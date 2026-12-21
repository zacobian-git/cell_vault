import os
from dotenv import load_dotenv
load_dotenv()
from flask import Flask, abort, render_template, redirect, url_for, flash, request, jsonify, send_from_directory, session, make_response
from flask_mail import Mail
from flask_login import LoginManager, login_user, logout_user, current_user, login_required
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed
from flask_wtf.csrf import CSRFProtect, CSRFError
from wtforms import StringField, PasswordField, SubmitField, SelectField, TextAreaField, IntegerField, BooleanField, DateField
from wtforms.validators import DataRequired, Email, Length, EqualTo, ValidationError, NumberRange, Optional, InputRequired
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from werkzeug.exceptions import HTTPException, SecurityError
from datetime import datetime, timedelta
from core.forms import ResetPasswordForm, password_strength, password_problem
from core.helpers import external_url
from core.uploads import DOCUMENT_EXTENSIONS, document_problem, served_type
from core.email_utils import generate_otp, send_otp_email, save_otp, verify_otp, otp_cooldown_left
from core.ratelimit import too_many, client_ip
from core import totp
from core.superadmin import (ActionError, IMPERSONATOR_KEY, audit, block_reason, create_super_admin,
                             stop_impersonation)
from core.enforcement import enforce_account_state, clear_auth_session, PASSWORD_RESET_MESSAGE
from core.db import db
from core.config import Config, IS_PRODUCTION, check_environment
from core import security
from core.growth import growth_summary, format_cells
from core.freezers import alerts_for as freezer_alerts
from core.lineage import (RELATIONS, RELATION_SHORT, parent_choices, current_parent, read_parent_form, apply_parent,
                          remove_links_for, family)
from core.plans import (requires_feature, cell_lines_left, cell_line_limit, effective_plan, has_feature, PLANS,
                         plan_context, platform_context, grant_plan, own_plan, PLAN_ORDER)
from core.platform_settings import setting
from core.helpers import (is_safe_redirect, workspace_user_ids_for, my_lab, can_view_cell_line, has_workspace_permission_on,
                          vial_totals, usage_totals, deduct_vials, parse_rack_box, csv_response, normalize_position,
                          position_taken, attention_items, can_act, can_delete_cell_line, cell_line_permissions, LOW_STOCK_THRESHOLD,
                          cell_line_health, boxes_for, BOX_ROWS, last_myco_tests, BOX_PRESETS, DEFAULT_BOX, MAX_BOX_ROWS, MAX_BOX_COLS,
                          box_sizes, box_size_of, find_box, clean_box_size, row_labels,
                          storage_tree, remember_places, place_in_use, split_rsb, PLACE_LIMITS,
                          documents_folder, document_path)
import json
import secrets
import uuid
import click

# Initialize Flask app
app = Flask(__name__)
app.config.from_object(Config)
for _level, _problem in check_environment(app.config):
    if _level == 'error':
        raise RuntimeError(f'Refusing to start: {_problem}')
    app.logger.warning('Configuration: %s', _problem)
if not app.config['SESSION_COOKIE_SECURE'] and os.environ.get('FLASK_ENV') not in ('development', 'testing'):
    # Easy to miss on a VPS: without FLASK_ENV=production, login cookies are also sent over plain http
    app.logger.warning('FLASK_ENV is not "production": secure cookies and HSTS are off. Set FLASK_ENV=production in .env on a server.')
# Render and Vercel terminate HTTPS at a proxy: trust its X-Forwarded-* headers so
# url_for(..., _external=True) builds https:// links (emails use external_url and APP_BASE_URL when it is set).
from werkzeug.middleware.proxy_fix import ProxyFix
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Before anything else: plain http goes to https in production
app.before_request(security.force_https)

# Initialize extensions
db.init_app(app)
mail = Mail(app)
csrf = CSRFProtect(app)

login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message_category = 'info'

# Register blueprints
from routes.team_routes import team_bp, inject_notification_data
from routes.culture_routes import culture_bp
from routes.inventory_routes import inventory_bp, _qr_svg
from core.registration import (parse_inventory, apply_inventory, occupancy_for, current_inventory, summarize, box_key,
                               ALL_INVENTORY_RIGHTS, DOC_TYPES as REG_DOC_TYPES)

app.register_blueprint(team_bp)
app.register_blueprint(culture_bp)
app.register_blueprint(inventory_bp)
from routes.freezer_routes import freezers_bp
from routes.billing_routes import billing_bp, razorpay_webhook
app.register_blueprint(billing_bp)
app.register_blueprint(freezers_bp)
from routes.superadmin_routes import superadmin_bp, impersonation_context
app.register_blueprint(superadmin_bp)
from routes.support_routes import support_bp
app.register_blueprint(support_bp)
from routes.community_routes import community_bp
app.register_blueprint(community_bp)
from routes.pwa_routes import pwa_bp
app.register_blueprint(pwa_bp)
csrf.exempt(razorpay_webhook)          # Razorpay signs its webhooks instead
app.context_processor(impersonation_context)
app.context_processor(plan_context)
app.add_template_filter(format_cells, 'cells')
app.context_processor(platform_context)          # PLAN_PRICES, PLAN_INFO, announcement, ...
app.context_processor(inject_notification_data)
app.jinja_env.globals['csp_nonce'] = security.csp_nonce

try:
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
except OSError as e:  # read-only filesystem
    app.logger.warning('Upload folder %s is not writable: %s', app.config['UPLOAD_FOLDER'], e)

IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

# Import all models so SQLAlchemy knows about every table
from models import (
    User, CellLine, StorageLocation, StorageBox, StoragePlace, Batch, UsageLog, Document, Protocol,
    OTPVerification, Role, Permission, UserPermission, Workspace,
    WorkspaceMember, Invitation, ActivityLog, TeamNotification,
    Culture, CultureObservation, PassagingLog, CryoThawLog, SharedCellLineData,
    Subscription, Payment, UsageLogPosition
)

# Auto-create all tables on startup (safe to run repeatedly; a race between workers is harmless)
with app.app_context():
    try:
        db.create_all()
    except Exception as e:  # e.g. two workers creating the same table at once, or the DB not reachable yet
        app.logger.warning('db.create_all() skipped: %s', e)
        db.session.rollback()


def _add_missing_columns():
    """create_all() never alters existing tables: add columns introduced after a table was first made."""
    # Keep in step with migrations/2026_12_superadmin.sql, 2026_12_platform_controls.sql, 2026_12_culture_reminders.sql
    # and 2026_12_plan_switching.sql
    false, true = ('FALSE', 'TRUE') if db.engine.dialect.name == 'postgresql' else ('0', '1')
    wanted = {
        'otp_verification': [('attempts', 'INTEGER NOT NULL DEFAULT 0')],
        'user': [('is_banned', f'BOOLEAN NOT NULL DEFAULT {false}'),
                 ('banned_reason', 'VARCHAR(255)'),
                 ('last_login_at', 'TIMESTAMP'),
                 ('must_reset_password', f'BOOLEAN NOT NULL DEFAULT {false}'),
                 ('totp_secret', 'VARCHAR(64)'),
                 ('cell_line_limit', 'INTEGER')],
        'workspace': [('is_active', f'BOOLEAN NOT NULL DEFAULT {true}'),
                      ('suspended_reason', 'VARCHAR(255)'),
                      ('deleted_at', 'TIMESTAMP')],
        'subscription': [('status', "VARCHAR(20) NOT NULL DEFAULT 'active'"),
                         ('cancelled_at', 'TIMESTAMP'),
                         ('next_plan', 'VARCHAR(20)'),
                         ('next_starts_at', 'TIMESTAMP'),
                         ('next_ends_at', 'TIMESTAMP')],
        'payment': [('offer_id', 'INTEGER REFERENCES offer(id) ON DELETE SET NULL'),
                    ('starts_later', f'BOOLEAN NOT NULL DEFAULT {false}'),
                    ('carried_value', 'INTEGER NOT NULL DEFAULT 0')],
        'auto_renewal': [('offer_id', 'INTEGER REFERENCES offer(id) ON DELETE SET NULL'),
                         ('starts_at', 'TIMESTAMP')],
        'public_profile': [('guidelines_accepted_at', 'TIMESTAMP'),
                           ('muted_until', 'TIMESTAMP'),
                           ('mute_reason', 'VARCHAR(255)')],
        'community_post': [('pending', f'BOOLEAN NOT NULL DEFAULT {false}')],
        'culture': [('next_observation', 'TIMESTAMP'),
                    ('reminder_email', f'BOOLEAN NOT NULL DEFAULT {true}'),
                    ('reminder_sent_for', 'TIMESTAMP')],
    }
    try:
        inspector = db.inspect(db.engine)
        for table, columns in wanted.items():
            if not inspector.has_table(table):
                continue
            have = {c['name'] for c in inspector.get_columns(table)}
            for name, ddl in columns:
                if name not in have:
                    with db.engine.begin() as conn:
                        conn.execute(db.text(f'ALTER TABLE "{table}" ADD COLUMN {name} {ddl}'))   # "user" is reserved in Postgres
                    app.logger.info('Added column %s.%s', table, name)
                    if (table, name) == ('culture', 'next_observation'):
                        # carry over the next observation already planned on each culture's observations
                        with db.engine.begin() as conn:
                            conn.execute(db.text(
                                'UPDATE culture SET next_observation = (SELECT MAX(o.next_observation) '
                                'FROM culture_observation o WHERE o.culture_id = culture.id)'))
    except Exception as e:  # another worker added it first, or the DB is not reachable yet
        app.logger.warning('Column check skipped: %s', e)


with app.app_context():
    _add_missing_columns()

# Foreign keys that pages filter by on every request. PostgreSQL does not index foreign keys by itself, and
# create_all() never adds an index to a table that already exists, so add them here (same names as the models').
_INDEXED = [('workspace_member', 'workspace_id'), ('workspace_member', 'user_id'), ('cell_line', 'user_id'),
            ('storage_location', 'cell_line_id'), ('storage_location', 'user_id'), ('storage_box', 'user_id'),
            ('batch', 'cell_line_id'), ('usage_log', 'cell_line_id'), ('document', 'cell_line_id'),
            ('culture', 'cell_line_id'), ('culture', 'user_id'), ('culture_observation', 'culture_id'),
            ('passaging_log', 'culture_id'), ('cryo_thaw_log', 'culture_id'), ('activity_log', 'workspace_id'),
            ('team_notification', 'user_id')]


def _add_missing_indexes():
    try:
        inspector = db.inspect(db.engine)
        for table, column in _INDEXED:
            if not inspector.has_table(table):
                continue
            if any(ix['column_names'][:1] == [column] for ix in inspector.get_indexes(table)):
                continue
            with db.engine.begin() as conn:
                conn.execute(db.text(f'CREATE INDEX IF NOT EXISTS ix_{table}_{column} ON "{table}" ({column})'))
            app.logger.info('Added index %s.%s', table, column)
    except Exception as e:  # another worker added it first, or the DB is not reachable yet
        app.logger.warning('Index check skipped: %s', e)


with app.app_context():
    _add_missing_indexes()


def _seed_community_lines():
    """Pages for the common cell lines, so Community is not empty on day one. Adds only what is missing."""
    from core.community import seed_lines
    try:
        added = seed_lines()
        if added:
            app.logger.info('Added %s community line pages', added)
    except Exception as e:  # another worker seeded first, or the DB is not reachable yet
        db.session.rollback()
        app.logger.warning('Community line seeding skipped: %s', e)


with app.app_context():
    _seed_community_lines()

# Custom Jinja2 filter
@app.template_filter('json_loads')
def json_loads_filter(value):
    return json.loads(value)

# Error handler
def _wants_json():
    return (request.path.startswith(('/api/', '/billing/checkout', '/billing/verify', '/billing/webhook', '/storage/places'))
            or request.accept_mimetypes.best == 'application/json' or request.headers.get('X-Requested-With') == 'fetch')


@app.errorhandler(500)
def handle_error(e):
    app.logger.exception('Error during request %s', request.path)
    db.session.rollback()
    if _wants_json():
        return jsonify({'error': 'Internal server error'}), 500
    return render_template('errors/500.html'), 500


_ERROR_TEXT = {
    400: ('Something was wrong with that request', 'The page could not read what was sent. Please go back and try again.'),
    403: ('You do not have access to this page', 'Your account is not allowed to open this. Ask your lab admin if you think it should be.'),
    404: ('Page not found', 'This page does not exist, or it was moved or removed.'),
    405: ('That page cannot be opened like this', 'Please use the buttons and links inside Cell Vault instead.'),
    413: ('That file is too large', 'Files can be at most 16 MB. Please choose a smaller file.'),
}


@app.errorhandler(HTTPException)
def handle_http_error(e):
    """Our own page (or JSON) for 4xx errors, instead of Werkzeug's plain one. 429 and 500 have their own handlers."""
    if isinstance(e, SecurityError):
        return e            # Host not in TRUSTED_HOSTS: no URL can be built for this request, so the plain 400
    if e.code == 429:
        return handle_too_many(e)
    if e.code not in _ERROR_TEXT:
        return e
    if _wants_json():
        return jsonify({'error': e.description or _ERROR_TEXT[e.code][0]}), e.code
    heading, message = _ERROR_TEXT[e.code]
    signed_in = current_user.is_authenticated
    return render_template('errors/error.html', code=e.code, heading=heading, message=message,
                           home=url_for('dashboard') if signed_in else url_for('index'),
                           home_label='Back to the dashboard' if signed_in else 'Go to the home page'), e.code


@app.errorhandler(CSRFError)
def handle_csrf_error(e):
    """The form's security token expired (page left open too long) or is missing: explain and let them retry."""
    if _wants_json():
        return jsonify({'error': 'Your session expired. Reload the page and try again.'}), 400
    flash('This page was open for a long time, so the form expired for your security. Please try again.', 'warning')
    back = request.referrer or ''
    if back.startswith(request.host_url):
        back = '/' + back[len(request.host_url):]
    return redirect(back if is_safe_redirect(back) else url_for('index'))


@app.errorhandler(429)
def handle_too_many(e):
    if _wants_json():
        return jsonify({'error': 'Too many attempts. Please wait a few minutes and try again.'}), 429
    flash('Too many attempts. Please wait a few minutes and try again.', 'danger')
    return redirect(url_for('login'))


# Banned users, suspended organizations, super admins kept in their console (core/enforcement.py)
app.before_request(enforce_account_state)


@app.after_request
def security_headers(response):
    """CSP with a per-request nonce, HSTS and the other hardening headers, and CORS for allowed origins only
    (core/security.py)."""
    return security.cors(security.security_headers(response))


@login_manager.user_loader
def load_user(user_id):
    """Session ids are 'id:stamp'; the stamp changes with the password, so a password change or reset
    signs out every other session and remember-me cookie."""
    uid, _, stamp = str(user_id).partition(':')
    if not uid.isdigit() or not stamp:
        return None
    user = db.session.get(User, int(uid))
    return user if user and secrets.compare_digest(user.session_stamp(), stamp) else None


def _norm_email(value):
    return (value or '').strip().lower()


def _user_by_email(email):
    return User.query.filter(db.func.lower(User.email) == _norm_email(email)).first()


# Forms
class RegistrationForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired(), Length(min=2, max=20)])
    email = StringField('Email', validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField('Password', validators=[DataRequired(), password_strength])
    confirm_password = PasswordField('Confirm Password', validators=[DataRequired(), EqualTo('password', message='Passwords must match.')])
    submit = SubmitField('Create account')
    
    def validate_username(self, username):
        user = User.query.filter(db.func.lower(User.username) == (username.data or '').strip().lower()).first()
        if user:
            raise ValidationError('Username is already taken. Please choose a different one.')
            
    def validate_email(self, email):
        if _user_by_email(email.data):
            raise ValidationError('Email is already registered. Please use a different one.')

class LoginForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])
    remember = BooleanField('Remember Me')
    submit = SubmitField('Login')

class CellLineForm(FlaskForm):
    name = StringField('Cell Line Name', validators=[DataRequired(), Length(max=100)])
    source = StringField('Source', validators=[DataRequired(), Length(max=100)])
    species = SelectField('Species', choices=[
        ('human', 'Human'), 
        ('mouse', 'Mouse'),
        ('rat', 'Rat'),
        ('hamster', 'Hamster'),
        ('monkey', 'Monkey'),
        ('other', 'Other')
    ], validators=[DataRequired()])
    cell_type = StringField('Cell Type', validators=[DataRequired(), Length(max=100)])
    passage_number = IntegerField('Passage Number', validators=[InputRequired(message='Enter the current passage (0 if just received).'), NumberRange(min=0, max=500)])
    growth_medium = StringField('Growth Medium', validators=[Length(max=200)])
    culture_conditions = TextAreaField('Culture Conditions')
    doubling_time = StringField('Doubling Time', validators=[Length(max=50)])
    genetic_modification = TextAreaField('Genetic Modifications')
    contamination_status = SelectField('Contamination Status', choices=[
        ('not_tested', 'Not Tested'),
        ('negative', 'Negative'),
        ('positive', 'Positive')
    ], validators=[DataRequired()])
    # Additional Information fields
    description = TextAreaField('Description')
    special_properties = TextAreaField('Special Properties')
    applications = TextAreaField('Applications')
    submit = SubmitField('Save Cell Line')

class StorageLocationForm(FlaskForm):
    room_number = StringField('Room Number', validators=[DataRequired(), Length(max=50)])
    freezer_name = StringField('Freezer Name/Number', validators=[DataRequired(), Length(max=100)])
    rack_number = StringField('Rack Number', validators=[DataRequired(), Length(max=40)])
    box_number = StringField('Box Number', validators=[DataRequired(), Length(max=40)])
    vial_position = StringField('Vial Position (e.g., A3, B2)', validators=[DataRequired(), Length(max=20)])
    submit = SubmitField('Add Storage Location')

    def validate_vial_position(self, field):
        pos = normalize_position(field.data)
        if not pos:
            raise ValidationError('Use a box position: a row letter and a column number, e.g. C4.')
        field.data = pos

    def rack_shelf_box(self):
        return f"Rack {self.rack_number.data.strip()}, Box {self.box_number.data.strip()}"

    def slot_conflict(self, owner_id, exclude_id=None):
        """Adds a form error and returns True if the slot is outside the box or another vial already occupies it."""
        rows, cols = box_size_of(owner_id, self.room_number.data, self.freezer_name.data, self.rack_shelf_box())
        if not normalize_position(self.vial_position.data, rows, cols):
            self.vial_position.errors = list(self.vial_position.errors) + [
                f'{self.vial_position.data} is outside this {rows} × {cols} box (rows A–{row_labels(rows)[-1]}, columns 1–{cols}).']
            return True
        clash = position_taken(owner_id, self.room_number.data, self.freezer_name.data,
                               self.rack_shelf_box(), self.vial_position.data, exclude_id)
        if clash:
            holder = clash.cell_line.name if can_view_cell_line(clash.cell_line) else 'a vial of another lab member'
            self.vial_position.errors = list(self.vial_position.errors) + [
                f'{self.vial_position.data} in this box already holds {holder}.']
        return bool(clash)

class BatchForm(FlaskForm):
    batch_number = StringField('Batch/Lot Number', validators=[DataRequired(), Length(max=50)])
    thawing_date = DateField('Thawing Date', format='%Y-%m-%d', validators=[Optional()])
    expansion_details = TextAreaField('Expansion Details')
    cryopreservation_date = DateField('Cryopreservation Date', format='%Y-%m-%d', validators=[Optional()])
    vial_count = IntegerField('Number of Vials', validators=[DataRequired(), NumberRange(min=1)])
    submit = SubmitField('Add Batch Information')

class DocumentForm(FlaskForm):
    title = StringField('Document Title', validators=[DataRequired(), Length(max=100)])
    document_type = SelectField('Document Type', choices=[
        ('str_auth', 'STR Authentication'),
        ('mycoplasma', 'Mycoplasma Test'),
        ('certificate', 'Certificate'),
        ('other', 'Other')
    ], validators=[DataRequired()])
    file = FileField('Upload File', validators=[FileAllowed(sorted(DOCUMENT_EXTENSIONS))])
    description = TextAreaField('Description', validators=[Length(max=5000)])
    submit = SubmitField('Upload Document')

    def validate_file(self, field):
        if field.data and getattr(field.data, 'filename', ''):
            problem = document_problem(field.data)
            if problem:
                raise ValidationError(problem)

class UsageLogForm(FlaskForm):
    purpose = TextAreaField('Purpose of Use', validators=[DataRequired()])
    vials_used = IntegerField('Number of Vials Used', validators=[DataRequired(), NumberRange(min=1)])
    notes = TextAreaField('Notes')
    date = DateField('Date', format='%Y-%m-%d', default=datetime.now, validators=[Optional()])
    submit = SubmitField('Log Usage')

class VerifyEmailForm(FlaskForm):
    otp = StringField('Verification Code', validators=[DataRequired()])
    submit = SubmitField('Verify Email')

class ForgotPasswordForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    submit = SubmitField('Request Password Reset')

# Profile routes
@app.route('/profile')
@login_required
def profile():
    uid = current_user.id
    lab = my_lab(current_user)
    team = None
    if lab is not None:
        me = WorkspaceMember.query.filter_by(workspace_id=lab.id, user_id=uid).first()
        team = {'id': lab.id, 'members': len({m.user_id for m in lab.members} | {lab.owner_id}),
                'role': 'Lab admin' if lab.owner_id == uid else (me.role.name.title() if me and me.role else 'Member'),
                'admin': lab.owner.full_name or lab.owner.username if lab.owner else None}
    stats = {
        'cell_lines': CellLine.query.filter_by(user_id=uid).count(),
        'vials': StorageLocation.query.filter_by(user_id=uid).count(),
        'documents': Document.query.filter_by(user_id=uid).count(),
        'team': team['members'] if team else 0,
    }
    joined = current_user.date_joined.strftime('%d %b %Y') if current_user.date_joined else None
    return render_template('profile.html', stats=stats, team=team, joined=joined,
                           max_photo_mb=PROFILE_PHOTO_MAX_MB,
                           display_name=current_user.full_name or current_user.username)

@app.route('/complete-profile', methods=['GET', 'POST'])
@login_required
def complete_profile():
    """Step 4: Profile completion after email verification"""
    # If user already has completed profile, redirect to dashboard
    if current_user.full_name and current_user.company and current_user.designation:
        return redirect(url_for('dashboard'))
    
    if request.method == 'POST':
        # Update user profile information
        def clean(name, limit):
            return (request.form.get(name) or '').strip()[:limit] or None
        current_user.full_name = clean('full_name', 100)
        current_user.company = clean('company', 100)
        current_user.designation = clean('designation', 100)
        current_user.address = clean('address', 2000)
        
        db.session.commit()
        
        flash('Profile completed successfully! Welcome to Cell Vault.', 'success')
        return redirect(url_for('dashboard'))
    
    return render_template('profile_completion.html')

def allowed_file(filename):
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in app.config['ALLOWED_EXTENSIONS']


PROFILE_PHOTO_MAX_MB = 5
_IMAGE_SIGNATURES = (
    (b'\x89PNG\r\n\x1a\n', 'png'),
    (b'\xff\xd8\xff', 'jpg'),
    (b'GIF87a', 'gif'),
    (b'GIF89a', 'gif'),
)


def _sniff_image(head):
    """Return the real image type from the first bytes of the file, or None."""
    for sig, kind in _IMAGE_SIGNATURES:
        if head.startswith(sig):
            return kind
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'
    return None


def _remove_profile_file(filename):
    if not filename:
        return
    path = os.path.join(app.config['UPLOAD_FOLDER'], os.path.basename(filename))
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError as e:
        app.logger.warning('Could not delete old profile photo %s: %s', filename, e)


def _photo_response(ok, message, status=200):
    """JSON for the click-to-upload avatar (fetch), redirect + flash for a plain form post."""
    wants_json = request.headers.get('X-Requested-With') == 'fetch' or request.accept_mimetypes.best == 'application/json'
    if wants_json:
        url = (url_for('static', filename='uploads/' + current_user.profile_picture)
               if current_user.profile_picture else None)
        return jsonify(ok=ok, message=message, url=url), (status if not ok else 200)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('profile'))


@app.route('/upload_profile_picture', methods=['POST'])
@login_required
def upload_profile_picture():
    file = request.files.get('profile_picture')
    if not file or not file.filename:
        return _photo_response(False, 'Choose an image to upload.', 400)
    data = file.read(PROFILE_PHOTO_MAX_MB * 1024 * 1024 + 1)
    if len(data) > PROFILE_PHOTO_MAX_MB * 1024 * 1024:
        return _photo_response(False, f'That image is larger than {PROFILE_PHOTO_MAX_MB} MB.', 413)
    kind = _sniff_image(data[:16])
    if not kind:
        return _photo_response(False, 'Only PNG, JPG, GIF or WebP images can be used as a profile photo.', 400)
    # A new name each time so browsers don't keep showing the cached old photo
    filename = f"profile_{current_user.id}_{uuid.uuid4().hex[:8]}.{kind}"
    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    with open(os.path.join(app.config['UPLOAD_FOLDER'], filename), 'wb') as fh:
        fh.write(data)
    old = current_user.profile_picture
    current_user.profile_picture = filename
    db.session.commit()
    if old and old != filename:
        _remove_profile_file(old)
    return _photo_response(True, 'Profile photo updated.')


@app.route('/remove_profile_picture', methods=['POST'])
@login_required
def remove_profile_picture():
    old = current_user.profile_picture
    current_user.profile_picture = None
    db.session.commit()
    _remove_profile_file(old)
    return _photo_response(True, 'Profile photo removed.')


@app.route('/update_profile', methods=['POST'])
@login_required
def update_profile():
    def clean(name, limit):
        return (request.form.get(name) or '').strip()[:limit] or None
    current_user.full_name = clean('full_name', 100)
    current_user.company = clean('company', 100)
    current_user.designation = clean('designation', 100)
    current_user.address = clean('address', 2000)
    db.session.commit()
    flash('Profile updated successfully!', 'success')
    return redirect(url_for('profile'))

@app.route('/change_password', methods=['POST'])
@login_required
def change_password():
    current_password = request.form.get('current_password')
    new_password = request.form.get('new_password')
    confirm_password = request.form.get('confirm_password')
    
    if not current_password or not check_password_hash(current_user.password, current_password):
        flash('Current password is incorrect.', 'danger')
    elif password_problem(new_password):
        flash(password_problem(new_password), 'danger')
    elif new_password != confirm_password:
        flash('New passwords do not match.', 'danger')
    else:
        user = current_user._get_current_object()     # the real User: login_user() with the proxy itself recurses
        user.password = generate_password_hash(new_password)
        db.session.commit()
        login_user(user)                # new session id for this browser; every other session is signed out
        security.password_changed(user, 'changed')
        flash('Password changed. Any other devices signed in to your account have been signed out.', 'success')
    return redirect(url_for('profile'))

# Routes
@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    return render_template('index.html')

@app.route('/get-started')
def get_started():
    """Redirect to registration as the first step"""
    return redirect(url_for('register'))

@app.route('/register', methods=['GET', 'POST'])
def register():
    """User registration"""
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    if not setting('signups_open'):        # people invited to a workspace can still join (team.register_from_invitation)
        flash('New sign-ups are closed at the moment. If your lab invited you, use the link in the invitation email.', 'info')
        return redirect(url_for('login'))

    form = RegistrationForm()
    if request.method == 'POST' and too_many('register', client_ip(), 10, 3600):
        abort(429)
    if form.validate_on_submit():
        try:
            # Someone who signs up creates their own lab, so they administer it.
            # Roles for other people are chosen by that admin when adding them to a workspace.
            role_obj = Role.query.filter_by(name='admin').first()
            if not role_obj:
                role_obj = Role(name='admin', description='Full access to all workspace features')
                db.session.add(role_obj)
                db.session.commit()

            hashed_password = generate_password_hash(form.password.data)
            user = User(username=form.username.data.strip(), email=_norm_email(form.email.data), password=hashed_password,
                        role='admin', role_id=role_obj.id)

            # Create user workspace
            user.workspace_id = str(uuid.uuid4())

            db.session.add(user)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.exception('Creating an account failed')
            flash('An error occurred during registration. Please try again.', 'danger')
            return render_template('register.html', form=form)

        try:
            otp = generate_otp()
            email_sent = send_otp_email(user.email, otp, 'verification')

            if email_sent:
                save_otp(user.email, otp, 'verification')
                session['email_for_verification'] = user.email
                session['user_id_for_verification'] = user.id
                flash('Your account has been created! Please verify your email with the code sent to your inbox.', 'success')
                return redirect(url_for('verify_email'))
            else:
                flash('Your account has been created, but we could not send the verification email. You can still log in and verify later.', 'warning')
                return redirect(url_for('login'))
        except Exception:
            app.logger.exception('Sending the verification email failed')
            flash('Your account has been created! You can now log in.', 'success')
            return redirect(url_for('login'))

    return render_template('register.html', form=form)

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    """Direct signup route (alias for register)"""
    return register()

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        # If authenticated but profile not complete, redirect to profile completion
        if not current_user.full_name or not current_user.company or not current_user.designation:
            return redirect(url_for('complete_profile'))
        return redirect(url_for('dashboard'))
    
    form = LoginForm()
    if form.validate_on_submit():
        email = _norm_email(form.email.data)
        if too_many('login-ip', client_ip(), 30, 900) or too_many('login-email', email, 10, 900):
            abort(429)
        user = _user_by_email(email)
        if security.login_locked(email):         # counted in the database, so it holds across every worker
            security.login_refused(email, user)
            flash(f'Too many failed sign-ins. Wait {security.LOCK_WINDOW.seconds // 60} minutes and try again, '
                  'or reset your password.', 'danger')
            return render_template('login.html', title='Login', form=form), 429
        if user and user.must_reset_password:
            # An admin replaced the password with a random one, so nobody can know it: say what to do
            flash(PASSWORD_RESET_MESSAGE, 'warning')
            return redirect(url_for('forgot_password'))
        # Hash the password even when there is no such account, so the answer takes as long either way
        password_ok = check_password_hash(user.password if user else _DUMMY_HASH, form.password.data) and user is not None
        if not password_ok:
            security.login_failed(email, user)
        if password_ok:
            blocked = block_reason(user)
            if blocked:
                flash(blocked, 'danger')
                return render_template('login.html', title='Login', form=form)
            # Check if email is verified
            if not user.is_email_verified:
                session['email_for_verification'] = user.email
                if otp_cooldown_left(user.email, 'verification'):
                    flash('Please verify your email first. Use the code we sent you a moment ago.', 'warning')
                    return redirect(url_for('verify_email'))
                otp = generate_otp()
                if send_otp_email(user.email, otp, 'verification'):
                    save_otp(user.email, otp, 'verification')
                    session['email_for_verification'] = user.email
                    flash('Please verify your email first. A new verification code has been sent to your email.', 'warning')
                    return redirect(url_for('verify_email'))
                else:
                    flash('There was an issue sending the verification email. Please try again.', 'danger')
                    return redirect(url_for('login'))
            
            next_page = request.args.get('next')
            if user.is_super_admin:
                if user.totp_secret:
                    session['pending_2fa'] = {'uid': user.id, 'stamp': user.session_stamp(),
                                              'remember': bool(form.remember.data),
                                              'at': datetime.utcnow().timestamp()}
                    return redirect(url_for('login_2fa'))
                return _finish_super_admin_login(user, remember=form.remember.data, with_2fa=False)

            session.pop(IMPERSONATOR_KEY, None)
            login_user(user, remember=form.remember.data)
            user.last_login_at = datetime.utcnow()
            db.session.commit()
            security.login_succeeded(user)
            
            # Check if profile is complete
            if not user.full_name or not user.company or not user.designation:
                flash('Please complete your profile to continue.', 'info')
                return redirect(url_for('complete_profile'))
            
            return redirect(next_page if is_safe_redirect(next_page) else url_for('dashboard'))
        else:
            flash('Login unsuccessful. Please check email and password.', 'danger')
    return render_template('login.html', title='Login', form=form)


PENDING_2FA_SECONDS = 300
_DUMMY_HASH = generate_password_hash('no account has this password')


def _finish_super_admin_login(user, remember, with_2fa):
    clear_auth_session()
    login_user(user, remember=False)        # the console never stays signed in after the browser closes
    user.last_login_at = datetime.utcnow()
    audit('superadmin_login', 'user', user.id, actor=user, two_factor=with_2fa)
    db.session.commit()
    security.login_succeeded(user)
    return redirect(url_for('superadmin.dashboard'))


@app.route('/login/2fa', methods=['GET', 'POST'])
def login_2fa():
    """Second step for super admins with two-factor authentication on."""
    pending = session.get('pending_2fa') or {}
    user = db.session.get(User, pending.get('uid')) if pending.get('uid') else None
    expired = datetime.utcnow().timestamp() - pending.get('at', 0) > PENDING_2FA_SECONDS
    if (user is None or expired or not user.totp_secret or not user.is_super_admin
            or not secrets.compare_digest(user.session_stamp(), pending.get('stamp', ''))):
        session.pop('pending_2fa', None)
        flash('Please sign in again.', 'warning')
        return redirect(url_for('login'))
    if request.method == 'POST':
        if too_many('2fa-user', str(user.id), 5, 300) or too_many('2fa-ip', client_ip(), 20, 900):
            session.pop('pending_2fa', None)
            abort(429)
        if totp.verify(user.totp_secret, request.form.get('code')):
            return _finish_super_admin_login(user, remember=pending.get('remember', False), with_2fa=True)
        security.two_factor_failed(user)
        flash('That code is not right. Use the newest code from your authenticator app.', 'danger')
    return render_template('login_2fa.html', title='Two-factor authentication')

@app.route('/logout', methods=['POST'])
def logout():
    if session.get(IMPERSONATOR_KEY) and stop_impersonation() is not None:
        flash('Back to your super admin account.', 'success')
        return redirect(url_for('superadmin.dashboard'))
    logout_user()
    clear_auth_session()
    for key in list(session.keys()):
        if key == 'email_for_verification':
            session.pop(key)
    return redirect(url_for('index'))

@app.route('/verify-email', methods=['GET', 'POST'])
def verify_email():
    """Email verification after registration"""
    if current_user.is_authenticated and current_user.is_email_verified:
        return redirect(url_for('dashboard'))

    if 'email_for_verification' not in session:
        flash('No email to verify. Please register or login first.', 'warning')
        return redirect(url_for('login'))

    form = VerifyEmailForm()
    if form.validate_on_submit():
        email = session['email_for_verification']
        otp = form.otp.data
        if too_many('otp-ip', client_ip(), 30, 900):
            abort(429)

        if verify_otp(email, otp, 'verification'):
            user = _user_by_email(email)
            if user and (user.is_super_admin or block_reason(user)):
                # Never a shortcut past two-factor or a ban: confirm the address, then sign in normally
                user.is_email_verified = True
                user.email_verified_at = datetime.utcnow()
                db.session.commit()
                session.pop('email_for_verification', None)
                flash('Email verified. Please sign in.', 'success')
                return redirect(url_for('login'))
            if user:
                user.is_email_verified = True
                user.email_verified_at = datetime.utcnow()
                db.session.commit()

                login_user(user)

                session.pop('email_for_verification', None)

                flash('Email successfully verified! Please complete your profile.', 'success')
                return redirect(url_for('complete_profile'))
            else:
                flash('User not found. Please register again.', 'danger')
                return redirect(url_for('register'))
        else:
            flash('Invalid or expired verification code. Please try again.', 'danger')

    return render_template('verify_email.html', title='Verify Email', form=form)

@app.route('/resend-verification', methods=['POST'])
def resend_verification():
    if 'email_for_verification' not in session:
        flash('No email to verify. Please register or login first.', 'warning')
        return redirect(url_for('login'))
    
    email = session['email_for_verification']
    wait = otp_cooldown_left(email, 'verification')
    if wait:
        flash(f'Please wait {wait} seconds before asking for another code.', 'warning')
        return redirect(url_for('verify_email'))
    if too_many('otp-send', email, 5, 3600):
        abort(429)
    otp = generate_otp()

    if send_otp_email(email, otp, 'verification'):
        save_otp(email, otp, 'verification')
        flash('A new verification code has been sent to your email.', 'success')
    else:
        flash('There was an issue sending the verification email. Please try again.', 'danger')
    
    return redirect(url_for('verify_email'))

@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    
    form = ForgotPasswordForm()
    if form.validate_on_submit():
        email = _norm_email(form.email.data)
        if too_many('forgot-ip', client_ip(), 10, 3600):
            abort(429)
        user = _user_by_email(email)
        # The same answer whether or not the address has an account, so the page can't be used to find accounts
        if user and not otp_cooldown_left(user.email, 'reset_password') and not too_many('otp-send', user.email, 5, 3600):
            otp = generate_otp()
            if send_otp_email(user.email, otp, 'reset_password'):
                save_otp(user.email, otp, 'reset_password')
            else:
                app.logger.error('Could not send the password reset email')
        session['email_for_reset'] = email
        flash('If that email has an account, a reset code is on its way. It expires in 10 minutes.', 'info')
        return redirect(url_for('reset_password'))
    
    return render_template('forgot_password.html', title='Forgot Password', form=form)

@app.route('/reset-password', methods=['GET', 'POST'])
def reset_password():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    
    # Check if we have an email for reset
    if 'email_for_reset' not in session:
        flash('No password reset requested. Please submit a forgot password request first.', 'warning')
        return redirect(url_for('forgot_password'))
    
    form = ResetPasswordForm()
    if form.validate_on_submit():
        email = session['email_for_reset']
        otp = form.otp.data
        if too_many('otp-ip', client_ip(), 30, 900):
            abort(429)

        if verify_otp(email, otp, 'reset_password'):
            # Update user's password
            user = _user_by_email(email)
            if user:
                hashed_password = generate_password_hash(form.password.data)
                user.password = hashed_password
                user.must_reset_password = False
                db.session.commit()
                security.password_changed(user, 'reset')
                
                # Clear the session
                session.pop('email_for_reset', None)
                
                flash('Your password has been updated! You can now log in with your new password.', 'success')
                return redirect(url_for('login'))
            else:
                flash('User not found. Please try again.', 'danger')
                return redirect(url_for('forgot_password'))
        else:
            flash('Invalid or expired reset code. Please try again.', 'danger')
    
    return render_template('reset_password.html', title='Reset Password', form=form)

@app.route('/dashboard')
@login_required
def dashboard():
    user_ids = workspace_user_ids_for(current_user)
    now = datetime.now()

    cell_lines = CellLine.query.filter(CellLine.user_id.in_(user_ids)).all()
    ids = [cl.id for cl in cell_lines]
    stock = vial_totals(ids)
    total_vials = sum(stock.values())
    out_of_stock = sum(1 for cl in cell_lines if stock.get(cl.id, 0) == 0)
    low_stock = sum(1 for cl in cell_lines if 0 < stock.get(cl.id, 0) < LOW_STOCK_THRESHOLD)
    positive = sum(1 for cl in cell_lines if cl.contamination_status == 'positive')

    # Cultures: count, and the next check due for each (latest observation's "next observation")
    active = Culture.query.filter(Culture.user_id.in_(user_ids), Culture.is_active.is_(True)) \
        .options(db.joinedload(Culture.cell_line)).all()
    latest = {}
    if active:
        for obs in CultureObservation.query.filter(CultureObservation.culture_id.in_([c.id for c in active])) \
                .order_by(CultureObservation.observation_date).all():
            latest[obs.culture_id] = obs          # ordered ascending, so the last write wins
    tasks = []
    for c in active:
        obs = latest.get(c.id)
        if obs and obs.next_observation:
            due = obs.next_observation
            state = 'bad' if due < now else ('warn' if due.date() == now.date() else 'ok')
            tasks.append(dict(culture=c, due=due, state=state))
        elif not obs and (now - c.start_date).days >= 2:
            tasks.append(dict(culture=c, due=None, state='warn'))   # started but never checked
    tasks.sort(key=lambda t: (t['due'] is not None, t['due'] or now))

    recent_logs = UsageLog.query.filter(UsageLog.cell_line_id.in_(ids), UsageLog.date >= now - timedelta(days=14)) \
        .options(db.joinedload(UsageLog.cell_line), db.joinedload(UsageLog.user)) \
        .order_by(UsageLog.date.desc()).limit(6).all() if ids else []

    # Vials taken per week, last 12 weeks (weeks start on Monday), and the 12 weeks before for comparison
    this_monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    first_week = this_monday - timedelta(weeks=11)
    weeks = [dict(start=first_week + timedelta(weeks=i), label=(first_week + timedelta(weeks=i)).strftime('%d %b'), vials=0, entries=0) for i in range(12)]
    prev_total = 0
    if ids:
        for log in UsageLog.query.filter(UsageLog.cell_line_id.in_(ids), UsageLog.date >= first_week - timedelta(weeks=12)) \
                .with_entities(UsageLog.date, UsageLog.vials_used).all():
            i = (log.date - first_week).days // 7
            if 0 <= i < 12:
                weeks[i]['vials'] += log.vials_used or 0
                weeks[i]['entries'] += 1
            elif i < 0:
                prev_total += log.vials_used or 0
    usage = dict(weeks=weeks, total=sum(w['vials'] for w in weeks), prev=prev_total,
                 peak=max(weeks, key=lambda w: w['vials']), top=max([w['vials'] for w in weeks] + [1]))

    # Mycoplasma: status split, and lines without a test report in the last 90 days
    myco_last = last_myco_tests(ids)
    myco = dict(negative=0, not_tested=0, positive=0)
    for cl in cell_lines:
        myco[cl.contamination_status if cl.contamination_status in myco else 'not_tested'] += 1
    myco_due = sum(1 for cl in cell_lines if not myco_last.get(cl.id) or (now - myco_last[cl.id]).days > 90)
    str_done = db.session.query(Document.cell_line_id).filter(Document.cell_line_id.in_(ids), Document.document_type == 'str_auth') \
        .distinct().count() if ids else 0

    # Stock, lowest first: the lines most likely to run out
    stock_rows = sorted(({'cl': cl, 'vials': stock.get(cl.id, 0)} for cl in cell_lines), key=lambda r: (r['vials'], r['cl'].name.lower()))
    for r in stock_rows:
        r['state'] = 'out' if r['vials'] == 0 else ('low' if r['vials'] < LOW_STOCK_THRESHOLD else 'ok')
    stock_top = max([r['vials'] for r in stock_rows] + [1])

    # Freezer space: positions filled vs positions in every box (each box at its own size)
    box_info = {}                                   # (owner, box key) -> [room, freezer, rows, cols, vials]
    for b in StorageBox.query.filter(StorageBox.user_id == current_user.id).all():
        box_info[(b.user_id, box_key(b.room_number, b.freezer_name, b.rack_shelf_box))] = [b.room_number, b.freezer_name, b.rows, b.cols, 0]
    for uid, room, freezer, rsb in StorageLocation.query.filter(StorageLocation.user_id == current_user.id).with_entities(
            StorageLocation.user_id, StorageLocation.room_number, StorageLocation.freezer_name, StorageLocation.rack_shelf_box).all():
        info = box_info.setdefault((uid, box_key(room, freezer, rsb)), [room, freezer, *DEFAULT_BOX, 0])
        info[4] += 1
    by_freezer = {}
    for (uid, _), (room, freezer, rows, cols, vials) in box_info.items():
        f = by_freezer.setdefault((uid, room.strip().lower(), freezer.strip().lower()),
                                  dict(room=room, freezer=freezer, boxes=0, used=0, capacity=0))
        f['boxes'] += 1
        f['used'] += min(vials, rows * cols)
        f['capacity'] += rows * cols
    freezers = sorted(by_freezer.values(), key=lambda f: (-f['used'] / f['capacity'], f['freezer'].lower()))
    for f in freezers:
        f['pct'] = round(100 * f['used'] / f['capacity'])
    space = dict(capacity=sum(f['capacity'] for f in freezers), used=sum(f['used'] for f in freezers),
                 empty_boxes=sum(1 for info in box_info.values() if not info[4]))

    return render_template('dashboard.html', title='Dashboard', now=now,
                           kpi=dict(lines=len(cell_lines), positive=positive, vials=total_vials, boxes=len(box_info),
                                    low=low_stock, out=out_of_stock, cultures=len(active), due=sum(1 for t in tasks if t['state'] != 'ok')),
                           attention=attention_items(cell_lines, stock),
                           tasks=tasks[:6], recent_logs=recent_logs,
                           usage=usage, myco=myco, myco_due=myco_due, str_done=str_done, space=space,
                           stock_rows=stock_rows[:8], stock_more=max(len(stock_rows) - 8, 0), stock_top=stock_top,
                           freezers=freezers[:6], freezer_more=max(len(freezers) - 6, 0),
                           team_view=len(user_ids) > 1, team_size=len(user_ids),
                           freezer_alerts=freezer_alerts(current_user))


def _duplicate_name(owner_id, name, exclude_id=None):
    q = CellLine.query.filter(CellLine.user_id == owner_id, db.func.lower(CellLine.name) == (name or '').strip().lower())
    if exclude_id:
        q = q.filter(CellLine.id != exclude_id)
    return q.first() is not None


def _parent_setting(cell_line):
    """What the 'Derived from' fields show: what was typed, else the saved link, else ?parent= on a new line."""
    if request.method == 'POST':
        return dict(id=request.form.get('parent_id', type=int), relation=request.form.get('parent_relation') or 'derived',
                    note=request.form.get('parent_note') or '')
    link = current_parent(cell_line)
    if link:
        return dict(id=link.parent_id, relation=link.relation, note=link.note or '')
    return dict(id=request.args.get('parent', type=int) if cell_line is None else None,
                relation=request.args.get('relation') if request.args.get('relation') in RELATIONS else 'derived', note='')


def _render_cell_line_form(form, mode, cell_line=None, errors=None, can=None, details_locked=False, parent_error=None):
    owner_id = cell_line.user_id if cell_line else current_user.id
    stored = current_inventory(cell_line)          # what is in the database now
    inventory = dict(stored)                         # what the page starts from
    if request.method == 'POST':                     # after a failed save, keep what the user typed
        stored_keys = {box_key(b['room'], b['freezer'], b['rsb']) for b in stored['boxes']}
        try:
            inventory['batches'] = [b for b in json.loads(request.form.get('batches_json') or '[]') if isinstance(b, dict)]
            inventory['boxes'] = [dict(b, existing=box_key(b.get('room'), b.get('freezer'), b.get('rsb')) in stored_keys)
                                  for b in json.loads(request.form.get('positions_json') or '[]') if isinstance(b, dict)]
        except ValueError:
            pass
    return render_template('cell_lines/form.html', title='Register cell line' if mode == 'new' else f'Edit {cell_line.name}',
                           form=form, mode=mode, cell_line=cell_line, setup_errors=errors or {},
                           setup=request.form if request.method == 'POST' else {},
                           inventory=inventory, stored=stored if cell_line else dict(batches=[], boxes=[]),
                           can=can or ALL_INVENTORY_RIGHTS,
                           occupancy=occupancy_for(owner_id, cell_line.id if cell_line else None),
                           doc_types=REG_DOC_TYPES, box_rows=BOX_ROWS, box_presets=BOX_PRESETS,
                           max_rows=MAX_BOX_ROWS, max_cols=MAX_BOX_COLS, details_locked=details_locked,
                           places=storage_tree(owner_id),
                           parent_lines=parent_choices(cell_line), parent=_parent_setting(cell_line),
                           relations=RELATIONS, parent_error=parent_error,
                           start_step=request.args.get('step', type=int), start_box=request.args.get('box', ''), today=datetime.now().strftime('%Y-%m-%d'))


def _save_cell_line(form, cell_line, plan, success_message):
    """Commit the line and its inventory plan together; clean up files only once the commit is final."""
    saved = None
    try:
        saved, remove_later = apply_inventory(cell_line, plan, current_user.id, documents_folder())
        db.session.commit()
    except Exception:
        db.session.rollback()
        if saved and os.path.exists(saved):
            os.remove(saved)
        app.logger.exception('Saving cell line failed')
        flash('Could not save. Nothing was changed; please try again.', 'danger')
        return False
    _remove_files(remove_later)
    flash(success_message, 'success')
    return True


@app.route('/cell_line/new', methods=['GET', 'POST'])
@login_required
def new_cell_line():
    if cell_lines_left(current_user) == 0:
        flash(f'Your account includes up to {cell_line_limit(current_user)} cell lines. '
              'Upgrade your plan or contact us to register more.', 'warning')
        return redirect(url_for('billing.billing', need='lab'))
    form = CellLineForm()
    if request.method == 'POST':
        valid = form.validate_on_submit()
        plan, errors = parse_inventory(request.form, request.files, current_user.id, current_user.id)
        parent_id, relation, note, parent_error = read_parent_form(request.form)
        if valid and _duplicate_name(current_user.id, form.name.data):
            form.name.errors = list(form.name.errors) + ['You already have a cell line with this name.']
            valid = False
        if valid and not errors and not parent_error:
            cell_line = CellLine(user_id=current_user.id, **{f: getattr(form, f).data for f in CELL_LINE_FIELDS})
            cell_line.name = cell_line.name.strip()
            db.session.add(cell_line)
            apply_parent(cell_line, parent_id, relation, note)
            extras = summarize(plan)
            if _save_cell_line(form, cell_line, plan, f'{cell_line.name} registered' + (f' ({extras}).' if extras else '.')):
                return redirect(url_for('cell_line_detail', cell_line_id=cell_line.id))
        else:
            flash('Please fix the highlighted fields.', 'danger')
        return _render_cell_line_form(form, 'new', errors=errors, parent_error=parent_error)
    # Registering a line derived from another (?parent=): start from the parent's details
    parent_id = request.args.get('parent', type=int)
    parent = db.session.get(CellLine, parent_id) if parent_id else None
    if parent and parent_id in {i for i, _ in parent_choices()}:
        for field in ('species', 'cell_type', 'growth_medium', 'culture_conditions', 'doubling_time', 'passage_number'):
            getattr(form, field).data = getattr(parent, field)
        form.source.data = f'Derived in-house from {parent.name}'[:100]
    return _render_cell_line_form(form, 'new')


@app.route('/cell_line/<int:cell_line_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_cell_line(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    can = cell_line_permissions(cell_line)
    # The same page edits the line and its vials. Someone allowed to manage vials or reports but not the
    # line's details gets the page with the details locked.
    details_locked = not can.get('edit_cell_line')
    if details_locked and not any(can.get(k) for k in INVENTORY_RIGHTS):
        flash('You do not have permission to edit this cell line.', 'danger')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))

    form = CellLineForm(obj=cell_line) if request.method == 'GET' or details_locked else CellLineForm()
    if request.method == 'POST':
        # Details locked: only the CSRF token is checked here; the line's own fields are not read at all
        valid = FlaskForm().validate_on_submit() if details_locked else form.validate_on_submit()
        plan, errors = parse_inventory(request.form, request.files, cell_line.user_id, current_user.id, cell_line, can)
        parent_error = None
        if not details_locked:
            parent_id, relation, note, parent_error = read_parent_form(request.form, cell_line)
        if valid and not details_locked and _duplicate_name(cell_line.user_id, form.name.data, exclude_id=cell_line.id):
            form.name.errors = list(form.name.errors) + ['Another cell line already uses this name.']
            valid = False
        if valid and not errors and not parent_error:
            if not details_locked:
                for field in CELL_LINE_FIELDS:
                    setattr(cell_line, field, getattr(form, field).data)
                cell_line.name = cell_line.name.strip()
                apply_parent(cell_line, parent_id, relation, note)
            extras = summarize(plan)
            if _save_cell_line(form, cell_line, plan, 'Changes saved' + (f' ({extras}).' if extras else '.')):
                return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
        else:
            flash('Please fix the highlighted fields.', 'danger')
        return _render_cell_line_form(form, 'edit', cell_line=cell_line, errors=errors, can=can, details_locked=details_locked,
                                      parent_error=parent_error)
    return _render_cell_line_form(form, 'edit', cell_line=cell_line, can=can, details_locked=details_locked)


INVENTORY_RIGHTS = ('create_batch', 'edit_batch', 'delete_batch', 'create_storage', 'edit_storage', 'delete_storage',
                    'upload_document', 'delete_document')


@app.route('/cell_line/<int:cell_line_id>', methods=['GET'])
@login_required
def cell_line_detail(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if not can_view_cell_line(cell_line):
        flash('You do not have permission to view this cell line.', 'danger')
        return redirect(url_for('dashboard'))

    storage_locations = StorageLocation.query.filter_by(cell_line_id=cell_line_id) \
        .order_by(StorageLocation.freezer_name, StorageLocation.rack_shelf_box, StorageLocation.vial_position).all()
    batches = Batch.query.filter_by(cell_line_id=cell_line_id) \
        .order_by(Batch.cryopreservation_date.desc().nullslast(), Batch.date_added.desc()).all()
    usage_logs = UsageLog.query.filter_by(cell_line_id=cell_line_id).order_by(UsageLog.date.desc()).all()
    documents = Document.query.filter_by(cell_line_id=cell_line_id).order_by(Document.upload_date.desc()).all()
    cultures = Culture.query.filter_by(cell_line_id=cell_line_id).order_by(Culture.start_date.desc()).all()
    stock = sum(b.vial_count or 0 for b in batches)
    qr = _qr_svg(external_url('cell_line_detail', cell_line_id=cell_line_id))
    people = {l.user_id for l in usage_logs} | {d.user_id for d in documents} | {cell_line.user_id}
    growth = growth_summary(cultures) if has_feature(current_user, 'growth') else None
    from core.community import match_line, top_tips, profiles_for, author_label
    community_line = match_line(cell_line.name)
    tips_unlocked = has_feature(current_user, 'community_tips')
    tips = top_tips(community_line) if community_line and tips_unlocked else []

    return render_template('cell_line_detail.html',
                           title=cell_line.name,
                           cell_line=cell_line,
                           storage_locations=storage_locations,
                           batches=batches,
                           usage_logs=usage_logs,
                           documents=documents,
                           cultures=cultures,
                           boxes=boxes_for(storage_locations, cell_line.user_id),
                           box_rows=BOX_ROWS,
                           health=cell_line_health(cell_line, batches, usage_logs, documents, stock),
                           doc_types=DOC_TYPES,
                           users={u.id: u for u in User.query.filter(User.id.in_(people)).all()},
                           can=cell_line_permissions(cell_line),
                           qr=qr,
                           growth=growth,
                           lineage=family(cell_line), relation_short=RELATION_SHORT, relations=RELATIONS,
                           stock=stock, community_line=community_line, tips_unlocked=tips_unlocked, tips=tips,
                           tip_authors=profiles_for(tips), tip_label=author_label)


DOC_TYPES = {'str_auth': 'STR authentication', 'mycoplasma': 'Mycoplasma test', 'certificate': 'Certificate', 'other': 'Other'}

CELL_LINE_FIELDS = ('name', 'source', 'species', 'cell_type', 'passage_number', 'genetic_modification',
                    'contamination_status', 'growth_medium', 'culture_conditions', 'doubling_time',
                    'description', 'special_properties', 'applications')

def _purge_cell_line(cell_line):
    """Delete a line and everything hanging off it. Returns file paths to remove after the commit."""
    files = [document_path(d.file_path) for d in cell_line.documents if d.file_path]
    # storage, batches, usage logs and documents go via the ORM cascade; cultures and shares do not
    for culture in cell_line.cultures:
        db.session.delete(culture)
    for shared in cell_line.shared_data:
        db.session.delete(shared)
    remove_links_for(cell_line)      # its children stay, as lines of unknown origin
    db.session.delete(cell_line)
    return files


def _return_vials(cell_line, count):
    """Put vials back into stock: on the most recent batch, or a new 'Returned' batch if none is left."""
    if count <= 0:
        return
    batch = Batch.query.filter_by(cell_line_id=cell_line.id) \
        .order_by(Batch.cryopreservation_date.desc().nullslast(), Batch.date_added.desc(), Batch.id.desc()).first()
    if batch:
        batch.vial_count = (batch.vial_count or 0) + count
    else:
        db.session.add(Batch(batch_number='Returned', vial_count=count, cell_line_id=cell_line.id, user_id=cell_line.user_id,
                             expansion_details='Vials returned from a corrected or deleted usage entry'))


def _remove_files(paths):
    for path in paths:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            app.logger.warning('Could not remove %s', path)


@app.route('/cell_line/<int:cell_line_id>/delete', methods=['POST'])
@login_required
def delete_cell_line(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if not can_delete_cell_line(cell_line):
        flash('You do not have permission to delete this cell line.', 'danger')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    name = cell_line.name
    files = _purge_cell_line(cell_line)
    db.session.commit()
    _remove_files(files)          # only after the database change is final
    flash(f'{name} and all its data were deleted.', 'success')
    return redirect(url_for('inventory.cell_lines'))


@app.route('/cell-lines/delete', methods=['POST'])
@login_required
def bulk_delete_cell_lines():
    ids = {int(i) for i in request.form.getlist('ids') if i.isdigit()}
    back = request.form.get('next')
    back = back if is_safe_redirect(back) else url_for('inventory.cell_lines')
    if not ids:
        flash('Select at least one cell line to delete.', 'warning')
        return redirect(back)
    if len(ids) > 500:
        flash('Delete at most 500 lines at a time.', 'warning')
        return redirect(back)

    lines = CellLine.query.filter(CellLine.id.in_(ids)).all()
    allowed = [cl for cl in lines if can_delete_cell_line(cl)]
    denied = [cl.name for cl in lines if cl not in allowed]
    files = []
    for cl in allowed:
        files += _purge_cell_line(cl)
    db.session.commit()
    _remove_files(files)

    if allowed:
        names = ', '.join(cl.name for cl in allowed[:5]) + (f' and {len(allowed) - 5} more' if len(allowed) > 5 else '')
        flash(f'Deleted {len(allowed)} cell line{"s" if len(allowed) != 1 else ""}: {names}.', 'success')
    if denied:
        flash(f'Skipped {len(denied)} you are not allowed to delete: {", ".join(denied[:5])}.', 'warning')
    if len(lines) < len(ids):
        flash(f'{len(ids) - len(lines)} selected line(s) no longer existed.', 'info')
    return redirect(back)

@app.route('/cell_line/<int:cell_line_id>/storage/new', methods=['GET', 'POST'])
@login_required
def new_storage_location(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if not can_act(cell_line, 'create_storage'):
        flash('You do not have permission to add storage for this cell line.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = StorageLocationForm()
    if form.validate_on_submit() and not form.slot_conflict(cell_line.user_id):
        storage_location = StorageLocation(
            room_number=form.room_number.data.strip(),
            freezer_name=form.freezer_name.data.strip(),
            rack_shelf_box=form.rack_shelf_box(),
            vial_position=form.vial_position.data,
            cell_line_id=cell_line_id,
            user_id=cell_line.user_id
        )
        db.session.add(storage_location)
        remember_places(cell_line.user_id, storage_location.room_number, storage_location.freezer_name, storage_location.rack_shelf_box)
        db.session.commit()
        flash('Storage location has been added!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id, _anchor='inventory'))
    
    # Saved and in-use places of the line's owner, for the suggestion lists
    tree = storage_tree(cell_line.user_id)
    existing_rooms = tree['rooms']
    existing_freezers = sorted({f['name'] for f in tree['freezers']})
    existing_racks = sorted({r['name'] for r in tree['racks']})
    existing_boxes = sorted({b['box'] for b in tree['boxes']})

    return render_template('new_storage_location.html',
        title='Add Storage Location',
        form=form,
        cell_line=cell_line,
        existing_rooms=existing_rooms,
        existing_freezers=existing_freezers,
        existing_racks=existing_racks,
        existing_boxes=existing_boxes
    )

@app.route('/storage/<int:storage_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_storage_location(storage_id):
    storage_location = StorageLocation.query.get_or_404(storage_id)
    if not can_act(storage_location.cell_line, 'edit_storage'):
        flash('You do not have permission to edit this storage location.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = StorageLocationForm()
    
    if request.method == 'GET':
        # Parse rack and box from rack_shelf_box
        rack_number, box_number = parse_rack_box(storage_location.rack_shelf_box)
        
        form.room_number.data = storage_location.room_number
        form.freezer_name.data = storage_location.freezer_name
        form.rack_number.data = rack_number
        form.box_number.data = box_number
        form.vial_position.data = storage_location.vial_position
    
    if form.validate_on_submit() and not form.slot_conflict(storage_location.user_id, exclude_id=storage_location.id):
        storage_location.room_number = form.room_number.data.strip()
        storage_location.freezer_name = form.freezer_name.data.strip()
        storage_location.rack_shelf_box = form.rack_shelf_box()
        storage_location.vial_position = form.vial_position.data
        remember_places(storage_location.user_id, storage_location.room_number, storage_location.freezer_name, storage_location.rack_shelf_box)
        db.session.commit()
        flash('Storage location has been updated!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=storage_location.cell_line_id, _anchor='inventory'))
    
    return render_template('edit_storage_location.html',
        title='Edit Storage Location',
        form=form,
        storage_location=storage_location,
        cell_line=CellLine.query.get(storage_location.cell_line_id))

@app.route('/storage/<int:storage_id>/delete', methods=['POST'])
@login_required
def delete_storage_location(storage_id):
    storage_location = StorageLocation.query.get_or_404(storage_id)
    if not can_act(storage_location.cell_line, 'delete_storage'):
        flash('You do not have permission to delete this storage location.', 'danger')
        return redirect(url_for('dashboard'))
    
    db.session.delete(storage_location)
    db.session.commit()
    left = sum(b.vial_count or 0 for b in Batch.query.filter_by(cell_line_id=storage_location.cell_line_id))
    flash(f'Position {storage_location.vial_position} removed. Stock is unchanged ({left} vial{"" if left == 1 else "s"}); '
          'if that vial was used or thrown away, log it with Take this vial so the count stays right.', 'success')
    return redirect(url_for('cell_line_detail', cell_line_id=storage_location.cell_line_id, _anchor='inventory'))



@app.route('/cell_line/<int:cell_line_id>/batch/new', methods=['GET', 'POST'])
@login_required
def new_batch(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if not can_act(cell_line, 'create_batch'):
        flash('You do not have permission to add batch information for this cell line.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = BatchForm()
    if form.validate_on_submit():
        batch = Batch(
            batch_number=form.batch_number.data,
            thawing_date=form.thawing_date.data,
            expansion_details=form.expansion_details.data,
            cryopreservation_date=form.cryopreservation_date.data,
            vial_count=form.vial_count.data,
            cell_line_id=cell_line_id,
            user_id=cell_line.user_id
        )
        db.session.add(batch)
        db.session.commit()
        flash('Batch information has been added!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id, _anchor='inventory'))
    return render_template('new_batch.html', title='Add Batch Information', form=form, cell_line=cell_line)

@app.route('/batch/<int:batch_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_batch(batch_id):
    batch = Batch.query.get_or_404(batch_id)
    if not can_act(batch.cell_line, 'edit_batch'):
        flash('You do not have permission to edit this batch.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = BatchForm()
    
    if request.method == 'GET':
        form.batch_number.data = batch.batch_number
        form.thawing_date.data = batch.thawing_date
        form.expansion_details.data = batch.expansion_details
        form.cryopreservation_date.data = batch.cryopreservation_date
        form.vial_count.data = batch.vial_count
    
    if form.validate_on_submit():
        batch.batch_number = form.batch_number.data
        batch.thawing_date = form.thawing_date.data
        batch.expansion_details = form.expansion_details.data
        batch.cryopreservation_date = form.cryopreservation_date.data
        batch.vial_count = form.vial_count.data
        
        db.session.commit()
        flash('Batch information has been updated!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=batch.cell_line_id, _anchor='inventory'))
    
    return render_template('edit_batch.html', title='Edit Batch Information', form=form, batch=batch, cell_line=CellLine.query.get(batch.cell_line_id))

@app.route('/batch/<int:batch_id>/delete', methods=['POST'])
@login_required
def delete_batch(batch_id):
    batch = Batch.query.get_or_404(batch_id)
    if not can_act(batch.cell_line, 'delete_batch'):
        flash('You do not have permission to delete this batch.', 'danger')
        return redirect(url_for('dashboard'))
    
    cell_line_id = batch.cell_line_id
    db.session.delete(batch)
    db.session.commit()
    flash('Batch has been deleted!', 'success')
    return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id, _anchor='inventory'))

@app.before_request
def block_public_uploads():
    """New documents are stored in UPLOAD_FOLDER/documents, which this public route cannot reach. Documents
    uploaded before that still sit next to the profile photos, so refuse any file that belongs to a document."""
    path = request.path.replace('\\', '/')
    if path.lower().startswith('/static/uploads/'):
        name = path.rsplit('/', 1)[-1]
        if Document.query.filter(db.func.lower(Document.file_path) == name.lower()).first():
            abort(404)


@app.route('/static/uploads/<path:filename>')
def public_upload(filename):
    """Profile photos. Served from UPLOAD_FOLDER, which in production may be outside static/
    (e.g. /tmp on Vercel or a mounted disk on Render). Documents are refused by block_public_uploads.
    Only image files are served here, so a stray document file is never public."""
    name = os.path.basename(filename)
    if name.rsplit('.', 1)[-1].lower() not in IMAGE_EXTENSIONS | {'webp'}:
        abort(404)
    return send_from_directory(app.config['UPLOAD_FOLDER'], name, max_age=86400)


@app.route('/uploads/<filename>')
@login_required
def uploaded_file(filename):
    # Security check: verify the document belongs to the current user
    document = Document.query.filter_by(file_path=filename).first_or_404()
    if document.user_id != current_user.id and not can_view_cell_line(document.cell_line):
        flash('You do not have permission to access this file.', 'danger')
        return redirect(url_for('dashboard'))
    path = document_path(document.file_path)
    mimetype, inline = served_type(document.file_path)
    # PDFs and images open in the browser, anything else downloads. The type comes from our own list, never
    # from the upload, and the sandbox CSP keeps any script inside a file from running as this site.
    response = send_from_directory(os.path.dirname(path), os.path.basename(path), mimetype=mimetype,
                                   as_attachment=not inline, download_name=os.path.basename(path).split('_', 1)[-1])
    response.headers['Content-Security-Policy'] = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
    response.headers['Cache-Control'] = 'private, no-store'
    return response

@app.route('/cell_line/<int:cell_line_id>/usage/new', methods=['GET', 'POST'])
@login_required
def new_usage_log(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if not can_act(cell_line, 'create_usage_log'):
        flash('You do not have permission to log usage for this cell line.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = UsageLogForm()
    positions = StorageLocation.query.filter_by(cell_line_id=cell_line_id) \
        .order_by(StorageLocation.room_number, StorageLocation.freezer_name, StorageLocation.rack_shelf_box,
                  StorageLocation.vial_position).all()
    available = vial_totals([cell_line_id]).get(cell_line_id, 0)
    untracked = max(available - len(positions), 0)      # vials in stock that have no freezer position
    by_id = {p.id: p for p in positions}
    if request.method == 'POST':
        picked_ids = {i for i in request.form.getlist('positions', type=int) if i in by_id}
    else:
        picked_ids = {i for i in request.args.getlist('position', type=int) if i in by_id}
        if picked_ids and not form.vials_used.data:
            form.vials_used.data = len(picked_ids)

    def render():
        return render_template('new_usage_log.html', title='Take vials', form=form, cell_line=cell_line,
                               positions=positions, picked=picked_ids, untracked=untracked, available=available)

    if form.validate_on_submit():
        n = form.vials_used.data
        problem = None
        if n > available:
            # Never log vials that were not there: deleting or editing the log later would add them back
            problem = f'Only {available} vial{"" if available == 1 else "s"} in stock. Add a batch first if more were frozen.'
        elif len(picked_ids) > n:
            problem = f'You ticked {len(picked_ids)} tubes but entered {n} vials. Make them match.'
        elif n - len(picked_ids) > untracked:
            need = n - untracked
            problem = (f'Tick which tube{"s" if need > 1 else ""} you took out of the freezer '
                       f'({need} of the {n} must come from a stored position).')
        if problem:
            form.vials_used.errors = list(form.vials_used.errors) + [problem]
            return render()

        log_date = datetime.combine(form.date.data, datetime.now().time()) if form.date.data else datetime.now()
        usage_log = UsageLog(purpose=form.purpose.data, vials_used=n, notes=form.notes.data,
                             cell_line_id=cell_line_id, user_id=current_user.id, date=log_date)
        db.session.add(usage_log)
        for pid in sorted(picked_ids):
            loc = by_id[pid]
            usage_log.positions.append(UsageLogPosition(room_number=loc.room_number, freezer_name=loc.freezer_name,
                                                        rack_shelf_box=loc.rack_shelf_box, vial_position=loc.vial_position))
            db.session.delete(loc)          # the tube is out of the freezer
        deduct_vials(cell_line_id, n)
        db.session.commit()
        where = ', '.join(p.vial_position for p in usage_log.positions)
        flash(f'Took {n} vial{"" if n == 1 else "s"} of {cell_line.name}' + (f' from {where}.' if where else '.'), 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id, _anchor='usage'))
    return render()

def _may_change_usage_log(usage_log, permission_name):
    """Someone with the permission on the line, or the person who logged the entry while they may still log usage
    on that line (so a member removed from the lab can no longer change its stock)."""
    cell_line = usage_log.cell_line
    if can_act(cell_line, permission_name):
        return True
    return usage_log.user_id == current_user.id and can_act(cell_line, 'create_usage_log')


@app.route('/usage/<int:usage_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_usage_log(usage_id):
    usage_log = UsageLog.query.get_or_404(usage_id)
    if not _may_change_usage_log(usage_log, 'edit_usage_log'):
        flash('You do not have permission to edit this usage log.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = UsageLogForm()
    
    if request.method == 'GET':
        form.purpose.data = usage_log.purpose
        form.vials_used.data = usage_log.vials_used
        form.notes.data = usage_log.notes
        form.date.data = usage_log.date
    
    if form.validate_on_submit():
        # Store original vials used for adjustment
        original_vials = usage_log.vials_used
        new_vials = form.vials_used.data
        vial_difference = new_vials - original_vials
        if new_vials < len(usage_log.positions):
            form.vials_used.errors = list(form.vials_used.errors) + [
                f'This entry emptied {len(usage_log.positions)} freezer position(s) '
                f'({", ".join(p.vial_position for p in usage_log.positions)}). Delete the entry instead to put tubes back.']
            return render_template('edit_usage_log.html', title='Edit Usage Log', form=form, usage_log=usage_log,
                                   cell_line=usage_log.cell_line)
        available = vial_totals([usage_log.cell_line_id]).get(usage_log.cell_line_id, 0)
        if vial_difference > available:
            form.vials_used.errors = list(form.vials_used.errors) + [
                f'Only {available} more vial{"" if available == 1 else "s"} in stock, so this log can go up to {original_vials + available}.']
            return render_template('edit_usage_log.html', title='Edit Usage Log', form=form, usage_log=usage_log,
                                   cell_line=usage_log.cell_line)
        
        usage_log.purpose = form.purpose.data
        usage_log.vials_used = new_vials
        usage_log.notes = form.notes.data
        if form.date.data:
            usage_log.date = datetime.combine(form.date.data, usage_log.date.time() if usage_log.date else datetime.min.time())
        
        # Only adjust batch vial counts if the number of vials used has changed
        if vial_difference != 0:
            # If using more vials, deduct from batches
            if vial_difference > 0:
                deduct_vials(usage_log.cell_line_id, vial_difference)
            # If using fewer vials, add back to the most recent batch
            elif vial_difference < 0:
                _return_vials(usage_log.cell_line, -vial_difference)
        
        db.session.commit()
        flash('Usage log has been updated!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=usage_log.cell_line_id, _anchor='usage'))
    
    return render_template('edit_usage_log.html', title='Edit Usage Log', form=form, usage_log=usage_log, cell_line=CellLine.query.get(usage_log.cell_line_id))

@app.route('/usage/<int:usage_id>/delete', methods=['POST'])
@login_required
def delete_usage_log(usage_id):
    usage_log = UsageLog.query.get_or_404(usage_id)
    if not _may_change_usage_log(usage_log, 'delete_usage_log'):
        flash('You do not have permission to delete this usage log.', 'danger')
        return redirect(url_for('dashboard'))
    
    cell_line_id = usage_log.cell_line_id
    
    _return_vials(usage_log.cell_line, usage_log.vials_used or 0)

    # Put the tubes back where they were, unless something else has taken the slot since
    owner_id = usage_log.cell_line.user_id
    restored, occupied = [], []
    for p in usage_log.positions:
        if position_taken(owner_id, p.room_number, p.freezer_name, p.rack_shelf_box, p.vial_position):
            occupied.append(p.vial_position)
            continue
        db.session.add(StorageLocation(room_number=p.room_number, freezer_name=p.freezer_name, rack_shelf_box=p.rack_shelf_box,
                                       vial_position=p.vial_position, cell_line_id=cell_line_id, user_id=owner_id))
        restored.append(p.vial_position)

    db.session.delete(usage_log)
    db.session.commit()
    msg = 'Usage log deleted and the vials returned to stock.'
    if restored:
        msg += f' Back in the freezer: {", ".join(restored)}.'
    if occupied:
        msg += f' {", ".join(occupied)} now hold{"s" if len(occupied) == 1 else ""} another vial, so add a new position for those.'
    flash(msg, 'warning' if occupied else 'success')
    return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id, _anchor='usage'))

@app.route('/cell_line/<int:cell_line_id>/document/new', methods=['GET', 'POST'])
@login_required
@requires_feature('documents')
def new_document(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if not can_act(cell_line, 'upload_document'):
        flash('You do not have permission to add documents for this cell line.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = DocumentForm()
    if form.validate_on_submit():
        if form.file.data:
            filename = secure_filename(form.file.data.filename) or 'upload'
            stem, dot, ext = filename.rpartition('.')
            if dot and len(filename) > 120:          # keep the extension; disks and file_path (255) have limits
                filename = f"{stem[:110]}.{ext[:10]}"
            unique_filename = f"{uuid.uuid4().hex}_{filename[:120]}"
            form.file.data.save(os.path.join(documents_folder(), unique_filename))
        else:
            unique_filename = None
            
        document = Document(
            title=form.title.data,
            document_type=form.document_type.data,
            file_path=unique_filename,
            description=form.description.data,
            cell_line_id=cell_line_id,
            user_id=current_user.id,
            upload_date=datetime.now()
        )
        db.session.add(document)
        db.session.commit()
        flash('Document has been uploaded!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id, _anchor='documents'))
    return render_template('new_document.html', title='Upload Document', form=form, cell_line=cell_line)

# Route for uploaded files is defined above

def _box_fields(form):
    """room, freezer, 'Rack X, Box Y' from a box form (rack+box fields, or a ready rsb)."""
    room = (form.get('room') or '').strip()[:50]
    freezer = (form.get('freezer') or '').strip()[:100]
    rsb = (form.get('rsb') or '').strip()
    if not rsb and (form.get('rack') or '').strip() and (form.get('box') or '').strip():
        rsb = f"Rack {form['rack'].strip()}, Box {form['box'].strip()}"
    return room, freezer, rsb[:100]


def _box_vials(owner_id, room, freezer, rsb):
    return StorageLocation.query.filter(
        StorageLocation.user_id == owner_id,
        db.func.lower(StorageLocation.room_number) == room.lower(),
        db.func.lower(StorageLocation.freezer_name) == freezer.lower(),
        db.func.lower(StorageLocation.rack_shelf_box) == rsb.lower()).all()


def _back_to_map():
    nxt = request.form.get('next')
    return redirect(nxt if nxt and is_safe_redirect(nxt) else url_for('freezer_map'))


@app.route('/boxes/new', methods=['POST'])
@login_required
def create_box():
    room, freezer, rsb = _box_fields(request.form)
    size, bad = clean_box_size(request.form.get('rows'), request.form.get('cols'))
    if not (room and freezer and rsb):
        flash('A box needs a room, freezer, rack and box.', 'danger')
    elif bad:
        flash(bad, 'danger')
    elif find_box(current_user.id, room, freezer, rsb) or _box_vials(current_user.id, room, freezer, rsb):
        flash(f'{rsb} in {freezer} already exists. Use “Change size” on it instead.', 'warning')
    else:
        db.session.add(StorageBox(user_id=current_user.id, room_number=room, freezer_name=freezer,
                                  rack_shelf_box=rsb, rows=size[0], cols=size[1]))
        remember_places(current_user.id, room, freezer, rsb)
        db.session.commit()
        flash(f'{rsb} ({size[0]} × {size[1]}) added to {freezer}.', 'success')
    return _back_to_map()


@app.route('/boxes/resize', methods=['POST'])
@login_required
def resize_box():
    room, freezer, rsb = _box_fields(request.form)
    size, bad = clean_box_size(request.form.get('rows'), request.form.get('cols'))
    if bad or not (room and freezer and rsb):
        flash(bad or 'Unknown box.', 'danger')
        return _back_to_map()
    box = find_box(current_user.id, room, freezer, rsb)
    vials = _box_vials(current_user.id, room, freezer, rsb)
    if not box and not vials:
        flash('That box no longer exists.', 'warning')
        return _back_to_map()
    old = (box.rows, box.cols) if box else DEFAULT_BOX
    # A vial that sits on the grid now must still fit; nothing is moved or dropped silently
    outside = sorted({l.vial_position for l in vials
                      if normalize_position(l.vial_position, *old) and not normalize_position(l.vial_position, *size)})
    if outside:
        flash(f'{rsb} cannot become {size[0]} × {size[1]}: vials sit at {", ".join(outside[:8])}'
              f'{"…" if len(outside) > 8 else ""}. Move them first.', 'danger')
        return _back_to_map()
    if box:
        box.rows, box.cols = size
    else:
        db.session.add(StorageBox(user_id=current_user.id, room_number=vials[0].room_number, freezer_name=vials[0].freezer_name,
                                  rack_shelf_box=vials[0].rack_shelf_box, rows=size[0], cols=size[1]))
    db.session.commit()
    flash(f'{rsb} is now {size[0]} × {size[1]} ({size[0] * size[1]} positions).', 'success')
    return _back_to_map()


@app.route('/boxes/delete', methods=['POST'])
@login_required
def delete_box():
    room, freezer, rsb = _box_fields(request.form)
    box = find_box(current_user.id, room, freezer, rsb)
    if _box_vials(current_user.id, room, freezer, rsb):
        flash(f'{rsb} still holds vials. Move or remove them first.', 'danger')
    elif box:
        db.session.delete(box)
        db.session.commit()
        flash(f'{rsb} removed from {freezer}.', 'success')
    return _back_to_map()


@app.route('/storage/places', methods=['POST'])
@login_required
def storage_places():
    """Add or remove a saved room / freezer / rack. JSON in, the updated tree out."""
    data = request.get_json(silent=True) or {}
    action, kind = data.get('action'), data.get('kind')
    room = str(data.get('room') or '').strip()[:PLACE_LIMITS['room']]
    freezer = str(data.get('freezer') or '').strip()[:PLACE_LIMITS['freezer']]
    name = str(data.get('name') or '').strip()
    if kind not in ('room', 'freezer', 'rack') or action not in ('add', 'delete'):
        return jsonify(error='Unknown request.'), 400
    if kind == 'room':
        room = name = name[:PLACE_LIMITS['room']]
    elif kind == 'freezer':
        freezer = name = name[:PLACE_LIMITS['freezer']]
    else:
        name = name[:PLACE_LIMITS['rack']]
    if not name or (kind != 'room' and not room) or (kind == 'rack' and not freezer):
        return jsonify(error='Enter a name.'), 400
    if ',' in name and kind == 'rack':
        return jsonify(error='A rack name cannot contain a comma.'), 400

    lower = db.func.lower
    q = StoragePlace.query.filter(StoragePlace.user_id == current_user.id, StoragePlace.kind == kind, lower(StoragePlace.name) == name.lower())
    if kind != 'room':
        q = q.filter(lower(StoragePlace.room) == room.lower())
    if kind == 'rack':
        q = q.filter(lower(StoragePlace.freezer) == freezer.lower())
    existing = q.all()
    if action == 'add':
        if not existing:
            remember_places(current_user.id, room, freezer if kind != 'room' else None,
                            f'Rack {name}, Box 1' if kind == 'rack' else None)
            db.session.commit()
    else:
        if place_in_use(current_user.id, kind, room, freezer, name if kind == 'rack' else None):
            return jsonify(error=f'{name} still has boxes or vials in it, so it stays in the list.'), 409
        # removing a room or freezer also removes the saved places inside it
        children = StoragePlace.query.filter(StoragePlace.user_id == current_user.id, lower(StoragePlace.room) == room.lower())
        if kind == 'room':
            existing += children.filter(StoragePlace.kind.in_(('freezer', 'rack'))).all()
        elif kind == 'freezer':
            existing += children.filter(StoragePlace.kind == 'rack', lower(StoragePlace.freezer) == freezer.lower()).all()
        for p in existing:
            db.session.delete(p)
        db.session.commit()
    return jsonify(tree=storage_tree(current_user.id))


@app.route('/freezer_map')
@login_required
def freezer_map():
    # Get filter parameters
    species_filter = request.args.get('species', '')
    cell_type_filter = request.args.get('cell_type', '')
    contamination_filter = request.args.get('contamination', '')
    room_filter = request.args.get('room', '')
    freezer_filter = request.args.get('freezer', '')
    rack_filter = request.args.get('rack', '')
    box_filter = request.args.get('box', '')
    
    # Get all storage locations for the current user
    storage_locations = StorageLocation.query.filter_by(user_id=current_user.id).all()
    
    # Get all cell lines for filter options
    all_cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    cell_lines_by_id = {cl.id: cl for cl in all_cell_lines}
    species_options = sorted(list(set([cl.species for cl in all_cell_lines])))
    cell_type_options = sorted(list(set([cl.cell_type for cl in all_cell_lines])))
    contamination_options = ['not_tested', 'negative', 'positive']
    
    # Get storage location filter options
    room_options = sorted(list(set([loc.room_number for loc in storage_locations if loc.room_number])))
    freezer_options = sorted(list(set([loc.freezer_name for loc in storage_locations if loc.freezer_name])))
    
    # Extract rack and box options from rack_shelf_box field
    parsed = {loc.id: parse_rack_box(loc.rack_shelf_box) for loc in storage_locations}
    rack_options = sorted({r for r, _ in parsed.values() if r})
    box_options = sorted({b for _, b in parsed.values() if b})

    # Organize by room and freezer
    freezers = {}
    for location in storage_locations:
        cell_line = cell_lines_by_id.get(location.cell_line_id) or db.session.get(CellLine, location.cell_line_id)
        if cell_line is None:
            continue

        # Apply cell line filters
        if species_filter and cell_line.species != species_filter:
            continue
        if cell_type_filter and cell_line.cell_type != cell_type_filter:
            continue
        if contamination_filter and cell_line.contamination_status != contamination_filter:
            continue
        
        # Apply storage location filters
        if room_filter and location.room_number != room_filter:
            continue
        if freezer_filter and location.freezer_name != freezer_filter:
            continue
        
        # Apply rack and box filters
        rack, box = parsed[location.id]
        if (rack_filter and rack != rack_filter) or (box_filter and box != box_filter):
            continue

        room_key = location.room_number
        freezer_key = location.freezer_name
        
        if room_key not in freezers:
            freezers[room_key] = {}
            
        if freezer_key not in freezers[room_key]:
            freezers[room_key][freezer_key] = []
            
        freezers[room_key][freezer_key].append({
            'id': location.id,
            'cell_line_id': location.cell_line_id,
            'cell_line_name': cell_line.name,
            'species': cell_line.species,
            'cell_type': cell_line.cell_type,
            'contamination_status': cell_line.contamination_status,
            'rack_shelf_box': location.rack_shelf_box,
            'vial_position': location.vial_position,
            'rack_shelf_box_details': location.rack_shelf_box
        })
    
    # Lay each box out at its own size (9 × 9 unless the lab set another); positions off the grid are listed separately
    palette = ['#0E6B66', '#E0532F', '#C98A1B', '#5B4F9B', '#5E7D33', '#2F78B4', '#9C5A3C', '#7A7F86']
    sizes = box_sizes(current_user.id)
    line_colors, boxes = {}, {}

    def new_box(room, freezer, label):
        rows, cols = sizes.get(box_key(room, freezer, label), DEFAULT_BOX)
        return dict(room=room, freezer=freezer, label=label, rows=rows, cols=cols, row_labels=row_labels(rows),
                    capacity=rows * cols, custom=box_key(room, freezer, label) in sizes, slots={}, loose=[], lines=set())

    for room, by_freezer in freezers.items():
        for freezer, items in by_freezer.items():
            for item in items:
                color = line_colors.setdefault(item['cell_line_id'], (item['cell_line_name'], palette[len(line_colors) % len(palette)]))[1]
                key = (room, freezer, item['rack_shelf_box'])
                if key not in boxes:
                    boxes[key] = new_box(*key)
                box = boxes[key]
                pos = normalize_position(item['vial_position'], box['rows'], box['cols'])
                item['color'] = color
                box['lines'].add(item['cell_line_id'])
                if pos and pos not in box['slots']:
                    box['slots'][pos] = item
                else:
                    box['loose'].append(item)
    # Empty boxes the lab set up show too, unless a cell-line filter is narrowing the view
    if not (species_filter or cell_type_filter or contamination_filter):
        used = {box_key(*k) for k in boxes}
        for sb in StorageBox.query.filter_by(user_id=current_user.id).all():
            k = box_key(sb.room_number, sb.freezer_name, sb.rack_shelf_box)
            rack, bx = parse_rack_box(sb.rack_shelf_box)
            if k in used or (room_filter and sb.room_number != room_filter) or (freezer_filter and sb.freezer_name != freezer_filter) \
                    or (rack_filter and rack != rack_filter) or (box_filter and bx != box_filter):
                continue
            boxes[(sb.room_number, sb.freezer_name, sb.rack_shelf_box)] = new_box(sb.room_number, sb.freezer_name, sb.rack_shelf_box)
            room_options = sorted(set(room_options) | {sb.room_number})
            freezer_options = sorted(set(freezer_options) | {sb.freezer_name})
    box_list = sorted(boxes.values(), key=lambda b: (b['room'] or '', b['freezer'] or '', b['label'] or ''))
    for b in box_list:
        b['occupied'] = len(b['slots']) + len(b['loose'])

    return render_template('freezer_map.html',
                           title='Freezer Map',
                           freezers=freezers,
                           boxes=box_list,
                           line_colors=line_colors,
                           box_presets=BOX_PRESETS, max_rows=MAX_BOX_ROWS, max_cols=MAX_BOX_COLS,
                           places=storage_tree(current_user.id),
                           species_options=species_options,
                           room_options=room_options,
                           freezer_options=freezer_options,
                           rack_options=rack_options,
                           box_options=box_options,
                           cell_type_options=cell_type_options,
                           contamination_options=contamination_options,
                           current_species=species_filter,
                           current_cell_type=cell_type_filter,
                           current_contamination=contamination_filter,
                           current_room=room_filter,
                           current_freezer=freezer_filter,
                           current_rack=rack_filter,
                           current_box=box_filter)

@app.route('/analytics')
@login_required
@requires_feature('analytics')
def analytics():
    cell_lines = CellLine.query.filter(CellLine.user_id.in_(workspace_user_ids_for(current_user))).all()
    
    ids = [cl.id for cl in cell_lines]
    usage, stock = usage_totals(ids), vial_totals(ids)
    usage_data = [{'name': cl.name, 'usage': usage.get(cl.id, 0), 'age': (datetime.now() - cl.date_created).days}
                  for cl in cell_lines]
    stock_data = [{'name': cl.name, 'stock': stock.get(cl.id, 0)} for cl in cell_lines]

    # Prepare contamination data
    contamination_counts = {'positive': 0, 'negative': 0, 'not_tested': 0}
    for cl in cell_lines:
        if cl.contamination_status in contamination_counts:
            contamination_counts[cl.contamination_status] += 1

    return render_template('analytics.html', 
                          usage_data=json.dumps(usage_data),
                          stock_data=json.dumps(stock_data),
                          contamination_data=json.dumps(contamination_counts))

@app.route('/export/analytics/csv')
@login_required
@requires_feature('export')
def export_analytics_csv():
    cell_lines = CellLine.query.filter(CellLine.user_id.in_(workspace_user_ids_for(current_user))).all()
    ids = [cl.id for cl in cell_lines]
    usage, stock = usage_totals(ids), vial_totals(ids)
    rows = [['Cell Line', 'Vials Used', 'Current Stock', 'Contamination Status']]
    rows += [[cl.name, usage.get(cl.id, 0), stock.get(cl.id, 0), cl.contamination_status] for cl in cell_lines]
    return csv_response(rows, f'cell_vault_analytics_{datetime.now():%Y%m%d}.csv')

@app.route('/export/csv')
@login_required
@requires_feature('export')
def export_csv():
    cell_lines = CellLine.query.filter(CellLine.user_id.in_(workspace_user_ids_for(current_user))).all()
    ids = [cl.id for cl in cell_lines]
    usage, stock = usage_totals(ids), vial_totals(ids)
    rows = [['Name', 'Species', 'Cell Type', 'Passage', 'Vials Used', 'Total Stock', 'Contamination Status']]
    rows += [[cl.name, cl.species, cl.cell_type, cl.passage_number, usage.get(cl.id, 0), stock.get(cl.id, 0),
              cl.contamination_status] for cl in cell_lines]
    return csv_response(rows, 'cell_vault_export.csv')

@app.route('/export/pdf')
@login_required
def export_pdf():
    # The actual PDF generation will be handled client-side by jsPDF
    # This endpoint just returns success for the AJAX call
    return jsonify({'status': 'success'})

@app.route('/export/print')
@login_required
def export_print():
    # Print functionality is handled client-side
    return jsonify({'status': 'success'})

@app.route('/search')
@login_required
def search():
    query = request.args.get('query', '').strip()
    if not query:
        return render_template('search_results.html', title='Search Results', results=[])
    
    # % and _ typed by the user are plain characters, not SQL wildcards
    escaped = query[:100].replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    pattern = f"%{escaped}%"
    user_ids = workspace_user_ids_for(current_user)

    # Search in cell lines
    cell_lines = CellLine.query.filter(
        CellLine.user_id.in_(user_ids),
        (CellLine.name.ilike(pattern, escape='\\') |
         CellLine.source.ilike(pattern, escape='\\') |
         CellLine.species.ilike(pattern, escape='\\') |
         CellLine.cell_type.ilike(pattern, escape='\\') |
         CellLine.genetic_modification.ilike(pattern, escape='\\'))
    ).all()
    
    # Search in storage locations
    storage_locations = StorageLocation.query.filter(
        StorageLocation.user_id.in_(user_ids),
        (StorageLocation.room_number.ilike(pattern, escape='\\') |
         StorageLocation.freezer_name.ilike(pattern, escape='\\') |
         StorageLocation.rack_shelf_box.ilike(pattern, escape='\\') |
         StorageLocation.vial_position.ilike(pattern, escape='\\'))
    ).all()
    
    # Combine results
    results = {
        'cell_lines': cell_lines,
        'storage_locations': storage_locations
    }
    
    return render_template('search_results.html', title='Search Results', results=results, query=query)

# Culture observation reminders: called by a cron (vercel.json, or an external one) with the CRON_SECRET
@app.route('/tasks/culture-reminders', methods=['GET', 'POST'])
@csrf.exempt
def culture_reminders_task():
    expected = app.config.get('CRON_SECRET')
    given = (request.headers.get('Authorization') or '').removeprefix('Bearer ').strip() or request.args.get('key', '')
    if not expected or not secrets.compare_digest(given.encode('utf-8', 'replace'), expected.encode()):
        abort(404)                      # not configured, or not the cron: look like nothing is here
    from core.reminders import send_culture_reminders
    sent, failed = send_culture_reminders(lead_hours=request.args.get('lead_hours', type=float))
    return jsonify(sent=sent, failed=failed, at=datetime.utcnow().isoformat())


# Health check endpoint for monitoring
@app.route('/health')
def health_check():
    """Health check endpoint for monitoring services"""
    try:
        # Test database connection
        db.session.execute(db.text('SELECT 1'))
        return jsonify({
            'status': 'healthy',
            'database': 'connected',
            'timestamp': datetime.utcnow().isoformat()
        }), 200
    except Exception as e:
        return jsonify({
            'status': 'unhealthy',
            'database': 'disconnected',
            'timestamp': datetime.utcnow().isoformat()
        }), 500

# API endpoints for AJAX requests
@app.route('/api/cell_lines')
@login_required
def api_cell_lines():
    cell_lines = CellLine.query.filter(CellLine.user_id.in_(workspace_user_ids_for(current_user))).all()
    return jsonify([{
        'id': cell_line.id,
        'name': cell_line.name,
        'species': cell_line.species,
        'cell_type': cell_line.cell_type
    } for cell_line in cell_lines])

@app.route('/api/storage_locations')
@login_required
def api_storage_locations():
    storage_locations = StorageLocation.query.filter(StorageLocation.user_id.in_(workspace_user_ids_for(current_user))).all()
    return jsonify([{
        'id': location.id,
        'room_number': location.room_number,
        'freezer_name': location.freezer_name,
        'rack_shelf_box': location.rack_shelf_box,
        'vial_position': location.vial_position,
        'cell_line_id': location.cell_line_id
    } for location in storage_locations])

@app.cli.command('send-test-email')
@click.argument('to')
def send_test_email_command(to):
    """Check the email settings in .env:  flask --app app send-test-email you@example.com"""
    from core.email_utils import send_templated_email, mail_configured
    cfg = app.config
    if cfg.get('RESEND_API_KEY'):
        print(f"Using Resend API  sender={cfg.get('MAIL_DEFAULT_SENDER') or 'NOT SET (set MAIL_DEFAULT_SENDER)'}")
    else:
        print(f"Server {cfg['MAIL_SERVER']}:{cfg['MAIL_PORT']}  TLS={cfg['MAIL_USE_TLS']}  SSL={cfg['MAIL_USE_SSL']}  "
              f"user set={'yes' if cfg.get('MAIL_USERNAME') else 'NO'}  password set={'yes' if cfg.get('MAIL_PASSWORD') else 'NO'}")
    if not mail_configured(app):
        print('Email is not configured: set RESEND_API_KEY and MAIL_DEFAULT_SENDER '
              '(or MAIL_USERNAME / MAIL_PASSWORD / MAIL_SERVER for SMTP) in .env')
        return
    with app.test_request_context(base_url=cfg.get('APP_BASE_URL') or 'http://localhost:5000'):
        ok = send_templated_email('Cell Vault test email', to, 'Email is working',
                                  ['This is a test message from your Cell Vault installation. '
                                   'Verification codes, password resets and team invitations will be sent the same way.'])
    print('Sent - check the inbox (and spam folder).' if ok else 'FAILED - see the error above.')


@app.cli.command('send-culture-reminders')
@click.option('--lead-hours', type=float, default=None, help='Remind about observations due within this many hours (default 18).')
def send_culture_reminders_command(lead_hours):
    """Email reminders for culture observations that are due:  flask --app app send-culture-reminders"""
    from core.reminders import send_culture_reminders
    with app.test_request_context(base_url=app.config.get('APP_BASE_URL') or 'http://localhost:5000'):
        sent, failed = send_culture_reminders(lead_hours=lead_hours)
    print(f'{sent} reminder(s) sent, {failed} failed')


@app.cli.command('generate-vapid-keys')
def generate_vapid_keys_command():
    """Keys for push notifications (phone app):  flask --app app generate-vapid-keys  then copy the lines into .env"""
    from core.push import generate_keys
    public, private = generate_keys()
    print('# Add these lines to .env, then restart the app. Keep VAPID_PRIVATE_KEY secret, and do not change the')
    print('# keys later: every device that turned notifications on would have to turn them on again.')
    print(f'VAPID_PUBLIC_KEY={public}')
    print(f'VAPID_PRIVATE_KEY={private}')
    print('VAPID_SUBJECT=mailto:you@yourdomain.com')


@app.cli.command('create-superadmin')
@click.argument('email')
def create_superadmin_command(email):
    """Create a platform super admin (prompts for the password):  flask --app app create-superadmin you@company.com

    This is the only way to create one; registration and every web form refuse to."""
    password = click.prompt('Password', hide_input=True, confirmation_prompt=True)
    problem = password_problem(password) or (None if len(password) >= 12 else 'Use at least 12 characters for a super admin.')
    if problem:
        raise click.ClickException(problem)
    try:
        user = create_super_admin(email, password)
    except ActionError as e:
        raise click.ClickException(str(e))
    click.echo(f'Super admin {user.email} created (username {user.username}). Sign in at /login, then open '
               f'/superadmin/security to turn on two-factor authentication.')


@app.cli.command('check-env')
def check_env_command():
    """Check the environment variables:  flask --app app check-env  (exit code 1 if something must be fixed)."""
    problems = check_environment(app.config, production=True)
    for level, message in problems:
        click.echo(f'{level.upper():8} {message}')
    if not problems:
        click.echo('OK: no problems found.')
    click.echo(f'Running as production: {IS_PRODUCTION}. HTTPS redirect: {app.config["FORCE_HTTPS"]}. '
               f'Debug: {app.debug}. CORS origins: {", ".join(app.config["ALLOWED_ORIGINS"]) or "none (same site only)"}.')
    if any(level == 'error' for level, _ in problems):
        raise SystemExit(1)


@app.cli.command('set-plan')
@click.argument('email')
@click.argument('plan', type=click.Choice(PLAN_ORDER))
@click.option('--days', default=30, show_default=True, help='How long the plan lasts (0 = never expires).')
def set_plan_command(email, plan, days):
    """Give an account a plan by hand:  flask --app app set-plan someone@lab.org lab --days 365"""
    user = User.query.filter(db.func.lower(User.email) == email.strip().lower()).first()
    if not user:
        raise click.ClickException(f'No account with email {email}')
    if user.is_super_admin:
        raise click.ClickException('Super admin accounts have no plan.')
    sub = user.subscription or Subscription(user_id=user.id)
    db.session.add(sub)
    sub.plan = plan
    sub.expires_at = None if plan == 'bench' or days == 0 else datetime.utcnow() + timedelta(days=days)
    sub.status, sub.cancelled_at = 'active', None
    db.session.commit()
    until = 'no end date' if sub.expires_at is None else f'until {sub.expires_at:%d %b %Y}'
    print(f'{user.email}: {PLANS[plan]["name"]} plan, {until}')


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    debug_mode = app.config.get('DEBUG', False)
    app.run(host='0.0.0.0', port=port, debug=debug_mode)


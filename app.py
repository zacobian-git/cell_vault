import os
from flask import Flask, render_template, redirect, url_for, flash, request, jsonify, send_from_directory, session
from flask_mail import Mail
from flask_sqlalchemy import SQLAlchemy
from core.db import db
from flask_login import LoginManager, UserMixin, login_user, logout_user, current_user, login_required
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed
from wtforms import StringField, PasswordField, SubmitField, SelectField, TextAreaField, IntegerField, BooleanField, DateField
from wtforms.validators import DataRequired, Email, Length, EqualTo, ValidationError
from core.forms import ResetPasswordForm
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from flask import session, flash, redirect, url_for
from datetime import datetime, timedelta
from core.email_utils import generate_otp, send_otp_email, save_otp, verify_otp
import sqlite3
import json
import uuid
import stripe
from authlib.integrations.flask_client import OAuth
from flask_wtf.csrf import CSRFProtect

# Initialize Flask app
app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY')
database_url = os.environ.get('DATABASE_URL', 'sqlite:///cell_vault.db')
# Fix for Render's PostgreSQL URL format
if database_url.startswith('postgres://'):
    database_url = database_url.replace('postgres://', 'postgresql://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = database_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
# Configure upload folder - use /tmp for Render's ephemeral filesystem
if os.environ.get('RENDER'):
    app.config['UPLOAD_FOLDER'] = '/tmp/uploads'
else:
    app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static/uploads')
app.config['ALLOWED_EXTENSIONS'] = {'png', 'jpg', 'jpeg', 'gif'}

# Stripe configuration
app.config['STRIPE_PUBLIC_KEY'] = os.environ.get('STRIPE_PUBLIC_KEY')
app.config['STRIPE_SECRET_KEY'] = os.environ.get('STRIPE_SECRET_KEY')

# Razorpay configuration
app.config['RAZORPAY_KEY_ID'] = os.environ.get

# Initialize OAuth
oauth = OAuth(app)
google = oauth.register(
    name='google',
    client_id=os.environ.get('GOOGLE_CLIENT_ID'),
    client_secret=os.environ.get('GOOGLE_CLIENT_SECRET'),
    access_token_url='https://accounts.google.com/o/oauth2/token',
    access_token_params=None,
    authorize_url='https://accounts.google.com/o/oauth2/auth',
    authorize_params=None,
    api_base_url='https://www.googleapis.com/oauth2/v1/',
    client_kwargs={'scope': 'openid email profile'}
)

# Email configuration
app.config['MAIL_SERVER'] = 'smtp.gmail.com'
app.config['MAIL_PORT'] = 587
app.config['MAIL_USE_TLS'] = True
app.config['MAIL_USERNAME'] = os.environ.get('MAIL_USERNAME', 'your_email@gmail.com')
app.config['MAIL_PASSWORD'] = os.environ.get('MAIL_PASSWORD', 'your_app_password')

# Ensure upload directory exists
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Initialize login manager
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message_category = 'info'

# Initialize database
db.init_app(app)

# Initialize Flask-Mail
mail = Mail(app)

# Initialize CSRF protection
csrf = CSRFProtect(app)

# Add custom Jinja2 filters
def json_loads(value):
    """Custom filter to load JSON string"""
    return json.loads(value)

app.jinja_env.filters['json_loads'] = json_loads

# Error handling
def handle_error(e):
    app.logger.error(f'Error during request: {str(e)}')
    db.session.rollback()
    return jsonify({'error': 'Internal server error'}), 500

app.register_error_handler(500, handle_error)

# Database transaction management
def commit_or_rollback():
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.error(f'Database transaction failed: {str(e)}')
        raise

# Import models
from models import User, CellLine, StorageLocation, Batch, UsageLog, Document, Protocol
from models.models_team import WorkspaceMember, Role
from models.models_subscription import SubscriptionPlan, UserSubscription, PaymentHistory
from models.models_workspace import Workspace
from models.models_culture import Culture, CultureObservation, PassagingLog, CryoThawLog

# Import and register blueprints from categorized route files
from routes.subscription_routes import subscription_bp, init_subscription_plans
app.register_blueprint(subscription_bp, url_prefix='/subscription')

from routes.team_routes import team_bp, inject_notification_data
app.register_blueprint(team_bp)
app.context_processor(inject_notification_data)

from routes.culture_routes import culture_bp
app.register_blueprint(culture_bp)

from routes.shared_routes import shared_bp
app.register_blueprint(shared_bp)

# Initialize Stripe with environment variable
stripe.api_key = app.config['STRIPE_SECRET_KEY']


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# Forms
class RegistrationForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired(), Length(min=2, max=20)])
    email = StringField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])
    confirm_password = PasswordField('Confirm Password', validators=[DataRequired(), EqualTo('password')])
    role = SelectField('Role', choices=[
        ('admin', 'Admin'),
        ('member', 'Member'),
        ('viewer', 'Viewer')
    ], validators=[DataRequired()])
    submit = SubmitField('Sign Up')
    
    def validate_username(self, username):
        user = User.query.filter_by(username=username.data).first()
        if user:
            raise ValidationError('Username is already taken. Please choose a different one.')
            
    def validate_email(self, email):
        user = User.query.filter_by(email=email.data).first()
        if user:
            raise ValidationError('Email is already registered. Please use a different one.')

class LoginForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])
    remember = BooleanField('Remember Me')
    submit = SubmitField('Login')

class CellLineForm(FlaskForm):
    name = StringField('Cell Line Name', validators=[DataRequired()])
    source = StringField('Source', validators=[DataRequired()])
    species = SelectField('Species', choices=[
        ('human', 'Human'), 
        ('mouse', 'Mouse'),
        ('rat', 'Rat'),
        ('hamster', 'Hamster'),
        ('monkey', 'Monkey'),
        ('other', 'Other')
    ], validators=[DataRequired()])
    cell_type = StringField('Cell Type', validators=[DataRequired()])
    passage_number = IntegerField('Passage Number', validators=[DataRequired()])
    growth_medium = StringField('Growth Medium')
    culture_conditions = TextAreaField('Culture Conditions')
    doubling_time = StringField('Doubling Time')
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
    room_number = StringField('Room Number', validators=[DataRequired()])
    freezer_name = StringField('Freezer Name/Number', validators=[DataRequired()])
    rack_number = StringField('Rack Number', validators=[DataRequired()])
    box_number = StringField('Box Number', validators=[DataRequired()])
    vial_position = StringField('Vial Position (e.g., A3, B2)', validators=[DataRequired()])
    submit = SubmitField('Add Storage Location')

class BatchForm(FlaskForm):
    batch_number = StringField('Batch/Lot Number', validators=[DataRequired()])
    thawing_date = DateField('Thawing Date', format='%Y-%m-%d')
    expansion_details = TextAreaField('Expansion Details')
    cryopreservation_date = DateField('Cryopreservation Date', format='%Y-%m-%d')
    vial_count = IntegerField('Number of Vials', validators=[DataRequired()])
    submit = SubmitField('Add Batch Information')

class DocumentForm(FlaskForm):
    title = StringField('Document Title', validators=[DataRequired()])
    document_type = SelectField('Document Type', choices=[
        ('str_auth', 'STR Authentication'),
        ('mycoplasma', 'Mycoplasma Test'),
        ('certificate', 'Certificate'),
        ('other', 'Other')
    ], validators=[DataRequired()])
    file = FileField('Upload File', validators=[FileAllowed(['pdf', 'jpg', 'png', 'doc', 'docx'])])
    description = TextAreaField('Description')
    submit = SubmitField('Upload Document')

class UsageLogForm(FlaskForm):
    purpose = TextAreaField('Purpose of Use', validators=[DataRequired()])
    vials_used = IntegerField('Number of Vials Used', validators=[DataRequired()])
    notes = TextAreaField('Notes')
    date = DateField('Date', format='%Y-%m-%d', default=datetime.now)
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
    return render_template('profile.html')

@app.route('/complete-profile', methods=['GET', 'POST'])
@login_required
def complete_profile():
    """Step 4: Profile completion after email verification"""
    # If user already has completed profile, redirect to dashboard
    if current_user.full_name and current_user.company and current_user.designation:
        return redirect(url_for('dashboard'))
    
    if request.method == 'POST':
        # Update user profile information
        current_user.full_name = request.form.get('full_name')
        current_user.company = request.form.get('company')
        current_user.designation = request.form.get('designation')
        current_user.address = request.form.get('address')
        
        db.session.commit()
        
        flash('Profile completed successfully! Welcome to Cell Vault.', 'success')
        return redirect(url_for('dashboard'))
    
    return render_template('profile_completion.html')

def allowed_file(filename):
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in app.config['ALLOWED_EXTENSIONS']


@app.route('/upload_profile_picture', methods=['POST'])
@login_required
@csrf.exempt
def upload_profile_picture():
    if 'profile_picture' in request.files:
        file = request.files['profile_picture']
        if file and allowed_file(file.filename):
            filename = secure_filename(f"profile_{current_user.id}.{file.filename.split('.')[-1]}")
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
            current_user.profile_picture = filename
            db.session.commit()
            flash('Profile picture updated successfully!', 'success')
        else:
            flash('Invalid file type. Only images are allowed.', 'danger')
    return redirect(url_for('profile'))

@app.route('/update_profile', methods=['POST'])
@login_required
def update_profile():
    current_user.full_name = request.form.get('full_name')
    current_user.company = request.form.get('company')
    current_user.designation = request.form.get('designation')
    current_user.address = request.form.get('address')
    db.session.commit()
    flash('Profile updated successfully!', 'success')
    return redirect(url_for('profile'))

@app.route('/change_password', methods=['POST'])
@login_required
def change_password():
    current_password = request.form.get('current_password')
    new_password = request.form.get('new_password')
    confirm_password = request.form.get('confirm_password')
    
    if not check_password_hash(current_user.password, current_password):
        flash('Current password is incorrect.', 'danger')
    elif new_password != confirm_password:
        flash('New passwords do not match.', 'danger')
    else:
        current_user.password = generate_password_hash(new_password)
        db.session.commit()
        flash('Password changed successfully!', 'success')
    return redirect(url_for('profile'))

# Routes
@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    return render_template('index.html')

@app.route('/get-started')
def get_started():
    """Redirect to subscription plan selection as the first step"""
    return redirect(url_for('select_subscription'))

@app.route('/select-subscription', methods=['GET', 'POST'])
def select_subscription():
    """Step 1: Allow user to select a subscription plan"""
    # Get all active subscription plans
    plans = SubscriptionPlan.query.filter_by(is_active=True).all()
    
    if request.method == 'POST':
        selected_plan_id = request.form.get('selected_plan')
        if selected_plan_id:
            # Store the selected plan ID in session
            session['selected_plan_id'] = selected_plan_id
            # Redirect to registration page
            return redirect(url_for('register'))
        else:
            flash('Please select a subscription plan to continue.', 'warning')
    
    return render_template('subscription_select.html', plans=plans)

@app.route('/register', methods=['GET', 'POST'])
def register():
    """User registration with automatic free plan assignment"""
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    
    # Auto-assign free plan if none selected
    if 'selected_plan_id' not in session:
        # Try to get the Basic/Free plan
        basic_plan = SubscriptionPlan.query.filter_by(name='Basic').first()
        if basic_plan:
            session['selected_plan_id'] = basic_plan.id
        else:
            # Initialize plans if they don't exist
            init_subscription_plans()
            basic_plan = SubscriptionPlan.query.filter_by(name='Basic').first()
            if basic_plan:
                session['selected_plan_id'] = basic_plan.id
    
    form = RegistrationForm()
    if form.validate_on_submit():
        try:
            print(f"Registration form submitted for: {form.email.data}")
            # Get or create the role
            role_name = form.role.data
            role_obj = Role.query.filter_by(name=role_name).first()
            if not role_obj:
                # Create default roles if they don't exist
                role_obj = Role(name=role_name, description=f'{role_name.title()} role')
                db.session.add(role_obj)
                db.session.commit()
            
            hashed_password = generate_password_hash(form.password.data)
            user = User(username=form.username.data, email=form.email.data, password=hashed_password, role=form.role.data, role_id=role_obj.id)
            
            # Create user workspace
            user_workspace_id = str(uuid.uuid4())
            user.workspace_id = user_workspace_id
            
            # Save user to database first
            db.session.add(user)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"Error creating user: {e}")
            flash('An error occurred during registration. Please try again.', 'danger')
            return render_template('register.html', form=form)
        
        try:
            # Generate and send OTP for email verification
            otp = generate_otp()
            email_sent = send_otp_email(user.email, otp, 'verification')
            
            if email_sent:
                save_otp(user.email, otp, 'verification')
                
                # Store email and user ID in session for verification
                session['email_for_verification'] = user.email
                session['user_id_for_verification'] = user.id
                
                # Store selected plan ID for later assignment after verification
                session['selected_plan_id_for_user'] = session.get('selected_plan_id')
                
                flash('Your account has been created! Please verify your email with the code sent to your inbox.', 'success')
                return redirect(url_for('verify_email'))
            else:
                # Email failed, but account is created - allow manual verification later
                flash('Your account has been created, but we could not send the verification email. You can still log in and verify later.', 'warning')
                
                # Auto-assign the selected plan since email verification failed
                plan_id = session.get('selected_plan_id')
                if plan_id:
                    plan = SubscriptionPlan.query.get(plan_id)
                    if plan:
                        end_date = datetime.utcnow() + timedelta(days=365)
                        new_subscription = UserSubscription(
                            user_id=user.id,
                            plan_id=plan_id,
                            start_date=datetime.utcnow(),
                            end_date=end_date,
                            is_active=True
                        )
                        db.session.add(new_subscription)
                        db.session.commit()
                
                return redirect(url_for('login'))
        except Exception as e:
            print(f"Error during email/subscription: {e}")
            # Still allow login even if email/subscription fails
            flash('Your account has been created! You can now log in.', 'success')
            return redirect(url_for('login'))
    
    return render_template('register.html', form=form)

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    """Direct signup route (alias for register)"""
    return register()

@app.route('/quick-signup', methods=['GET', 'POST'])
def quick_signup():
    """Quick signup without email verification (for testing)"""
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    
    form = RegistrationForm()
    if form.validate_on_submit():
        try:
            print(f"Quick signup for: {form.email.data}")
            
            # Get or create basic plan
            basic_plan = SubscriptionPlan.query.filter_by(name='Basic').first()
            if not basic_plan:
                print("No basic plan found, initializing...")
                init_subscription_plans()
                basic_plan = SubscriptionPlan.query.filter_by(name='Basic').first()
            
            hashed_password = generate_password_hash(form.password.data)
            # Get or create the role
            role_name = form.role.data
            role_obj = Role.query.filter_by(name=role_name).first()
            if not role_obj:
                # Create default roles if they don't exist
                role_obj = Role(name=role_name, description=f'{role_name.title()} role')
                db.session.add(role_obj)
                db.session.commit()
            
            user = User(
                username=form.username.data, 
                email=form.email.data, 
                password=hashed_password, 
                role=form.role.data,
                role_id=role_obj.id,
                is_email_verified=True  # Skip email verification
            )
            
            # Create user workspace
            user_workspace_id = str(uuid.uuid4())
            user.workspace_id = user_workspace_id
            
            print(f"Creating user: {user.username}, {user.email}")
            
            # Save user to database
            db.session.add(user)
            db.session.commit()
            
            print(f"User created with ID: {user.id}")
            
            # Auto-assign basic plan
            if basic_plan:
                end_date = datetime.utcnow() + timedelta(days=365)
                new_subscription = UserSubscription(
                    user_id=user.id,
                    plan_id=basic_plan.id,
                    start_date=datetime.utcnow(),
                    end_date=end_date,
                    is_active=True
                )
                db.session.add(new_subscription)
                db.session.commit()
                print(f"Subscription created for user {user.id}")
            
            flash('Account created successfully! You can now log in.', 'success')
            return redirect(url_for('login'))
            
        except Exception as e:
            db.session.rollback()
            print(f"Error in quick signup: {e}")
            import traceback
            traceback.print_exc()
            flash(f'Registration failed: {str(e)}', 'danger')
            return render_template('register.html', form=form)
    
    # Show form validation errors
    if form.errors:
        print(f"Form validation errors: {form.errors}")
        for field, errors in form.errors.items():
            for error in errors:
                flash(f'{field}: {error}', 'danger')
    
    return render_template('register.html', form=form)

@app.route('/debug-db')
def debug_db():
    """Debug route to check database connectivity"""
    try:
        # Test database connection
        user_count = User.query.count()
        plan_count = SubscriptionPlan.query.count()
        
        return jsonify({
            'status': 'success',
            'user_count': user_count,
            'plan_count': plan_count,
            'database_url': bool(os.environ.get('DATABASE_URL'))
        })
    except Exception as e:
        return jsonify({
            'status': 'error',
            'error': str(e)
        }), 500

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        # If authenticated but profile not complete, redirect to profile completion
        if not current_user.full_name or not current_user.company or not current_user.designation:
            return redirect(url_for('complete_profile'))
        return redirect(url_for('dashboard'))
    
    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data).first()
        if user and check_password_hash(user.password, form.password.data):
            # Check if email is verified
            if not user.is_email_verified:
                # Generate and send new OTP for verification
                otp = generate_otp()
                if send_otp_email(user.email, otp, 'verification'):
                    save_otp(user.email, otp, 'verification')
                    session['email_for_verification'] = user.email
                    flash('Please verify your email first. A new verification code has been sent to your email.', 'warning')
                    return redirect(url_for('verify_email'))
                else:
                    flash('There was an issue sending the verification email. Please try again.', 'danger')
                    return redirect(url_for('login'))
            
            login_user(user, remember=form.remember.data)
            
            # Check if profile is complete
            if not user.full_name or not user.company or not user.designation:
                flash('Please complete your profile to continue.', 'info')
                return redirect(url_for('complete_profile'))
            
            next_page = request.args.get('next')
            return redirect(next_page) if next_page else redirect(url_for('dashboard'))
        else:
            flash('Login unsuccessful. Please check email and password.', 'danger')
    return render_template('login.html', title='Login', form=form)

@app.route('/logout')
def logout():
    logout_user()
    # Clear OAuth session if exists
    for key in list(session.keys()):
        if key.startswith('google_') or key == 'email_for_verification':
            session.pop(key)
    return redirect(url_for('index'))

@app.route('/verify-email', methods=['GET', 'POST'])
def verify_email():
    """Step 3: Email verification after registration"""
    if current_user.is_authenticated and current_user.is_email_verified:
        return redirect(url_for('dashboard'))
    
    # Check if we have an email to verify
    if 'email_for_verification' not in session:
        flash('No email to verify. Please register or login first.', 'warning')
        return redirect(url_for('login'))
    
    form = VerifyEmailForm()
    if form.validate_on_submit():
        email = session['email_for_verification']
        otp = form.otp.data
        
        if verify_otp(email, otp, 'verification'):
            # Update user's email verification status
            user = User.query.filter_by(email=email).first()
            if user:
                user.is_email_verified = True
                user.email_verified_at = datetime.utcnow()
                db.session.commit()
                
                # Log the user in
                login_user(user)
                
                # Assign the selected subscription plan to the user
                if 'selected_plan_id_for_user' in session:
                    plan_id = session.pop('selected_plan_id_for_user')
                    plan = SubscriptionPlan.query.get(plan_id)
                    if plan:
                        # Create a new subscription with the selected plan
                        end_date = datetime.utcnow() + timedelta(days=365)  # 1 year from now
                        new_subscription = UserSubscription(
                            user_id=user.id,
                            plan_id=plan.id,
                            end_date=end_date,
                            is_active=True,
                            payment_status='free' if plan.name == 'Basic' else 'pending',
                            auto_renew=True
                        )
                        db.session.add(new_subscription)
                        db.session.commit()
                
                # Clear the verification session variables
                session.pop('email_for_verification', None)
                session.pop('selected_plan_id', None)
                
                # Redirect to profile completion page
                flash('Email successfully verified! Please complete your profile.', 'success')
                return redirect(url_for('complete_profile'))
            else:
                flash('User not found. Please register again.', 'danger')
                return redirect(url_for('register'))
        else:
            flash('Invalid or expired verification code. Please try again.', 'danger')
    
    return render_template('verify_email.html', title='Verify Email', form=form)

@app.route('/resend-verification')
def resend_verification():
    if 'email_for_verification' not in session:
        flash('No email to verify. Please register or login first.', 'warning')
        return redirect(url_for('login'))
    
    email = session['email_for_verification']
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
        user = User.query.filter_by(email=form.email.data).first()
        if user:
            # Generate and send OTP for password reset
            otp = generate_otp()
            if send_otp_email(user.email, otp, 'reset_password'):
                save_otp(user.email, otp, 'reset_password')
                session['email_for_reset'] = user.email
                flash('A password reset code has been sent to your email.', 'success')
                return redirect(url_for('reset_password'))
            else:
                flash('There was an issue sending the reset email. Please try again.', 'danger')
        else:
            # Don't reveal that the email doesn't exist for security reasons
            flash('If your email is registered, you will receive a password reset code.', 'info')
    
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
        
        if verify_otp(email, otp, 'reset_password'):
            # Update user's password
            user = User.query.filter_by(email=email).first()
            if user:
                hashed_password = generate_password_hash(form.password.data)
                user.password = hashed_password
                db.session.commit()
                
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

@app.route('/login/google')
def google_login():
    redirect_uri = url_for('google_callback', _external=True)
    return google.authorize_redirect(redirect_uri)

@app.route('/login/google/callback')
def google_callback():
    token = google.authorize_access_token()
    resp = google.get('userinfo')
    user_info = resp.json()
    
    # Check if user exists with this Google ID
    user = User.query.filter_by(google_id=user_info['id']).first()
    is_new_user = False
    
    if not user:
        # Check if user exists with this email
        user = User.query.filter_by(email=user_info['email']).first()
        
        if user:
            # Update existing user with Google ID
            user.google_id = user_info['id']
            user.is_email_verified = True  # Google accounts are verified
            if not user.email_verified_at:
                user.email_verified_at = datetime.utcnow()
        else:
            # Create new user
            is_new_user = True
            username = user_info.get('name', '').replace(' ', '_').lower()
            # Check if username exists and append numbers if needed
            base_username = username
            counter = 1
            while User.query.filter_by(username=username).first():
                username = f"{base_username}{counter}"
                counter += 1
            
            # Generate a random password for the user (they'll login via Google)
            password = generate_password_hash(str(uuid.uuid4()))
            
            user = User(
                username=username,
                email=user_info['email'],
                password=password,
                google_id=user_info['id'],
                is_email_verified=True,
                email_verified_at=datetime.utcnow(),
                workspace_id=str(uuid.uuid4()),
                role='member'  # Default role
            )
            db.session.add(user)
            
            # Assign Basic plan to new users
            basic_plan = SubscriptionPlan.query.filter_by(name='Basic').first()
            if basic_plan:
                end_date = datetime.utcnow() + timedelta(days=365)  # 1 year from now
                new_subscription = UserSubscription(
                    user_id=user.id,
                    plan_id=basic_plan.id,
                    end_date=end_date,
                    is_active=True,
                    payment_status='free',
                    auto_renew=True
                )
                db.session.add(new_subscription)
        
        db.session.commit()
    
    # Log in the user
    login_user(user)
    
    # If profile is not complete, redirect to profile completion page
    if not user.full_name or not user.company or not user.designation:
        flash('Please complete your profile to continue.', 'info')
        return redirect(url_for('complete_profile'))
    
    return redirect(url_for('dashboard'))

@app.route('/dashboard')
@login_required
def dashboard():
    # Get user's workspace information
    from models.models_team import WorkspaceMember
    from models.models_culture import Culture, CultureObservation, PassagingLog, CryoThawLog
    
    # Get the user's workspace
    user_workspace_id = current_user.workspace_id
    
    # Find all users in the same workspace (including the current user)
    workspace_members = db.session.query(User.id).join(
        WorkspaceMember, WorkspaceMember.user_id == User.id
    ).filter(WorkspaceMember.workspace_id == user_workspace_id).all()
    
    # Extract user IDs from the query result
    workspace_user_ids = [member[0] for member in workspace_members]
    
    # Add current user to the list if not already included
    if current_user.id not in workspace_user_ids:
        workspace_user_ids.append(current_user.id)
    
    # Get all cell lines for all users in the workspace
    cell_lines = CellLine.query.filter(CellLine.user_id.in_(workspace_user_ids)).all()
    
    # Calculate total vials across all cell lines and batches
    total_vials = 0
    vials_by_cell_line = {}
    batch_details_by_cell_line = {}
    total_locations = StorageLocation.query.filter(StorageLocation.user_id.in_(workspace_user_ids)).count()
    for cell_line in cell_lines:
        # Get all batches for this cell line
        batches = Batch.query.filter_by(cell_line_id=cell_line.id).order_by(Batch.cryopreservation_date.desc()).all()
        
        # Calculate total vials for this cell line
        cell_line_vials = sum([batch.vial_count for batch in batches])
        total_vials += cell_line_vials
        vials_by_cell_line[cell_line.id] = cell_line_vials
        
        # Store batch details for this cell line
        batch_details = []
        for batch in batches:
            batch_details.append({
                'id': batch.id,
                'batch_number': batch.batch_number,
                'vial_count': batch.vial_count,
                'cryopreservation_date': batch.cryopreservation_date,
                'thawing_date': batch.thawing_date
            })
        batch_details_by_cell_line[cell_line.id] = batch_details
    
    # Get all storage locations for all users in the workspace
    storage_locations = StorageLocation.query.filter(StorageLocation.user_id.in_(workspace_user_ids)).all()
    
    # Group storage locations by freezer for better organization
    freezer_locations = {}
    for location in storage_locations:
        if location.freezer_name not in freezer_locations:
            freezer_locations[location.freezer_name] = []
        freezer_locations[location.freezer_name].append(location)
    
    # Enhanced low stock alerts with more details
    low_stock_alerts = []
    low_stock_threshold = 3  # Threshold for low stock alert
    for cell_line in cell_lines:
        cell_line_vials = vials_by_cell_line.get(cell_line.id, 0)
        if cell_line_vials < low_stock_threshold:
            # Get storage locations for this cell line
            locations = [loc for loc in storage_locations if loc.cell_line_id == cell_line.id]
            low_stock_alerts.append({
                'cell_line': cell_line.name,
                'cell_line_id': cell_line.id,
                'vials': cell_line_vials,
                'locations': locations,
                'last_usage': UsageLog.query.filter_by(cell_line_id=cell_line.id)
                                    .order_by(UsageLog.date.desc()).first()
            })
    
    # Get recent activity with eager loading of cell_line relationship for all workspace users, but only for the last 2 days
    two_days_ago = datetime.now() - timedelta(days=2)
    recent_logs = UsageLog.query \
        .filter(UsageLog.user_id.in_(workspace_user_ids), UsageLog.date >= two_days_ago) \
        .join(UsageLog.cell_line) \
        .options(db.joinedload(UsageLog.cell_line)) \
        .order_by(UsageLog.date.desc()) \
        .all()
    
    # Get usage statistics for all workspace users
    usage_stats = db.session.query(
        CellLine.name, 
        db.func.sum(UsageLog.vials_used).label('total_used')
    ).join(UsageLog).filter(CellLine.user_id.in_(workspace_user_ids))\
     .group_by(CellLine.name).all()
    
    # Get vial distribution by species
    vials_by_species = {}
    for cell_line in cell_lines:
        species = cell_line.species
        vial_count = vials_by_cell_line.get(cell_line.id, 0)
        if species in vials_by_species:
            vials_by_species[species] += vial_count
        else:
            vials_by_species[species] = vial_count
    
    # Get user information for each cell line to display ownership
    cell_line_owners = {}
    for cell_line in cell_lines:
        owner = User.query.get(cell_line.user_id)
        cell_line_owners[cell_line.id] = owner.username if owner else 'Unknown'
    
    # Add a flag to indicate if we're showing workspace data
    is_showing_workspace_data = len(workspace_user_ids) > 1
    
    # Get culture tracking data for the dashboard
    active_cultures = Culture.query.filter(Culture.user_id.in_(workspace_user_ids), Culture.is_active == True).order_by(Culture.start_date.desc()).limit(5).all()
    
    # Get recent culture observations
    recent_observations = CultureObservation.query.filter(CultureObservation.user_id.in_(workspace_user_ids)).order_by(CultureObservation.observation_date.desc()).limit(5).all()
    
    # Get recent passaging logs
    recent_passaging = PassagingLog.query.filter(PassagingLog.user_id.in_(workspace_user_ids)).order_by(PassagingLog.passage_date.desc()).limit(3).all()
    
    # Count total active cultures
    total_active_cultures = Culture.query.filter(Culture.user_id.in_(workspace_user_ids), Culture.is_active == True).count()
    
    return render_template('dashboard.html', title='Dashboard', 
                           cell_lines=cell_lines, 
                           total_vials=total_vials,
                           storage_locations=storage_locations,
                           freezer_locations=freezer_locations,
                           low_stock_alerts=low_stock_alerts,
                           recent_logs=recent_logs,
                           usage_stats=usage_stats,
                           vials_by_cell_line=vials_by_cell_line,
                           total_locations=total_locations,
                           batch_details_by_cell_line=batch_details_by_cell_line,
                           vials_by_species=vials_by_species,
                           cell_line_owners=cell_line_owners,
                           is_showing_workspace_data=is_showing_workspace_data,
                           now=datetime.now(),
                           # Culture tracking data
                           active_cultures=active_cultures,
                           recent_observations=recent_observations,
                           recent_passaging=recent_passaging,
                           total_active_cultures=total_active_cultures)

@app.route('/cell_line/new', methods=['GET', 'POST'])
@login_required
def new_cell_line():
    form = CellLineForm()
    if form.validate_on_submit():
        # Check user's subscription plan limits
        user_subscription = UserSubscription.query.filter_by(user_id=current_user.id, is_active=True).first()
        if not user_subscription:
            flash('You need an active subscription to add cell lines.', 'danger')
            return redirect(url_for('subscription.pricing'))
            
        plan = SubscriptionPlan.query.get(user_subscription.plan_id)
        current_cell_lines = CellLine.query.filter_by(user_id=current_user.id).count()
        
        # Check if user has reached their plan limit (0 means unlimited)
        if plan.max_cell_lines > 0 and current_cell_lines >= plan.max_cell_lines:
            flash(f'Your {plan.name} plan allows maximum {plan.max_cell_lines} cell lines. Please upgrade your plan to add more.', 'danger')
            return redirect(url_for('subscription.subscription'))
            
        cell_line = CellLine(
            name=form.name.data,
            source=form.source.data,
            species=form.species.data,
            cell_type=form.cell_type.data,
            passage_number=form.passage_number.data,
            genetic_modification=form.genetic_modification.data,
            contamination_status=form.contamination_status.data,
            user_id=current_user.id,
            growth_medium=form.growth_medium.data,
            culture_conditions=form.culture_conditions.data,
            doubling_time=form.doubling_time.data,
            description=form.description.data,
            special_properties=form.special_properties.data,
            applications=form.applications.data
            
        )
        db.session.add(cell_line)
        db.session.commit()
        flash('Cell line has been registered!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line.id))
    return render_template('new_cell_line.html', title='Register Cell Line', form=form)

@app.route('/cell_line/<int:cell_line_id>', methods=['GET'])
@login_required
def cell_line_detail(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    
    # Check if user is the owner of the cell line
    if cell_line.user_id == current_user.id:
        # User is viewing their own cell line
        storage_locations = StorageLocation.query.filter_by(cell_line_id=cell_line_id).all()
        batches = Batch.query.filter_by(cell_line_id=cell_line_id).all()
        usage_logs = UsageLog.query.filter_by(cell_line_id=cell_line_id).order_by(UsageLog.date.desc()).all()
        documents = Document.query.filter_by(cell_line_id=cell_line_id).all()
        
        return render_template('cell_line_detail.html', 
                               title=cell_line.name,
                               cell_line=cell_line,
                               storage_locations=storage_locations,
                               batches=batches,
                               usage_logs=usage_logs,
                               documents=documents)
    
    # Check if the cell line belongs to a workspace admin and the current user is a member/viewer
    from models_team import WorkspaceMember, Workspace
    
    # Find workspaces where current user is a member and the cell line owner is the admin
    workspaces = Workspace.query.filter_by(owner_id=cell_line.user_id).all()
    
    for workspace in workspaces:
        # Check if current user is a member of this workspace
        member = WorkspaceMember.query.filter_by(
            workspace_id=workspace.id,
            user_id=current_user.id
        ).first()
        
        if member:
            # User is a member/viewer of a workspace where the cell line owner is admin
            # Allow access to view the cell line
            storage_locations = StorageLocation.query.filter_by(cell_line_id=cell_line_id).all()
            batches = Batch.query.filter_by(cell_line_id=cell_line_id).all()
            usage_logs = UsageLog.query.filter_by(cell_line_id=cell_line_id).order_by(UsageLog.date.desc()).all()
            documents = Document.query.filter_by(cell_line_id=cell_line_id).all()
            
            return render_template('cell_line_detail.html', 
                                   title=cell_line.name,
                                   cell_line=cell_line,
                                   storage_locations=storage_locations,
                                   batches=batches,
                                   usage_logs=usage_logs,
                                   documents=documents)
    
    # If we get here, the user doesn't have permission to view this cell line
    flash('You do not have permission to view this cell line.', 'danger')
    return redirect(url_for('dashboard'))

@app.route('/cell_line/<int:cell_line_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_cell_line(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    
    # Check if user is the owner of the cell line
    if cell_line.user_id == current_user.id:
        # User can edit their own cell line
        can_edit = True
    else:
        # Check if the cell line belongs to a workspace admin and the current user is a member with edit permission
        from models_team import WorkspaceMember, Workspace, Permission, UserPermission
        
        # Find workspaces where current user is a member and the cell line owner is the admin
        workspaces = Workspace.query.filter_by(owner_id=cell_line.user_id).all()
        can_edit = False
        
        for workspace in workspaces:
            # Check if current user is a member of this workspace
            member = WorkspaceMember.query.filter_by(
                workspace_id=workspace.id,
                user_id=current_user.id
            ).first()
            
            if member and member.role.name in ['admin', 'member']:
                # Check if user has edit_cell_line permission
                permission = UserPermission.query.join(Permission).filter(
                    UserPermission.user_id == current_user.id,
                    UserPermission.workspace_id == workspace.id,
                    Permission.name == 'edit_cell_line'
                ).first()
                
                if permission and permission.is_enabled:
                    can_edit = True
                    break
    
    if not can_edit:
        flash('You do not have permission to edit this cell line.', 'danger')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    
    form = CellLineForm()
    
    if request.method == 'GET':
        form.name.data = cell_line.name
        form.source.data = cell_line.source
        form.species.data = cell_line.species
        form.cell_type.data = cell_line.cell_type
        form.passage_number.data = cell_line.passage_number
        form.genetic_modification.data = cell_line.genetic_modification
        form.contamination_status.data = cell_line.contamination_status
        form.growth_medium.data = cell_line.growth_medium
        form.culture_conditions.data = cell_line.culture_conditions
        form.doubling_time.data = cell_line.doubling_time
        form.description.data = cell_line.description
        form.special_properties.data = cell_line.special_properties
        form.applications.data = cell_line.applications

    if form.validate_on_submit():
        cell_line.name = form.name.data
        cell_line.source = form.source.data
        cell_line.species = form.species.data
        cell_line.cell_type = form.cell_type.data
        cell_line.passage_number = form.passage_number.data
        cell_line.genetic_modification = form.genetic_modification.data
        cell_line.contamination_status = form.contamination_status.data
        cell_line.growth_medium = form.growth_medium.data
        cell_line.culture_conditions = form.culture_conditions.data
        cell_line.doubling_time = form.doubling_time.data
        cell_line.description = form.description.data
        cell_line.special_properties = form.special_properties.data
        cell_line.applications = form.applications.data

        db.session.commit()
        flash('Cell line information has been updated!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    
    return render_template('edit_cell_line.html', title='Edit Cell Line', form=form, cell_line=cell_line)

@app.route('/cell_line/<int:cell_line_id>/delete', methods=['POST'])
@login_required
def delete_cell_line(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    
    # Check if user is the owner of the cell line
    if cell_line.user_id == current_user.id:
        # User can delete their own cell line
        can_delete = True
    else:
        # Check if the cell line belongs to a workspace admin and the current user is an admin with delete permission
        from models_team import WorkspaceMember, Workspace, Permission, UserPermission
        
        # Find workspaces where current user is a member and the cell line owner is the admin
        workspaces = Workspace.query.filter_by(owner_id=cell_line.user_id).all()
        can_delete = False
        
        for workspace in workspaces:
            # Check if current user is an admin of this workspace
            member = WorkspaceMember.query.filter_by(
                workspace_id=workspace.id,
                user_id=current_user.id
            ).first()
            
            if member and member.role.name == 'admin':
                # Check if user has delete_cell_line permission
                permission = UserPermission.query.join(Permission).filter(
                    UserPermission.user_id == current_user.id,
                    UserPermission.workspace_id == workspace.id,
                    Permission.name == 'delete_cell_line'
                ).first()
                
                if permission and permission.is_enabled:
                    can_delete = True
                    break
    
    if not can_delete:
        flash('You do not have permission to delete this cell line.', 'danger')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    
    # Delete related documents and their files
    for document in cell_line.documents:
        if document.file_path:
            file_path = os.path.join(app.config['UPLOAD_FOLDER'], document.file_path)
            if os.path.exists(file_path):
                os.remove(file_path)
        db.session.delete(document)
    
    # Delete related storage locations
    for location in cell_line.storage_locations:
        db.session.delete(location)
    
    # Delete related batches
    for batch in cell_line.batches:
        db.session.delete(batch)
    
    # Delete related usage logs
    for log in cell_line.usage_logs:
        db.session.delete(log)
    
    # Finally delete the cell line
    db.session.delete(cell_line)
    db.session.commit()
    
    flash('Cell line and all related data have been deleted!', 'success')
    return redirect(url_for('dashboard'))

@app.route('/cell_line/<int:cell_line_id>/storage/new', methods=['GET', 'POST'])
@login_required
def new_storage_location(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if cell_line.user_id != current_user.id:
        flash('You do not have permission to add storage for this cell line.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = StorageLocationForm()
    if form.validate_on_submit():
        # Construct the rack_shelf_box field properly
        rack_shelf_box = f"Rack {form.rack_number.data}, Box {form.box_number.data}"
        
        storage_location = StorageLocation(
            room_number=form.room_number.data,
            freezer_name=form.freezer_name.data,
            rack_shelf_box=rack_shelf_box,
            vial_position=form.vial_position.data,
            cell_line_id=cell_line_id,
            user_id=current_user.id
        )
        db.session.add(storage_location)
        db.session.commit()
        flash('Storage location has been added!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    
    # Get existing storage locations for dropdowns
    existing_rooms = db.session.query(StorageLocation.room_number).distinct().all()
    existing_rooms = [room[0] for room in existing_rooms if room[0]]

    existing_freezers = db.session.query(StorageLocation.freezer_name).distinct().all()
    existing_freezers = [freezer[0] for freezer in existing_freezers if freezer[0]]

    # Extract rack and box numbers from existing locations
    existing_racks = []
    existing_boxes = []
    existing_locations = db.session.query(StorageLocation.rack_shelf_box).distinct().all()
    for location in existing_locations:
        if location[0]:
            parts = location[0].split(',')
            if len(parts) >= 1 and 'Rack' in parts[0]:
                rack = parts[0].strip().replace('Rack ', '')
                if rack not in existing_racks:
                    existing_racks.append(rack)
            if len(parts) >= 2 and 'Box' in parts[1]:
                box = parts[1].strip().replace('Box ', '')
                if box not in existing_boxes:
                    existing_boxes.append(box)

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
    if storage_location.user_id != current_user.id:
        flash('You do not have permission to edit this storage location.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = StorageLocationForm()
    
    if request.method == 'GET':
        # Parse rack and box from rack_shelf_box
        rack_box_parts = storage_location.rack_shelf_box.split(',')
        rack_number = rack_box_parts[0].replace('Rack ', '').strip() if len(rack_box_parts) > 0 else ''
        box_number = rack_box_parts[1].replace('Box ', '').strip() if len(rack_box_parts) > 1 else ''
        
        form.room_number.data = storage_location.room_number
        form.freezer_name.data = storage_location.freezer_name
        form.rack_number.data = rack_number
        form.box_number.data = box_number
        form.vial_position.data = storage_location.vial_position
    
    if form.validate_on_submit():
        room_number = form.room_number.data
        freezer_name = form.freezer_name.data
        rack_number = form.rack_number.data
        box_number = form.box_number.data
        
        rack_shelf_box = f"Rack {rack_number}, Box {box_number}"
        
        storage_location.room_number = room_number
        storage_location.freezer_name = freezer_name
        storage_location.rack_shelf_box = rack_shelf_box
        storage_location.vial_position = form.vial_position.data
        
        db.session.commit()
        flash('Storage location has been updated!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=storage_location.cell_line_id))
    
    return render_template('edit_storage_location.html',
        title='Edit Storage Location',
        form=form,
        storage_location=storage_location,
        cell_line=CellLine.query.get(storage_location.cell_line_id))
    
    # Get existing storage locations for dropdowns
    existing_rooms = db.session.query(StorageLocation.room_number).distinct().all()
    existing_rooms = [room[0] for room in existing_rooms if room[0]]

    existing_freezers = db.session.query(StorageLocation.freezer_name).distinct().all()
    existing_freezers = [freezer[0] for freezer in existing_freezers if freezer[0]]

    # Extract rack and box numbers from existing locations
    existing_racks = []
    existing_boxes = []
    existing_locations = db.session.query(StorageLocation.rack_shelf_box).distinct().all()
    for location in existing_locations:
        if location[0]:
            parts = location[0].split(',')
            if len(parts) >= 1 and 'Rack' in parts[0]:
                rack = parts[0].strip().replace('Rack ', '')
                if rack not in existing_racks:
                    existing_racks.append(rack)
            if len(parts) >= 2 and 'Box' in parts[1]:
                box = parts[1].strip().replace('Box ', '')
                if box not in existing_boxes:
                    existing_boxes.append(box)

    return render_template('new_storage_location.html',
        title='Add Storage Location',
        form=form,
        cell_line=cell_line,
        existing_rooms=existing_rooms,
        existing_freezers=existing_freezers,
        existing_racks=existing_racks,
        existing_boxes=existing_boxes
    )

@app.route('/storage/<int:storage_id>/delete', methods=['POST'])
@login_required
def delete_storage_location(storage_id):
    storage_location = StorageLocation.query.get_or_404(storage_id)
    if storage_location.user_id != current_user.id:
        flash('You do not have permission to delete this storage location.', 'danger')
        return redirect(url_for('dashboard'))
    
    db.session.delete(storage_location)
    db.session.commit()
    flash('Storage location has been deleted!', 'success')
    return redirect(url_for('cell_line_detail', cell_line_id=storage_location.cell_line_id))



@app.route('/cell_line/<int:cell_line_id>/batch/new', methods=['GET', 'POST'])
@login_required
def new_batch(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if cell_line.user_id != current_user.id:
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
            user_id=current_user.id
        )
        db.session.add(batch)
        db.session.commit()
        flash('Batch information has been added!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    return render_template('new_batch.html', title='Add Batch Information', form=form, cell_line=cell_line)

@app.route('/batch/<int:batch_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_batch(batch_id):
    batch = Batch.query.get_or_404(batch_id)
    if batch.user_id != current_user.id:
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
        return redirect(url_for('cell_line_detail', cell_line_id=batch.cell_line_id))
    
    return render_template('edit_batch.html', title='Edit Batch Information', form=form, batch=batch, cell_line=CellLine.query.get(batch.cell_line_id))

@app.route('/batch/<int:batch_id>/delete', methods=['POST'])
@login_required
def delete_batch(batch_id):
    batch = Batch.query.get_or_404(batch_id)
    if batch.user_id != current_user.id:
        flash('You do not have permission to delete this batch.', 'danger')
        return redirect(url_for('dashboard'))
    
    cell_line_id = batch.cell_line_id
    db.session.delete(batch)
    db.session.commit()
    flash('Batch has been deleted!', 'success')
    return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))

@app.route('/uploads/<filename>')
@login_required
def uploaded_file(filename):
    # Security check: verify the document belongs to the current user
    document = Document.query.filter_by(file_path=filename).first_or_404()
    if document.user_id != current_user.id:
        flash('You do not have permission to access this file.', 'danger')
        return redirect(url_for('dashboard'))
    
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

@app.route('/cell_line/<int:cell_line_id>/usage/new', methods=['GET', 'POST'])
@login_required
def new_usage_log(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if cell_line.user_id != current_user.id:
        flash('You do not have permission to log usage for this cell line.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = UsageLogForm()
    form.date.data = datetime.now()
    if form.validate_on_submit():
        usage_log = UsageLog(
            purpose=form.purpose.data,
            vials_used=form.vials_used.data,
            notes=form.notes.data,
            cell_line_id=cell_line_id,
            user_id=current_user.id,
            date=datetime.now()
        )
        db.session.add(usage_log)
        
        # Update vial count in batches
        batches = Batch.query.filter_by(cell_line_id=cell_line_id).order_by(Batch.cryopreservation_date).all()
        vials_to_deduct = form.vials_used.data
        for batch in batches:
            if vials_to_deduct <= 0:
                break
            if batch.vial_count >= vials_to_deduct:
                batch.vial_count -= vials_to_deduct
                vials_to_deduct = 0
            else:
                vials_to_deduct -= batch.vial_count
                batch.vial_count = 0
        
        db.session.commit()
        flash('Usage has been logged!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    return render_template('new_usage_log.html', title='Log Usage', form=form, cell_line=cell_line)

@app.route('/usage/<int:usage_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_usage_log(usage_id):
    usage_log = UsageLog.query.get_or_404(usage_id)
    if usage_log.user_id != current_user.id:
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
        
        usage_log.purpose = form.purpose.data
        usage_log.vials_used = new_vials
        usage_log.notes = form.notes.data
        usage_log.date = form.date.data
        
        # Only adjust batch vial counts if the number of vials used has changed
        if vial_difference != 0:
            # If using more vials, deduct from batches
            if vial_difference > 0:
                batches = Batch.query.filter_by(cell_line_id=usage_log.cell_line_id).order_by(Batch.cryopreservation_date).all()
                vials_to_deduct = vial_difference
                for batch in batches:
                    if vials_to_deduct <= 0:
                        break
                    if batch.vial_count >= vials_to_deduct:
                        batch.vial_count -= vials_to_deduct
                        vials_to_deduct = 0
                    else:
                        vials_to_deduct -= batch.vial_count
                        batch.vial_count = 0
            # If using fewer vials, add back to the most recent batch
            elif vial_difference < 0:
                most_recent_batch = Batch.query.filter_by(cell_line_id=usage_log.cell_line_id).order_by(Batch.cryopreservation_date.desc()).first()
                if most_recent_batch:
                    most_recent_batch.vial_count += abs(vial_difference)
        
        db.session.commit()
        flash('Usage log has been updated!', 'success')
        return redirect(url_for('cell_line_detail', cell_line_id=usage_log.cell_line_id))
    
    return render_template('edit_usage_log.html', title='Edit Usage Log', form=form, usage_log=usage_log, cell_line=CellLine.query.get(usage_log.cell_line_id))

@app.route('/usage/<int:usage_id>/delete', methods=['POST'])
@login_required
def delete_usage_log(usage_id):
    usage_log = UsageLog.query.get_or_404(usage_id)
    if usage_log.user_id != current_user.id:
        flash('You do not have permission to delete this usage log.', 'danger')
        return redirect(url_for('dashboard'))
    
    cell_line_id = usage_log.cell_line_id
    
    # Return vials to the most recent batch
    most_recent_batch = Batch.query.filter_by(cell_line_id=cell_line_id).order_by(Batch.cryopreservation_date.desc()).first()
    if most_recent_batch:
        most_recent_batch.vial_count += usage_log.vials_used
    
    db.session.delete(usage_log)
    db.session.commit()
    flash('Usage log has been deleted!', 'success')
    return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))

@app.route('/cell_line/<int:cell_line_id>/document/new', methods=['GET', 'POST'])
@login_required
def new_document(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    if cell_line.user_id != current_user.id:
        flash('You do not have permission to add documents for this cell line.', 'danger')
        return redirect(url_for('dashboard'))
    
    form = DocumentForm()
    if form.validate_on_submit():
        if form.file.data:
            filename = secure_filename(form.file.data.filename)
            unique_filename = f"{uuid.uuid4().hex}_{filename}"
            file_path = os.path.join(app.config['UPLOAD_FOLDER'], unique_filename)
            form.file.data.save(file_path)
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
        return redirect(url_for('cell_line_detail', cell_line_id=cell_line_id))
    return render_template('new_document.html', title='Upload Document', form=form, cell_line=cell_line)

# Route for uploaded files is defined above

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
    species_options = sorted(list(set([cl.species for cl in all_cell_lines])))
    cell_type_options = sorted(list(set([cl.cell_type for cl in all_cell_lines])))
    contamination_options = ['not_tested', 'negative', 'positive']
    
    # Get storage location filter options
    room_options = sorted(list(set([loc.room_number for loc in storage_locations if loc.room_number])))
    freezer_options = sorted(list(set([loc.freezer_name for loc in storage_locations if loc.freezer_name])))
    
    # Extract rack and box options from rack_shelf_box field
    rack_options = []
    box_options = []
    for location in storage_locations:
        if location.rack_shelf_box:
            parts = location.rack_shelf_box.split(',')
            if len(parts) >= 1 and 'Rack' in parts[0]:
                rack = parts[0].strip().replace('Rack ', '')
                if rack not in rack_options:
                    rack_options.append(rack)
            if len(parts) >= 2 and 'Box' in parts[1]:
                box = parts[1].strip().replace('Box ', '')
                if box not in box_options:
                    box_options.append(box)
    rack_options.sort()
    box_options.sort()
    
    # Organize by room and freezer
    freezers = {}
    for location in storage_locations:
        cell_line = CellLine.query.get(location.cell_line_id)
        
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
        if rack_filter or box_filter:
            parts = location.rack_shelf_box.split(',') if location.rack_shelf_box else []
            rack_match = True
            box_match = True
            
            if rack_filter and (len(parts) < 1 or 'Rack' not in parts[0] or rack_filter != parts[0].strip().replace('Rack ', '')):
                rack_match = False
            
            if box_filter and (len(parts) < 2 or 'Box' not in parts[1] or box_filter != parts[1].strip().replace('Box ', '')):
                box_match = False
                
            if not (rack_match and box_match):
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
    
    return render_template('freezer_map.html', 
                           title='Freezer Map', 
                           freezers=freezers,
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
def analytics():
    # Get analytics data for the current user
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    
    # Prepare usage data
    usage_data = []
    for cell_line in cell_lines:
        usage_logs = UsageLog.query.filter_by(cell_line_id=cell_line.id).all()
        total_usage = sum([log.vials_used for log in usage_logs])
        usage_data.append({
            'name': cell_line.name,
            'usage': total_usage,
            'age': (datetime.now() - cell_line.date_created).days
        })
    
    # Prepare stock data
    stock_data = []
    for cell_line in cell_lines:
        batches = Batch.query.filter_by(cell_line_id=cell_line.id).all()
        total_stock = sum([batch.vial_count for batch in batches])
        stock_data.append({
            'name': cell_line.name,
            'stock': total_stock
        })
    
    # Prepare contamination data
    contamination_counts = {
        'positive': CellLine.query.filter_by(user_id=current_user.id, contamination_status='positive').count(),
        'negative': CellLine.query.filter_by(user_id=current_user.id, contamination_status='negative').count(),
        'not_tested': CellLine.query.filter_by(user_id=current_user.id, contamination_status='not_tested').count()
    }
    
    return render_template('analytics.html', 
                          usage_data=json.dumps(usage_data),
                          stock_data=json.dumps(stock_data),
                          contamination_data=json.dumps(contamination_counts))

@app.route('/export/analytics/csv')
@login_required
def export_analytics_csv():
    # Get analytics data for the current user
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    
    # Prepare CSV data
    csv_data = []
    csv_data.append(['Cell Line', 'Vials Used', 'Current Stock', 'Contamination Status'])
    
    for cell_line in cell_lines:
        # Get usage data
        usage_logs = UsageLog.query.filter_by(cell_line_id=cell_line.id).all()
        total_usage = sum([log.vials_used for log in usage_logs])
        
        # Get stock data
        batches = Batch.query.filter_by(cell_line_id=cell_line.id).all()
        total_stock = sum([batch.vial_count for batch in batches])
        
        csv_data.append([
            cell_line.name,
            total_usage,
            total_stock,
            cell_line.contamination_status
        ])
    
    # Convert to CSV string
    csv_string = '\n'.join([','.join(map(str, row)) for row in csv_data])
    
    # Create response
    response = make_response(csv_string)
    response.headers['Content-Disposition'] = f'attachment; filename=cell_vault_analytics_{datetime.now().strftime("%Y%m%d")}.csv'
    response.headers['Content-type'] = 'text/csv'
    return response

@app.route('/export/analytics/pdf')
@login_required
def export_analytics_pdf():
    # Get analytics data for the current user
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    
    # Prepare data for PDF
    data = {
        'title': 'Cell Vault Analytics Report',
        'date': datetime.now().strftime('%Y-%m-%d'),
        'total_cell_lines': len(cell_lines),
        'total_vials': sum([sum([batch.vial_count for batch in Batch.query.filter_by(cell_line_id=cell_line.id).all()]) for cell_line in cell_lines]),
        'cell_lines': [
            {
                'name': cell_line.name,
                'usage': sum([log.vials_used for log in UsageLog.query.filter_by(cell_line_id=cell_line.id).all()]),
                'stock': sum([batch.vial_count for batch in Batch.query.filter_by(cell_line_id=cell_line.id).all()]),
                'contamination_status': cell_line.contamination_status
            } for cell_line in cell_lines
        ]
    }
    
    # Render PDF template
    pdf = render_template('analytics_pdf.html', data=data)
    
    # Create response (using pdfkit or similar would be better for production)
    response = make_response(pdf)
    response.headers['Content-Disposition'] = f'attachment; filename=cell_vault_analytics_{datetime.now().strftime("%Y%m%d")}.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response
    contamination_data=json.dumps(contamination_counts)

@app.route('/export/csv')
@login_required
def export_csv():
    # Get analytics data
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    
    # Prepare CSV data
    csv_data = "Name,Species,Cell Type,Passage,Vials Used,Total Stock,Contamination Status\n"
    for cell_line in cell_lines:
        usage_logs = UsageLog.query.filter_by(cell_line_id=cell_line.id).all()
        batches = Batch.query.filter_by(cell_line_id=cell_line.id).all()
        total_usage = sum([log.vials_used for log in usage_logs])
        total_stock = sum([batch.vial_count for batch in batches])
        
        csv_data += f"{cell_line.name},{cell_line.species},{cell_line.cell_type},{cell_line.passage_number},"
        csv_data += f"{total_usage},{total_stock},{cell_line.contamination_status}\n"
    
    # Create response with CSV data
    response = make_response(csv_data)
    response.headers['Content-Disposition'] = 'attachment; filename=cell_vault_export.csv'
    response.headers['Content-type'] = 'text/csv'
    return response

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
    query = request.args.get('query', '')
    if not query:
        return render_template('search_results.html', title='Search Results', results=[])
    
    # Search in cell lines
    cell_lines = CellLine.query.filter(
        CellLine.user_id == current_user.id,
        (CellLine.name.contains(query) |
         CellLine.source.contains(query) |
         CellLine.species.contains(query) |
         CellLine.cell_type.contains(query) |
         CellLine.genetic_modification.contains(query))
    ).all()
    
    # Search in storage locations
    storage_locations = StorageLocation.query.filter(
        StorageLocation.user_id == current_user.id,
        (StorageLocation.room_number.contains(query) |
         StorageLocation.freezer_name.contains(query) |
         StorageLocation.rack_shelf_box.contains(query) |
         StorageLocation.vial_position.contains(query))
    ).all()
    
    # Combine results
    results = {
        'cell_lines': cell_lines,
        'storage_locations': storage_locations
    }
    
    return render_template('search_results.html', title='Search Results', results=results, query=query)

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
            'error': str(e),
            'timestamp': datetime.utcnow().isoformat()
        }), 500

# API endpoints for AJAX requests
@app.route('/api/cell_lines')
@login_required
def api_cell_lines():
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    return jsonify([{
        'id': cell_line.id,
        'name': cell_line.name,
        'species': cell_line.species,
        'cell_type': cell_line.cell_type
    } for cell_line in cell_lines])

@app.route('/api/storage_locations')
@login_required
def api_storage_locations():
    storage_locations = StorageLocation.query.filter_by(user_id=current_user.id).all()
    return jsonify([{
        'id': location.id,
        'room_number': location.room_number,
        'freezer_name': location.freezer_name,
        'rack_shelf_box': location.rack_shelf_box,
        'vial_position': location.vial_position,
        'cell_line_id': location.cell_line_id
    } for location in storage_locations])

# Initialize database
with app.app_context():
    db.create_all()
def create_tables():
    db.create_all()

# Direct routes for pricing and subscription
@app.route('/pricing')
def pricing():
    return redirect(url_for('subscription.pricing'))

@app.route('/subscribe/<plan>')
@login_required
def subscribe(plan):
    return redirect(url_for('subscription.subscribe', plan=plan))

@app.route('/subscription')
@login_required
def subscription():
    return redirect(url_for('subscription.subscription'))

# Initialize subscription plans when the app starts
@app.before_request
def setup_subscription_plans():
    init_subscription_plans()

if __name__ == '__main__':
    with app.app_context():
        db.create_all()  # This will create tables for all models including subscription models
        init_subscription_plans()  # Initialize subscription plans
    port = int(os.environ.get('PORT', 5000))
    debug_mode = os.environ.get('FLASK_ENV') == 'development'
    app.run(host='0.0.0.0', port=port, debug=debug_mode)


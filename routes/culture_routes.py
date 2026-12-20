from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, abort
from flask_login import login_required, current_user
from models import CellLine
from models import Culture, CultureObservation, PassagingLog, CryoThawLog
from core.db import db
from datetime import datetime, timedelta
from flask_wtf import FlaskForm
from wtforms import StringField, TextAreaField, SelectField, DateTimeField, DateTimeLocalField, FloatField, IntegerField, BooleanField, DateField, SubmitField
from wtforms.validators import DataRequired, Length, Optional
from functools import wraps
from core.growth import culture_forecast, forecast_chart, suggest_next_observation
from core.reminders import schedule, fallback_doubling

DT_FORMATS = ['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M']   # the browser's date-time picker, or typed by hand

# Initialize blueprint
culture_bp = Blueprint('culture', __name__, url_prefix='/culture')


@culture_bp.before_request
def _culture_plan_check():
    from core.plans import has_feature, redirect_to_upgrade
    if current_user.is_authenticated and not has_feature(current_user, 'cultures'):
        return redirect_to_upgrade('cultures')

# Forms
class CultureForm(FlaskForm):
    cell_line_id = SelectField('Cell Line', coerce=int, validators=[DataRequired()])
    start_date = DateTimeLocalField('Culture Start Date', format=DT_FORMATS, validators=[DataRequired()])
    seeding_density = StringField('Seeding Density / Number of Cells', validators=[DataRequired(), Length(max=100)])
    flask_type = StringField('Flask Type', validators=[DataRequired(), Length(max=100)])
    flask_size = StringField('Flask Size', validators=[DataRequired(), Length(max=50)])
    media_composition = TextAreaField('Media Composition (base media, serum, supplements)', validators=[DataRequired()])
    initial_confluency = StringField('Initial Confluency or Cell Number', validators=[Optional(), Length(max=50)])
    co2_conditions = StringField('CO₂ Conditions', validators=[DataRequired(), Length(max=50)])
    temperature = StringField('Temperature Conditions', validators=[DataRequired(), Length(max=50)])
    notes = TextAreaField('Notes', validators=[Optional()])
    next_observation = DateTimeLocalField('First Observation', format=DT_FORMATS, validators=[Optional()])
    reminder_email = BooleanField('Remind me on the observation date (email, and phone if notifications are on)', default=True)
    submit = SubmitField('Start Culture')

class ObservationForm(FlaskForm):
    observation_date = DateTimeLocalField('Date/Time', format=DT_FORMATS, validators=[DataRequired()])
    morphology = TextAreaField('Morphology Observations', validators=[Optional()])
    cell_count = StringField('Cell Count', validators=[Optional(), Length(max=100)])
    viability = StringField('Viability %', validators=[Optional(), Length(max=50)])
    confluency = StringField('Confluency %', validators=[Optional(), Length(max=50)])
    media_change = BooleanField('Media Changed?')
    media_composition = TextAreaField('Media Composition (if changed)', validators=[Optional()])
    next_observation = DateTimeLocalField('Next Planned Observation', format=DT_FORMATS, validators=[Optional()])
    reminder_email = BooleanField('Send a reminder on that date (email and phone)', default=True)
    notes = TextAreaField('Notes', validators=[Optional()])
    submit = SubmitField('Save Observation')

class PassagingForm(FlaskForm):
    passage_date = DateTimeLocalField('Date/Time', format=DT_FORMATS, validators=[DataRequired()])
    trypsinization_volume = StringField('Trypsinization Volume', validators=[Optional(), Length(max=50)])
    split_ratio = StringField('Split Ratio', validators=[DataRequired(), Length(max=50)])
    new_passage_number = IntegerField('New Passage Number', validators=[DataRequired()])
    notes = TextAreaField('Notes', validators=[Optional()])
    submit = SubmitField('Save Passaging Log')

class CryoThawForm(FlaskForm):
    log_date = DateTimeLocalField('Date/Time', format=DT_FORMATS, validators=[DataRequired()])
    log_type = SelectField('Type', choices=[('freezing', 'Freezing'), ('thawing', 'Thawing')], validators=[DataRequired()])
    vial_id = StringField('Vial ID', validators=[DataRequired(), Length(max=100)])
    cell_density = StringField('Cell Density', validators=[Optional(), Length(max=100)])
    freezing_media = TextAreaField('Freezing Media Used', validators=[Optional()])
    storage_location = StringField('Storage Location', validators=[Optional(), Length(max=255)])
    notes = TextAreaField('Notes', validators=[Optional()])
    submit = SubmitField('Save Log')

# Helper function to check if user has access to a culture
def has_culture_access(culture):
    """Check if current user has access to view a culture"""
    # If user is the owner, they have access
    if culture.user_id == current_user.id:
        return True
        
    # Member of a workspace owned by the culture's owner
    from models import WorkspaceMember, Workspace
    return db.session.query(WorkspaceMember.id).join(Workspace, Workspace.id == WorkspaceMember.workspace_id) \
        .filter(WorkspaceMember.user_id == current_user.id, Workspace.owner_id == culture.user_id).first() is not None

def can_work_on_culture(culture, *permissions):
    """Writing to a culture: its owner, or a workspace member granted one of these permissions on its cell line.
    Seeing a culture (has_culture_access) is not enough: viewers must not change records."""
    if culture.user_id == current_user.id:
        return True
    from core.helpers import has_workspace_permission_on
    cell_line = culture.cell_line
    return cell_line is not None and any(has_workspace_permission_on(cell_line, p) for p in permissions)


def _next_after(field, after):
    """The next planned observation has to come after the given time."""
    if field.data and after and field.data <= after:
        field.errors.append('Plan the next observation for after this one.')
        return False
    return True


def _dates_ok(form):
    """A start date not in the future, and a first observation after it."""
    ok = True
    if form.start_date.data and form.start_date.data > datetime.utcnow() + timedelta(days=1):
        form.start_date.errors.append('The start date cannot be in the future.')
        ok = False
    return _next_after(form.next_observation, form.start_date.data) and ok


# Routes
@culture_bp.route('/')
@login_required
def cultures():
    # Get user's own cultures
    own_cultures = Culture.query.filter_by(user_id=current_user.id).all()
    
    # Cultures owned by the owners of workspaces the user belongs to
    from models import WorkspaceMember, Workspace
    owner_ids = db.session.query(Workspace.owner_id).join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id) \
        .filter(WorkspaceMember.user_id == current_user.id, Workspace.owner_id != current_user.id).distinct()
    shared_cultures = Culture.query.filter(Culture.user_id.in_(owner_ids)).all()

    return render_template('culture/index.html', cultures=own_cultures, shared_cultures=shared_cultures, now=datetime.utcnow())

@culture_bp.route('/new', methods=['GET', 'POST'])
@login_required
def new_culture():
    form = CultureForm()
    
    # Get cell lines for the dropdown
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    form.cell_line_id.choices = [(cl.id, cl.name) for cl in cell_lines]
    if not cell_lines:
        flash('Register a cell line before starting a culture.', 'info')
        return redirect(url_for('new_cell_line'))
    if request.method == 'GET':
        preselect = request.args.get('cell_line_id', type=int)
        if preselect in {cl.id for cl in cell_lines}:
            form.cell_line_id.data = preselect
        form.start_date.data = datetime.utcnow().replace(second=0, microsecond=0)

    if form.validate_on_submit() and _dates_ok(form):
        culture = Culture(
            cell_line_id=form.cell_line_id.data,
            start_date=form.start_date.data,
            seeding_density=form.seeding_density.data,
            flask_type=form.flask_type.data,
            flask_size=form.flask_size.data,
            media_composition=form.media_composition.data,
            initial_confluency=form.initial_confluency.data,
            co2_conditions=form.co2_conditions.data,
            temperature=form.temperature.data,
            notes=form.notes.data,
            user_id=current_user.id
        )
        schedule(culture, form.next_observation.data, form.reminder_email.data)
        db.session.add(culture)
        db.session.commit()
        flash('New culture started successfully!', 'success')
        return redirect(url_for('culture.culture_detail', culture_id=culture.id))
    
    return render_template('culture/new.html', form=form, title='Start New Culture')

@culture_bp.route('/<int:culture_id>')
@login_required
def culture_detail(culture_id):
    culture = Culture.query.get_or_404(culture_id)
    
    # Check if user has access
    if not has_culture_access(culture):
        flash('You do not have permission to view this culture.', 'danger')
        return redirect(url_for('culture.cultures'))
    
    # Get observations, passaging logs, and cryo/thaw logs
    observations = CultureObservation.query.filter_by(culture_id=culture_id).order_by(CultureObservation.observation_date.desc()).all()
    passaging_logs = PassagingLog.query.filter_by(culture_id=culture_id).order_by(PassagingLog.passage_date.desc()).all()
    cryo_thaw_logs = CryoThawLog.query.filter_by(culture_id=culture_id).order_by(CryoThawLog.log_date.desc()).all()

    from core.plans import has_feature
    forecast = culture_forecast(culture, fallback_doubling(culture)) if has_feature(current_user, 'growth') else None

    return render_template('culture/detail.html', 
                           forecast=forecast,
                           forecast_chart=forecast_chart(forecast) if forecast else None,
                           suggested_next=suggest_next_observation(culture, forecast),
                           culture=culture, 
                           observations=observations, 
                           passaging_logs=passaging_logs, 
                           cryo_thaw_logs=cryo_thaw_logs,
                           can_log=can_work_on_culture(culture, 'create_usage_log', 'edit_cell_line'),
                           can_passage=can_work_on_culture(culture, 'edit_cell_line'),
                           now=datetime.utcnow(), timedelta=timedelta)

@culture_bp.route('/<int:culture_id>/observation/new', methods=['GET', 'POST'])
@login_required
def new_observation(culture_id):
    culture = Culture.query.get_or_404(culture_id)
    
    # Check if user has access
    if not can_work_on_culture(culture, 'create_usage_log', 'edit_cell_line'):
        flash('You do not have permission to add observations to this culture.', 'danger')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id) if has_culture_access(culture) else url_for('culture.cultures'))
    
    form = ObservationForm()
    if request.method == 'GET':
        form.observation_date.data = datetime.utcnow().replace(second=0, microsecond=0)
        form.reminder_email.data = culture.reminder_email is not False

    if form.validate_on_submit() and _next_after(form.next_observation, form.observation_date.data):
        observation = CultureObservation(
            culture_id=culture_id,
            observation_date=form.observation_date.data,
            morphology=form.morphology.data,
            cell_count=form.cell_count.data,
            viability=form.viability.data,
            confluency=form.confluency.data,
            media_change=form.media_change.data,
            media_composition=form.media_composition.data if form.media_change.data else None,
            media_change_date=form.observation_date.data if form.media_change.data else None,
            next_observation=form.next_observation.data,
            notes=form.notes.data,
            user_id=current_user.id
        )
        db.session.add(observation)
        # This look is done: the culture's schedule becomes whatever was planned next (or nothing)
        schedule(culture, form.next_observation.data, form.reminder_email.data)
        db.session.commit()
        flash('Observation added successfully!' + (f" Next one planned for {form.next_observation.data:%d %b, %H:%M}."
              if form.next_observation.data else ''), 'success')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id))
    
    forecast = None
    from core.plans import has_feature
    if has_feature(current_user, 'growth'):
        forecast = culture_forecast(culture, fallback_doubling(culture))
    return render_template('culture/forms.html', form=form, culture=culture, title='Add Observation',
                           suggested_next=suggest_next_observation(culture, forecast))

@culture_bp.route('/<int:culture_id>/passaging/new', methods=['GET', 'POST'])
@login_required
def new_passaging(culture_id):
    culture = Culture.query.get_or_404(culture_id)
    
    # Check if user has access
    # Passaging also changes the cell line's passage number, so it needs the right to edit the line
    if not can_work_on_culture(culture, 'edit_cell_line'):
        flash('You do not have permission to add passaging logs to this culture.', 'danger')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id) if has_culture_access(culture) else url_for('culture.cultures'))
    
    form = PassagingForm()
    cell_line = culture.cell_line
    if request.method == 'GET':
        form.passage_date.data = datetime.utcnow().replace(second=0, microsecond=0)
        form.new_passage_number.data = cell_line.passage_number + 1 if cell_line else None
    
    if form.validate_on_submit():
        passaging = PassagingLog(
            culture_id=culture_id,
            passage_date=form.passage_date.data,
            trypsinization_volume=form.trypsinization_volume.data,
            split_ratio=form.split_ratio.data,
            new_passage_number=form.new_passage_number.data,
            notes=form.notes.data,
            user_id=current_user.id
        )
        db.session.add(passaging)
        
        # Update the cell line's passage number
        if cell_line:
            cell_line.passage_number = form.new_passage_number.data
        
        db.session.commit()
        flash('Passaging log added successfully!', 'success')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id))
    
    return render_template('culture/forms.html', form=form, culture=culture, title='Add Passaging Log')

@culture_bp.route('/<int:culture_id>/cryothaw/new', methods=['GET', 'POST'])
@login_required
def new_cryothaw(culture_id):
    culture = Culture.query.get_or_404(culture_id)
    
    # Check if user has access
    if not can_work_on_culture(culture, 'create_usage_log', 'edit_cell_line'):
        flash('You do not have permission to add cryo/thaw logs to this culture.', 'danger')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id) if has_culture_access(culture) else url_for('culture.cultures'))
    
    form = CryoThawForm()
    if request.method == 'GET':
        form.log_date.data = datetime.utcnow().replace(second=0, microsecond=0)
    
    if form.validate_on_submit():
        cryothaw = CryoThawLog(
            culture_id=culture_id,
            log_date=form.log_date.data,
            log_type=form.log_type.data,
            vial_id=form.vial_id.data,
            cell_density=form.cell_density.data,
            freezing_media=form.freezing_media.data,
            storage_location=form.storage_location.data,
            notes=form.notes.data,
            user_id=current_user.id
        )
        db.session.add(cryothaw)
        
        # If freezing, mark culture as inactive
        if form.log_type.data == 'freezing':
            culture.is_active = False
        
        db.session.commit()
        flash('Cryo/Thaw log added successfully!', 'success')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id))
    
    return render_template('culture/forms.html', form=form, culture=culture, title='Add Cryo/Thaw Log')

@culture_bp.route('/<int:culture_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_culture(culture_id):
    culture = Culture.query.get_or_404(culture_id)
    
    # Check if user has access
    if culture.user_id != current_user.id:
        flash('You do not have permission to edit this culture.', 'danger')
        return redirect(url_for('culture.cultures'))
    
    form = CultureForm(obj=culture) if request.method == 'GET' else CultureForm()
    form.submit.label.text = 'Save Changes'
    form.next_observation.label.text = 'Next Planned Observation'
    
    # Get cell lines for the dropdown
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    form.cell_line_id.choices = [(cl.id, cl.name) for cl in cell_lines]
    
    if form.validate_on_submit() and _dates_ok(form):
        culture.cell_line_id = form.cell_line_id.data
        culture.start_date = form.start_date.data
        schedule(culture, form.next_observation.data, form.reminder_email.data)
        culture.seeding_density = form.seeding_density.data
        culture.flask_type = form.flask_type.data
        culture.flask_size = form.flask_size.data
        culture.media_composition = form.media_composition.data
        culture.initial_confluency = form.initial_confluency.data
        culture.co2_conditions = form.co2_conditions.data
        culture.temperature = form.temperature.data
        culture.notes = form.notes.data
        
        db.session.commit()
        flash('Culture updated successfully!', 'success')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id))
    
    return render_template('culture/edit.html', form=form, culture=culture, title='Edit Culture')

@culture_bp.route('/<int:culture_id>/toggle', methods=['POST'])
@login_required
def toggle_culture(culture_id):
    """End an active culture (discarded / harvested) or resume one that was ended by mistake."""
    culture = Culture.query.get_or_404(culture_id)
    if culture.user_id != current_user.id:
        flash('Only the person who started this culture can end or resume it.', 'danger')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id))
    culture.is_active = not culture.is_active
    db.session.commit()
    flash('Culture resumed.' if culture.is_active else 'Culture ended. Its records are kept.', 'success')
    return redirect(url_for('culture.culture_detail', culture_id=culture_id))

@culture_bp.route('/<int:culture_id>/schedule', methods=['POST'])
@login_required
def schedule_observation(culture_id):
    """Plan, move or clear the next observation from the culture page, and switch its email reminder."""
    culture = Culture.query.get_or_404(culture_id)
    if not can_work_on_culture(culture, 'create_usage_log', 'edit_cell_line'):
        flash('You do not have permission to plan observations on this culture.', 'danger')
        return redirect(url_for('culture.culture_detail', culture_id=culture_id) if has_culture_access(culture) else url_for('culture.cultures'))
    when = None
    if request.form.get('action') != 'clear':
        raw = (request.form.get('next_observation') or '').strip()
        for fmt in DT_FORMATS:
            try:
                when = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
        if raw and when is None:
            flash('Could not read that date and time.', 'danger')
            return redirect(url_for('culture.culture_detail', culture_id=culture_id))
        if when is None:
            when = culture.next_observation          # only the reminder switch changed
    schedule(culture, when, request.form.get('reminder_email') == 'on')
    db.session.commit()
    if when:
        flash(f"Next observation planned for {when:%d %b %Y, %H:%M}."
              + (' You will get an email reminder.' if culture.reminder_email else ' No email reminder.'), 'success')
    else:
        flash('Next observation cleared.', 'success')
    return redirect(url_for('culture.culture_detail', culture_id=culture_id))

@culture_bp.route('/<int:culture_id>/delete', methods=['POST'])
@login_required
def delete_culture(culture_id):
    culture = Culture.query.get_or_404(culture_id)
    
    # Check if user has access
    if culture.user_id != current_user.id:
        flash('You do not have permission to delete this culture.', 'danger')
        return redirect(url_for('culture.cultures'))
    
    db.session.delete(culture)
    db.session.commit()
    flash('Culture deleted successfully!', 'success')
    return redirect(url_for('culture.cultures'))
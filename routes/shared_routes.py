from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, abort
from flask_login import login_required, current_user
from models import User, CellLine, Batch, StorageLocation, UsageLog, db
from models.models_team import WorkspaceMember, Workspace, TeamNotification
from models.models_shared import SharedCellLineData
from datetime import datetime
from flask_wtf import FlaskForm
from wtforms import SelectField, TextAreaField, SelectMultipleField, SubmitField, widgets
from wtforms.validators import DataRequired, Optional
from functools import wraps

# Initialize blueprint
shared_bp = Blueprint('shared', __name__, url_prefix='/shared')

# Custom widget for multiple select checkboxes
class MultiCheckboxField(SelectMultipleField):
    widget = widgets.ListWidget(prefix_label=False)
    option_widget = widgets.CheckboxInput()

# Forms
class ShareCellLineForm(FlaskForm):
    cell_lines = MultiCheckboxField('Cell Lines to Share', coerce=int, validators=[DataRequired()])
    members = MultiCheckboxField('Team Members', coerce=int, validators=[DataRequired()])
    notes = TextAreaField('Notes for Team Members', validators=[Optional()])
    submit = SubmitField('Share Cell Lines')

# Helper function to check if user is an admin
def require_admin(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Check if user is an admin
        workspace_id = kwargs.get('workspace_id')
        if not workspace_id:
            abort(404)
            
        workspace = Workspace.query.get_or_404(workspace_id)
        
        # Check if user is the workspace owner/admin
        if workspace.owner_id != current_user.id:
            flash('You do not have permission to access this page.', 'danger')
            return redirect(url_for('team.workspaces'))
            
        return f(*args, **kwargs)
    return decorated_function

# Helper function to check if user is a member
def require_member(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Get all workspaces where user is a member
        memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
        
        if not memberships:
            flash('You are not a member of any workspace.', 'warning')
            return redirect(url_for('dashboard'))
            
        return f(*args, **kwargs)
    return decorated_function

# Admin routes for sharing cell lines
@shared_bp.route('/admin/share/<int:workspace_id>', methods=['GET', 'POST'])
@login_required
@require_admin
def admin_share(workspace_id):
    workspace = Workspace.query.get_or_404(workspace_id)
    
    # Get all cell lines owned by the admin
    cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    
    # Get all members of the workspace
    members = WorkspaceMember.query.filter_by(workspace_id=workspace_id).all()
    members = [m for m in members if m.user_id != current_user.id]  # Exclude admin
    
    form = ShareCellLineForm()
    form.cell_lines.choices = [(c.id, c.name) for c in cell_lines]
    form.members.choices = [(m.user_id, User.query.get(m.user_id).username) for m in members]
    
    if form.validate_on_submit():
        cell_line_ids = form.cell_lines.data
        member_ids = form.members.data
        notes = form.notes.data
        
        # Create shared data entries
        for cell_line_id in cell_line_ids:
            for member_id in member_ids:
                # Check if already shared
                existing = SharedCellLineData.query.filter_by(
                    admin_id=current_user.id,
                    member_id=member_id,
                    cell_line_id=cell_line_id
                ).first()
                
                if not existing:
                    shared_data = SharedCellLineData(
                        admin_id=current_user.id,
                        member_id=member_id,
                        cell_line_id=cell_line_id,
                        notes=notes
                    )
                    db.session.add(shared_data)
                    
                    # Create notification for member
                    cell_line = CellLine.query.get(cell_line_id)
                    notification = TeamNotification(
                        user_id=member_id,
                        message=f"{current_user.username} has shared cell line '{cell_line.name}' with you.",
                        is_read=False
                    )
                    db.session.add(notification)
        
        db.session.commit()
        flash('Cell lines shared successfully!', 'success')
        return redirect(url_for('shared.admin_shared_data', workspace_id=workspace_id))
    
    return render_template('shared/admin_share.html', form=form, workspace=workspace)

@shared_bp.route('/admin/manage/<int:workspace_id>')
@login_required
@require_admin
def admin_shared_data(workspace_id):
    workspace = Workspace.query.get_or_404(workspace_id)
    
    # Get all members of the workspace
    members = WorkspaceMember.query.filter_by(workspace_id=workspace_id).all()
    members = [m for m in members if m.user_id != current_user.id]  # Exclude admin
    
    # Get shared data for each member
    member_data = []
    for member in members:
        user = User.query.get(member.user_id)
        shared_data = SharedCellLineData.query.filter_by(
            admin_id=current_user.id,
            member_id=user.id
        ).all()
        
        member_data.append({
            'user': user,
            'shared_data': shared_data
        })
    
    return render_template('shared/admin_manage.html', 
                           workspace=workspace, 
                           member_data=member_data)

@shared_bp.route('/admin/remove/<int:shared_id>', methods=['POST'])
@login_required
def admin_remove_shared(shared_id):
    shared_data = SharedCellLineData.query.get_or_404(shared_id)
    
    # Verify that current user is the admin who shared this data
    if shared_data.admin_id != current_user.id:
        flash('You do not have permission to remove this shared data.', 'danger')
        return redirect(url_for('team.workspaces'))
    
    workspace_id = None
    # Find the workspace this member belongs to
    memberships = WorkspaceMember.query.filter_by(user_id=shared_data.member_id).all()
    for membership in memberships:
        workspace = Workspace.query.get(membership.workspace_id)
        if workspace and workspace.owner_id == current_user.id:
            workspace_id = workspace.id
            break
    
    db.session.delete(shared_data)
    db.session.commit()
    
    flash('Shared cell line data removed successfully.', 'success')
    if workspace_id:
        return redirect(url_for('shared.admin_shared_data', workspace_id=workspace_id))
    return redirect(url_for('team.workspaces'))

# Member routes for viewing shared cell lines
@shared_bp.route('/member/data')
@login_required
@require_member
def member_shared_data():
    # Get all shared cell line data for this member
    shared_data = SharedCellLineData.query.filter_by(member_id=current_user.id).all()
    
    # Group by admin
    admin_data = {}
    for data in shared_data:
        admin = User.query.get(data.admin_id)
        if admin.id not in admin_data:
            admin_data[admin.id] = {
                'admin': admin,
                'shared_data': []
            }
        admin_data[admin.id]['shared_data'].append(data)
    
    return render_template('shared/member_data.html', admin_data=admin_data)

@shared_bp.route('/member/view/<int:shared_id>')
@login_required
def member_view_shared(shared_id):
    shared_data = SharedCellLineData.query.get_or_404(shared_id)
    
    # Verify that current user is the member who received this data
    if shared_data.member_id != current_user.id:
        flash('You do not have permission to view this shared data.', 'danger')
        return redirect(url_for('dashboard'))
    
    # Update view count and last viewed timestamp
    shared_data.view_count += 1
    shared_data.last_viewed_at = datetime.utcnow()
    db.session.commit()
    
    # Get cell line details
    cell_line = shared_data.cell_line
    
    # Get related data
    batches = Batch.query.filter_by(cell_line_id=cell_line.id).all()
    storage_locations = StorageLocation.query.filter_by(cell_line_id=cell_line.id).all()
    usage_logs = UsageLog.query.filter_by(cell_line_id=cell_line.id).all()
    
    return render_template('shared/member_view.html', 
                           shared_data=shared_data,
                           cell_line=cell_line,
                           batches=batches,
                           storage_locations=storage_locations,
                           usage_logs=usage_logs)
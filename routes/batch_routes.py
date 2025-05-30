from flask import Blueprint, render_template, redirect, url_for, flash, request, abort
from flask_login import login_required, current_user
from models import Batch, CellLine, db, User
from models_team import WorkspaceMember, Workspace
from functools import wraps

# Initialize blueprint
batch_bp = Blueprint('batch', __name__)

# Helper function to check if user has access to a batch
def has_batch_access(batch):
    """Check if current user has access to view a batch"""
    # If user is the owner, they have access
    if batch.cell_line.user_id == current_user.id:
        return True
        
    # Check if user is a member of the workspace that contains this batch's cell line
    workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
    
    for membership in workspace_memberships:
        workspace = Workspace.query.get(membership.workspace_id)
        if workspace and workspace.owner_id == batch.cell_line.user_id:
            # User is a member of a workspace owned by the cell line owner
            return True
    
    return False

# Permission decorator for batch operations
def require_batch_permission(permission_name):
    def decorator(f):
        @wraps(f)
        def decorated_function(batch_id, *args, **kwargs):
            batch = Batch.query.get_or_404(batch_id)
            
            # If user owns the batch, they have all permissions
            if batch.cell_line.user_id == current_user.id:
                return f(batch_id, *args, **kwargs)
            
            # For view permission, check workspace membership
            if permission_name == 'view_batch' and has_batch_access(batch):
                return f(batch_id, *args, **kwargs)
            
            # For other permissions, check if user has the specific permission in the workspace
            workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
            
            for membership in workspace_memberships:
                workspace = Workspace.query.get(membership.workspace_id)
                if workspace and workspace.owner_id == batch.cell_line.user_id:
                    if current_user.has_permission(permission_name, workspace.id):
                        return f(batch_id, *args, **kwargs)
            
            flash('You do not have permission to perform this action.', 'danger')
            return redirect(url_for('batch.batches'))
            
        return decorated_function
    return decorator

@batch_bp.route('/')
@login_required
def batches():
    # Get user's own batches
    own_batches = Batch.query.join(CellLine).filter(CellLine.user_id == current_user.id).all()
    
    # Get batches shared through workspaces
    shared_batches = []
    
    # Get workspaces where user is a member
    workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
    
    for membership in workspace_memberships:
        workspace = Workspace.query.get(membership.workspace_id)
        if workspace:
            # Get batches owned by the workspace owner
            owner_batches = Batch.query.join(CellLine).filter(CellLine.user_id == workspace.owner_id).all()
            shared_batches.extend(owner_batches)
    
    # Remove duplicates
    shared_batches = list({b.id: b for b in shared_batches}.values())
    
    # Filter out batches that are already in own_batches
    shared_batches = [b for b in shared_batches if b.id not in [ob.id for ob in own_batches]]
    
    return render_template('batches/index.html', batches=own_batches, shared_batches=shared_batches)

@batch_bp.route('/<int:batch_id>')
@login_required
@require_batch_permission('view_batch')
def batch_detail(batch_id):
    batch = Batch.query.get_or_404(batch_id)
    
    # Check if this is a shared batch
    is_shared = batch.cell_line.user_id != current_user.id
    
    # Get owner information if shared
    owner = None
    if is_shared:
        owner = User.query.get(batch.cell_line.user_id)
    
    return render_template('batches/detail.html', batch=batch, is_shared=is_shared, owner=owner)

@batch_bp.route('/create', methods=['GET', 'POST'])
@login_required
def create_batch():
    form = BatchForm()
    form.cell_line_id.choices = [(c.id, c.name) for c in CellLine.query.filter_by(user_id=current_user.id).all()]
    
    if form.validate_on_submit():
        batch = Batch(
            batch_number=form.batch_number.data,
            thawing_date=form.thawing_date.data,
            expansion_details=form.expansion_details.data,
            cryopreservation_date=form.cryopreservation_date.data,
            vial_count=form.vial_count.data,
            cell_line_id=form.cell_line_id.data,
            user_id=current_user.id
        )
        db.session.add(batch)
        db.session.commit()
        flash('Batch created successfully!', 'success')
        return redirect(url_for('batch.batches'))
    
    return render_template('batches/create.html', form=form)

@batch_bp.route('/<int:batch_id>/edit', methods=['GET', 'POST'])
@login_required
@require_batch_permission('edit_batch')
def edit_batch(batch_id):
    batch = Batch.query.get_or_404(batch_id)
    
    form = BatchForm(obj=batch)
    form.cell_line_id.choices = [(c.id, c.name) for c in CellLine.query.filter_by(user_id=current_user.id).all()]
    
    if form.validate_on_submit():
        batch.batch_number = form.batch_number.data
        batch.thawing_date = form.thawing_date.data
        batch.expansion_details = form.expansion_details.data
        batch.cryopreservation_date = form.cryopreservation_date.data
        batch.vial_count = form.vial_count.data
        batch.cell_line_id = form.cell_line_id.data
        db.session.commit()
        flash('Batch updated successfully!', 'success')
        return redirect(url_for('batch.batch_detail', batch_id=batch.id))
    
    return render_template('batches/edit.html', form=form, batch=batch)

@batch_bp.route('/<int:batch_id>/delete', methods=['POST'])
@login_required
@require_batch_permission('delete_batch')
def delete_batch(batch_id):
    batch = Batch.query.get_or_404(batch_id)
    
    db.session.delete(batch)
    db.session.commit()
    flash('Batch deleted successfully!', 'success')
    return redirect(url_for('batch.batches'))
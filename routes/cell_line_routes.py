from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, abort
from flask_login import login_required, current_user
from models import CellLine, db
from models_team import WorkspaceMember, Workspace
from datetime import datetime
from functools import wraps

# Initialize blueprint
cell_line_bp = Blueprint('cell_line', __name__)

# Helper function to check if user has access to a cell line
def has_cell_line_access(cell_line):
    """Check if current user has access to view a cell line"""
    # If user is the owner, they have access
    if cell_line.user_id == current_user.id:
        return True
        
    # Check if user is a member of the workspace that contains this cell line
    workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
    
    for membership in workspace_memberships:
        workspace = Workspace.query.get(membership.workspace_id)
        if workspace and workspace.owner_id == cell_line.user_id:
            # User is a member of a workspace owned by the cell line owner
            return True
    
    return False

# Permission decorator for cell line operations
def require_cell_line_permission(permission_name):
    def decorator(f):
        @wraps(f)
        def decorated_function(cell_line_id, *args, **kwargs):
            cell_line = CellLine.query.get_or_404(cell_line_id)
            
            # If user owns the cell line, they have all permissions
            if cell_line.user_id == current_user.id:
                return f(cell_line_id, *args, **kwargs)
            
            # For view permission, check workspace membership
            if permission_name == 'view_cell_line' and has_cell_line_access(cell_line):
                return f(cell_line_id, *args, **kwargs)
            
            # For other permissions, check if user has the specific permission in the workspace
            workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
            
            for membership in workspace_memberships:
                workspace = Workspace.query.get(membership.workspace_id)
                if workspace and workspace.owner_id == cell_line.user_id:
                    if current_user.has_permission(permission_name, workspace.id):
                        return f(cell_line_id, *args, **kwargs)
            
            flash('You do not have permission to perform this action.', 'danger')
            return redirect(url_for('cell_line.cell_lines'))
            
        return decorated_function
    return decorator

@cell_line_bp.route('/')
@login_required
def cell_lines():
    # Get user's own cell lines
    own_cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()
    
    # Get cell lines shared through workspaces
    shared_cell_lines = []
    
    # Get workspaces where user is a member
    workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
    
    for membership in workspace_memberships:
        workspace = Workspace.query.get(membership.workspace_id)
        if workspace:
            # Get cell lines owned by the workspace owner
            owner_cell_lines = CellLine.query.filter_by(user_id=workspace.owner_id).all()
            shared_cell_lines.extend(owner_cell_lines)
    
    # Remove duplicates
    shared_cell_lines = list({cl.id: cl for cl in shared_cell_lines}.values())
    
    # Filter out cell lines that are already in own_cell_lines
    shared_cell_lines = [cl for cl in shared_cell_lines if cl.id not in [ocl.id for ocl in own_cell_lines]]
    
    return render_template('cell_lines/index.html', cell_lines=own_cell_lines, shared_cell_lines=shared_cell_lines)

@cell_line_bp.route('/<int:cell_line_id>')
@login_required
@require_cell_line_permission('view_cell_line')
def cell_line_detail(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    
    # Check if this is a shared cell line
    is_shared = cell_line.user_id != current_user.id
    
    # Get owner information if shared
    owner = None
    if is_shared:
        from models import User
        owner = User.query.get(cell_line.user_id)
    
    return render_template('cell_lines/detail.html', cell_line=cell_line, is_shared=is_shared, owner=owner)

@cell_line_bp.route('/create', methods=['GET', 'POST'])
@login_required
def create_cell_line():
    form = CellLineForm()
    if form.validate_on_submit():
        cell_line = CellLine(
            name=form.name.data,
            source=form.source.data,
            species=form.species.data,
            cell_type=form.cell_type.data,
            passage_number=form.passage_number.data,
            growth_medium=form.growth_medium.data,
            culture_conditions=form.culture_conditions.data,
            doubling_time=form.doubling_time.data,
            genetic_modification=form.genetic_modification.data,
            contamination_status=form.contamination_status.data,
            # Additional Information fields
            description=form.description.data,
            special_properties=form.special_properties.data,
            applications=form.applications.data,
            user_id=current_user.id
        )
        db.session.add(cell_line)
        db.session.commit()
        flash('Cell line created successfully!', 'success')
        return redirect(url_for('cell_line.cell_lines'))
    return render_template('cell_lines/create.html', form=form)

@cell_line_bp.route('/<int:cell_line_id>/edit', methods=['GET', 'POST'])
@login_required
@require_cell_line_permission('edit_cell_line')
def edit_cell_line(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    
    form = CellLineForm(obj=cell_line)
    if form.validate_on_submit():
        cell_line.name = form.name.data
        cell_line.source = form.source.data
        cell_line.species = form.species.data
        cell_line.cell_type = form.cell_type.data
        cell_line.passage_number = form.passage_number.data
        cell_line.growth_medium = form.growth_medium.data
        cell_line.culture_conditions = form.culture_conditions.data
        cell_line.doubling_time = form.doubling_time.data
        cell_line.genetic_modification = form.genetic_modification.data
        cell_line.contamination_status = form.contamination_status.data
        # Update Additional Information fields
        cell_line.description = form.description.data
        cell_line.special_properties = form.special_properties.data
        cell_line.applications = form.applications.data
        cell_line.last_updated = datetime.utcnow()
        db.session.commit()
        flash('Cell line updated successfully!', 'success')
        return redirect(url_for('cell_line.cell_line_detail', cell_line_id=cell_line.id))
    
    return render_template('cell_lines/edit.html', form=form, cell_line=cell_line)

@cell_line_bp.route('/<int:cell_line_id>/delete', methods=['POST'])
@login_required
@require_cell_line_permission('delete_cell_line')
def delete_cell_line(cell_line_id):
    cell_line = CellLine.query.get_or_404(cell_line_id)
    
    db.session.delete(cell_line)
    db.session.commit()
    flash('Cell line deleted successfully!', 'success')
    return redirect(url_for('cell_line.cell_lines'))
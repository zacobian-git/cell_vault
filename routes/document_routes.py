from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app, abort
from flask_login import login_required, current_user
from models import Document, CellLine, db, User
from models_team import WorkspaceMember, Workspace
import os
from werkzeug.utils import secure_filename
from functools import wraps

# Initialize blueprint
document_bp = Blueprint('document', __name__)

# Helper function to check if user has access to a document
def has_document_access(document):
    """Check if current user has access to view a document"""
    # If user is the owner, they have access
    if document.cell_line.user_id == current_user.id:
        return True
        
    # Check if user is a member of the workspace that contains this document's cell line
    workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
    
    for membership in workspace_memberships:
        workspace = Workspace.query.get(membership.workspace_id)
        if workspace and workspace.owner_id == document.cell_line.user_id:
            # User is a member of a workspace owned by the cell line owner
            return True
    
    return False

# Permission decorator for document operations
def require_document_permission(permission_name):
    def decorator(f):
        @wraps(f)
        def decorated_function(document_id, *args, **kwargs):
            document = Document.query.get_or_404(document_id)
            
            # If user owns the document, they have all permissions
            if document.cell_line.user_id == current_user.id:
                return f(document_id, *args, **kwargs)
            
            # For view permission, check workspace membership
            if permission_name == 'view_document' and has_document_access(document):
                return f(document_id, *args, **kwargs)
            
            # For other permissions, check if user has the specific permission in the workspace
            workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
            
            for membership in workspace_memberships:
                workspace = Workspace.query.get(membership.workspace_id)
                if workspace and workspace.owner_id == document.cell_line.user_id:
                    if current_user.has_permission(permission_name, workspace.id):
                        return f(document_id, *args, **kwargs)
            
            flash('You do not have permission to perform this action.', 'danger')
            return redirect(url_for('document.documents'))
            
        return decorated_function
    return decorator

@document_bp.route('/')
@login_required
def documents():
    # Get user's own documents
    own_documents = Document.query.join(CellLine).filter(CellLine.user_id == current_user.id).all()
    
    # Get documents shared through workspaces
    shared_documents = []
    
    # Get workspaces where user is a member
    workspace_memberships = WorkspaceMember.query.filter_by(user_id=current_user.id).all()
    
    for membership in workspace_memberships:
        workspace = Workspace.query.get(membership.workspace_id)
        if workspace:
            # Get documents owned by the workspace owner
            owner_documents = Document.query.join(CellLine).filter(CellLine.user_id == workspace.owner_id).all()
            shared_documents.extend(owner_documents)
    
    # Remove duplicates
    shared_documents = list({d.id: d for d in shared_documents}.values())
    
    # Filter out documents that are already in own_documents
    shared_documents = [d for d in shared_documents if d.id not in [od.id for od in own_documents]]
    
    return render_template('documents/index.html', documents=own_documents, shared_documents=shared_documents)

@document_bp.route('/<int:document_id>')
@login_required
@require_document_permission('view_document')
def document_detail(document_id):
    document = Document.query.get_or_404(document_id)
    
    # Check if this is a shared document
    is_shared = document.cell_line.user_id != current_user.id
    
    # Get owner information if shared
    owner = None
    if is_shared:
        owner = User.query.get(document.cell_line.user_id)
    
    return render_template('documents/detail.html', document=document, is_shared=is_shared, owner=owner)

@document_bp.route('/create', methods=['GET', 'POST'])
@login_required
def create_document():
    form = DocumentForm()
    form.cell_line_id.choices = [(c.id, c.name) for c in CellLine.query.filter_by(user_id=current_user.id).all()]
    
    if form.validate_on_submit():
        if form.file.data:
            filename = secure_filename(form.file.data.filename)
            filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
            form.file.data.save(filepath)
        else:
            filepath = None
            
        document = Document(
            title=form.title.data,
            document_type=form.document_type.data,
            file_path=filepath,
            description=form.description.data,
            cell_line_id=form.cell_line_id.data,
            user_id=current_user.id
        )
        db.session.add(document)
        db.session.commit()
        flash('Document uploaded successfully!', 'success')
        return redirect(url_for('document.documents'))
    
    return render_template('documents/create.html', form=form)

@document_bp.route('/<int:document_id>/edit', methods=['GET', 'POST'])
@login_required
@require_document_permission('edit_document')
def edit_document(document_id):
    document = Document.query.get_or_404(document_id)
    
    form = DocumentForm(obj=document)
    form.cell_line_id.choices = [(c.id, c.name) for c in CellLine.query.filter_by(user_id=current_user.id).all()]
    
    if form.validate_on_submit():
        if form.file.data:
            # Delete old file if exists
            if document.file_path and os.path.exists(document.file_path):
                os.remove(document.file_path)
                
            filename = secure_filename(form.file.data.filename)
            filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
            form.file.data.save(filepath)
            document.file_path = filepath
            
        document.title = form.title.data
        document.document_type = form.document_type.data
        document.description = form.description.data
        document.cell_line_id = form.cell_line_id.data
        db.session.commit()
        flash('Document updated successfully!', 'success')
        return redirect(url_for('document.document_detail', document_id=document.id))
    
    return render_template('documents/edit.html', form=form, document=document)

@document_bp.route('/<int:document_id>/delete', methods=['POST'])
@login_required
@require_document_permission('delete_document')
def delete_document(document_id):
    document = Document.query.get_or_404(document_id)
    
    # Delete file if exists
    if document.file_path and os.path.exists(document.file_path):
        os.remove(document.file_path)
    
    db.session.delete(document)
    db.session.commit()
    flash('Document deleted successfully!', 'success')
    return redirect(url_for('document.documents'))
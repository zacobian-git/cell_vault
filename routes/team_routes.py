from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, current_app, abort, g
from flask_login import login_required, current_user
from flask_mail import Message
from models import User, CellLine
from models import Role, Permission, UserPermission, Workspace, WorkspaceMember, Invitation, ActivityLog, TeamNotification
from core.db import db
from datetime import datetime, timedelta
from werkzeug.security import generate_password_hash
from flask_wtf import FlaskForm
from wtforms import StringField, SelectField, SubmitField, EmailField, BooleanField, TextAreaField, SelectMultipleField, widgets
from wtforms.validators import DataRequired, Email, ValidationError
import uuid
from functools import wraps

# Initialize blueprint
team_bp = Blueprint('team', __name__, url_prefix='/team')

# Context processor to make notification count available in all templates
def inject_notification_data():
    """Inject notification data into all templates"""
    if current_user.is_authenticated:
        notification_count = get_unread_notifications_count(current_user.id)
        recent_notifications = TeamNotification.query.filter_by(
            user_id=current_user.id,
            is_read=False
        ).order_by(TeamNotification.created_at.desc()).limit(5).all()
        
        return {
            'notification_count': notification_count,
            'notifications': recent_notifications
        }
    return {'notification_count': 0, 'notifications': []}

# Function to initialize roles and permissions
def init_roles_and_permissions():
    create_default_roles()
    create_default_permissions()
    
# Initialize notification system
def init_notification_system():
    """Initialize notification system for team management"""
    # Create necessary database tables if they don't exist
    from models import TeamNotification
    
    # Check if there are any pending notifications that need to be processed
    # This ensures notifications are properly handled even after server restarts
    pending_notifications = TeamNotification.query.filter_by(is_read=False).all()
    
    # Log initialization
    print(f"Notification system initialized with {len(pending_notifications)} pending notifications")
    return True

# Custom widget for multiple select checkboxes
class MultiCheckboxField(SelectMultipleField):
    widget = widgets.ListWidget(prefix_label=False)
    option_widget = widgets.CheckboxInput()

# Forms
class InviteUserForm(FlaskForm):
    email = EmailField('Email', validators=[DataRequired(), Email()])
    role = SelectField('Role', coerce=int, validators=[DataRequired()])
    custom_message = TextAreaField('Custom Message')
    custom_permissions = MultiCheckboxField('Custom Permissions')
    submit = SubmitField('Send Invitation')
    
    def validate_email(self, email):
        # Check if user is already a member of the workspace
        workspace_id = request.view_args.get('workspace_id')
        user = User.query.filter_by(email=email.data).first()
        
        if user:
            member = WorkspaceMember.query.filter_by(
                workspace_id=workspace_id,
                user_id=user.id
            ).first()
            
            if member:
                raise ValidationError('This user is already a member of this workspace.')
        
        # Check if there's already a pending invitation
        invitation = Invitation.query.filter_by(
            email=email.data,
            workspace_id=workspace_id,
            is_accepted=False
        ).first()
        
        if invitation and not invitation.is_expired:
            raise ValidationError('An invitation has already been sent to this email.')

class WorkspaceForm(FlaskForm):
    name = StringField('Workspace Name', validators=[DataRequired()])
    description = TextAreaField('Description')
    visibility = SelectField('Visibility', choices=[
        ('private', 'Private - Only invited members can access'),
        ('public', 'Public - All team members can view but not edit'),
        ('organization', 'Organization - All members of your organization can view')
    ], default='private')
    submit = SubmitField('Save Workspace')

class UserPermissionForm(FlaskForm):
    # This will be dynamically populated with permissions
    submit = SubmitField('Save Permissions')

class RoleForm(FlaskForm):
    name = StringField('Role Name', validators=[DataRequired()])
    description = TextAreaField('Description')
    permissions = MultiCheckboxField('Permissions')
    submit = SubmitField('Save Role')

# Helper functions
def send_invitation_email(invitation):
    from app import mail
    
    workspace = Workspace.query.get(invitation.workspace_id)
    inviter = User.query.get(invitation.inviter_id)
    role = Role.query.get(invitation.role_id)
    
    # Create invitation link
    invite_link = url_for('team.accept_invitation', token=invitation.token, _external=True)
    
    # Create message
    msg = Message(
        subject=f"{inviter.username} invited you to join their Cell Vault workspace",
        recipients=[invitation.email],
        sender=current_app.config['MAIL_USERNAME']
    )
    
    # Email body
    msg.body = f"""Hello,

{inviter.username} has invited you to join their Cell Vault workspace '{workspace.name}' as a {role.name}.

Click the link below to accept the invitation (valid for 48 hours):
{invite_link}

If you don't have an account yet, you'll be able to create one after accepting the invitation.

Best regards,
The Cell Vault Team
"""
    
    try:
        mail.send(msg)
        return True
    except Exception as e:
        current_app.logger.error(f'Failed to send invitation email: {e}')
        return False

def create_default_roles():
    """Create default roles if they don't exist"""
    default_roles = [
        {'name': 'admin', 'description': 'Full access to all workspace features'},
        {'name': 'member', 'description': 'Can view, create and edit most resources'},
        {'name': 'viewer', 'description': 'Read-only access to workspace resources'}
    ]
    
    for role_data in default_roles:
        if not Role.query.filter_by(name=role_data['name']).first():
            db.session.add(Role(**role_data))
    
    db.session.commit()

def create_default_permissions():
    """Create default permissions for each role"""
    # Define permissions by role
    permissions_by_role = {
        'admin': [
            {'name': 'invite_users', 'description': 'Can invite new users to the workspace'},
            {'name': 'manage_users', 'description': 'Can manage user roles and permissions'},
            {'name': 'create_cell_line', 'description': 'Can create new cell lines'},
            {'name': 'edit_cell_line', 'description': 'Can edit cell lines'},
            {'name': 'delete_cell_line', 'description': 'Can delete cell lines'},
            {'name': 'create_batch', 'description': 'Can create new batches'},
            {'name': 'edit_batch', 'description': 'Can edit batches'},
            {'name': 'delete_batch', 'description': 'Can delete batches'},
            {'name': 'create_storage', 'description': 'Can create storage locations'},
            {'name': 'edit_storage', 'description': 'Can edit storage locations'},
            {'name': 'delete_storage', 'description': 'Can delete storage locations'},
            {'name': 'create_usage_log', 'description': 'Can create new usage logs'},
            {'name': 'edit_usage_log', 'description': 'Can edit usage logs'},
            {'name': 'delete_usage_log', 'description': 'Can delete usage logs'},
            {'name': 'upload_document', 'description': 'Can upload documents'},
            {'name': 'delete_document', 'description': 'Can delete documents'},
            {'name': 'manage_workspace', 'description': 'Can manage workspace settings'}
        ],
        'member': [
            {'name': 'create_cell_line', 'description': 'Can create new cell lines'},
            {'name': 'edit_cell_line', 'description': 'Can edit cell lines'},
            {'name': 'create_batch', 'description': 'Can create new batches'},
            {'name': 'edit_batch', 'description': 'Can edit batches'},
            {'name': 'create_storage', 'description': 'Can create storage locations'},
            {'name': 'edit_storage', 'description': 'Can edit storage locations'},
            {'name': 'create_usage_log', 'description': 'Can create new usage logs'},
            {'name': 'edit_usage_log', 'description': 'Can edit usage logs'},
            {'name': 'upload_document', 'description': 'Can upload documents'}
        ],
        'viewer': [
            # Viewers have no default permissions that allow modification
        ]
    }
    
    # Get roles
    admin_role = Role.query.filter_by(name='admin').first()
    member_role = Role.query.filter_by(name='member').first()
    viewer_role = Role.query.filter_by(name='viewer').first()
    
    # Create permissions for each role
    for role_name, permissions in permissions_by_role.items():
        role = Role.query.filter_by(name=role_name).first()
        if role:
            for perm_data in permissions:
                perm = Permission.query.filter_by(name=perm_data['name'], role_id=role.id).first()
                if not perm:
                    perm = Permission(name=perm_data['name'], description=perm_data['description'], role_id=role.id)
                    db.session.add(perm)
    
    db.session.commit()

# Permission cache key
def get_permission_cache_key(user_id, workspace_id):
    return f"user_permissions:{user_id}:{workspace_id}"

# Optimized permission check
def has_permission(user_id, workspace_id, permission_name):
    """Check if user has specific permission in workspace with caching"""
    cache_key = get_permission_cache_key(user_id, workspace_id)
    
    # Try to get from Flask's g object cache first
    if hasattr(g, cache_key):
        permissions = getattr(g, cache_key)
    else:
        # Query database if not in cache
        permissions = set()
        
        # Get role permissions
        member = WorkspaceMember.query.filter_by(
            user_id=user_id,
            workspace_id=workspace_id
        ).first()
        
        if member and member.role:
            for perm in member.role.permissions:
                permissions.add(perm.name)
        
        # Get additional user-specific permissions
        user_perms = UserPermission.query.filter_by(
            user_id=user_id,
            workspace_id=workspace_id
        ).all()
        
        for perm in user_perms:
            if perm.is_enabled:
                permissions.add(perm.permission.name)
            else:
                permissions.discard(perm.permission.name)
        
        # Store in cache
        setattr(g, cache_key, permissions)
    
    return permission_name in permissions

# Permission decorator
def require_permission(permission_name):
    """Decorator to check if user has specific permission"""
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            # Check if user is a global admin first
            if current_user.is_admin:
                return f(*args, **kwargs)
                
            # Get user's permissions for current workspace
            workspace_id = kwargs.get('workspace_id') or request.view_args.get('workspace_id')
            if not workspace_id:
                flash('Workspace not found.', 'danger')
                return redirect(url_for('team.workspaces'))
            
            # Check if user is workspace owner
            workspace = Workspace.query.get(workspace_id)
            if workspace and workspace.owner_id == current_user.id:
                return f(*args, **kwargs)
            
            # Use optimized permission check
            if has_permission(current_user.id, workspace_id, permission_name):
                return f(*args, **kwargs)
            
            flash('You do not have permission to perform this action.', 'danger')
            return redirect(url_for('team.workspaces'))
            
        return decorated_function
    return decorator

# Helper function to log activity
def log_activity(workspace_id, action, details=None, target_user_id=None, notify_all_members=False):
    """Log activity and create notifications
    
    Args:
        workspace_id: ID of the workspace where the activity occurred
        action: Description of the action (e.g., 'invited_user', 'updated_cell_line')
        details: Additional details about the action
        target_user_id: ID of the user affected by the action (if applicable)
        notify_all_members: Whether to notify all workspace members (default: False)
    """
    # Create activity log
    activity = ActivityLog(
        user_id=current_user.id,
        workspace_id=workspace_id,
        action=action,
        details=details,
        target_user_id=target_user_id
    )
    db.session.add(activity)
    db.session.flush()  # Get the activity ID without committing
    
    workspace = Workspace.query.get(workspace_id)
    notification_message = f"Activity in workspace '{workspace.name}': {action}"
    if details:
        notification_message += f" - {details}"
    
    # Send notification to target user if specified
    if target_user_id and target_user_id != current_user.id:
        notification = TeamNotification(
            user_id=target_user_id,
            activity_log_id=activity.id,
            message=notification_message,
            is_read=False,
            created_at=datetime.utcnow()
        )
        db.session.add(notification)
    
    # Notify all workspace members if requested
    if notify_all_members:
        # Get all workspace members except the current user
        members = WorkspaceMember.query.filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id != current_user.id
        ).all()
        
        for member in members:
            # Skip the target user if they've already been notified
            if target_user_id and member.user_id == target_user_id:
                continue
                
            notification = TeamNotification(
                user_id=member.user_id,
                activity_log_id=activity.id,
                message=notification_message,
                is_read=False,
                created_at=datetime.utcnow()
            )
            db.session.add(notification)
    
    db.session.commit()

# Helper function to check if the user is a workspace admin
def is_workspace_admin(workspace_id):
    """Check if the current user is an admin of the given workspace."""
    if current_user.is_admin:
        return True

    # Check if user is workspace owner
    workspace = Workspace.query.get(workspace_id)
    if workspace and workspace.owner_id == current_user.id:
        return True
        
    member = WorkspaceMember.query.filter_by(
        workspace_id=workspace_id,
        user_id=current_user.id
    ).first()

    return member and member.role.name == 'admin'

# Helper function to get unread notifications count
def get_unread_notifications_count(user_id):
    """Get the count of unread notifications for a user"""
    return TeamNotification.query.filter_by(user_id=user_id, is_read=False).count()

# Helper function to create a notification
def create_notification(user_id, message, activity_log_id=None):
    """Create a notification for a user"""
    notification = TeamNotification(
        user_id=user_id,
        activity_log_id=activity_log_id,
        message=message,
        is_read=False,
        created_at=datetime.utcnow()
    )
    db.session.add(notification)
    db.session.commit()
    return notification

# Helper function to validate workspace access
def validate_workspace_access(workspace_id):
    """Validate if the current user has access to the workspace."""
    workspace = Workspace.query.get_or_404(workspace_id)
    if not current_user.is_authenticated:
        abort(403, description="User not authenticated.")

    member = WorkspaceMember.query.filter_by(
        workspace_id=workspace_id,
        user_id=current_user.id
    ).first()

    if not member and workspace.owner_id != current_user.id:
        abort(403, description="Access denied to the workspace.")

    return workspace

# Notification Routes
@team_bp.route('/notifications')
@login_required
def view_notifications():
    """View all notifications for the current user"""
    # Get all notifications for the current user
    notifications = TeamNotification.query.filter_by(
        user_id=current_user.id
    ).order_by(TeamNotification.created_at.desc()).all()
    
    return render_template(
        'team/notifications.html',
        notifications=notifications
    )

@team_bp.route('/notifications/mark-read/<int:notification_id>', methods=['POST'])
@login_required
def mark_notification_read(notification_id):
    """Mark a notification as read"""
    notification = TeamNotification.query.get_or_404(notification_id)
    
    # Ensure the notification belongs to the current user
    if notification.user_id != current_user.id:
        abort(403, description="You don't have permission to access this notification.")
    
    notification.is_read = True
    db.session.commit()
    
    # If AJAX request, return JSON response
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': True})
    
    # Otherwise redirect back to notifications page
    return redirect(url_for('team.view_notifications'))

@team_bp.route('/notifications/mark-all-read', methods=['POST'])
@login_required
def mark_all_notifications_read_route():
    """Mark all notifications as read for the current user"""
    notifications = TeamNotification.query.filter_by(
        user_id=current_user.id,
        is_read=False
    ).all()
    
    for notification in notifications:
        notification.is_read = True
    
    db.session.commit()
    
    # If AJAX request, return JSON response
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': True, 'count': len(notifications)})
    
    flash(f'{len(notifications)} notifications marked as read.', 'success')
    return redirect(url_for('team.view_notifications'))

# Routes
@team_bp.route('/workspaces')
@login_required
def workspaces():
    """List all workspaces the user is a member of"""
    # Get workspaces owned by the user
    owned_workspaces = Workspace.query.filter_by(owner_id=current_user.id).all()
    
    # Get workspaces the user is a member of
    member_workspaces = Workspace.query.join(WorkspaceMember).filter(
        WorkspaceMember.user_id == current_user.id
    ).all()
    
    # Combine and remove duplicates
    all_workspaces = list(set(owned_workspaces + member_workspaces))
    
    # Get pending invitations
    pending_invitations = Invitation.query.filter_by(
        email=current_user.email,
        is_accepted=False
    ).filter(Invitation.expires_at > datetime.utcnow()).all()
    
    # Get unread notifications
    unread_notifications = TeamNotification.query.filter_by(
        user_id=current_user.id,
        is_read=False
    ).order_by(TeamNotification.created_at.desc()).limit(5).all()
    
    return render_template(
        'team/workspaces.html',
        workspaces=all_workspaces,
        pending_invitations=pending_invitations,
        notifications=unread_notifications
    )

@team_bp.route('/workspace/new', methods=['GET', 'POST'])
@login_required
def new_workspace():
    """Create a new workspace"""
    form = WorkspaceForm()
    
    if form.validate_on_submit():
        # Create workspace
        workspace = Workspace(
            name=form.name.data,
            description=form.description.data,
            owner_id=current_user.id
        )
        db.session.add(workspace)
        db.session.flush()  # Get workspace ID
        
        # Ensure roles exist
        create_default_roles()
        
        # Add current user as admin
        admin_role = Role.query.filter_by(name='admin').first()
        member = WorkspaceMember(
            workspace_id=workspace.id,
            user_id=current_user.id,
            role_id=admin_role.id
        )
        db.session.add(member)
        
        # Create default permissions
        create_default_permissions()
        
        db.session.commit()
        
        flash('Workspace created successfully!', 'success')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace.id))
    
    return render_template('team/new_workspace.html', form=form)

@team_bp.route('/workspace/<int:workspace_id>')
@login_required
def workspace_detail(workspace_id):
    """View workspace details"""
    workspace = validate_workspace_access(workspace_id)
    
    # Get user's role in the workspace
    member = WorkspaceMember.query.filter_by(
        workspace_id=workspace_id,
        user_id=current_user.id
    ).first()
    
    is_owner = workspace.owner_id == current_user.id
    is_admin = is_owner or (member and member.role.name == 'admin')
    is_member = member is not None
    user_role = member.role.name if member else 'owner' if is_owner else None
    
    # Get all members
    members = WorkspaceMember.query.filter_by(workspace_id=workspace_id).all()
    
    # Get pending invitations (only for admins)
    pending_invitations = []
    if is_admin:
        pending_invitations = Invitation.query.filter_by(
            workspace_id=workspace_id,
            is_accepted=False
        ).filter(Invitation.expires_at > datetime.utcnow()).all()
    
    # Get shared content based on role
    shared_cell_lines = []
    member_cell_lines = []
    
    # If user is a member/viewer, they can see admin's cell lines
    if not is_owner and is_member:
        shared_cell_lines = CellLine.query.filter_by(user_id=workspace.owner_id).all()
    
    # If user is the owner/admin, they can see members' cell lines
    if is_owner or is_admin:
        # Get all workspace members except the current user
        workspace_members = WorkspaceMember.query.filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id != current_user.id
        ).all()
        
        member_ids = [m.user_id for m in workspace_members]
        if member_ids:
            member_cell_lines = CellLine.query.filter(CellLine.user_id.in_(member_ids)).all()
    
    return render_template(
        'team/workspace_detail.html',
        workspace=workspace,
        members=members,
        pending_invitations=pending_invitations,
        is_admin=is_admin,
        is_owner=is_owner,
        user_role=user_role,
        shared_cell_lines=shared_cell_lines,
        member_cell_lines=member_cell_lines
    )

@team_bp.route('/workspace/<int:workspace_id>/invite', methods=['GET', 'POST'])
@login_required
@require_permission('invite_users')
def invite_user(workspace_id):
    """Invite a user to the workspace with enhanced permission controls"""
    workspace = validate_workspace_access(workspace_id)

    # Check if user has permission to invite users
    if not is_workspace_admin(workspace_id) and workspace.owner_id != current_user.id:
        flash('Only workspace administrators can invite users.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    # Get available roles
    roles = Role.query.all()

    # Get all permissions for custom permission assignment
    all_permissions = Permission.query.all()

    form = InviteUserForm()
    form.role.choices = [(role.id, role.name.capitalize()) for role in roles]
    form.custom_permissions.choices = [(str(perm.id), f"{perm.name} - {perm.description}") for perm in all_permissions]

    if form.validate_on_submit():
        # Create invitation
        invitation = Invitation(
            email=form.email.data,
            workspace_id=workspace_id,
            role_id=form.role.data,
            inviter_id=current_user.id,
            custom_message=form.custom_message.data,
            custom_permissions=','.join(form.custom_permissions.data) if form.custom_permissions.data else None
        )
        db.session.add(invitation)
        db.session.commit()

        # Send invitation email
        if not send_invitation_email(invitation):
            flash('Invitation created, but the email could not be sent. Share this link manually: '
                  + url_for('team.accept_invitation', token=invitation.token, _external=True), 'warning')

        # Log activity
        log_activity(
            workspace_id=workspace_id,
            action='invited_user',
            details=f"Invited {form.email.data} with role {db.session.get(Role, form.role.data).name}"
        )

        flash(f'Invitation sent to {form.email.data}!', 'success')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    return render_template(
        'team/invite_user.html',
        form=form,
        workspace=workspace,
        roles=roles,
        all_permissions=all_permissions
    )

@team_bp.route('/invitation/<token>', methods=['GET', 'POST'])
@login_required
def accept_invitation(token):
    """Accept an invitation with enhanced permission handling"""
    invitation = Invitation.query.filter_by(token=token).first_or_404()

    if invitation.is_expired:
        flash('This invitation has expired.', 'danger')
        return redirect(url_for('index'))

    if invitation.is_accepted:
        flash('This invitation has already been accepted.', 'info')
        return redirect(url_for('team.workspaces'))

    if invitation.email != current_user.email:
        flash('This invitation was sent to a different email address.', 'danger')
        return redirect(url_for('index'))

    workspace = Workspace.query.get(invitation.workspace_id)
    if not workspace:
        flash('Workspace not found.', 'danger')
        return redirect(url_for('team.workspaces'))

    if WorkspaceMember.query.filter_by(workspace_id=workspace.id, user_id=current_user.id).first():
        invitation.is_accepted = True
        invitation.accepted_at = datetime.utcnow()
        db.session.commit()
        flash('You are already a member of this workspace.', 'info')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace.id))

    # Accept invitation
    invitation.is_accepted = True
    invitation.accepted_at = datetime.utcnow()

    # Add user to workspace with the role pre-selected by the admin
    member = WorkspaceMember(
        workspace_id=invitation.workspace_id,
        user_id=current_user.id,
        role_id=invitation.role_id
    )
    db.session.add(member)

    # Update the user's role_id to match the invitation role
    user = User.query.get(current_user.id)
    user.role_id = invitation.role_id

    role = Role.query.get(invitation.role_id)
    user.role = role.name

    # Add default permissions based on role
    permissions = Permission.query.filter_by(role_id=invitation.role_id).all()
    for permission in permissions:
        user_permission = UserPermission(
            user_id=current_user.id,
            permission_id=permission.id,
            workspace_id=invitation.workspace_id,
            is_enabled=True
        )
        db.session.add(user_permission)

    # Add any custom permissions from the invitation
    if invitation.custom_permissions:
        custom_permission_ids = invitation.permission_ids
        for perm_id in custom_permission_ids:
            existing_perm = UserPermission.query.filter_by(
                user_id=current_user.id,
                permission_id=perm_id,
                workspace_id=invitation.workspace_id
            ).first()
            if not existing_perm:
                custom_perm = UserPermission(
                    user_id=current_user.id,
                    permission_id=perm_id,
                    workspace_id=invitation.workspace_id,
                    is_enabled=True
                )
                db.session.add(custom_perm)

    log_activity(
        workspace_id=invitation.workspace_id,
        action='joined_workspace',
        details=f"{current_user.username} joined as {role.name}",
        target_user_id=workspace.owner_id,
        notify_all_members=True
    )

    create_notification(
        user_id=current_user.id,
        message=f"Welcome to workspace '{workspace.name}'! You've been added as a {role.name}."
    )

    db.session.commit()

    flash(f'You have joined the workspace as a {role.name}!', 'success')
    return redirect(url_for('team.workspace_detail', workspace_id=invitation.workspace_id))

@team_bp.route('/invitation/register/<token>', methods=['GET', 'POST'])
def register_from_invitation(token):
    """Register a new user from an invitation"""
    from app import RegistrationForm

    invitation = Invitation.query.filter_by(token=token).first_or_404()

    if invitation.is_expired:
        flash('This invitation has expired.', 'danger')
        return redirect(url_for('index'))

    if invitation.is_accepted:
        flash('This invitation has already been accepted.', 'info')
        return redirect(url_for('login'))

    workspace = Workspace.query.get(invitation.workspace_id)
    if not workspace:
        flash('Workspace not found.', 'danger')
        return redirect(url_for('index'))

    form = RegistrationForm()
    # The role comes from the invitation, not from the user (the template has no role field)
    del form.role

    # Pre-fill email and make it read-only
    form.email.data = invitation.email
    form.email.render_kw = {'readonly': True}

    if form.validate_on_submit():
        # Create user
        hashed_password = generate_password_hash(form.password.data)
        user = User(
            username=form.username.data,
            email=form.email.data,
            password=hashed_password,
            is_email_verified=True,  # Auto-verify since they clicked the email link
            email_verified_at=datetime.utcnow()
        )
        db.session.add(user)
        db.session.flush()  # Get user ID
        
        # Accept invitation
        invitation.is_accepted = True
        invitation.accepted_at = datetime.utcnow()
        
        # Add user to workspace with the role pre-selected by the admin
        member = WorkspaceMember(
            workspace_id=invitation.workspace_id,
            user_id=user.id,
            role_id=invitation.role_id
        )
        db.session.add(member)
        
        # Update the user's role_id to match the invitation role
        # This ensures the user has the role assigned by the admin
        user.role_id = invitation.role_id
        
        # Get the role name and update user's role
        role = Role.query.get(invitation.role_id)
        user.role = role.name
        
        # Add default permissions based on role
        permissions = Permission.query.filter_by(role_id=invitation.role_id).all()
        
        for permission in permissions:
            user_permission = UserPermission(
                user_id=user.id,
                permission_id=permission.id,
                workspace_id=invitation.workspace_id,
                is_enabled=True
            )
            db.session.add(user_permission)
        
        db.session.commit()
        
        flash('Your account has been created! You can now log in.', 'success')
        return redirect(url_for('login'))
    
    return render_template('team/register_from_invitation.html', form=form, invitation=invitation)

@team_bp.route('/notifications/mark-read/<int:notification_id>')
@login_required
def mark_notification_read_from_list(notification_id):
    """Mark a notification as read from notification list"""
    notification = TeamNotification.query.get_or_404(notification_id)
    
    # Ensure the notification belongs to the current user
    if notification.user_id != current_user.id:
        flash('You do not have permission to access this notification.', 'danger')
        return redirect(url_for('team.workspaces'))
    
    notification.is_read = True
    db.session.commit()
    
    # If the request is AJAX, return JSON response
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': True})
    
    # Otherwise redirect back to referring page or workspaces
    next_page = request.args.get('next') or request.referrer or url_for('team.workspaces')
    return redirect(next_page)

@team_bp.route('/notifications/mark-all-read')
@login_required
def mark_all_notifications_read():
    """Mark all notifications as read for the current user"""
    notifications = TeamNotification.query.filter_by(user_id=current_user.id, is_read=False).all()
    
    for notification in notifications:
        notification.is_read = True
    
    db.session.commit()
    
    # If the request is AJAX, return JSON response
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': True, 'count': len(notifications)})
    
    flash('All notifications marked as read.', 'success')
    next_page = request.args.get('next') or request.referrer or url_for('team.workspaces')
    return redirect(next_page)

@team_bp.route('/notifications/paginated')
@login_required
def view_paginated_notifications():
    """View paginated notifications for the current user"""
    page = request.args.get('page', 1, type=int)
    per_page = 20
    
    # Get all notifications for the current user, newest first
    notifications_pagination = TeamNotification.query.filter_by(
        user_id=current_user.id
    ).order_by(TeamNotification.created_at.desc()).paginate(page=page, per_page=per_page)
    
    # Mark as viewed (but not necessarily read)
    unread_count = TeamNotification.query.filter_by(user_id=current_user.id, is_read=False).count()
    
    return render_template(
        'team/notifications.html',
        notifications=notifications_pagination.items,
        pagination=notifications_pagination,
        unread_count=unread_count
    )

@team_bp.route('/notifications/mark-all')
@login_required
def view_and_mark_notifications():
    """View all notifications and mark them as read"""
    # Get all notifications for the current user
    notifications = TeamNotification.query.filter_by(
        user_id=current_user.id
    ).order_by(TeamNotification.created_at.desc()).all()
    
    # Mark all as read when viewed
    for notification in notifications:
        if not notification.is_read:
            notification.is_read = True
    
    db.session.commit()
    
    return render_template(
        'team/notifications.html',
        notifications=notifications
    )

@team_bp.route('/notification/<int:notification_id>/mark-read', methods=['POST'])
@login_required
def mark_single_notification_read(notification_id):
    """Mark a notification as read"""
    notification = TeamNotification.query.filter_by(
        id=notification_id,
        user_id=current_user.id
    ).first_or_404()
    
    notification.is_read = True
    db.session.commit()
    
    return jsonify({'success': True})

@team_bp.route('/workspace/<int:workspace_id>/activity')
@login_required
def workspace_activity(workspace_id):
    """View activity log for a workspace"""
    workspace = validate_workspace_access(workspace_id)
    
    # Get activity logs for the workspace
    activity_logs = ActivityLog.query.filter_by(
        workspace_id=workspace_id
    ).order_by(ActivityLog.created_at.desc()).limit(200).all()
    
    return render_template(
        'team/activity_log.html',
        workspace=workspace,
        activity_logs=activity_logs
    )

@team_bp.route('/workspace/<int:workspace_id>/member/<int:user_id>/update-role', methods=['POST'])
@login_required
@require_permission('manage_users')
def update_member_role(workspace_id, user_id):
    """Update a member's role in the workspace"""
    workspace = validate_workspace_access(workspace_id)
    
    # Ensure user is not the workspace owner
    if workspace.owner_id == user_id:
        flash('Cannot change the role of the workspace owner.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    
    # Get the new role ID from the form
    new_role_id = request.form.get('role_id', type=int)
    if not new_role_id or not db.session.get(Role, new_role_id):
        flash('No role selected.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    
    # Get the member
    member = WorkspaceMember.query.filter_by(
        workspace_id=workspace_id,
        user_id=user_id
    ).first_or_404()
    
    # Get the old and new role names for logging
    old_role = Role.query.get(member.role_id)
    new_role = Role.query.get(new_role_id)
    
    # Update the member's role
    member.role_id = new_role_id
    
    # Update user permissions based on the new role
    # First, remove all existing permissions
    UserPermission.query.filter_by(
        user_id=user_id,
        workspace_id=workspace_id
    ).delete()
    
    # Then add permissions based on the new role
    permissions = Permission.query.filter_by(role_id=new_role_id).all()
    for permission in permissions:
        user_permission = UserPermission(
            user_id=user_id,
            permission_id=permission.id,
            workspace_id=workspace_id,
            is_enabled=True
        )
        db.session.add(user_permission)
    
    db.session.commit()
    
    # Invalidate permission cache for the user in this workspace
    cache_key = get_permission_cache_key(user_id, workspace_id)
    if hasattr(g, cache_key):
        delattr(g, cache_key)
    
    # Log the role change (log_activity also notifies the target user)
    target_user = db.session.get(User, user_id)
    log_activity(
        workspace_id=workspace_id,
        action='updated_member_role',
        details=f"{target_user.username}'s role in '{workspace.name}' changed from {old_role.name} to {new_role.name}",
        target_user_id=user_id
    )

    flash(f'Updated {target_user.username}\'s role to {new_role.name}.', 'success')
    return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

@team_bp.route('/workspace/<int:workspace_id>/member/<int:user_id>/remove', methods=['POST'])
@login_required
@require_permission('manage_users')
def remove_workspace_member(workspace_id, user_id):
    """Remove a member from the workspace"""
    workspace = validate_workspace_access(workspace_id)
    
    # Ensure user is not the workspace owner
    if workspace.owner_id == user_id:
        flash('Cannot remove the workspace owner.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    
    # Get the member
    member = WorkspaceMember.query.filter_by(
        workspace_id=workspace_id,
        user_id=user_id
    ).first_or_404()
    
    # Get user info for notification
    target_user = User.query.get(user_id)
    member_role = Role.query.get(member.role_id)
    
    # Delete all user permissions for this workspace
    UserPermission.query.filter_by(
        user_id=user_id,
        workspace_id=workspace_id
    ).delete()
    
    # Remove the member
    db.session.delete(member)
    
    # Log the removal (log_activity also notifies the removed user)
    log_activity(
        workspace_id=workspace_id,
        action='removed_member',
        details=f"Removed {target_user.username} ({member_role.name}) from workspace '{workspace.name}'",
        target_user_id=user_id
    )

    flash(f'Removed {target_user.username} from the workspace.', 'success')
    return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

@team_bp.route('/workspace/<int:workspace_id>/member/<int:user_id>/permissions', methods=['GET', 'POST'])
@login_required
@require_permission('manage_users')
def manage_user_permissions(workspace_id, user_id):
    """Manage a user's permissions"""
    workspace = validate_workspace_access(workspace_id)
    user = User.query.get_or_404(user_id)
    
    # Restrict to workspace owner or admin
    if not is_workspace_admin(workspace_id):
        flash('Only workspace administrators can manage user permissions.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    
    # Get member's role
    member = WorkspaceMember.query.filter_by(
        workspace_id=workspace_id,
        user_id=user_id
    ).first_or_404()
    
    role = Role.query.get(member.role_id)
    
    # Get all permissions for this role
    role_permissions = Permission.query.filter_by(role_id=role.id).all()
    
    # Get user's current permissions
    # Optimize by fetching all user permissions for the user and workspace in one query
    user_perms_list = UserPermission.query.filter_by(
        user_id=user_id,
        workspace_id=workspace_id
    ).all()

    user_permissions = {}
    for user_perm in user_perms_list:
        user_permissions[user_perm.permission_id] = user_perm.is_enabled

    # Default to enabled if not explicitly set
    for perm in role_permissions:
        if perm.id not in user_permissions:
            user_permissions[perm.id] = True

    # Dynamically create form class with permissions
    class DynamicUserPermissionForm(UserPermissionForm):
        pass

    for perm in role_permissions:
        field_name = f'perm_{perm.id}'
        # Set default value based on user_permissions
        default_value = user_permissions.get(perm.id, False)
        setattr(DynamicUserPermissionForm, field_name, BooleanField(perm.description, default=default_value))

    # Instantiate the form
    if request.method == 'POST':
        form = DynamicUserPermissionForm(request.form)
    else:
        # Pass initial data for GET request
        initial_data = {f'perm_{perm.id}': user_permissions.get(perm.id, False) for perm in role_permissions}
        form = DynamicUserPermissionForm(data=initial_data)

    if form.validate_on_submit():
        # Update permissions
        for perm in role_permissions:
            is_enabled = getattr(form, f'perm_{perm.id}').data
            
            # Get or create permission
            user_perm = UserPermission.query.filter_by(
                user_id=user_id,
                permission_id=perm.id,
                workspace_id=workspace_id
            ).first()
            
            if not user_perm:
                user_perm = UserPermission(
                    user_id=user_id,
                    permission_id=perm.id,
                    workspace_id=workspace_id,
                    is_enabled=is_enabled
                )
                db.session.add(user_perm)
            else:
                user_perm.is_enabled = is_enabled
        
        db.session.commit()
        
        # Invalidate permission cache for the user in this workspace
        cache_key = get_permission_cache_key(user_id, workspace_id)
        if hasattr(g, cache_key):
            delattr(g, cache_key)
        
        flash('User permissions updated successfully!', 'success')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    
    # Ensure dynamic fields are added to the form before rendering
    # This is necessary for both GET requests and when form validation fails
    if request.method == 'GET' or not form.validate_on_submit():
        for perm in role_permissions:
            field_name = f'perm_{perm.id}'
            if not hasattr(form, field_name):
                field = BooleanField(perm.description, default=user_permissions.get(perm.id, False))
                
                setattr(form, field_name, field)

    # Pass the form and permissions to the template
    return render_template(
        'team/user_permissions.html',
        form=form,
        workspace=workspace,
        user=user,
        role=role,
        permissions=role_permissions
    )

@team_bp.route('/invitation/<token>/cancel', methods=['POST'])
@login_required
def cancel_invitation(token):
    """Cancel a pending invitation"""
    invitation = Invitation.query.filter_by(token=token).first_or_404()
    
    # Check if user is admin
    if not is_workspace_admin(invitation.workspace_id):
        flash('You do not have permission to cancel invitations.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=invitation.workspace_id))
    
    # Delete invitation
    db.session.delete(invitation)
    db.session.commit()
    
    flash('Invitation cancelled successfully!', 'success')
    return redirect(url_for('team.workspace_detail', workspace_id=invitation.workspace_id))

@team_bp.route('/workspace/<int:workspace_id>/permissions', methods=['GET', 'POST'])
@login_required
@require_permission('manage_permissions')
def workspace_permission_manager(workspace_id):
    """Manage permissions for a workspace"""
    workspace = Workspace.query.get_or_404(workspace_id)
    
    # Check if user is admin
    if not is_workspace_admin(workspace_id):
        flash('You do not have permission to manage permissions.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    
    # Get all members of the workspace
    members = WorkspaceMember.query.filter_by(workspace_id=workspace_id).all()
    
    # Get all roles
    roles = Role.query.all()
    
    return render_template(
        'team/manage_permissions.html',
        workspace=workspace,
        members=members,
        roles=roles
    )


@team_bp.route('/workspace/<int:workspace_id>/role/<int:role_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_role(workspace_id, role_id):
    """Edit a role and its permissions"""
    workspace = Workspace.query.get_or_404(workspace_id)
    role = Role.query.get_or_404(role_id)
    
    # Roles are shared by all workspaces, so only site administrators may edit them
    if not current_user.is_admin:
        flash('Roles are shared across all workspaces and can only be edited by a site administrator.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    # Get all permissions for this role
    permissions = Permission.query.filter_by(role_id=role_id).all()
    
    # Create form with permissions
    form = RoleForm(obj=role)
    
    # Set permissions as choices
    all_permissions = [
        ('invite_users', 'Can invite new users to the workspace'),
        ('manage_users', 'Can manage user roles and permissions'),
        ('create_cell_line', 'Can create new cell lines'),
        ('edit_cell_line', 'Can edit cell lines'),
        ('delete_cell_line', 'Can delete cell lines'),
        ('create_batch', 'Can create new batches'),
        ('edit_batch', 'Can edit batches'),
        ('delete_batch', 'Can delete batches'),
        ('create_storage', 'Can create storage locations'),
        ('edit_storage', 'Can edit storage locations'),
        ('delete_storage', 'Can delete storage locations'),
        ('create_usage_log', 'Can create new usage logs'),
        ('edit_usage_log', 'Can edit usage logs'),
        ('delete_usage_log', 'Can delete usage logs'),
        ('upload_document', 'Can upload documents'),
        ('delete_document', 'Can delete documents'),
        ('manage_workspace', 'Can manage workspace settings')
    ]
    form.permissions.choices = [(p[0], p[1]) for p in all_permissions]
    
    # Set default selected permissions
    if request.method == 'GET':
        form.permissions.data = [p.name for p in permissions]
    
    if form.validate_on_submit():
        # Update role details
        role.name = form.name.data
        role.description = form.description.data
        
        # Update permissions
        # First, delete all existing permissions
        Permission.query.filter_by(role_id=role_id).delete()
        
        # Then create new permissions based on form data
        for perm_name in form.permissions.data:
            # Find the description from all_permissions
            perm_desc = next((p[1] for p in all_permissions if p[0] == perm_name), '')
            
            new_perm = Permission(
                name=perm_name,
                description=perm_desc,
                role_id=role_id
            )
            db.session.add(new_perm)
        
        db.session.commit()
        flash(f'Role "{role.name}" updated successfully!', 'success')
        return redirect(url_for('team.workspace_permission_manager', workspace_id=workspace_id))
    
    return render_template(
        'team/edit_role.html',
        form=form,
        role=role,
        workspace=workspace
    )

@team_bp.route('/workspace/<int:workspace_id>/role/<int:role_id>/permissions', methods=['POST'])
@login_required
def update_role_permissions(workspace_id, role_id):
    """Update permissions for a specific role"""
    workspace = Workspace.query.get_or_404(workspace_id)
    role = Role.query.get_or_404(role_id)

    if not is_workspace_admin(workspace_id):
        flash('You do not have permission to manage permissions.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    
    permissions = Permission.query.filter_by(role_id=role_id).all()
    members = WorkspaceMember.query.filter_by(workspace_id=workspace_id, role_id=role_id).all()

    # Update the per-user overrides in THIS workspace only
    for perm in permissions:
        is_enabled = request.form.get(f'perm_{perm.id}') is not None
        for member in members:
            user_perm = UserPermission.query.filter_by(
                user_id=member.user_id,
                permission_id=perm.id,
                workspace_id=workspace_id
            ).first()
            
            if not user_perm:
                user_perm = UserPermission(
                    user_id=member.user_id,
                    permission_id=perm.id,
                    workspace_id=workspace_id
                )
                db.session.add(user_perm)
            
            user_perm.is_enabled = is_enabled
    
    db.session.commit()
    
    flash(f'Permissions for {role.name} role updated successfully!', 'success')
    return redirect(url_for('team.manage_user_permissions', workspace_id=workspace_id, user_id=workspace.owner_id))

@team_bp.route('/workspace/<int:workspace_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_workspace(workspace_id):
    """Edit workspace details."""
    workspace = validate_workspace_access(workspace_id)

    # Restrict to workspace owner only
    if workspace.owner_id != current_user.id:
        flash('Only the workspace owner can edit this workspace.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    form = WorkspaceForm()

    if request.method == 'GET':
        form.name.data = workspace.name
        form.description.data = workspace.description

    if form.validate_on_submit():
        workspace.name = form.name.data
        workspace.description = form.description.data
        db.session.commit()
        flash('Workspace details updated successfully!', 'success')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    return render_template('team/edit_workspace.html', form=form, workspace=workspace)

@team_bp.route('/workspace/<int:workspace_id>/delete', methods=['GET', 'POST'])
@login_required
def delete_workspace(workspace_id):
    """Delete a workspace after confirmation."""
    workspace = validate_workspace_access(workspace_id)

    # Restrict to workspace owner only
    if workspace.owner_id != current_user.id:
        flash('Only the workspace owner can delete this workspace.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    if request.method == 'POST':
        # Delete all invitations related to this workspace to avoid IntegrityError
        Invitation.query.filter_by(workspace_id=workspace_id).delete()
        db.session.delete(workspace)
        db.session.commit()
        flash('Workspace deleted successfully!', 'success')
        return redirect(url_for('team.workspaces'))

    return render_template('team/delete_workspace_confirm.html', workspace=workspace)

@team_bp.route('/workspace/<int:workspace_id>/admin-cell-lines', methods=['GET'])
@login_required
def admin_cell_lines(workspace_id):
    """Allow members and viewers to see admin's cell lines and take actions based on permissions."""
    workspace = validate_workspace_access(workspace_id)

    # Get admin's cell lines
    admin_cell_lines = CellLine.query.filter_by(user_id=workspace.owner_id).all()

    # Check if the current user is a member or viewer
    member = WorkspaceMember.query.filter_by(
        workspace_id=workspace_id,
        user_id=current_user.id
    ).first()

    if not member:
        flash('You do not have access to this workspace.', 'danger')
        return redirect(url_for('team.workspaces'))

    # If the current user is the admin, they shouldn't see this page
    if workspace.owner_id == current_user.id:
        flash('This page is for workspace members to view admin cell lines.', 'info')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    # Get permissions for the current user
    user_permissions = UserPermission.query.join(Permission).filter(
        UserPermission.user_id == current_user.id,
        UserPermission.workspace_id == workspace_id
    ).all()

    # Map permissions to a dictionary for easy access
    permissions = {perm.permission.name: perm.is_enabled for perm in user_permissions}

    return render_template(
        'team/admin_cell_lines.html',
        workspace=workspace,
        admin_cell_lines=admin_cell_lines,
        permissions=permissions
    )

@team_bp.route('/workspace/<int:workspace_id>/member-cell-lines', methods=['GET'])
@login_required
def member_cell_lines(workspace_id):
    """Allow members to see their own cell lines and related details."""
    workspace = validate_workspace_access(workspace_id)

    # Get cell lines for the current member
    member_cell_lines = CellLine.query.filter_by(user_id=current_user.id).all()

    return render_template(
        'team/member_cell_lines.html',
        workspace=workspace,
        member_cell_lines=member_cell_lines
    )
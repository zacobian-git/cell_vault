from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, current_app, abort, g
from flask_login import login_required, current_user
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
from core.plans import requires_workspace_feature, requires_own_feature, workspace_has
from core.ratelimit import too_many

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
        email.data = (email.data or '').strip().lower()
        user = User.query.filter(db.func.lower(User.email) == email.data).first()
        if user and user.is_super_admin:
            raise ValidationError('This address can\'t be invited to a workspace.')
        
        if user:
            member = WorkspaceMember.query.filter_by(
                workspace_id=workspace_id,
                user_id=user.id
            ).first()
            
            if member:
                raise ValidationError('This user is already a member of this workspace.')
        
        # Check if there's already a pending invitation
        invitation = Invitation.query.filter(
            db.func.lower(Invitation.email) == email.data,
            Invitation.workspace_id == workspace_id,
            Invitation.is_accepted.is_(False)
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
    from core.email_utils import send_templated_email
    workspace = Workspace.query.get(invitation.workspace_id)
    inviter = User.query.get(invitation.inviter_id)
    role = Role.query.get(invitation.role_id)
    invite_link = url_for('team.accept_invitation', token=invitation.token, _external=True)
    return send_templated_email(
        f"{inviter.username} invited you to {workspace.name} on Cell Vault",
        invitation.email,
        f"Join {workspace.name}",
        [f"{inviter.full_name or inviter.username} has invited you to the Cell Vault workspace '{workspace.name}' "
         f"as {role.name if role else 'a member'}.",
         "The invitation is valid for 48 hours. If you don't have an account yet, you can create one after opening the link."],
        button=('Accept invitation', invite_link),
        footer="If you weren't expecting this invitation, you can ignore this email.")


def send_member_welcome_email(user, workspace, added_by, temp_password=None):
    """Tell someone an admin added them to a workspace (and give a first password if one was set)."""
    from core.email_utils import send_templated_email
    paragraphs = [f"{added_by.full_name or added_by.username} added you to the Cell Vault workspace '{workspace.name}'."]
    if temp_password:
        paragraphs += [f"Sign in with this email address and the temporary password below, then change it from your profile page.",
                       f"Temporary password: {temp_password}"]
    else:
        paragraphs += ["Sign in with your existing Cell Vault account to see it."]
    return send_templated_email(
        f"You've been added to {workspace.name} on Cell Vault", user.email, f"Welcome to {workspace.name}",
        paragraphs, button=('Sign in to Cell Vault', url_for('login', _external=True)))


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

# ---------------------------------------------------------------------------
# Per-member permissions
#
# Each member of a workspace gets one UserPermission row per permission name
# (enabled or not), written by set_member_permissions(). That makes the
# per-user choice authoritative for both checks in the app:
#   * has_permission() below (role permissions, then user overrides), and
#   * core.helpers.has_workspace_permission_on() (enabled user rows only).
# ---------------------------------------------------------------------------
PERMISSION_GROUPS = [
    ('Cell lines', 'fa-vials', [
        ('create_cell_line', 'Register lines', 'Add new cell lines to the inventory'),
        ('edit_cell_line', 'Edit details', 'Change a line\'s name, source, passage and QC fields'),
        ('delete_cell_line', 'Delete lines', 'Remove a whole cell line with its batches and vials'),
    ]),
    ('Batches', 'fa-layer-group', [
        ('create_batch', 'Add batches', 'Record a new frozen batch'),
        ('edit_batch', 'Edit batches', 'Change batch numbers, dates and vial counts'),
        ('delete_batch', 'Delete batches', 'Remove a batch'),
    ]),
    ('Freezer & vials', 'fa-table-cells', [
        ('create_storage', 'Place vials', 'Put vials into boxes and create new boxes'),
        ('edit_storage', 'Move vials', 'Move vials between positions and boxes'),
        ('delete_storage', 'Remove vials', 'Take vial positions out of storage'),
    ]),
    ('Usage log', 'fa-clipboard-list', [
        ('create_usage_log', 'Log usage', 'Record vials taken out (thaws, shipments)'),
        ('edit_usage_log', 'Edit entries', 'Correct existing usage entries'),
        ('delete_usage_log', 'Delete entries', 'Remove usage entries'),
    ]),
    ('Documents', 'fa-folder-open', [
        ('upload_document', 'Upload', 'Attach STR, mycoplasma and other files'),
        ('delete_document', 'Delete', 'Remove attached files'),
    ]),
    ('Team & workspace', 'fa-people-group', [
        ('invite_users', 'Add & invite people', 'Add members or send invitations'),
        ('manage_users', 'Manage members', 'Change roles and permissions, remove members'),
        ('manage_workspace', 'Workspace settings', 'Rename the workspace and change its settings'),
    ]),
]
PERMISSION_NAMES = [name for _, _, perms in PERMISSION_GROUPS for name, _, _ in perms]
PERMISSION_LABELS = {name: label for _, _, perms in PERMISSION_GROUPS for name, label, _ in perms}


def canonical_permissions():
    """{name: Permission} - one row per name (the admin role holds every permission)."""
    admin = Role.query.filter_by(name='admin').first()
    if admin is None or not admin.permissions:   # fresh database: seed (these commit)
        create_default_roles()
        create_default_permissions()
        admin = Role.query.filter_by(name='admin').first()
    rows = {}
    for perm in Permission.query.order_by(Permission.id).all():
        if perm.name not in rows or (admin and perm.role_id == admin.id and rows[perm.name].role_id != admin.id):
            rows[perm.name] = perm
    for name in PERMISSION_NAMES:          # any name missing from the defaults
        if name not in rows:
            rows[name] = Permission(name=name, description=PERMISSION_LABELS[name], role_id=admin.id if admin else None)
            db.session.add(rows[name])
    db.session.flush()
    return rows


def role_default_permissions():
    """{role_id: [permission names]} for the role presets on the permission screens."""
    out = {}
    for role in Role.query.all():
        out[role.id] = sorted({p.name for p in Permission.query.filter_by(role_id=role.id).all()} & set(PERMISSION_NAMES))
    return out


def member_permission_names(user_id, workspace_id):
    """The permissions a member effectively has (same rules as has_permission, uncached)."""
    names = set()
    member = WorkspaceMember.query.filter_by(user_id=user_id, workspace_id=workspace_id).first()
    if member and member.role:
        names |= {p.name for p in member.role.permissions}
    for up in UserPermission.query.filter_by(user_id=user_id, workspace_id=workspace_id).all():
        if up.is_enabled:
            names.add(up.permission.name)
        else:
            names.discard(up.permission.name)
    return names & set(PERMISSION_NAMES)


def set_member_permissions(user_id, workspace_id, names):
    """Make `names` exactly the member's permissions in this workspace. Caller commits."""
    names = set(names) & set(PERMISSION_NAMES)
    rows = canonical_permissions()
    UserPermission.query.filter_by(user_id=user_id, workspace_id=workspace_id).delete()
    for name in PERMISSION_NAMES:
        db.session.add(UserPermission(user_id=user_id, workspace_id=workspace_id,
                                      permission_id=rows[name].id, is_enabled=name in names))
    cache_key = get_permission_cache_key(user_id, workspace_id)
    if hasattr(g, cache_key):
        delattr(g, cache_key)
    return names


def chosen_permissions(form):
    """Permission names ticked in a submitted grid (checkboxes named "perm")."""
    return [n for n in form.getlist('perm') if n in PERMISSION_NAMES]


def invitation_permissions(invitation):
    """The permission set an invitation grants: the admin's exact choice, else role defaults (+ legacy extras)."""
    if invitation.permission_names is not None:
        return set(invitation.permission_names)
    names = {p.name for p in Permission.query.filter_by(role_id=invitation.role_id).all()}
    if invitation.permission_ids:
        names |= {p.name for p in Permission.query.filter(Permission.id.in_(invitation.permission_ids)).all()}
    return names


def can_manage_members(workspace_id):
    """Owner, global admin, workspace admin, or a member granted manage_users."""
    return is_workspace_admin(workspace_id) or has_permission(current_user.id, workspace_id, 'manage_users')


def can_add_members(workspace_id):
    return is_workspace_admin(workspace_id) or has_permission(current_user.id, workspace_id, 'invite_users')


def is_workspace_owner(workspace_id):
    ws = db.session.get(Workspace, workspace_id)
    return bool(current_user.is_admin or (ws and ws.owner_id == current_user.id))


def assignable_roles(workspace_id):
    """Roles the current user may give. Only owners and admins can make someone an admin."""
    roles = Role.query.order_by(Role.id).all()
    return roles if is_workspace_admin(workspace_id) else [r for r in roles if r.name != 'admin']


def grantable_permissions(workspace_id):
    """Permissions the current user may grant: everything for owners/admins, otherwise only their own."""
    if is_workspace_admin(workspace_id):
        return set(PERMISSION_NAMES)
    return member_permission_names(current_user.id, workspace_id)


def can_manage_target(workspace_id, user_id):
    """Whether the current user may change or remove this member. Nobody changes the owner or themselves
    here; only the owner (or a site admin) changes another admin."""
    ws = db.session.get(Workspace, workspace_id)
    if ws is None or user_id == ws.owner_id or user_id == current_user.id:
        return False
    target = WorkspaceMember.query.filter_by(workspace_id=workspace_id, user_id=user_id).first()
    if target and target.role and target.role.name == 'admin':
        return is_workspace_owner(workspace_id)
    return True


def generate_temp_password(length=12):
    import secrets, string
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = ''.join(secrets.choice(alphabet) for _ in range(length))
        if any(c.isalpha() for c in pw) and any(c.isdigit() for c in pw):
            return pw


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

def ensure_own_workspace(user):
    """Every lab admin has one workspace for their team; create it the first time it's needed."""
    ws = Workspace.query.filter_by(owner_id=user.id).order_by(Workspace.id).first()
    if ws:
        return ws
    canonical_permissions()                    # makes sure roles and permissions exist
    admin_role = Role.query.filter_by(name='admin').first()
    ws = Workspace(name=f"{user.full_name or user.username}'s lab",
                   description=(f"{user.company} team" if user.company else 'Lab team'), owner_id=user.id)
    db.session.add(ws)
    db.session.flush()
    db.session.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role_id=admin_role.id))
    db.session.commit()
    return ws


@team_bp.route('/members/new')
@login_required
@requires_own_feature('team')
def add_new_member():
    """Sidebar shortcut: add someone to your lab's workspace (created on first use)."""
    ws = ensure_own_workspace(current_user)
    return redirect(url_for('team.add_member', workspace_id=ws.id))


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
    
    member_perms = {m.user_id: (len(PERMISSION_NAMES) if m.user_id == workspace.owner_id
                                else len(member_permission_names(m.user_id, workspace_id))) for m in members}
    return render_template(
        'team/workspace_detail.html',
        workspace=workspace,
        members=sorted(members, key=lambda m: (m.user_id != workspace.owner_id, (m.user.full_name or m.user.username).lower())),
        member_perms=member_perms,
        total_perms=len(PERMISSION_NAMES),
        can_manage=can_manage_members(workspace_id),
        can_add=can_add_members(workspace_id),
        roles=Role.query.order_by(Role.id).all(),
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
@requires_workspace_feature('team')
def invite_user(workspace_id):
    """Invite a user to the workspace with enhanced permission controls"""
    workspace = validate_workspace_access(workspace_id)

    if not can_add_members(workspace_id):
        flash('Only workspace administrators can invite people.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    roles = assignable_roles(workspace_id)
    role_defaults = role_default_permissions()
    grantable = grantable_permissions(workspace_id)

    form = InviteUserForm()
    form.role.choices = [(role.id, role.name.capitalize()) for role in roles]
    form.custom_permissions.choices = []          # the grid posts "perm" checkboxes instead

    if request.method == 'GET':
        member_role = next((r for r in roles if r.name == 'member'), roles[0] if roles else None)
        if member_role:
            form.role.data = member_role.id

    if form.validate_on_submit():
        role = db.session.get(Role, form.role.data)
        custom = request.form.get('perm_grid') and workspace_has(workspace_id, 'permissions')
        chosen = chosen_permissions(request.form) if custom else role_defaults.get(role.id, [])
        chosen = set(chosen) & grantable          # nobody hands out rights they don't have themselves
        invitation = Invitation(
            email=form.email.data.strip().lower(),
            workspace_id=workspace_id,
            role_id=role.id,
            inviter_id=current_user.id,
            custom_message=form.custom_message.data,
            custom_permissions='names:' + ','.join(sorted(set(chosen)))
        )
        db.session.add(invitation)
        db.session.commit()

        link = url_for('team.accept_invitation', token=invitation.token, _external=True)
        if send_invitation_email(invitation):
            flash(f'Invitation sent to {invitation.email}.', 'success')
        else:
            flash('Invitation created, but the email could not be sent. Share this link manually: ' + link, 'warning')

        log_activity(workspace_id=workspace_id, action='invited_user',
                     details=f"Invited {invitation.email} as {role.name} ({len(set(chosen))} permissions)")
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    selected = set(chosen_permissions(request.form)) if request.method == 'POST' else set(role_defaults.get(form.role.data, []))
    return render_template('team/invite_user.html', form=form, workspace=workspace, roles=roles,
                           groups=PERMISSION_GROUPS, selected=selected, role_defaults=role_defaults,
                           custom_permissions=workspace_has(workspace_id, 'permissions'))


@team_bp.route('/workspace/<int:workspace_id>/members/lookup')
@login_required
@requires_workspace_feature('team')
def lookup_member(workspace_id):
    """Tell the Add member form whether an email already has an account (admins only)."""
    validate_workspace_access(workspace_id)
    if not can_add_members(workspace_id):
        abort(403)
    if too_many('member-lookup', str(current_user.id), 60, 3600):
        return jsonify(found=False)
    email = (request.args.get('email') or '').strip().lower()
    if '@' not in email:
        return jsonify(found=False)
    user = User.query.filter(db.func.lower(User.email) == email).first()
    if not user:
        return jsonify(found=False)
    already = WorkspaceMember.query.filter_by(workspace_id=workspace_id, user_id=user.id).first() is not None
    # Only whether to ask for a username: never the person's name, so this can't be used to look people up
    return jsonify(found=True, member=already)


@team_bp.route('/workspace/<int:workspace_id>/members/add', methods=['GET', 'POST'])
@login_required
@requires_workspace_feature('team')
def add_member(workspace_id):
    """Add someone to the workspace straight away - an existing account, or a new one created here."""
    workspace = validate_workspace_access(workspace_id)
    if not can_add_members(workspace_id):
        flash('Only workspace administrators can add members.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    from core.forms import password_problem
    roles = assignable_roles(workspace_id)
    role_defaults = role_default_permissions()
    grantable = grantable_permissions(workspace_id)
    default_role = next((r for r in roles if r.name == 'member'), roles[0] if roles else None)
    errors = {}
    values = {'email': '', 'username': '', 'full_name': '', 'role_id': default_role.id if default_role else None,
              'password_mode': 'generate', 'notify': True}
    selected = set(role_defaults.get(values['role_id'], []))

    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        values.update(email=email, username=(request.form.get('username') or '').strip(),
                      full_name=(request.form.get('full_name') or '').strip()[:100],
                      role_id=request.form.get('role_id', type=int),
                      password_mode=request.form.get('password_mode') or 'generate',
                      notify=bool(request.form.get('notify')))
        selected = set(chosen_permissions(request.form)) & grantable
        role = db.session.get(Role, values['role_id']) if values['role_id'] else None
        if not role or role.id not in {r.id for r in roles}:
            errors['role_id'] = 'Choose a role.'

        import re as _re
        if not _re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
            errors['email'] = 'Enter a valid email address.'
        user = User.query.filter(db.func.lower(User.email) == email).first() if 'email' not in errors else None
        if user and user.is_super_admin:
            errors['email'] = "This address can't be added to a workspace."
        elif user and WorkspaceMember.query.filter_by(workspace_id=workspace_id, user_id=user.id).first():
            errors['email'] = 'That person is already a member of this workspace.'

        temp_password = None
        if not user and 'email' not in errors:
            uname = values['username']
            if not _re.match(r'^[A-Za-z0-9_.-]{2,20}$', uname):
                errors['username'] = 'Use 2-20 letters, numbers, dots, dashes or underscores.'
            elif User.query.filter(db.func.lower(User.username) == uname.lower()).first():
                errors['username'] = 'That username is taken.'
            if values['password_mode'] == 'set':
                pw = request.form.get('password') or ''
                problem = password_problem(pw)
                if problem:
                    errors['password'] = problem
                temp_password = pw
            else:
                temp_password = generate_temp_password()

        if not errors and user is not None:
            # An existing account is never added without its owner agreeing: it gets an invitation to accept.
            if not workspace_has(workspace_id, 'permissions'):
                selected = set(role_defaults.get(role.id, [])) & grantable
            for inv in Invitation.query.filter_by(workspace_id=workspace_id, is_accepted=False).all():
                if inv.email.lower() == email:
                    db.session.delete(inv)
            invitation = Invitation(email=email, workspace_id=workspace_id, role_id=role.id, inviter_id=current_user.id,
                                    custom_permissions='names:' + ','.join(sorted(selected)))
            db.session.add(invitation)
            db.session.commit()
            log_activity(workspace_id=workspace_id, action='invited_user',
                         details=f"Invited {email} as {role.name} ({len(selected)} permissions)")
            if send_invitation_email(invitation):
                flash(f'{email} already has a Cell Vault account, so we sent them an invitation. '
                      'They join once they accept it.', 'success')
            else:
                flash('Invitation created, but the email could not be sent. Share this link with them: '
                      + url_for('team.accept_invitation', token=invitation.token, _external=True), 'warning')
            return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

        if not errors:
            created = user is None
            if created:
                user = User(username=values['username'], email=email, full_name=values['full_name'] or None,
                            password=generate_password_hash(temp_password), role=role.name, role_id=role.id,
                            workspace_id=str(uuid.uuid4()),
                            is_email_verified=True, email_verified_at=datetime.utcnow())  # vouched for by the admin
                db.session.add(user)
                db.session.flush()
            db.session.add(WorkspaceMember(workspace_id=workspace_id, user_id=user.id, role_id=role.id))
            db.session.flush()
            if not workspace_has(workspace_id, 'permissions'):     # Lab plan: role defaults only
                selected = set(role_defaults.get(role.id, [])) & grantable
            granted = set_member_permissions(user.id, workspace_id, selected)
            # a pending invitation for the same address is no longer needed
            for inv in Invitation.query.filter_by(workspace_id=workspace_id, is_accepted=False).all():
                if inv.email.lower() == email:
                    db.session.delete(inv)
            db.session.commit()

            log_activity(workspace_id=workspace_id, action='added_member',
                         details=f"Added {user.username} as {role.name} with {len(granted)} permissions"
                                 + (' (new account)' if created else ''),
                         target_user_id=user.id)
            emailed = values['notify'] and send_member_welcome_email(user, workspace, current_user,
                                                                     temp_password if created else None)
            if created and values['password_mode'] == 'generate' and not emailed:
                flash(f"Account created for {user.username}. Temporary password: {temp_password} - "
                      "share it with them privately; it won't be shown again.", 'warning')
            elif created:
                flash(f"Account created for {user.username} and added to {workspace.name}."
                      + (' A welcome email with sign-in details was sent.' if emailed else ''), 'success')
            else:
                flash(f"{user.username} was added to {workspace.name}." + (' They have been notified by email.' if emailed else ''), 'success')
            return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    return render_template('team/add_member.html', workspace=workspace, roles=roles, groups=PERMISSION_GROUPS,
                           selected=selected, role_defaults=role_defaults, values=values, errors=errors,
                           custom_permissions=workspace_has(workspace_id, 'permissions'))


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

    if (invitation.email or '').strip().lower() != (current_user.email or '').strip().lower():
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
    if not user.is_super_admin:              # a platform super admin keeps their role
        user.role = role.name

    db.session.flush()
    set_member_permissions(current_user.id, invitation.workspace_id, invitation_permissions(invitation))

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

    form = RegistrationForm()  # no role field: the role comes from the invitation

    # Pre-fill email and make it read-only
    form.email.data = invitation.email
    form.email.render_kw = {'readonly': True}

    if form.validate_on_submit():
        # Create user
        hashed_password = generate_password_hash(form.password.data)
        user = User(
            username=form.username.data.strip(),
            email=(invitation.email or '').strip().lower(),
            password=hashed_password,
            workspace_id=str(uuid.uuid4()),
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
        if not user.is_super_admin:
            user.role = role.name
        
        set_member_permissions(user.id, invitation.workspace_id, invitation_permissions(invitation))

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
@requires_workspace_feature('activity')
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
    
    if not can_manage_target(workspace_id, user_id):
        flash("You can't change this member's role.", 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    new_role_id = request.form.get('role_id', type=int)
    if not new_role_id or new_role_id not in {r.id for r in assignable_roles(workspace_id)}:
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
    
    # A role change resets the member to that role's default permissions
    set_member_permissions(user_id, workspace_id, {p.name for p in new_role.permissions} & grantable_permissions(workspace_id))
    db.session.commit()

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
    
    if not can_manage_target(workspace_id, user_id):
        flash("You can't remove this member." if workspace.owner_id != user_id else 'Cannot remove the workspace owner.', 'danger')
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
@requires_workspace_feature('permissions')
def manage_user_permissions(workspace_id, user_id):
    """Choose exactly what one member may do in this workspace."""
    workspace = validate_workspace_access(workspace_id)
    if not can_manage_members(workspace_id):
        flash('Only workspace administrators can manage member permissions.', 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    user = User.query.get_or_404(user_id)
    member = WorkspaceMember.query.filter_by(workspace_id=workspace_id, user_id=user_id).first_or_404()
    if user_id == workspace.owner_id:
        flash('The workspace owner always has every permission.', 'info')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    if user_id == current_user.id:
        flash("You can't change your own permissions - ask another administrator.", 'warning')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))
    if not can_manage_target(workspace_id, user_id):
        flash("Only the workspace owner can change another administrator's access.", 'danger')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    roles = assignable_roles(workspace_id)
    role_defaults = role_default_permissions()
    grantable = grantable_permissions(workspace_id)

    if request.method == 'POST':
        from flask_wtf import FlaskForm as _CsrfOnly
        if not _CsrfOnly().validate_on_submit():
            flash('Your session expired - please try again.', 'danger')
            return redirect(request.url)
        new_role = db.session.get(Role, request.form.get('role_id', type=int) or member.role_id)
        if new_role is None or (new_role.id != member.role_id and new_role.id not in {r.id for r in roles}):
            flash('You cannot give that role.', 'danger')
            return redirect(request.url)
        old_role = member.role
        before = member_permission_names(user_id, workspace_id)
        member.role_id = new_role.id
        # Rights the editor doesn't hold themselves are left exactly as they were
        wanted = (set(chosen_permissions(request.form)) & grantable) | (before - grantable)
        granted = set_member_permissions(user_id, workspace_id, wanted)
        db.session.commit()
        added, removed = granted - before, before - granted
        parts = []
        if old_role and old_role.id != new_role.id:
            parts.append(f'role {old_role.name} → {new_role.name}')
        if added:
            parts.append('allowed: ' + ', '.join(PERMISSION_LABELS[n].lower() for n in sorted(added)))
        if removed:
            parts.append('removed: ' + ', '.join(PERMISSION_LABELS[n].lower() for n in sorted(removed)))
        if parts:
            log_activity(workspace_id=workspace_id, action='updated_permissions',
                         details=f"{user.username}'s access in '{workspace.name}' changed ({'; '.join(parts)})",
                         target_user_id=user_id)
        flash(f"Saved {user.full_name or user.username}'s permissions ({len(granted)} of {len(PERMISSION_NAMES)} allowed).", 'success')
        return redirect(url_for('team.workspace_detail', workspace_id=workspace_id))

    return render_template('team/user_permissions.html', workspace=workspace, user=user, member=member, roles=roles,
                           groups=PERMISSION_GROUPS, selected=member_permission_names(user_id, workspace_id),
                           role_defaults=role_defaults)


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
@requires_workspace_feature('permissions')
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
@requires_workspace_feature('permissions')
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
@requires_workspace_feature('permissions')
def update_role_permissions(workspace_id, role_id):
    """Update permissions for a specific role"""
    workspace = Workspace.query.get_or_404(workspace_id)
    role = Role.query.get_or_404(role_id)

    if not is_workspace_admin(workspace_id) or (role.name == 'admin' and not is_workspace_owner(workspace_id)):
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
from flask_login import UserMixin
from datetime import datetime, timedelta
from core.db import db
import uuid
from sqlalchemy.ext.declarative import declared_attr

# Import Workspace model directly to avoid circular imports
from .models_workspace import Workspace

class Role(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)  # admin, member, viewer
    description = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    permissions = db.relationship('Permission', backref='role', lazy=True, cascade="all, delete-orphan")
    users = db.relationship('User', backref='role_info', lazy=True, cascade="all, delete-orphan")
    
    def __repr__(self):
        return f"Role('{self.name}')"

class Permission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False)  # create_cell_line, edit_cell_line, delete_cell_line, etc.
    description = db.Column(db.String(255), nullable=True)
    role_id = db.Column(db.Integer, db.ForeignKey('role.id', ondelete="CASCADE"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    def __repr__(self):
        return f"Permission('{self.name}', role='{self.role.name}')"

class UserPermission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    permission_id = db.Column(db.Integer, db.ForeignKey('permission.id', ondelete="CASCADE"), nullable=False)
    workspace_id = db.Column(db.Integer, db.ForeignKey('workspace.id', ondelete="CASCADE"), nullable=False)  # Add this line
    is_enabled = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    permission = db.relationship('Permission', backref='user_permissions', lazy=True)
    
    def __repr__(self):
        return f"UserPermission(user_id={self.user_id}, permission='{self.permission.name}', enabled={self.is_enabled})"

# Use string references to avoid circular imports with models_workspace.py

class WorkspaceMember(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey('workspace.id', ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    role_id = db.Column(db.Integer, db.ForeignKey('role.id', ondelete="CASCADE"), nullable=False)
    joined_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='workspaces', lazy=True)
    role = db.relationship('Role', backref='workspace_members', lazy=True)
    
    def __repr__(self):
        return f"WorkspaceMember(workspace_id={self.workspace_id}, user_id={self.user_id}, role='{self.role.name}')"

class Invitation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)
    token = db.Column(db.String(100), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))
    workspace_id = db.Column(db.Integer, db.ForeignKey('workspace.id', ondelete="CASCADE"), nullable=False)
    role_id = db.Column(db.Integer, db.ForeignKey('role.id', ondelete="CASCADE"), nullable=False)
    inviter_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, default=lambda: datetime.utcnow() + timedelta(hours=48))
    is_accepted = db.Column(db.Boolean, default=False)
    accepted_at = db.Column(db.DateTime, nullable=True)
    custom_message = db.Column(db.Text, nullable=True)
    custom_permissions = db.Column(db.Text, nullable=True)  # Comma-separated permission IDs
    
    # Relationships
    workspace = db.relationship('Workspace', backref='invitations', lazy=True)
    role = db.relationship('Role', backref='invitations', lazy=True)
    inviter = db.relationship('User', backref='sent_invitations', lazy=True)
    
    @property
    def is_expired(self):
        return datetime.utcnow() > self.expires_at
    
    @property
    def permission_ids(self):
        """Return list of permission IDs from custom_permissions string"""
        if not self.custom_permissions:
            return []
        return [int(pid) for pid in self.custom_permissions.split(',') if pid]
    
    def __repr__(self):
        return f"Invitation(email='{self.email}', workspace='{self.workspace.name}', role='{self.role.name}', expired={self.is_expired})"

class ActivityLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey('workspace.id', ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    target_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=True)  # User affected by the action
    action = db.Column(db.String(255), nullable=False)
    details = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    is_read = db.Column(db.Boolean, default=False)  # For notification system
    
    # Relationships
    workspace = db.relationship('Workspace', backref='activity_logs', lazy=True)
    user = db.relationship('User', foreign_keys=[user_id], backref='activity_logs', lazy=True)
    target_user = db.relationship('User', foreign_keys=[target_user_id], backref='targeted_activity_logs', lazy=True)
    
    def __repr__(self):
        return f"ActivityLog(workspace='{self.workspace.name}', user='{self.user.username}', action='{self.action}')"

class TeamNotification(db.Model):
    """Model for team-related notifications"""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)  # Recipient
    activity_log_id = db.Column(db.Integer, db.ForeignKey('activity_log.id', ondelete="CASCADE"), nullable=True)
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='notifications', lazy=True)
    activity_log = db.relationship('ActivityLog', backref='notifications', lazy=True)
    
    def __repr__(self):
        return f"TeamNotification(user_id={self.user_id}, is_read={self.is_read})"

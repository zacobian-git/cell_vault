from flask_login import UserMixin
from datetime import datetime
from core.db import db
import uuid

class Workspace(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    uuid = db.Column(db.String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    owner_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Define relationships with string references to avoid circular imports
    members = db.relationship('WorkspaceMember', backref='workspace', lazy=True, cascade="all, delete-orphan")
    owner = db.relationship('User', foreign_keys=[owner_id], backref='owned_workspaces', lazy=True)
    
    def __repr__(self):
        return f"Workspace('{self.name}', uuid='{self.uuid}')"
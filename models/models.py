from flask_login import UserMixin
from datetime import datetime
from core.db import db
# Avoid circular import
# from models_workspace import Workspace

class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(20), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(60), nullable=False)
    workspace_id = db.Column(db.String(36), unique=True, nullable=True)  # UUID for user workspace
    role = db.Column(db.String(20), default='researcher')  # admin, researcher, technician
    role_id = db.Column(db.Integer, db.ForeignKey('role.id'), nullable=False, default=2)  # Default to 'member' role (ID 2)
    date_joined = db.Column(db.DateTime, default=datetime.utcnow)
    is_email_verified = db.Column(db.Boolean, default=False)
    email_verified_at = db.Column(db.DateTime, nullable=True)
    google_id = db.Column(db.String(100), unique=True, nullable=True)  # For Google OAuth login
    profile_picture = db.Column(db.String(255), nullable=True)
    full_name = db.Column(db.String(100), nullable=True)
    company = db.Column(db.String(100), nullable=True)
    designation = db.Column(db.String(100), nullable=True)
    address = db.Column(db.Text, nullable=True)
    is_admin = db.Column(db.Boolean, default=False)  # Global admin flag
    
    # Relationships
    cell_lines = db.relationship('CellLine', backref='owner', lazy=True, cascade="all, delete-orphan")
    storage_locations = db.relationship('StorageLocation', backref='owner', lazy=True, cascade="all, delete-orphan")
    batches = db.relationship('Batch', backref='owner', lazy=True, cascade="all, delete-orphan")
    usage_logs = db.relationship('UsageLog', backref='user', lazy=True, cascade="all, delete-orphan")
    documents = db.relationship('Document', backref='owner', lazy=True, cascade="all, delete-orphan")
    protocols = db.relationship('Protocol', backref='owner', lazy=True, cascade="all, delete-orphan")
    # Workspace relationship is defined in the Workspace model
    # Team-related relationships are defined in models_team.py
    
    def has_permission(self, permission_name, workspace_id=None):
        """Check if user has a specific permission in a workspace"""
        if self.is_admin:
            return True
            
        # If no workspace specified, check all permissions
        if workspace_id is None:
            for user_perm in self.user_permissions:
                if user_perm.permission.name == permission_name and user_perm.is_enabled:
                    return True
        else:
            # Check for workspace-specific permissions
            from models_team import UserPermission, Permission
            permission = UserPermission.query.join(Permission).filter(
                UserPermission.user_id == self.id,
                UserPermission.workspace_id == workspace_id,
                Permission.name == permission_name,
                UserPermission.is_enabled == True
            ).first()
            
            if permission:
                return True
                
        return False
    
    def is_workspace_admin(self, workspace_id):
        """Check if user is admin of a specific workspace"""
        from models_team import WorkspaceMember
        
        if self.is_admin:
            return True
            
        member = WorkspaceMember.query.filter_by(
            workspace_id=workspace_id,
            user_id=self.id
        ).first()
        
        if member and member.role.name == 'admin':
            return True
            
        return False
    
    def __repr__(self):
        return f"User('{self.username}', '{self.email}', '{self.workspace_id}')"

class CellLine(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    source = db.Column(db.String(100), nullable=False)  # vendor, collaborator, self-derived
    species = db.Column(db.String(50), nullable=False)  # human, mouse, etc.
    cell_type = db.Column(db.String(100), nullable=False)  # epithelial, fibroblast, stem cell, etc.
    passage_number = db.Column(db.Integer, nullable=False)  # at registration
    growth_medium = db.Column(db.String(200), nullable=True)  # growth medium composition
    culture_conditions = db.Column(db.Text, nullable=True)  # temperature, CO2, etc.
    doubling_time = db.Column(db.String(50), nullable=True)  # cell doubling time
    genetic_modification = db.Column(db.Text, nullable=True)  # if any
    contamination_status = db.Column(db.String(20), nullable=False)  # not_tested, negative, positive
    # Additional Information fields
    description = db.Column(db.Text, nullable=True)  # general description
    special_properties = db.Column(db.Text, nullable=True)  # special characteristics
    applications = db.Column(db.Text, nullable=True)  # research applications
    date_created = db.Column(db.DateTime, default=datetime.utcnow)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    
    # Relationships
    storage_locations = db.relationship('StorageLocation', backref='cell_line', lazy=True, cascade="all, delete-orphan")
    batches = db.relationship('Batch', backref='cell_line', lazy=True, cascade="all, delete-orphan")
    usage_logs = db.relationship('UsageLog', backref='cell_line', lazy=True, cascade="all, delete-orphan")
    documents = db.relationship('Document', backref='cell_line', lazy=True, cascade="all, delete-orphan")
    
    def __repr__(self):
        return f"CellLine('{self.name}', '{self.species}', '{self.cell_type}')"

class StorageLocation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    room_number = db.Column(db.String(50), nullable=False)
    freezer_name = db.Column(db.String(100), nullable=False)
    rack_shelf_box = db.Column(db.String(100), nullable=False)
    vial_position = db.Column(db.String(20), nullable=False)  # e.g., A3, B2
    date_added = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    
    def __repr__(self):
        return f"StorageLocation('{self.freezer_name}', '{self.rack_shelf_box}', '{self.vial_position}')"

class Batch(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    batch_number = db.Column(db.String(50), nullable=False)
    thawing_date = db.Column(db.Date, nullable=True)
    expansion_details = db.Column(db.Text, nullable=True)
    cryopreservation_date = db.Column(db.Date, nullable=True)
    vial_count = db.Column(db.Integer, nullable=False)
    date_added = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    
    def __repr__(self):
        return f"Batch('{self.batch_number}', '{self.vial_count} vials')"

class UsageLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    purpose = db.Column(db.Text, nullable=False)
    vials_used = db.Column(db.Integer, nullable=False)
    notes = db.Column(db.Text, nullable=True)
    date = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    
    # Removed duplicate relationship to resolve conflict with User.usage_logs backref
    
    def __repr__(self):
        return f"UsageLog('{self.date}', '{self.vials_used} vials used')"

class Document(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    document_type = db.Column(db.String(50), nullable=False)  # STR authentication, mycoplasma test, etc.
    file_path = db.Column(db.String(255), nullable=True)
    description = db.Column(db.Text, nullable=True)
    upload_date = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete="CASCADE"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    
    def __repr__(self):
        return f"Document('{self.title}', '{self.document_type}')"

class Protocol(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100), nullable=False)
    protocol_type = db.Column(db.String(50), nullable=False)  # thawing, culturing, freezing, testing
    content = db.Column(db.Text, nullable=False)
    date_created = db.Column(db.DateTime, default=datetime.utcnow)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    
    def __repr__(self):
        return f"Protocol('{self.title}', '{self.protocol_type}')"


class OTPVerification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)
    otp = db.Column(db.String(10), nullable=False)
    purpose = db.Column(db.String(20), nullable=False)  # 'verification' or 'reset_password'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    
    def __repr__(self):
        return f"OTPVerification('{self.email}', '{self.purpose}', '{self.otp}')"
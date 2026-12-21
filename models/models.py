import hashlib
from datetime import datetime, timedelta
from flask_login import UserMixin
from core.db import db
import uuid

SUPER_ADMIN_ROLE = 'super_admin'


# ---------------------------------------------------------------------------
# Role & Permission
# ---------------------------------------------------------------------------

class Role(db.Model):
    __tablename__ = 'role'

    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(50), unique=True, nullable=False)
    description = db.Column(db.String(255), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)

    permissions      = db.relationship('Permission',      backref='role', lazy=True, cascade='all, delete-orphan')
    users            = db.relationship('User',            backref='role_info', lazy=True)
    workspace_members = db.relationship('WorkspaceMember', backref='role', lazy=True)
    invitations      = db.relationship('Invitation',      backref='role', lazy=True)

    def __repr__(self):
        return f"<Role {self.name}>"


class Permission(db.Model):
    __tablename__ = 'permission'

    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(50),  nullable=False)
    description = db.Column(db.String(255), nullable=True)
    role_id     = db.Column(db.Integer, db.ForeignKey('role.id', ondelete='CASCADE'), nullable=False)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)

    user_permissions = db.relationship('UserPermission', backref='permission', lazy=True)

    def __repr__(self):
        return f"<Permission {self.name}>"


class UserPermission(db.Model):
    __tablename__ = 'user_permission'

    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey('user.id',       ondelete='CASCADE'), nullable=False)
    permission_id = db.Column(db.Integer, db.ForeignKey('permission.id', ondelete='CASCADE'), nullable=False)
    workspace_id  = db.Column(db.Integer, db.ForeignKey('workspace.id',  ondelete='CASCADE'), nullable=False)
    is_enabled    = db.Column(db.Boolean, default=True)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at    = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self):
        return f"<UserPermission user={self.user_id} perm={self.permission_id}>"


# ---------------------------------------------------------------------------
# User
# ---------------------------------------------------------------------------

class User(db.Model, UserMixin):
    __tablename__ = 'user'

    id                = db.Column(db.Integer, primary_key=True)
    username          = db.Column(db.String(20),  unique=True, nullable=False)
    email             = db.Column(db.String(120), unique=True, nullable=False)
    password          = db.Column(db.String(255), nullable=False)
    workspace_id      = db.Column(db.String(36),  unique=True, nullable=True)
    role              = db.Column(db.String(20),  default='member')
    role_id           = db.Column(db.Integer, db.ForeignKey('role.id'), nullable=True)
    date_joined       = db.Column(db.DateTime, default=datetime.utcnow)
    is_email_verified = db.Column(db.Boolean, default=False)
    email_verified_at = db.Column(db.DateTime, nullable=True)
    google_id         = db.Column(db.String(100), unique=True, nullable=True)
    profile_picture   = db.Column(db.String(255), nullable=True)
    full_name         = db.Column(db.String(100), nullable=True)
    company           = db.Column(db.String(100), nullable=True)
    designation       = db.Column(db.String(100), nullable=True)
    address           = db.Column(db.Text, nullable=True)
    is_admin          = db.Column(db.Boolean, default=False)
    # Platform control (super admin) - see core/superadmin.py
    is_banned           = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    banned_reason       = db.Column(db.String(255), nullable=True)
    last_login_at       = db.Column(db.DateTime, nullable=True)
    must_reset_password = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    totp_secret         = db.Column(db.String(64), nullable=True)    # set = 2FA on (super admins only)
    cell_line_limit     = db.Column(db.Integer, nullable=True)       # None = the plan's limit, 0 = unlimited

    # Relationships
    cell_lines        = db.relationship('CellLine',         backref='owner',  lazy=True, cascade='all, delete-orphan')
    storage_locations = db.relationship('StorageLocation',  backref='owner',  lazy=True, cascade='all, delete-orphan')
    batches           = db.relationship('Batch',            backref='owner',  lazy=True, cascade='all, delete-orphan')
    usage_logs        = db.relationship('UsageLog',         backref='user',   lazy=True, cascade='all, delete-orphan')
    documents         = db.relationship('Document',         backref='owner',  lazy=True, cascade='all, delete-orphan')
    protocols         = db.relationship('Protocol',         backref='owner',  lazy=True, cascade='all, delete-orphan')
    cultures          = db.relationship('Culture',          backref='user',   lazy=True)
    owned_workspaces  = db.relationship('Workspace', foreign_keys='Workspace.owner_id', backref='owner', lazy=True)
    workspaces        = db.relationship('WorkspaceMember',  backref='user',   lazy=True)
    sent_invitations  = db.relationship('Invitation', foreign_keys='Invitation.inviter_id', backref='inviter', lazy=True)
    notifications     = db.relationship('TeamNotification', backref='user',   lazy=True)
    activity_logs     = db.relationship('ActivityLog', foreign_keys='ActivityLog.user_id',        backref='user',        lazy=True)
    targeted_activity = db.relationship('ActivityLog', foreign_keys='ActivityLog.target_user_id', backref='target_user', lazy=True)
    shared_cell_lines = db.relationship('SharedCellLineData', foreign_keys='SharedCellLineData.admin_id',  backref='admin',  lazy=True)
    received_cell_lines = db.relationship('SharedCellLineData', foreign_keys='SharedCellLineData.member_id', backref='member', lazy=True)

    def session_stamp(self):
        """Changes whenever the password changes, so old sessions and remember-me cookies stop working."""
        return hashlib.sha256((self.password or '').encode()).hexdigest()[:16]

    def get_id(self):
        return f'{self.id}:{self.session_stamp()}'

    @property
    def is_super_admin(self):
        """Platform operator: belongs to no workspace and is created only by `flask create-superadmin`."""
        return self.role == SUPER_ADMIN_ROLE

    def is_workspace_admin(self, workspace_id):
        if self.is_admin:
            return True
        member = WorkspaceMember.query.filter_by(workspace_id=workspace_id, user_id=self.id).first()
        return member and member.role.name == 'admin'

    def has_permission(self, permission_name, workspace_id=None):
        if self.is_admin:
            return True
        query = UserPermission.query.join(Permission).filter(
            UserPermission.user_id == self.id,
            Permission.name == permission_name,
            UserPermission.is_enabled == True
        )
        if workspace_id:
            query = query.filter(UserPermission.workspace_id == workspace_id)
        return query.first() is not None

    def __repr__(self):
        return f"<User {self.username}>"


# ---------------------------------------------------------------------------
# Workspace
# ---------------------------------------------------------------------------

class Workspace(db.Model):
    __tablename__ = 'workspace'

    id          = db.Column(db.Integer, primary_key=True)
    uuid        = db.Column(db.String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))
    name        = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    owner_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # Set by a super admin. A suspended workspace blocks its owner; a deleted one is hidden (soft delete).
    is_active        = db.Column(db.Boolean, default=True, nullable=False, server_default='1')
    suspended_reason = db.Column(db.String(255), nullable=True)
    deleted_at       = db.Column(db.DateTime, nullable=True)

    members       = db.relationship('WorkspaceMember', backref='workspace', lazy=True, cascade='all, delete-orphan')
    invitations   = db.relationship('Invitation',      backref='workspace', lazy=True, cascade='all, delete-orphan')
    activity_logs = db.relationship('ActivityLog',     backref='workspace', lazy=True, cascade='all, delete-orphan')

    def __repr__(self):
        return f"<Workspace {self.name}>"


class WorkspaceMember(db.Model):
    __tablename__ = 'workspace_member'

    id           = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey('workspace.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False, index=True)
    role_id      = db.Column(db.Integer, db.ForeignKey('role.id',      ondelete='CASCADE'), nullable=False)
    joined_at    = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<WorkspaceMember workspace={self.workspace_id} user={self.user_id}>"


class Invitation(db.Model):
    __tablename__ = 'invitation'

    id                 = db.Column(db.Integer, primary_key=True)
    email              = db.Column(db.String(120), nullable=False)
    token              = db.Column(db.String(100), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))
    workspace_id       = db.Column(db.Integer, db.ForeignKey('workspace.id', ondelete='CASCADE'), nullable=False)
    role_id            = db.Column(db.Integer, db.ForeignKey('role.id',      ondelete='CASCADE'), nullable=False)
    inviter_id         = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False)
    created_at         = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at         = db.Column(db.DateTime, default=lambda: datetime.utcnow() + timedelta(hours=48))
    is_accepted        = db.Column(db.Boolean,  default=False)
    accepted_at        = db.Column(db.DateTime, nullable=True)
    custom_message     = db.Column(db.Text,     nullable=True)
    custom_permissions = db.Column(db.Text,     nullable=True)

    @property
    def is_expired(self):
        return datetime.utcnow() > self.expires_at

    @property
    def permission_ids(self):
        """Legacy format: comma-separated Permission ids granted on top of the role."""
        if not self.custom_permissions or self.custom_permissions.startswith('names:'):
            return []
        return [int(p) for p in self.custom_permissions.split(',') if p.strip().isdigit()]

    @property
    def permission_names(self):
        """Current format ('names:a,b,c'): the exact permission set chosen by the admin, or None."""
        if self.custom_permissions and self.custom_permissions.startswith('names:'):
            return [n for n in self.custom_permissions[6:].split(',') if n]
        return None

    def __repr__(self):
        return f"<Invitation {self.email} workspace={self.workspace_id}>"


# ---------------------------------------------------------------------------
# Cell Line & related
# ---------------------------------------------------------------------------

class CellLine(db.Model):
    __tablename__ = 'cell_line'

    id                   = db.Column(db.Integer, primary_key=True)
    name                 = db.Column(db.String(100), nullable=False)
    source               = db.Column(db.String(100), nullable=False)
    species              = db.Column(db.String(50),  nullable=False)
    cell_type            = db.Column(db.String(100), nullable=False)
    passage_number       = db.Column(db.Integer,     nullable=False)
    growth_medium        = db.Column(db.String(200), nullable=True)
    culture_conditions   = db.Column(db.Text,        nullable=True)
    doubling_time        = db.Column(db.String(50),  nullable=True)
    genetic_modification = db.Column(db.Text,        nullable=True)
    contamination_status = db.Column(db.String(20),  nullable=False)
    description          = db.Column(db.Text,        nullable=True)
    special_properties   = db.Column(db.Text,        nullable=True)
    applications         = db.Column(db.Text,        nullable=True)
    date_created         = db.Column(db.DateTime, default=datetime.utcnow)
    user_id              = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)

    storage_locations = db.relationship('StorageLocation', backref='cell_line', lazy=True, cascade='all, delete-orphan')
    batches           = db.relationship('Batch',           backref='cell_line', lazy=True, cascade='all, delete-orphan')
    usage_logs        = db.relationship('UsageLog',        backref='cell_line', lazy=True, cascade='all, delete-orphan')
    documents         = db.relationship('Document',        backref='cell_line', lazy=True, cascade='all, delete-orphan')
    cultures          = db.relationship('Culture',         backref='cell_line', lazy=True)
    shared_data       = db.relationship('SharedCellLineData', backref='cell_line', lazy=True)

    def __repr__(self):
        return f"<CellLine {self.name}>"


class StorageLocation(db.Model):
    __tablename__ = 'storage_location'

    id            = db.Column(db.Integer, primary_key=True)
    room_number   = db.Column(db.String(50),  nullable=False)
    freezer_name  = db.Column(db.String(100), nullable=False)
    rack_shelf_box = db.Column(db.String(100), nullable=False)
    vial_position = db.Column(db.String(20),  nullable=False)
    date_added    = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id  = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id       = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False, index=True)

    def __repr__(self):
        return f"<StorageLocation {self.freezer_name} {self.vial_position}>"


class StorageBox(db.Model):
    """A physical freezer box and its grid size. Boxes without a row here are standard 9 × 9."""
    __tablename__ = 'storage_box'

    id             = db.Column(db.Integer, primary_key=True)
    room_number    = db.Column(db.String(50),  nullable=False)
    freezer_name   = db.Column(db.String(100), nullable=False)
    rack_shelf_box = db.Column(db.String(100), nullable=False)
    rows           = db.Column(db.Integer, nullable=False, default=9)
    cols           = db.Column(db.Integer, nullable=False, default=9)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    user_id        = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)

    def __repr__(self):
        return f"<StorageBox {self.freezer_name} {self.rack_shelf_box} {self.rows}x{self.cols}>"


class StoragePlace(db.Model):
    """A saved room, freezer (inside a room) or rack (inside a freezer), offered in the storage dropdowns."""
    __tablename__ = 'storage_place'

    id         = db.Column(db.Integer, primary_key=True)
    kind       = db.Column(db.String(10),  nullable=False)       # 'room' | 'freezer' | 'rack'
    name       = db.Column(db.String(100), nullable=False)
    room       = db.Column(db.String(50),  nullable=True)        # parent room (freezer, rack)
    freezer    = db.Column(db.String(100), nullable=True)        # parent freezer (rack)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)

    def __repr__(self):
        return f"<StoragePlace {self.kind} {self.name}>"


class Batch(db.Model):
    __tablename__ = 'batch'

    id                   = db.Column(db.Integer, primary_key=True)
    batch_number         = db.Column(db.String(50), nullable=False)
    thawing_date         = db.Column(db.Date,   nullable=True)
    expansion_details    = db.Column(db.Text,   nullable=True)
    cryopreservation_date = db.Column(db.Date,  nullable=True)
    vial_count           = db.Column(db.Integer, nullable=False)
    date_added           = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id         = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id              = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False)

    def __repr__(self):
        return f"<Batch {self.batch_number}>"


class UsageLog(db.Model):
    __tablename__ = 'usage_log'

    id           = db.Column(db.Integer, primary_key=True)
    purpose      = db.Column(db.Text,    nullable=False)
    vials_used   = db.Column(db.Integer, nullable=False)
    notes        = db.Column(db.Text,    nullable=True)
    date         = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False)

    def __repr__(self):
        return f"<UsageLog {self.vials_used} vials on {self.date}>"


class Document(db.Model):
    __tablename__ = 'document'

    id            = db.Column(db.Integer, primary_key=True)
    title         = db.Column(db.String(100), nullable=False)
    document_type = db.Column(db.String(50),  nullable=False)
    file_path     = db.Column(db.String(255), nullable=True)
    description   = db.Column(db.Text,        nullable=True)
    upload_date   = db.Column(db.DateTime, default=datetime.utcnow)
    cell_line_id  = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id       = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False)

    def __repr__(self):
        return f"<Document {self.title}>"


class Protocol(db.Model):
    __tablename__ = 'protocol'

    id            = db.Column(db.Integer, primary_key=True)
    title         = db.Column(db.String(100), nullable=False)
    protocol_type = db.Column(db.String(50),  nullable=False)
    content       = db.Column(db.Text, nullable=False)
    date_created  = db.Column(db.DateTime, default=datetime.utcnow)
    last_updated  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user_id       = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)

    def __repr__(self):
        return f"<Protocol {self.title}>"


# ---------------------------------------------------------------------------
# Culture tracking
# ---------------------------------------------------------------------------

class Culture(db.Model):
    __tablename__ = 'culture'

    id                 = db.Column(db.Integer, primary_key=True)
    cell_line_id       = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False, index=True)
    start_date         = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    seeding_density    = db.Column(db.String(100), nullable=False)
    flask_type         = db.Column(db.String(100), nullable=False)
    flask_size         = db.Column(db.String(50),  nullable=False)
    media_composition  = db.Column(db.Text,        nullable=False)
    initial_confluency = db.Column(db.String(50),  nullable=True)
    co2_conditions     = db.Column(db.String(50),  nullable=False)
    temperature        = db.Column(db.String(50),  nullable=False)
    notes              = db.Column(db.Text,        nullable=True)
    user_id            = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    is_active          = db.Column(db.Boolean, default=True)
    date_created       = db.Column(db.DateTime, default=datetime.utcnow)
    # The next planned look at the flask, and the email reminder for it
    next_observation   = db.Column(db.DateTime, nullable=True)
    reminder_email     = db.Column(db.Boolean, nullable=False, default=True)
    reminder_sent_for  = db.Column(db.DateTime, nullable=True)   # the next_observation a reminder already went out for

    observations  = db.relationship('CultureObservation', backref='culture', lazy=True, cascade='all, delete-orphan')
    passaging_logs = db.relationship('PassagingLog',      backref='culture', lazy=True, cascade='all, delete-orphan')
    cryo_logs     = db.relationship('CryoThawLog',        backref='culture', lazy=True, cascade='all, delete-orphan')

    def __repr__(self):
        return f"<Culture cell_line={self.cell_line_id} active={self.is_active}>"


class CultureObservation(db.Model):
    __tablename__ = 'culture_observation'

    id                 = db.Column(db.Integer, primary_key=True)
    culture_id         = db.Column(db.Integer, db.ForeignKey('culture.id', ondelete='CASCADE'), nullable=False, index=True)
    observation_date   = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    morphology         = db.Column(db.Text,        nullable=True)
    cell_count         = db.Column(db.String(100), nullable=True)
    viability          = db.Column(db.String(50),  nullable=True)
    confluency         = db.Column(db.String(50),  nullable=True)
    media_change       = db.Column(db.Boolean, default=False)
    media_composition  = db.Column(db.Text,        nullable=True)
    media_change_date  = db.Column(db.DateTime,    nullable=True)
    next_observation   = db.Column(db.DateTime,    nullable=True)
    notes              = db.Column(db.Text,        nullable=True)
    user_id            = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    date_created       = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref='culture_observations', lazy=True)

    def __repr__(self):
        return f"<CultureObservation culture={self.culture_id} date={self.observation_date}>"


class PassagingLog(db.Model):
    __tablename__ = 'passaging_log'

    id                   = db.Column(db.Integer, primary_key=True)
    culture_id           = db.Column(db.Integer, db.ForeignKey('culture.id', ondelete='CASCADE'), nullable=False, index=True)
    passage_date         = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    trypsinization_volume = db.Column(db.String(50),  nullable=True)
    split_ratio          = db.Column(db.String(50),   nullable=False)
    new_passage_number   = db.Column(db.Integer,      nullable=False)
    notes                = db.Column(db.Text,         nullable=True)
    user_id              = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    date_created         = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref='passaging_logs', lazy=True)

    def __repr__(self):
        return f"<PassagingLog culture={self.culture_id} passage={self.new_passage_number}>"


class CryoThawLog(db.Model):
    __tablename__ = 'cryo_thaw_log'

    id               = db.Column(db.Integer, primary_key=True)
    culture_id       = db.Column(db.Integer, db.ForeignKey('culture.id', ondelete='CASCADE'), nullable=False, index=True)
    log_date         = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    log_type         = db.Column(db.String(20),  nullable=False)  # 'freezing' or 'thawing'
    vial_id          = db.Column(db.String(100), nullable=False)
    cell_density     = db.Column(db.String(100), nullable=True)
    freezing_media   = db.Column(db.Text,        nullable=True)
    storage_location = db.Column(db.String(255), nullable=True)
    notes            = db.Column(db.Text,        nullable=True)
    user_id          = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    date_created     = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref='cryo_thaw_logs', lazy=True)

    def __repr__(self):
        return f"<CryoThawLog {self.log_type} culture={self.culture_id}>"


# ---------------------------------------------------------------------------
# Shared data
# ---------------------------------------------------------------------------

class SharedCellLineData(db.Model):
    __tablename__ = 'shared_cell_line_data'

    id            = db.Column(db.Integer, primary_key=True)
    admin_id      = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False)
    member_id     = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False)
    cell_line_id  = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False)
    notes         = db.Column(db.Text,     nullable=True)
    shared_at     = db.Column(db.DateTime, default=datetime.utcnow)
    last_viewed_at = db.Column(db.DateTime, nullable=True)
    view_count    = db.Column(db.Integer,  default=0)

    def __repr__(self):
        return f"<SharedCellLineData admin={self.admin_id} member={self.member_id}>"


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

class OTPVerification(db.Model):
    __tablename__ = 'otp_verification'

    id         = db.Column(db.Integer, primary_key=True)
    email      = db.Column(db.String(120), nullable=False)
    otp        = db.Column(db.String(10),  nullable=False)
    purpose    = db.Column(db.String(20),  nullable=False)  # 'verification' or 'reset_password'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    attempts   = db.Column(db.Integer, default=0, nullable=False, server_default='0')   # wrong guesses on this code

    def __repr__(self):
        return f"<OTPVerification {self.email} {self.purpose}>"


# ---------------------------------------------------------------------------
# Activity & Notifications
# ---------------------------------------------------------------------------

class ActivityLog(db.Model):
    __tablename__ = 'activity_log'

    id             = db.Column(db.Integer, primary_key=True)
    workspace_id   = db.Column(db.Integer, db.ForeignKey('workspace.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id        = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=False)
    target_user_id = db.Column(db.Integer, db.ForeignKey('user.id',      ondelete='CASCADE'), nullable=True)
    action         = db.Column(db.String(255), nullable=False)
    details        = db.Column(db.Text,        nullable=True)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    is_read        = db.Column(db.Boolean,  default=False)

    notifications = db.relationship('TeamNotification', backref='activity_log', lazy=True)

    def __repr__(self):
        return f"<ActivityLog workspace={self.workspace_id} action={self.action}>"


class TeamNotification(db.Model):
    __tablename__ = 'team_notification'

    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey('user.id',       ondelete='CASCADE'), nullable=False, index=True)
    activity_log_id = db.Column(db.Integer, db.ForeignKey('activity_log.id', ondelete='CASCADE'), nullable=True)
    message         = db.Column(db.Text,    nullable=False)
    is_read         = db.Column(db.Boolean, default=False)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<TeamNotification user={self.user_id} read={self.is_read}>"


# ---------------------------------------------------------------------------
# Plans and payments
# ---------------------------------------------------------------------------

class Subscription(db.Model):
    """The paid plan of one account. No row (or an expired one) means the free Bench plan."""
    __tablename__ = 'subscription'

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), unique=True, nullable=False)
    plan       = db.Column(db.String(20), nullable=False, default='bench')   # 'bench' | 'lab' | 'core'
    expires_at = db.Column(db.DateTime, nullable=True)                       # None = never expires
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    status       = db.Column(db.String(20), nullable=False, default='active', server_default='active')  # active | cancelled | past_due
    cancelled_at = db.Column(db.DateTime, nullable=True)
    # A plan bought to start when the current one ends. next_ends_at stays empty while an automatic renewal
    # that starts later waits for its first charge.
    next_plan      = db.Column(db.String(20), nullable=True)
    next_starts_at = db.Column(db.DateTime, nullable=True)
    next_ends_at   = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', backref=db.backref('subscription', uselist=False, cascade='all, delete-orphan'))

    def __repr__(self):
        return f"<Subscription user={self.user_id} plan={self.plan} until={self.expires_at}>"


class Payment(db.Model):
    """One Razorpay order and, once paid, the payment that settled it."""
    __tablename__ = 'payment'

    id                  = db.Column(db.Integer, primary_key=True)
    user_id             = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    plan                = db.Column(db.String(20), nullable=False)
    period              = db.Column(db.String(10), nullable=False)          # 'month' | 'year'
    currency            = db.Column(db.String(3),  nullable=False)          # 'INR' | 'USD'
    amount              = db.Column(db.Integer,    nullable=False)          # smallest unit: paise / cents
    status              = db.Column(db.String(20), nullable=False, default='created')   # created | paid | failed
    razorpay_order_id   = db.Column(db.String(64), unique=True, nullable=False)
    razorpay_payment_id = db.Column(db.String(64), unique=True, nullable=True)
    created_at          = db.Column(db.DateTime, default=datetime.utcnow)
    paid_at             = db.Column(db.DateTime, nullable=True)
    plan_starts_at      = db.Column(db.DateTime, nullable=True)
    plan_ends_at        = db.Column(db.DateTime, nullable=True)
    subtotal            = db.Column(db.Integer, nullable=True)             # before GST, smallest unit
    tax                 = db.Column(db.Integer, nullable=False, default=0)  # GST, smallest unit (0 for USD)
    razorpay_subscription_id = db.Column(db.String(64), nullable=True, index=True)   # set for auto-renew charges
    invoice_number      = db.Column(db.String(30), unique=True, nullable=True)
    invoice_data        = db.Column(db.Text, nullable=True)   # JSON snapshot of seller, buyer and tax split at issue
    offer_id            = db.Column(db.Integer, db.ForeignKey('offer.id', ondelete='SET NULL'), nullable=True)
    starts_later        = db.Column(db.Boolean, nullable=False, default=False)   # starts when the current plan ends
    carried_value       = db.Column(db.Integer, nullable=False, default=0)       # value of old-plan time added, same unit

    offer = db.relationship('Offer')
    user = db.relationship('User', backref=db.backref('payments', lazy=True, cascade='all, delete-orphan'))

    def __repr__(self):
        return f"<Payment {self.razorpay_order_id} {self.plan}/{self.period} {self.status}>"


class UsageLogPosition(db.Model):
    """A freezer position a usage log emptied, kept so deleting the log can put the tube back."""
    __tablename__ = 'usage_log_position'

    id             = db.Column(db.Integer, primary_key=True)
    usage_log_id   = db.Column(db.Integer, db.ForeignKey('usage_log.id', ondelete='CASCADE'), nullable=False, index=True)
    room_number    = db.Column(db.String(50),  nullable=False)
    freezer_name   = db.Column(db.String(100), nullable=False)
    rack_shelf_box = db.Column(db.String(100), nullable=False)
    vial_position  = db.Column(db.String(20),  nullable=False)

    usage_log = db.relationship('UsageLog', backref=db.backref('positions', lazy=True, cascade='all, delete-orphan'))

    @property
    def label(self):
        return f'{self.vial_position} · {self.rack_shelf_box} · {self.freezer_name}'


class CellLineParent(db.Model):
    """Where a line came from: one parent per line (a subclone, knockout, transduced line… of another line).
    A table of its own because create_all() adds tables but never columns to existing ones."""
    __tablename__ = 'cell_line_parent'

    id           = db.Column(db.Integer, primary_key=True)
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False, unique=True)
    parent_id    = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete='CASCADE'), nullable=False, index=True)
    relation     = db.Column(db.String(30), nullable=False, default='derived')
    note         = db.Column(db.String(200), nullable=True)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)

    child  = db.relationship('CellLine', foreign_keys=[cell_line_id])
    parent = db.relationship('CellLine', foreign_keys=[parent_id])


class FreezerUnit(db.Model):
    """A freezer, fridge or liquid-nitrogen tank whose temperature or LN2 level the lab logs.
    Belongs to a lab (the workspace owner); named like the freezers in storage positions."""
    __tablename__ = 'freezer_unit'
    __table_args__ = (db.UniqueConstraint('owner_id', 'room_number', 'freezer_name', name='uq_freezer_unit'),)

    id               = db.Column(db.Integer, primary_key=True)
    owner_id         = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    room_number      = db.Column(db.String(50),  nullable=False)
    freezer_name     = db.Column(db.String(100), nullable=False)
    kind             = db.Column(db.String(10),  nullable=False, default='m80')   # m80 | m20 | ln2 | fridge | other
    temp_max         = db.Column(db.Float, nullable=True)     # alarm when warmer than this (°C)
    ln2_min          = db.Column(db.Float, nullable=True)     # alarm when the LN2 level drops below this
    ln2_unit         = db.Column(db.String(4), nullable=False, default='%')    # % | cm
    check_every_days = db.Column(db.Integer, nullable=False, default=7)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)

    readings = db.relationship('FreezerReading', backref='unit', lazy='dynamic', cascade='all, delete-orphan',
                               order_by='FreezerReading.recorded_at.desc()')


class FreezerReading(db.Model):
    __tablename__ = 'freezer_reading'

    id           = db.Column(db.Integer, primary_key=True)
    unit_id      = db.Column(db.Integer, db.ForeignKey('freezer_unit.id', ondelete='CASCADE'), nullable=False, index=True)
    recorded_at  = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    temperature  = db.Column(db.Float, nullable=True)
    ln2_level    = db.Column(db.Float, nullable=True)
    note         = db.Column(db.String(200), nullable=True)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)


class BillingProfile(db.Model):
    """Who invoices are made out to. GSTIN is optional (for businesses that claim input tax credit)."""
    __tablename__ = 'billing_profile'

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), unique=True, nullable=False)
    legal_name = db.Column(db.String(150), nullable=True)
    gstin      = db.Column(db.String(15),  nullable=True)
    address    = db.Column(db.String(300), nullable=True)
    state_code = db.Column(db.String(2),   nullable=True)    # GST state code, e.g. '29' Karnataka
    country    = db.Column(db.String(60),  nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PlanTrial(db.Model):
    """The one free trial an account gets."""
    __tablename__ = 'plan_trial'

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), unique=True, nullable=False)
    plan       = db.Column(db.String(20), nullable=False)
    started_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    ends_at    = db.Column(db.DateTime, nullable=False)


class AutoRenewal(db.Model):
    """A Razorpay subscription that charges the customer every period until they turn it off."""
    __tablename__ = 'auto_renewal'

    id                       = db.Column(db.Integer, primary_key=True)
    user_id                  = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    plan                     = db.Column(db.String(20), nullable=False)
    period                   = db.Column(db.String(10), nullable=False)
    currency                 = db.Column(db.String(3),  nullable=False)
    subtotal                 = db.Column(db.Integer, nullable=False)
    tax                      = db.Column(db.Integer, nullable=False, default=0)
    amount                   = db.Column(db.Integer, nullable=False)   # charged each period, incl. GST
    razorpay_subscription_id = db.Column(db.String(64), unique=True, nullable=False)
    status                   = db.Column(db.String(20), nullable=False, default='created')  # created|active|halted|cancelled|completed
    created_at               = db.Column(db.DateTime, default=datetime.utcnow)
    cancelled_at             = db.Column(db.DateTime, nullable=True)
    offer_id                 = db.Column(db.Integer, db.ForeignKey('offer.id', ondelete='SET NULL'), nullable=True)
    starts_at                = db.Column(db.DateTime, nullable=True)   # set when it starts after the current plan


class RazorpayPlanRef(db.Model):
    """Razorpay needs a 'plan' object per price for subscriptions; made on first use and reused."""
    __tablename__ = 'razorpay_plan_ref'
    __table_args__ = (db.UniqueConstraint('plan', 'period', 'currency', 'amount', name='uq_razorpay_plan_ref'),)

    id               = db.Column(db.Integer, primary_key=True)
    plan             = db.Column(db.String(20), nullable=False)
    period           = db.Column(db.String(10), nullable=False)
    currency         = db.Column(db.String(3),  nullable=False)
    amount           = db.Column(db.Integer, nullable=False)
    razorpay_plan_id = db.Column(db.String(64), nullable=False)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)


class PlatformSetting(db.Model):
    """One platform-wide setting changed from the super admin console (see core/platform_settings.py)."""
    __tablename__ = 'platform_setting'

    key        = db.Column(db.String(50), primary_key=True)
    value      = db.Column(db.Text, nullable=False)            # JSON
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FeatureOverride(db.Model):
    """A feature switched on or off for one account, whatever its plan says."""
    __tablename__ = 'feature_override'
    __table_args__ = (db.UniqueConstraint('user_id', 'feature', name='uq_feature_override'),)

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    feature    = db.Column(db.String(30), nullable=False)
    enabled    = db.Column(db.Boolean, nullable=False)
    expires_at = db.Column(db.DateTime, nullable=True)         # None = until changed


class Offer(db.Model):
    """A percentage discount, for everyone or for chosen accounts. Applied automatically at checkout."""
    __tablename__ = 'offer'

    id         = db.Column(db.Integer, primary_key=True)
    title      = db.Column(db.String(100), nullable=False)
    percent    = db.Column(db.Integer, nullable=False)
    plan       = db.Column(db.String(20), nullable=True)       # None = any paid plan
    period     = db.Column(db.String(10), nullable=True)       # None = monthly and yearly
    recurring  = db.Column(db.Boolean, nullable=False, default=False)   # False = one payment per account
    everyone   = db.Column(db.Boolean, nullable=False, default=False)   # False = only the recipients
    max_users  = db.Column(db.Integer, nullable=True)          # how many accounts may use it
    ends_at    = db.Column(db.DateTime, nullable=True)
    is_active  = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    recipients = db.relationship('OfferRecipient', backref='offer', cascade='all, delete-orphan')

    @property
    def last_day(self):
        """ends_at is the midnight after the last day; this is the day to show."""
        return self.ends_at - timedelta(days=1) if self.ends_at else None


class OfferRecipient(db.Model):
    __tablename__ = 'offer_recipient'
    __table_args__ = (db.UniqueConstraint('offer_id', 'user_id', name='uq_offer_recipient'),)

    id       = db.Column(db.Integer, primary_key=True)
    offer_id = db.Column(db.Integer, db.ForeignKey('offer.id', ondelete='CASCADE'), nullable=False)
    user_id  = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)

    user = db.relationship('User')


class AuditLog(db.Model):
    """Every action a super admin takes. Rows are never edited or deleted by the app."""
    __tablename__ = 'audit_log'

    id          = db.Column(db.Integer, primary_key=True)
    actor_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True, index=True)
    action      = db.Column(db.String(50), nullable=False, index=True)
    target_type = db.Column(db.String(30), nullable=True)      # 'user' | 'workspace' | 'subscription'
    target_id   = db.Column(db.Integer, nullable=True)
    details     = db.Column(db.Text, nullable=True)            # JSON
    ip_address  = db.Column(db.String(45), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    actor = db.relationship('User', foreign_keys=[actor_id])

    def __repr__(self):
        return f"<AuditLog {self.action} {self.target_type}={self.target_id}>"


class InvoiceCounter(db.Model):
    """Sequential invoice numbers per Indian financial year (April-March), as GST rules require."""
    __tablename__ = 'invoice_counter'

    id   = db.Column(db.Integer, primary_key=True)
    year = db.Column(db.String(7), unique=True, nullable=False)   # '2026-27'
    last = db.Column(db.Integer, nullable=False, default=0)


class Feedback(db.Model):
    """A message from a signed-in user: a bug, an idea, a question. Answered from the super admin console."""
    __tablename__ = 'feedback'

    id          = db.Column(db.Integer, primary_key=True)
    user_id     = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    category    = db.Column(db.String(20), nullable=False, default='other')   # bug | idea | question | other
    subject     = db.Column(db.String(150), nullable=False)
    message     = db.Column(db.Text, nullable=False)
    rating      = db.Column(db.Integer, nullable=True)                         # 1-5, optional
    page        = db.Column(db.String(255), nullable=True)                     # where they were when they wrote it
    status      = db.Column(db.String(20), nullable=False, default='new', index=True)   # new | in_progress | resolved
    reply       = db.Column(db.Text, nullable=True)
    replied_at  = db.Column(db.DateTime, nullable=True)
    replied_by  = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    user = db.relationship('User', foreign_keys=[user_id], backref=db.backref('feedback', lazy=True, cascade='all, delete-orphan'))

    def __repr__(self):
        return f"<Feedback {self.category} user={self.user_id} {self.status}>"


# ---------------------------------------------------------------------------
# Community (see docs/COMMUNITY_PLAN.md): public pages per cell line, tips, questions and answers.
# Nothing here is generated from a lab's inventory; every row is something a person wrote on purpose.
# ---------------------------------------------------------------------------

class CommunityLine(db.Model):
    """One public page per common cell line. Aliases let 'HEK-293', 'hek293' and 'HEK 293' land on the same page."""
    __tablename__ = 'community_line'

    id             = db.Column(db.Integer, primary_key=True)
    slug           = db.Column(db.String(60), unique=True, nullable=False)
    name           = db.Column(db.String(80), nullable=False)
    aliases        = db.Column(db.Text, nullable=True)            # comma separated, as people write them
    species        = db.Column(db.String(60), nullable=True)
    tissue         = db.Column(db.String(120), nullable=True)
    cellosaurus_id = db.Column(db.String(20), nullable=True)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    def __repr__(self):
        return f"<CommunityLine {self.slug}>"


class PublicProfile(db.Model):
    """How a person appears in Community: their name and institution, or a handle they chose. Never their email."""
    __tablename__ = 'public_profile'

    user_id      = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True)
    display_name = db.Column(db.String(60), nullable=False)
    institution  = db.Column(db.String(100), nullable=True)
    anonymous    = db.Column(db.Boolean, default=False, nullable=False)
    verified     = db.Column(db.Boolean, default=False, nullable=False)   # "Verified lab" badge, stage 4
    created_at   = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    guidelines_accepted_at = db.Column(db.DateTime, nullable=True)       # must be set before posting
    muted_until  = db.Column(db.DateTime, nullable=True)                  # can read but not post until then
    mute_reason  = db.Column(db.String(255), nullable=True)

    user = db.relationship('User', backref=db.backref('public_profile', uselist=False, lazy=True,
                                                      cascade='all, delete-orphan'))


class CommunityPost(db.Model):
    """A question, a tip or an answer. Hidden posts stay in the table so moderation can be undone."""
    __tablename__ = 'community_post'

    id                 = db.Column(db.Integer, primary_key=True)
    kind               = db.Column(db.String(10), nullable=False, index=True)       # question | tip | answer
    line_id            = db.Column(db.Integer, db.ForeignKey('community_line.id', ondelete='SET NULL'), nullable=True, index=True)
    parent_id          = db.Column(db.Integer, db.ForeignKey('community_post.id', ondelete='CASCADE'), nullable=True, index=True)
    author_id          = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    title              = db.Column(db.String(150), nullable=True)
    body               = db.Column(db.Text, nullable=False)
    topic              = db.Column(db.String(20), nullable=False, default='other')
    score              = db.Column(db.Integer, nullable=False, default=0)
    accepted_answer_id = db.Column(db.Integer, nullable=True)
    hidden             = db.Column(db.Boolean, nullable=False, default=False, index=True)
    hidden_reason      = db.Column(db.String(255), nullable=True)
    pending            = db.Column(db.Boolean, nullable=False, default=False)   # hidden until a moderator approves it
    created_at         = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at         = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    line    = db.relationship('CommunityLine', backref=db.backref('posts', lazy='dynamic'))
    author  = db.relationship('User', backref=db.backref('community_posts', lazy=True, cascade='all, delete-orphan'))
    answers = db.relationship('CommunityPost', backref=db.backref('parent', remote_side=[id]), lazy='dynamic',
                              cascade='all, delete-orphan')

    def __repr__(self):
        return f"<CommunityPost {self.kind} {self.id}>"


class CommunityVote(db.Model):
    __tablename__ = 'community_vote'
    __table_args__ = (db.UniqueConstraint('user_id', 'post_id', name='uq_community_vote'),)

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    post_id    = db.Column(db.Integer, db.ForeignKey('community_post.id', ondelete='CASCADE'), nullable=False, index=True)
    value      = db.Column(db.Integer, nullable=False)          # +1 or -1
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    post = db.relationship('CommunityPost', backref=db.backref('votes', lazy=True, cascade='all, delete-orphan'))


class CommunityReport(db.Model):
    __tablename__ = 'community_report'

    id          = db.Column(db.Integer, primary_key=True)
    post_id     = db.Column(db.Integer, db.ForeignKey('community_post.id', ondelete='CASCADE'), nullable=False, index=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    reason      = db.Column(db.String(500), nullable=False)
    status      = db.Column(db.String(10), nullable=False, default='open', index=True)   # open | resolved
    created_at  = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    resolved_by = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    resolved_at = db.Column(db.DateTime, nullable=True)

    post     = db.relationship('CommunityPost', backref=db.backref('reports', lazy=True, cascade='all, delete-orphan'))
    reporter = db.relationship('User', foreign_keys=[reporter_id])


class CommunityStrike(db.Model):
    """A post a moderator removed for breaking the guidelines. Enough strikes mute the person for a while."""
    __tablename__ = 'community_strike'

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    post_id    = db.Column(db.Integer, db.ForeignKey('community_post.id', ondelete='SET NULL'), nullable=True)
    reason     = db.Column(db.String(255), nullable=False)
    given_by   = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


class CommunityBlock(db.Model):
    """One person no longer wants to see another's posts. Only the person who blocked sees the effect."""
    __tablename__ = 'community_block'
    __table_args__ = (db.UniqueConstraint('user_id', 'blocked_id', name='uq_community_block'),)

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    blocked_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


class PushSubscription(db.Model):
    """One browser or installed app that may receive push notifications for a user (Web Push).
    The endpoint is a URL at the browser vendor's push service; p256dh and auth encrypt the message to it."""
    __tablename__ = 'push_subscription'

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    endpoint   = db.Column(db.Text, nullable=False)
    endpoint_hash = db.Column(db.String(64), unique=True, nullable=False)    # endpoints are long; a unique index needs a short key
    p256dh     = db.Column(db.String(255), nullable=False)
    auth       = db.Column(db.String(64), nullable=False)
    user_agent = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    last_sent_at = db.Column(db.DateTime, nullable=True)

    @staticmethod
    def hash_endpoint(endpoint):
        return hashlib.sha256((endpoint or '').encode()).hexdigest()


class SecurityEvent(db.Model):
    """Sign-ins, failed sign-ins, password changes and the alerts sent about them (core/security.py).

    Counting these rows is also how sign-in attempts are limited, so the limit holds across every worker and
    serverless instance. The email is kept even when no account has it, to spot guessing against many addresses."""
    __tablename__ = 'security_event'
    __table_args__ = (db.Index('ix_security_event_kind_created', 'kind', 'created_at'),)

    id         = db.Column(db.Integer, primary_key=True)
    kind       = db.Column(db.String(40), nullable=False)      # see core/security.py EVENT_LABELS
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=True, index=True)
    email      = db.Column(db.String(120), nullable=True, index=True)
    ip_address = db.Column(db.String(45), nullable=True, index=True)
    user_agent = db.Column(db.String(255), nullable=True)
    detail     = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    user = db.relationship('User', foreign_keys=[user_id])

    def __repr__(self):
        return f"<SecurityEvent {self.kind} user={self.user_id} ip={self.ip_address}>"

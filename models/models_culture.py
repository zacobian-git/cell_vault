from flask_login import UserMixin
from datetime import datetime
from core.db import db

class Culture(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete="CASCADE"), nullable=False)
    start_date = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    seeding_density = db.Column(db.String(100), nullable=False)
    flask_type = db.Column(db.String(100), nullable=False)
    flask_size = db.Column(db.String(50), nullable=False)
    media_composition = db.Column(db.Text, nullable=False)
    initial_confluency = db.Column(db.String(50), nullable=True)
    co2_conditions = db.Column(db.String(50), nullable=False)
    temperature = db.Column(db.String(50), nullable=False)
    notes = db.Column(db.Text, nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    is_active = db.Column(db.Boolean, default=True)  # To track if culture is still ongoing
    date_created = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    cell_line = db.relationship('CellLine', backref='cultures', lazy=True)
    user = db.relationship('User', backref='cultures', lazy=True)
    observations = db.relationship('CultureObservation', backref='culture', lazy=True, cascade='all, delete-orphan')
    passaging_logs = db.relationship('PassagingLog', backref='culture', lazy=True, cascade='all, delete-orphan')
    cryo_logs = db.relationship('CryoThawLog', backref='culture', lazy=True, cascade='all, delete-orphan')
    
    def __repr__(self):
        return f"Culture(Cell Line: '{self.cell_line.name}', Started: '{self.start_date}')"

class CultureObservation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    culture_id = db.Column(db.Integer, db.ForeignKey('culture.id', ondelete="CASCADE"), nullable=False)
    observation_date = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    morphology = db.Column(db.Text, nullable=True)
    cell_count = db.Column(db.String(100), nullable=True)
    viability = db.Column(db.String(50), nullable=True)  # Percentage
    confluency = db.Column(db.String(50), nullable=True)  # Percentage
    media_change = db.Column(db.Boolean, default=False)
    media_composition = db.Column(db.Text, nullable=True)  # Only if media was changed
    media_change_date = db.Column(db.DateTime, nullable=True)
    next_observation = db.Column(db.DateTime, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    date_created = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='culture_observations', lazy=True)
    
    def __repr__(self):
        return f"Observation(Culture ID: {self.culture_id}, Date: '{self.observation_date}')"

class PassagingLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    culture_id = db.Column(db.Integer, db.ForeignKey('culture.id', ondelete="CASCADE"), nullable=False)
    passage_date = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    trypsinization_volume = db.Column(db.String(50), nullable=True)
    split_ratio = db.Column(db.String(50), nullable=False)
    new_passage_number = db.Column(db.Integer, nullable=False)
    notes = db.Column(db.Text, nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    date_created = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='passaging_logs', lazy=True)
    
    def __repr__(self):
        return f"Passaging(Culture ID: {self.culture_id}, New Passage: {self.new_passage_number})"

class CryoThawLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    culture_id = db.Column(db.Integer, db.ForeignKey('culture.id', ondelete="CASCADE"), nullable=False)
    log_date = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    log_type = db.Column(db.String(20), nullable=False)  # 'freezing' or 'thawing'
    vial_id = db.Column(db.String(100), nullable=False)
    cell_density = db.Column(db.String(100), nullable=True)
    freezing_media = db.Column(db.Text, nullable=True)
    storage_location = db.Column(db.String(255), nullable=True)  # Reference to storage location if applicable
    notes = db.Column(db.Text, nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    date_created = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='cryo_thaw_logs', lazy=True)
    
    def __repr__(self):
        return f"CryoThawLog({self.log_type}, Culture ID: {self.culture_id}, Date: '{self.log_date}')"
from flask_login import UserMixin
from datetime import datetime
from core.db import db

class SharedCellLineData(db.Model):
    """Model for cell line data shared by admins with team members"""
    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)  # Who shared the data
    member_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)  # Receiver of the data
    cell_line_id = db.Column(db.Integer, db.ForeignKey('cell_line.id', ondelete="CASCADE"), nullable=False)  # Linked to actual cell line
    notes = db.Column(db.Text, nullable=True)  # Optional message from admin
    shared_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_viewed_at = db.Column(db.DateTime, nullable=True)  # Track when member last viewed this data
    view_count = db.Column(db.Integer, default=0)  # Track how many times the data was viewed
    
    # Relationships
    admin = db.relationship('User', foreign_keys=[admin_id], backref='shared_cell_lines', lazy=True)
    member = db.relationship('User', foreign_keys=[member_id], backref='received_cell_lines', lazy=True)
    cell_line = db.relationship('CellLine', backref='shared_data', lazy=True)
    
    def __repr__(self):
        return f"SharedCellLineData(admin_id={self.admin_id}, member_id={self.member_id}, cell_line_id={self.cell_line_id})"
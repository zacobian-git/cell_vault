from flask_login import UserMixin
from datetime import datetime
from core.db import db

class SubscriptionPlan(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), nullable=False)
    price = db.Column(db.Float, nullable=False)
    billing_cycle = db.Column(db.String(20), nullable=False)  # monthly, yearly
    features = db.Column(db.Text, nullable=False)  # JSON string of features
    max_cell_lines = db.Column(db.Integer, nullable=False)
    max_storage_locations = db.Column(db.Integer, nullable=False)
    max_file_storage_mb = db.Column(db.Integer, nullable=False)
    max_team_members = db.Column(db.Integer, nullable=False, default=1)
    is_active = db.Column(db.Boolean, default=True)
    date_created = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    subscriptions = db.relationship('UserSubscription', backref='plan', lazy=True, cascade="all, delete-orphan")
    
    def __repr__(self):
        return f"SubscriptionPlan('{self.name}', '${self.price}/{self.billing_cycle}')"

class UserSubscription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    plan_id = db.Column(db.Integer, db.ForeignKey('subscription_plan.id', ondelete="CASCADE"), nullable=False)
    start_date = db.Column(db.DateTime, default=datetime.utcnow)
    end_date = db.Column(db.DateTime, nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    payment_status = db.Column(db.String(20), default='pending')  # pending, paid, failed
    payment_id = db.Column(db.String(100), nullable=True)  # Payment gateway reference ID
    last_payment_date = db.Column(db.DateTime, nullable=True)
    auto_renew = db.Column(db.Boolean, default=True)
    
    def __repr__(self):
        return f"UserSubscription(User: {self.user_id}, Plan: {self.plan_id}, Status: {self.payment_status})"

class PaymentHistory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False)
    subscription_id = db.Column(db.Integer, db.ForeignKey('user_subscription.id', ondelete="CASCADE"), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    payment_date = db.Column(db.DateTime, default=datetime.utcnow)
    payment_method = db.Column(db.String(50), nullable=False)  # credit_card, paypal, etc.
    transaction_id = db.Column(db.String(100), nullable=False)  # Payment gateway transaction ID
    status = db.Column(db.String(20), nullable=False)  # success, failed, refunded
    
    def __repr__(self):
        return f"PaymentHistory(User: {self.user_id}, Amount: ${self.amount}, Status: {self.status})"
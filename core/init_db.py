from app import app, db
from models import User, CellLine, StorageLocation, Batch, UsageLog, Document, Protocol
from models_culture import Culture, CultureObservation, PassagingLog, CryoThawLog

# Create database context
with app.app_context():
    # Create all tables
    db.create_all()
    
    print("Database initialized with culture tracking models!")
    print("Run this script with: python init_db.py")
from app import app, db
from models import User, CellLine, StorageLocation, Batch, UsageLog, Document, Protocol
from models_culture import Culture, CultureObservation, PassagingLog, CryoThawLog

# This script will create a new SQLite database with all tables and columns required by the app.
# Make sure your app's SQLALCHEMY_DATABASE_URI is set to use SQLite (e.g., 'sqlite:///cell_vault.db')

with app.app_context():
    db.create_all()
    print("SQLite database created with all required tables and columns!")
    print("Run this script with: python create_sqlite_db.py")
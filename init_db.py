#!/usr/bin/env python3
"""
Database initialization script for Cell Vault.
Run once after deployment: python init_db.py
The app also auto-creates tables on every startup via app.py.
"""

import sys
from app import app, db
import models  # ensures all models are registered with SQLAlchemy


def init_database():
    try:
        with app.app_context():
            print("Creating database tables...")
            db.create_all()
            print("✓ All tables created successfully")
        return True
    except Exception as e:
        print(f"❌ Database initialization failed: {e}")
        return False


if __name__ == "__main__":
    sys.exit(0 if init_database() else 1)

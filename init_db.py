#!/usr/bin/env python3
"""
Database initialization script for Cell Vault
Run this after deployment to set up the database schema and initial data
"""

import os
import sys
from app import app, db
from routes.subscription_routes import init_subscription_plans

def init_database():
    """Initialize the database with tables and default data"""
    try:
        with app.app_context():
            print("Creating database tables...")
            db.create_all()
            print("✓ Database tables created successfully")
            
            print("Initializing subscription plans...")
            init_subscription_plans()
            print("✓ Subscription plans initialized successfully")
            
            print("Database initialization completed!")
            return True
            
    except Exception as e:
        print(f"❌ Error during database initialization: {str(e)}")
        return False

if __name__ == "__main__":
    success = init_database()
    sys.exit(0 if success else 1)
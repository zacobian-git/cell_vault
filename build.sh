#!/usr/bin/env bash
# build.sh - Render build script for Cell Vault Flask app

set -o errexit  # exit on error

echo "🚀 Starting Cell Vault build process..."

# Install Python dependencies
echo "📦 Installing Python dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

# Make sure the uploads directory exists
echo "📁 Creating upload directories..."
mkdir -p static/uploads
mkdir -p /tmp/uploads

# Set executable permissions for Python scripts
echo "🔧 Setting permissions..."
chmod +x init_db.py

# Initialize database if DATABASE_URL is available
if [ -n "$DATABASE_URL" ]; then
    echo "🗄️  Initializing database..."
    python init_db.py
    if [ $? -eq 0 ]; then
        echo "✅ Database initialized successfully"
    else
        echo "⚠️  Database initialization failed, but continuing build..."
    fi
else
    echo "⚠️  DATABASE_URL not found, skipping database initialization"
fi

echo "✅ Build process completed successfully!"
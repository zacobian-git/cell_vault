#!/usr/bin/env bash
# build.sh - Render build script for Cell Vault Flask app

set -o errexit  # exit on error

echo "🚀 Starting Cell Vault build process..."

# Check Python version
echo "🐍 Python version:"
python --version

# Ensure we're using Python 3.11
if ! python --version | grep -q "3.11"; then
    echo "⚠️  Warning: Expected Python 3.11, got $(python --version)"
fi

# Install Python dependencies
echo "📦 Installing Python dependencies..."
pip install --upgrade pip setuptools wheel

# Install Pillow first with pre-compiled wheel
echo "📦 Installing Pillow..."
pip install --only-binary=Pillow Pillow



# Install remaining dependencies
echo "📦 Installing remaining dependencies..."
pip install -r requirements.txt

# Make sure the uploads directory exists
echo "📁 Creating upload directories..."
mkdir -p static/uploads
mkdir -p /tmp/uploads

# Set executable permissions for Python scripts
echo "🔧 Setting permissions..."
chmod +x init_db.py

# Test imports before database initialization
echo "🧪 Testing imports..."
python -c "
try:
    from app import app, db
    print('✅ App imports successful')
except Exception as e:
    print(f'❌ Import error: {e}')
    exit(1)
"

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
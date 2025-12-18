#!/usr/bin/env python3
"""
Generate a secure secret key for Flask application
Run this script to generate a new SECRET_KEY for production deployment
"""

import secrets

def generate_secret_key():
    """Generate a cryptographically secure secret key"""
    return secrets.token_hex(32)

if __name__ == "__main__":
    secret_key = generate_secret_key()
    print("Generated SECRET_KEY:")
    print(secret_key)
    print("\nAdd this to your Render environment variables:")
    print(f"SECRET_KEY={secret_key}")
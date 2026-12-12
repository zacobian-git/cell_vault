import os
import secrets
import string
from flask import url_for
from flask_mail import Mail, Message
from itsdangerous import URLSafeTimedSerializer
from datetime import datetime, timedelta
from models import User, OTPVerification
from core.db import db

# Initialize Mail
mail = Mail()

# Function to generate OTP
def generate_otp(length=6):
    """Generate a random OTP of specified length"""
    return ''.join(secrets.choice(string.digits) for _ in range(length))

# Function to send OTP via email
def send_otp_email(user_email, otp, purpose='verification'):
    """Send OTP to user's email for verification or password reset"""
    try:
        subject = 'Cell Vault - Email Verification' if purpose == 'verification' else 'Cell Vault - Password Reset'
        
        msg = Message(
            subject=subject,
            sender=os.environ.get('MAIL_USERNAME', 'cellvault@gmail.com'),
            recipients=[user_email]
        )
        
        if purpose == 'verification':
            msg.body = f"""Hello,

Thank you for registering with Cell Vault. Your verification code is: {otp}

This code will expire in 10 minutes.

If you did not request this code, please ignore this email.

Best regards,
Cell Vault Team"""
        else:  # password reset
            msg.body = f"""Hello,

You requested to reset your password for Cell Vault. Your password reset code is: {otp}

This code will expire in 10 minutes.

If you did not request this code, please ignore this email.

Best regards,
Cell Vault Team"""
        
        mail.send(msg)
        return True
    except Exception as e:
        print(f"Error sending email: {e}")
        return False

# Function to save OTP to database
def save_otp(email, otp, purpose='verification'):
    """Save OTP to database with expiration time"""
    # Check if there's an existing OTP for this email and purpose
    existing_otp = OTPVerification.query.filter_by(email=email, purpose=purpose).first()
    
    if existing_otp:
        # Update existing OTP
        existing_otp.otp = otp
        existing_otp.created_at = datetime.utcnow()
        existing_otp.expires_at = datetime.utcnow() + timedelta(minutes=10)
    else:
        # Create new OTP record
        new_otp = OTPVerification(
            email=email,
            otp=otp,
            purpose=purpose,
            expires_at=datetime.utcnow() + timedelta(minutes=10)
        )
        db.session.add(new_otp)
    
    db.session.commit()
    return True

# Function to verify OTP
def verify_otp(email, otp, purpose='verification'):
    """Verify if OTP is valid and not expired"""
    # Strip whitespace to handle accidental spaces from copy-paste or form input
    otp = otp.strip() if otp else otp

    otp_record = OTPVerification.query.filter_by(
        email=email,
        purpose=purpose
    ).first()

    if not otp_record:
        return False

    # Compare OTP value separately (case-insensitive strip for safety)
    if not otp or not secrets.compare_digest(otp_record.otp.strip(), otp):
        return False

    # Parse expires_at to datetime if SQLite returned it as a string
    expires_at = otp_record.expires_at
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.strptime(expires_at, '%Y-%m-%d %H:%M:%S.%f')
        except ValueError:
            expires_at = datetime.strptime(expires_at, '%Y-%m-%d %H:%M:%S')

    # Check if OTP is expired
    if datetime.utcnow() > expires_at:
        return False

    # If verification successful, delete the OTP record
    db.session.delete(otp_record)
    db.session.commit()

    return True

# Function to generate token for email verification
def generate_confirmation_token(email):
    """Generate a secure token for email verification"""
    serializer = URLSafeTimedSerializer(os.environ.get('SECRET_KEY', 'dev_key_for_cell_vault'))
    return serializer.dumps(email, salt=os.environ.get('SECURITY_PASSWORD_SALT', 'email-confirm-salt'))

# Function to confirm token for email verification
def confirm_token(token, expiration=3600):
    """Confirm the token for email verification"""
    serializer = URLSafeTimedSerializer(os.environ.get('SECRET_KEY', 'dev_key_for_cell_vault'))
    try:
        email = serializer.loads(
            token,
            salt=os.environ.get('SECURITY_PASSWORD_SALT', 'email-confirm-salt'),
            max_age=expiration
        )
        return email
    except Exception:
        return False
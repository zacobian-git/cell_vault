from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_user, logout_user, current_user, login_required
from werkzeug.security import generate_password_hash, check_password_hash
from models import User, db
from email_utils import generate_otp, send_otp_email, save_otp, verify_otp
from datetime import datetime
import uuid

# Initialize blueprint
auth_bp = Blueprint('auth', __name__)

@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))
    
    form = RegistrationForm()
    if form.validate_on_submit():
        hashed_password = generate_password_hash(form.password.data)
        user = User(
            username=form.username.data,
            email=form.email.data,
            password=hashed_password,
            role=form.role.data,
            workspace_id=str(uuid.uuid4())
        )
        db.session.add(user)
        db.session.commit()
        
        # Generate and send OTP
        otp = generate_otp()
        save_otp(form.email.data, otp)
        send_otp_email(form.email.data, otp)
        
        flash('Registration successful! Please check your email for verification code.', 'success')
        return redirect(url_for('auth.verify_email'))
    
    return render_template('auth/register.html', title='Register', form=form)

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('main.index'))
    
    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data).first()
        if user and check_password_hash(user.password, form.password.data):
            if not user.is_email_verified:
                flash('Please verify your email first.', 'warning')
                return redirect(url_for('auth.verify_email'))
            
            login_user(user, remember=form.remember.data)
            next_page = request.args.get('next')
            return redirect(next_page) if next_page else redirect(url_for('main.index'))
        else:
            flash('Login unsuccessful. Please check email and password.', 'danger')
    
    return render_template('auth/login.html', title='Login', form=form)

@auth_bp.route('/logout')
def logout():
    logout_user()
    return redirect(url_for('main.index'))

@auth_bp.route('/verify-email', methods=['GET', 'POST'])
def verify_email():
    if current_user.is_authenticated and current_user.is_email_verified:
        return redirect(url_for('main.index'))
    
    form = VerifyEmailForm()
    if form.validate_on_submit():
        if verify_otp(current_user.email if current_user.is_authenticated else session.get('email'), form.otp.data):
            if current_user.is_authenticated:
                current_user.is_email_verified = True
                current_user.email_verified_at = datetime.utcnow()
                db.session.commit()
                flash('Email verified successfully!', 'success')
                return redirect(url_for('main.index'))
            else:
                flash('Email verified successfully! Please login.', 'success')
                return redirect(url_for('auth.login'))
        else:
            flash('Invalid or expired verification code.', 'danger')
    
    return render_template('auth/verify_email.html', title='Verify Email', form=form)
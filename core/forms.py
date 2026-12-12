from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField, BooleanField
from wtforms.validators import DataRequired, Email, EqualTo, Length, ValidationError

PASSWORD_RULE = 'Use at least 8 characters, including a letter and a number.'


def password_problem(pw):
    """Return why a password is too weak, or None. Same rule as the strength meter in static/js/password.js."""
    pw = pw or ''
    if len(pw) < 8 or len(pw) > 128 or not any(c.isalpha() for c in pw) or not any(c.isdigit() for c in pw):
        return PASSWORD_RULE
    return None


def password_strength(form, field):
    """WTForms validator wrapping password_problem."""
    problem = password_problem(field.data)
    if problem:
        raise ValidationError(problem)


class ResetPasswordForm(FlaskForm):
    otp = StringField('Verification Code', validators=[DataRequired()])
    password = PasswordField('New Password', validators=[DataRequired(), password_strength])
    confirm_password = PasswordField('Confirm New Password', validators=[DataRequired(), EqualTo('password', message='Passwords must match.')])
    submit = SubmitField('Reset Password')
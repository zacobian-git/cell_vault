import json
import os
import secrets
import socket
import urllib.error
import urllib.request
from email.utils import formataddr
import string
from flask import url_for, current_app
from markupsafe import escape
from flask_mail import Mail, Message
from datetime import datetime, timedelta
from models import User, OTPVerification
from core.db import db

# Initialize Mail
mail = Mail()

# Function to generate OTP
def generate_otp(length=6):
    """Generate a random OTP of specified length"""
    return ''.join(secrets.choice(string.digits) for _ in range(length))

# ---------------------------------------------------------------------------
# Outgoing mail
# ---------------------------------------------------------------------------
RESEND_API_URL = 'https://api.resend.com/emails'


def mail_configured(app=None):
    """True when Resend or SMTP is set up (or sending is deliberately suppressed)."""
    app = app or current_app
    cfg = app.config
    if cfg.get('MAIL_SUPPRESS_SEND'):
        return True
    if cfg.get('RESEND_API_KEY'):
        return bool(cfg.get('MAIL_DEFAULT_SENDER'))
    return bool(cfg.get('MAIL_SERVER') and cfg.get('MAIL_DEFAULT_SENDER'))


def _format_sender(sender):
    """Flask-Mail keeps the sender as (name, address); Resend wants 'Name <address>'."""
    if isinstance(sender, (tuple, list)):
        return formataddr(tuple(sender))
    return sender


def _send_via_resend(app, subject, recipients, text, html, reply_to):
    """Send one email through Resend's HTTPS API. Raises on failure."""
    payload = {
        'from': _format_sender(app.config.get('MAIL_DEFAULT_SENDER')),
        'to': recipients,
        'subject': subject,
        'text': text,
    }
    if html:
        payload['html'] = html
    if reply_to:
        payload['reply_to'] = reply_to
    request = urllib.request.Request(
        RESEND_API_URL, data=json.dumps(payload).encode('utf-8'), method='POST',
        headers={'Authorization': f"Bearer {app.config['RESEND_API_KEY']}",
                 'Content-Type': 'application/json',
                 'User-Agent': 'cell-vault/1.0'})
    try:
        with urllib.request.urlopen(request, timeout=app.config.get('MAIL_TIMEOUT') or 15) as response:
            return json.loads(response.read() or b'{}')
    except urllib.error.HTTPError as e:
        detail = e.read().decode('utf-8', 'replace')
        raise RuntimeError(f'Resend API returned {e.code}: {detail}') from None


def _render_html(heading, paragraphs, code=None, button=None, footer=None):
    """A small, inline-styled layout that renders well in Gmail/Outlook."""
    parts = ''.join(
        f'<p style="margin:0 0 14px;font-size:15px;line-height:1.55;color:#15191E">{escape(p)}</p>' for p in paragraphs)
    if code:
        parts += ('<div style="margin:6px 0 18px;padding:14px 0;text-align:center;background:#DCEBE7;border-radius:8px;'
                  'font:600 28px/1 \'IBM Plex Mono\',Consolas,monospace;letter-spacing:8px;color:#0A4F4B">'
                  f'{escape(code)}</div>')
    if button:
        label, url = button
        parts += (f'<p style="margin:8px 0 18px"><a href="{escape(url)}" style="display:inline-block;padding:11px 20px;'
                  'background:#0E6B66;color:#fff;text-decoration:none;border-radius:6px;font-weight:600;font-size:14px">'
                  f'{escape(label)}</a></p>'
                  f'<p style="margin:0 0 14px;font-size:12px;color:#7A7F86;word-break:break-all">{escape(url)}</p>')
    foot = escape(footer or 'You received this email because of activity on your Cell Vault account.')
    return f"""<!DOCTYPE html><html><body style="margin:0;padding:24px 12px;background:#F3F0E8;font-family:'IBM Plex Sans',Segoe UI,Arial,sans-serif">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:520px;background:#FBFAF6;border:1px solid #D6CFBF;border-radius:10px">
<tr><td style="padding:18px 26px;border-bottom:1px solid #D6CFBF;font:600 17px Georgia,serif;color:#0E6B66">Cell Vault</td></tr>
<tr><td style="padding:24px 26px 10px"><h1 style="margin:0 0 16px;font:600 21px Georgia,serif;color:#15191E">{escape(heading)}</h1>{parts}</td></tr>
<tr><td style="padding:14px 26px 20px;border-top:1px solid #D6CFBF;font-size:12px;color:#7A7F86">{foot}</td></tr>
</table></td></tr></table></body></html>"""


def send_email(subject, recipients, text, html=None, reply_to=None):
    """Send one email through the configured SMTP server.

    Returns True on success. Failures are logged, never raised. When SMTP is not
    configured and the app runs in debug mode, the message is written to the log
    instead so local development still works (e.g. to read a verification code).
    """
    app = current_app._get_current_object()
    if isinstance(recipients, str):
        recipients = [recipients]
    recipients = [r for r in recipients if r]
    if not recipients:
        return False

    if not mail_configured(app):
        if app.debug or app.testing:
            app.logger.warning('SMTP not configured - email NOT sent. To: %s | Subject: %s\n%s',
                               ', '.join(recipients), subject, text)
            return True
        app.logger.error('SMTP not configured (set MAIL_SERVER / MAIL_USERNAME / MAIL_PASSWORD in .env); '
                         'could not send "%s"', subject)
        return False

    reply_to = reply_to or app.config.get('MAIL_REPLY_TO')
    if app.config.get('MAIL_SUPPRESS_SEND'):
        app.logger.info('MAIL_SUPPRESS_SEND is on - "%s" to %s logged, not sent', subject, ', '.join(recipients))
        return True

    if app.config.get('RESEND_API_KEY'):
        try:
            _send_via_resend(app, subject, recipients, text, html, reply_to)
            return True
        except Exception as e:  # bad key, unverified sender domain, network errors ...
            app.logger.error('Failed to send email "%s" to %s via Resend: %s', subject, ', '.join(recipients), e)
            return False

    msg = Message(subject=subject, recipients=recipients, body=text, html=html,
                  sender=app.config.get('MAIL_DEFAULT_SENDER'), reply_to=reply_to)
    # Flask-Mail 0.9.1 opens the SMTP connection without a timeout, so a blocked or
    # unreachable server would hang the request until gunicorn kills the worker.
    previous_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(app.config.get('MAIL_TIMEOUT') or 15)
    try:
        app.extensions['mail'].send(msg)
        return True
    except Exception as e:  # SMTP auth errors, timeouts, refused recipients ...
        app.logger.error('Failed to send email "%s" to %s: %s', subject, ', '.join(recipients), e)
        return False
    finally:
        socket.setdefaulttimeout(previous_timeout)


def send_templated_email(subject, recipients, heading, paragraphs, code=None, button=None, footer=None):
    """Build matching text + HTML bodies from the same content and send them."""
    text = '\n\n'.join([heading] + list(paragraphs)
                        + ([f'Code: {code}'] if code else [])
                        + ([f'{button[0]}: {button[1]}'] if button else [])
                        + ['- The Cell Vault team'])
    html = _render_html(heading, paragraphs, code=code, button=button, footer=footer)
    return send_email(subject, recipients, text, html)


def send_otp_email(user_email, otp, purpose='verification'):
    """Send a one-time code for email verification or password reset."""
    if purpose == 'verification':
        return send_templated_email(
            'Your Cell Vault verification code', user_email, 'Confirm your email address',
            ['Use this code to finish setting up your Cell Vault account. It expires in 10 minutes.'],
            code=otp, footer='If you did not create a Cell Vault account, you can ignore this email.')
    return send_templated_email(
        'Your Cell Vault password reset code', user_email, 'Reset your password',
        ['Use this code to choose a new password. It expires in 10 minutes.'],
        code=otp, footer='If you did not ask to reset your password, you can ignore this email - your password has not changed.')


OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5          # wrong guesses before the code is thrown away
OTP_RESEND_SECONDS = 60       # a new code at most once a minute per address


def _otp_record(email, purpose):
    return OTPVerification.query.filter(db.func.lower(OTPVerification.email) == (email or '').strip().lower(),
                                        OTPVerification.purpose == purpose).first()


def otp_cooldown_left(email, purpose='verification'):
    """Seconds until another code may be sent to this address (0 = now)."""
    rec = _otp_record(email, purpose)
    if not rec or not rec.created_at:
        return 0
    left = OTP_RESEND_SECONDS - (datetime.utcnow() - rec.created_at).total_seconds()
    return max(0, int(left))


def save_otp(email, otp, purpose='verification'):
    """Store a fresh code for this address (replacing any older one) with a clean attempt count."""
    email = (email or '').strip().lower()
    rec = _otp_record(email, purpose)
    if rec is None:
        rec = OTPVerification(email=email, purpose=purpose)
        db.session.add(rec)
    rec.otp = otp
    rec.created_at = datetime.utcnow()
    rec.expires_at = datetime.utcnow() + timedelta(minutes=OTP_TTL_MINUTES)
    rec.attempts = 0
    db.session.commit()
    return True


def verify_otp(email, otp, purpose='verification'):
    """True if the code is right and still valid. Each wrong guess counts; after
    OTP_MAX_ATTEMPTS the code is deleted and a new one has to be requested."""
    otp = (otp or '').strip()
    rec = _otp_record(email, purpose)
    if not rec:
        return False
    expires_at = rec.expires_at
    if isinstance(expires_at, str):          # SQLite can hand back strings
        try:
            expires_at = datetime.strptime(expires_at, '%Y-%m-%d %H:%M:%S.%f')
        except ValueError:
            expires_at = datetime.strptime(expires_at, '%Y-%m-%d %H:%M:%S')
    if datetime.utcnow() > expires_at or (rec.attempts or 0) >= OTP_MAX_ATTEMPTS:
        db.session.delete(rec)
        db.session.commit()
        return False
    if not otp or not secrets.compare_digest(rec.otp.strip().encode(), otp.encode('utf-8', 'replace')):
        rec.attempts = (rec.attempts or 0) + 1
        if rec.attempts >= OTP_MAX_ATTEMPTS:
            db.session.delete(rec)
        db.session.commit()
        return False
    db.session.delete(rec)
    db.session.commit()
    return True

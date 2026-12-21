"""Sign-in protection, security alerts, and the hardening applied to every request and response.

Sign-ins
- Every sign-in, failed sign-in and password change is a SecurityEvent row. Counting failed rows is how
  attempts are limited, so the limit holds across gunicorn workers and serverless instances (the in-memory
  limiter in core/ratelimit.py only sees its own process).
- An address with LOCK_FAILURES failed sign-ins in LOCK_WINDOW is locked for the rest of that window, even for
  the right password. An IP address with IP_FAILURES failures is refused the same way.
- "Weird" sign-ins are logged and reported: a sign-in from a device and network the account has not used
  before (the user gets an email), a locked account (user and site owner), one IP trying many different
  addresses (site owner), and every super admin sign-in (site owner).

Site-owner alerts go to SECURITY_ALERT_EMAIL (or SUPPORT_EMAIL). Each kind of alert is sent at most once per
ALERT_EVERY per subject, so an attacker can't use them to flood an inbox. Everything is also in the app log
and on the super admin Security page.

Responses
- A Content Security Policy with a fresh nonce per request: only <script> tags the app wrote itself run, so
  a script someone hides in a comment, a cell line note or a file name is never executed.
- HTTPS redirect, HSTS, frame, referrer, MIME-sniffing, permissions and cross-origin headers.
- CORS: no cross-origin access at all unless the Origin is listed in ALLOWED_ORIGINS (default: only the app's
  own domain); never '*', never with cookies for an unlisted origin.
"""
import random
import re
import secrets
from datetime import datetime, timedelta

from flask import current_app, g, redirect, request
from flask_login import current_user

from core.db import db
from core.ratelimit import client_ip

LOCK_FAILURES = 10                    # failed sign-ins for one address ...
LOCK_WINDOW = timedelta(minutes=15)   # ... within this window lock it for the rest of the window
IP_FAILURES = 30                      # failed sign-ins from one IP in LOCK_WINDOW block that IP
SPRAY_ADDRESSES = 5                   # one IP failing on this many different addresses = someone guessing accounts
ALERT_EVERY = timedelta(hours=1)
KEEP_EVENTS = timedelta(days=180)

EVENT_LABELS = {
    'login': 'Signed in',
    'login_failed': 'Failed sign-in',
    'login_blocked': 'Sign-in refused (too many failures)',
    'login_new_device': 'Sign-in from a new device',
    'account_locked': 'Account locked after failed sign-ins',
    'ip_spray': 'One IP tried many accounts',
    '2fa_failed': 'Wrong two-factor code',
    'superadmin_login': 'Super admin signed in',
    'password_changed': 'Password changed',
    'password_reset': 'Password reset by email code',
    'alert_sent': 'Alert email sent',
}
# What the super admin Security page lists: everything except the routine and the bookkeeping
NOTABLE = ('login_failed', 'login_blocked', 'login_new_device', 'account_locked', 'ip_spray', '2fa_failed',
           'superadmin_login', 'password_changed', 'password_reset')


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

def _user_agent():
    return (request.user_agent.string or '')[:255] if request else ''


def device_label(ua):
    """'Chrome on Windows' from a User-Agent string. Rough on purpose: it only has to tell devices apart."""
    ua = ua or ''
    browser = next((name for pattern, name in (
        (r'Edg/', 'Edge'), (r'OPR/|Opera', 'Opera'), (r'Firefox/', 'Firefox'), (r'SamsungBrowser', 'Samsung Internet'),
        (r'Chrome/|CriOS', 'Chrome'), (r'Safari/', 'Safari'), (r'curl|python|wget|httpie|Go-http', 'Script'))
        if re.search(pattern, ua)), 'Unknown browser')
    system = next((name for pattern, name in (
        (r'Windows', 'Windows'), (r'iPhone|iPad|iOS', 'iOS'), (r'Android', 'Android'), (r'Mac OS X|Macintosh', 'macOS'),
        (r'CrOS', 'ChromeOS'), (r'Linux', 'Linux')) if re.search(pattern, ua)), 'unknown system')
    return f'{browser} on {system}'


def record(kind, user=None, email=None, detail=None):
    """Add one event to the session. The caller commits (most callers commit right after)."""
    from models import SecurityEvent
    event = SecurityEvent(kind=kind, user_id=getattr(user, 'id', None),
                          email=((email or getattr(user, 'email', None) or '').strip().lower()[:120] or None),
                          ip_address=client_ip()[:45] if request else None, user_agent=_user_agent() or None,
                          detail=(detail or '')[:255] or None)
    db.session.add(event)
    if random.random() < 0.005:      # now and then, forget events older than KEEP_EVENTS
        SecurityEvent.query.filter(SecurityEvent.created_at < datetime.utcnow() - KEEP_EVENTS).delete()
    return event


def _count(kind, since, **filters):
    from models import SecurityEvent
    q = SecurityEvent.query.filter(SecurityEvent.kind == kind, SecurityEvent.created_at >= since)
    for column, value in filters.items():
        q = q.filter(getattr(SecurityEvent, column) == value)
    return q.count()


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

def _alert_due(key):
    """True (and remembered) if no alert with this key went out within ALERT_EVERY."""
    from models import SecurityEvent
    since = datetime.utcnow() - ALERT_EVERY
    if SecurityEvent.query.filter(SecurityEvent.kind == 'alert_sent', SecurityEvent.detail == key[:255],
                                  SecurityEvent.created_at >= since).first():
        return False
    record('alert_sent', detail=key)
    return True


def _where():
    return f'IP address {client_ip()}, {device_label(_user_agent())}, at {datetime.utcnow():%d %b %Y %H:%M} UTC'


def alert_owner(subject, lines, key):
    """Tell the site owner. Always logged; emailed to SECURITY_ALERT_EMAIL / SUPPORT_EMAIL when set."""
    if not _alert_due('owner:' + key):        # every event is in the security_event table; alert once per window
        return False
    current_app.logger.warning('SECURITY: %s | %s', subject, ' | '.join(lines))
    to = current_app.config.get('SECURITY_ALERT_EMAIL') or current_app.config.get('SUPPORT_EMAIL')
    if not to:
        return False
    from core.email_utils import send_templated_email
    return send_templated_email(f'[Cell Vault security] {subject}', to, subject, list(lines) + [_where()],
                                footer='Security alert from your Cell Vault server. Details are on the super admin '
                                       'Security page.')


def alert_user(user, subject, heading, paragraphs, key):
    if not _alert_due(f'user:{user.id}:{key}'):
        return False
    from core.email_utils import send_templated_email
    from core.helpers import external_url
    try:
        reset = external_url('forgot_password')
    except Exception:  # outside a request
        reset = None
    return send_templated_email(subject, user.email, heading, list(paragraphs) + [_where()],
                                button=('Not you? Reset your password', reset) if reset else None,
                                footer='We send this to keep your Cell Vault account safe.')


# ---------------------------------------------------------------------------
# Sign-in checks
# ---------------------------------------------------------------------------

def login_locked(email):
    """Refuse sign-in when this address or this IP has failed too often in the last LOCK_WINDOW."""
    from models import SecurityEvent
    since = datetime.utcnow() - LOCK_WINDOW
    email = (email or '').strip().lower()
    # A password reset with an email code proves the owner is back: failures before it no longer count
    reset = (db.session.query(db.func.max(SecurityEvent.created_at))
             .filter(SecurityEvent.kind.in_(('password_reset', 'password_changed')), SecurityEvent.email == email,
                     SecurityEvent.created_at >= since).scalar())
    return (_count('login_failed', max(since, reset) if reset else since, email=email) >= LOCK_FAILURES
            or _count('login_failed', since, ip_address=client_ip()) >= IP_FAILURES)


def login_refused(email, user=None):
    record('login_blocked', user=user, email=email)
    db.session.commit()


def login_failed(email, user=None, detail=None):
    """A wrong password (or unknown address). Locks and alerts once a threshold is crossed."""
    email = (email or '').strip().lower()
    record('login_failed', user=user, email=email, detail=detail)
    db.session.flush()
    since = datetime.utcnow() - LOCK_WINDOW
    failures = _count('login_failed', since, email=email)
    if user is not None and failures == LOCK_FAILURES:
        record('account_locked', user=user, detail=f'{failures} failed sign-ins in {LOCK_WINDOW.seconds // 60} minutes')
        alert_user(user, 'Someone is trying to sign in to your Cell Vault account', 'Too many wrong passwords',
                   [f'There were {failures} sign-in attempts with a wrong password, so we paused sign-in to your '
                    f'account for {LOCK_WINDOW.seconds // 60} minutes.',
                    'If this was you, wait a little and try again, or reset your password. If it was not you, your '
                    'password is still safe, but choose a stronger one if it is used anywhere else.'], 'locked')
        alert_owner(f'Account locked: {email}', [f'{failures} failed sign-ins for {email} within '
                                                 f'{LOCK_WINDOW.seconds // 60} minutes.'], f'locked:{email}')
    from models import SecurityEvent
    addresses = (db.session.query(db.func.count(db.distinct(SecurityEvent.email)))
                 .filter(SecurityEvent.kind == 'login_failed', SecurityEvent.created_at >= since,
                         SecurityEvent.ip_address == client_ip()).scalar())
    if addresses >= SPRAY_ADDRESSES:
        if _count('ip_spray', since, ip_address=client_ip()) == 0:
            record('ip_spray', detail=f'{addresses} different addresses')
        alert_owner(f'Account guessing from {client_ip()}',
                    [f'{addresses} different email addresses failed to sign in from {client_ip()} within '
                     f'{LOCK_WINDOW.seconds // 60} minutes. That IP is blocked after {IP_FAILURES} failures.'],
                    f'spray:{client_ip()}')
    db.session.commit()


def _unfamiliar(user):
    """Neither this network nor this kind of device has signed in to the account before. The very first
    sign-in we see has nothing to compare with, so it is never reported."""
    from models import SecurityEvent
    past = (SecurityEvent.query.filter(SecurityEvent.user_id == user.id,
                                       SecurityEvent.kind.in_(('login', 'superadmin_login')))
            .order_by(SecurityEvent.created_at.desc()).limit(50).all())
    if not past:
        return False
    device = device_label(_user_agent())
    return client_ip() not in {p.ip_address for p in past} and device not in {device_label(p.user_agent) for p in past}


def login_succeeded(user):
    new_device = _unfamiliar(user)
    if user.is_super_admin:
        record('superadmin_login', user=user)
        alert_owner(f'Super admin sign-in: {user.email}', [f'{user.email} signed in to the super admin console.'],
                    f'sa:{user.id}:{client_ip()}')
    else:
        record('login', user=user)
    if new_device:
        record('login_new_device', user=user, detail=device_label(_user_agent()))
        current_app.logger.warning('SECURITY: new device sign-in for user %s from %s (%s)', user.id, client_ip(),
                                   device_label(_user_agent()))
        alert_user(user, 'New sign-in to your Cell Vault account', 'New sign-in',
                   [f'Your account was just used on a device we have not seen before: {device_label(_user_agent())}.',
                    'If this was you, there is nothing to do.'], f'new:{client_ip()}')
    db.session.commit()


def two_factor_failed(user):
    record('2fa_failed', user=user)
    alert_owner(f'Wrong two-factor code for {user.email}',
                ['Someone with the right password for this super admin account entered a wrong authenticator code.'],
                f'2fa:{user.id}')
    db.session.commit()


def password_changed(user, how):
    """how: 'changed' (on the profile page) or 'reset' (with an email code)."""
    record('password_changed' if how == 'changed' else 'password_reset', user=user)
    alert_user(user, 'Your Cell Vault password was changed', 'Your password was changed',
               ['The password of your Cell Vault account was just ' + ('changed.' if how == 'changed' else
                                                                      'reset with a code sent to this address.'),
                'Every other device signed in to your account was signed out.'], f'pw:{datetime.utcnow():%Y%m%d%H%M%S}')
    db.session.commit()


# ---------------------------------------------------------------------------
# Requests and responses
# ---------------------------------------------------------------------------

def csp_nonce():
    """One random nonce per request, for every <script> the app writes (templates call csp_nonce())."""
    if 'csp_nonce' not in g:
        g.csp_nonce = secrets.token_urlsafe(18)
    return g.csp_nonce


def force_https():
    """before_request: send plain-http requests to https in production. ProxyFix has already applied
    X-Forwarded-Proto, so this sees the scheme the browser used. Health checks from the host stay on http."""
    if not current_app.config.get('FORCE_HTTPS') or request.is_secure:
        return None
    if request.endpoint in ('health_check',):
        return None
    url = request.url.replace('http://', 'https://', 1)
    return redirect(url, code=301 if request.method in ('GET', 'HEAD') else 308)


def _csp():
    nonce = csp_nonce()
    # 'strict-dynamic': scripts the app's own (nonce-carrying) scripts load, such as Razorpay Checkout and
    # Google Analytics, may run; nothing else. https: and 'unsafe-inline' are only for old browsers that don't
    # understand nonces; modern ones ignore both when a nonce is present.
    return '; '.join([
        f"script-src 'nonce-{nonce}' 'strict-dynamic' https: 'unsafe-inline'",
        "object-src 'none'",
        "base-uri 'self'",
        "frame-ancestors 'self'",
        "form-action 'self' https://api.razorpay.com",
    ] + (['upgrade-insecure-requests'] if current_app.config.get('FORCE_HTTPS') else []))


def security_headers(response):
    h = response.headers
    h.setdefault('Content-Security-Policy', _csp())
    h.setdefault('X-Frame-Options', 'SAMEORIGIN')
    h.setdefault('X-Content-Type-Options', 'nosniff')
    h.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    h.setdefault('Permissions-Policy', 'camera=(self), microphone=(), geolocation=(), payment=(self "https://api.razorpay.com"), '
                                       'usb=(), interest-cohort=()')
    h.setdefault('Cross-Origin-Opener-Policy', 'same-origin-allow-popups')   # Razorpay Checkout opens bank pages
    h.setdefault('X-Permitted-Cross-Domain-Policies', 'none')
    if current_app.config.get('SESSION_COOKIE_SECURE'):
        h.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
    if getattr(current_user, 'is_authenticated', False) and 'Cache-Control' not in h and request.endpoint != 'static':
        h['Cache-Control'] = 'no-store'      # signed-in pages must not stay in shared or back-button caches
    return response


def cors(response):
    """Cross-origin reads only for origins listed in ALLOWED_ORIGINS. Requests from any other site get no
    CORS headers, so the browser keeps the response from them (the default, and what we want)."""
    origin = request.headers.get('Origin')
    if not origin:
        return response
    response.headers.add('Vary', 'Origin')
    allowed = current_app.config.get('ALLOWED_ORIGINS') or ()
    if origin.rstrip('/') in allowed:
        response.headers['Access-Control-Allow-Origin'] = origin.rstrip('/')
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        if request.method == 'OPTIONS':
            response.headers['Access-Control-Allow-Methods'] = 'GET, POST'
            response.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-CSRFToken, X-Requested-With'
            response.headers['Access-Control-Max-Age'] = '600'
    return response

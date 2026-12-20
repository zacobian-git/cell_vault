"""Web Push: notifications on phones and desktops where someone installed Cell Vault or allowed notifications.

Setup (once): `flask --app app generate-vapid-keys`, put the three lines it prints into .env, restart.
Without the keys every function here does nothing, so the app runs the same as before.

A message goes from us to the push service of the person's browser (Google, Mozilla, Apple), encrypted for
that one browser; the service wakes the phone and our service worker (static/js/sw.js) shows it.
"""
from datetime import datetime
from urllib.parse import urlparse

from flask import current_app

from core.db import db
from models import PushSubscription

MAX_PER_USER = 10            # phones, tablets and browsers one person may register
SEND_TIMEOUT = 10            # seconds; a slow push service must not hold up the request or the cron
# Push services we send to. An endpoint elsewhere could make the server call an address of the sender's choosing.
PUSH_HOSTS = ('fcm.googleapis.com', 'android.googleapis.com', 'updates.push.services.mozilla.com',
              'web.push.apple.com', 'notify.windows.com', 'push.services.mozilla.com')


class PushError(Exception):
    pass


def enabled():
    cfg = current_app.config
    return bool(cfg.get('VAPID_PUBLIC_KEY') and cfg.get('VAPID_PRIVATE_KEY'))


def public_key():
    return current_app.config.get('VAPID_PUBLIC_KEY') if enabled() else None


def _allowed_endpoint(endpoint):
    try:
        url = urlparse(endpoint)
    except ValueError:
        return False
    host = (url.hostname or '').lower()
    return url.scheme == 'https' and any(host == h or host.endswith('.' + h) for h in PUSH_HOSTS)


def save_subscription(user, data, user_agent=None):
    """Store (or refresh) the subscription a browser sent from pushManager.subscribe()."""
    if not enabled():
        raise PushError('Notifications are not set up on this server yet.')
    data = data if isinstance(data, dict) else {}
    endpoint = str(data.get('endpoint') or '')
    keys = data.get('keys') if isinstance(data.get('keys'), dict) else {}
    p256dh, auth = str(keys.get('p256dh') or ''), str(keys.get('auth') or '')
    if not endpoint or len(endpoint) > 2000 or not p256dh or not auth or len(p256dh) > 255 or len(auth) > 64:
        raise PushError('This browser sent an incomplete subscription.')
    if not _allowed_endpoint(endpoint):
        raise PushError('This browser uses a push service Cell Vault does not support.')
    key = PushSubscription.hash_endpoint(endpoint)
    sub = PushSubscription.query.filter_by(endpoint_hash=key).first()
    if sub is None:
        mine = PushSubscription.query.filter_by(user_id=user.id).order_by(PushSubscription.created_at).all()
        for old in mine[:max(0, len(mine) - MAX_PER_USER + 1)]:
            db.session.delete(old)
        sub = PushSubscription(endpoint=endpoint, endpoint_hash=key)
        db.session.add(sub)
    # A browser handed to someone else (a shared lab phone) moves to whoever subscribed last
    sub.user_id, sub.p256dh, sub.auth = user.id, p256dh, auth
    sub.user_agent = (user_agent or '')[:255] or None
    return sub


def remove_subscription(user, endpoint):
    PushSubscription.query.filter_by(user_id=user.id,
                                     endpoint_hash=PushSubscription.hash_endpoint(endpoint or '')).delete()


def count_for(user):
    return PushSubscription.query.filter_by(user_id=user.id).count()


def send_to_user(user_id, title, body, url='/', tag=None):
    """Send one notification to every device of a user. Returns how many devices accepted it.
    Devices the push service says are gone (404/410) are forgotten. Never raises."""
    if not enabled():
        return 0
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        current_app.logger.warning('pywebpush is not installed: pip install -r requirements.txt')
        return 0
    import json
    payload = json.dumps({'title': title[:120], 'body': (body or '')[:300], 'url': url if str(url).startswith('/') else '/',
                          'tag': tag})
    cfg = current_app.config
    claims = {'sub': cfg.get('VAPID_SUBJECT') or f"mailto:{cfg.get('SUPPORT_EMAIL') or 'admin@localhost'}"}
    delivered = 0
    for sub in PushSubscription.query.filter_by(user_id=user_id).all():
        try:
            webpush(subscription_info={'endpoint': sub.endpoint, 'keys': {'p256dh': sub.p256dh, 'auth': sub.auth}},
                    data=payload, vapid_private_key=cfg['VAPID_PRIVATE_KEY'], vapid_claims=dict(claims),
                    ttl=24 * 3600, timeout=SEND_TIMEOUT)
            sub.last_sent_at = datetime.utcnow()
            delivered += 1
        except WebPushException as e:
            status = getattr(e.response, 'status_code', None)
            if status in (404, 410):
                db.session.delete(sub)          # the app was uninstalled or notifications turned off
            else:
                current_app.logger.warning('Push to subscription %s failed: %s', sub.id, e)
        except Exception as e:  # network trouble: try again next time
            current_app.logger.warning('Push to subscription %s failed: %s', sub.id, e)
    db.session.commit()
    return delivered


def generate_keys():
    """(public, private) VAPID keys as base64url strings, the form the browser and pywebpush expect."""
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid01, b64urlencode
    v = Vapid01()
    v.generate_keys()
    private = b64urlencode(v.private_key.private_numbers().private_value.to_bytes(32, 'big'))
    public = b64urlencode(v.public_key.public_bytes(serialization.Encoding.X962,
                                                    serialization.PublicFormat.UncompressedPoint))
    return public, private

"""Minimal Razorpay client: create orders and check signatures (standard library only).

Docs: https://razorpay.com/docs/payments/server-integration/
"""
import base64
import hashlib
from datetime import timezone
import hmac
import json
import urllib.error
import urllib.request

from flask import current_app

API_URL = 'https://api.razorpay.com/v1'


class RazorpayError(Exception):
    pass


def configured(app=None):
    cfg = (app or current_app).config
    return bool(cfg.get('RAZORPAY_KEY_ID') and cfg.get('RAZORPAY_KEY_SECRET'))


def _request(method, path, payload=None):
    cfg = current_app.config
    token = base64.b64encode(f"{cfg['RAZORPAY_KEY_ID']}:{cfg['RAZORPAY_KEY_SECRET']}".encode()).decode()
    req = urllib.request.Request(
        API_URL + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={'Authorization': f'Basic {token}', 'Content-Type': 'application/json', 'User-Agent': 'cell-vault/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get('error', {}).get('description')
        except Exception:
            detail = None
        raise RazorpayError(detail or f'Razorpay returned HTTP {e.code}') from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RazorpayError(f'Could not reach Razorpay: {e}') from None


def create_order(amount, currency, receipt, notes=None):
    """Create an order; `amount` is in the smallest unit (paise / cents)."""
    return _request('POST', '/orders', {'amount': amount, 'currency': currency, 'receipt': receipt[:40],
                                        'notes': notes or {}})


def fetch_order_payments(order_id):
    return _request('GET', f'/orders/{order_id}/payments').get('items', [])


def _hmac(secret, message):
    return hmac.new(secret.encode(), message if isinstance(message, bytes) else message.encode(), hashlib.sha256).hexdigest()


def _same(expected, given):
    """Constant-time compare that never raises (compare_digest refuses non-ASCII str)."""
    return hmac.compare_digest(expected.encode(), given.encode('utf-8', 'replace'))


def payment_signature_ok(order_id, payment_id, signature):
    """Checks the signature Checkout returns after a successful payment."""
    secret = current_app.config.get('RAZORPAY_KEY_SECRET')
    if not (secret and order_id and payment_id and isinstance(signature, str)):
        return False
    expected = _hmac(secret, f'{order_id}|{payment_id}')
    return _same(expected, signature)


def webhook_signature_ok(body, signature):
    """Checks X-Razorpay-Signature on a webhook delivery (signed with the webhook secret)."""
    secret = current_app.config.get('RAZORPAY_WEBHOOK_SECRET')
    if not (secret and isinstance(signature, str)):
        return False
    return _same(_hmac(secret, body), signature)


# ---- Subscriptions (auto-renewal) --------------------------------------------
# https://razorpay.com/docs/payments/subscriptions/

def create_plan(period, amount, currency, name, notes=None):
    """A Razorpay plan bills `amount` every month or year ('month' | 'year')."""
    return _request('POST', '/plans', {
        'period': 'monthly' if period == 'month' else 'yearly', 'interval': 1,
        'item': {'name': name[:60], 'amount': amount, 'currency': currency}, 'notes': notes or {}})


def create_subscription(plan_id, total_count, notes=None, start_at=None):
    """`start_at` (a datetime, UTC) delays the first charge: Checkout then only authorises the card."""
    body = {'plan_id': plan_id, 'total_count': total_count, 'customer_notify': 1, 'notes': notes or {}}
    if start_at is not None:
        body['start_at'] = int(start_at.replace(tzinfo=timezone.utc).timestamp())
    return _request('POST', '/subscriptions', body)


def cancel_subscription(subscription_id):
    """Stop all future charges now. What was already paid for stays paid for."""
    return _request('POST', f'/subscriptions/{subscription_id}/cancel', {'cancel_at_cycle_end': 0})


def subscription_signature_ok(payment_id, subscription_id, signature):
    """Checkout's signature for the first payment of a subscription: HMAC(payment_id|subscription_id)."""
    secret = current_app.config.get('RAZORPAY_KEY_SECRET')
    if not (secret and payment_id and subscription_id and isinstance(signature, str)):
        return False
    expected = _hmac(secret, f'{payment_id}|{subscription_id}')
    return _same(expected, signature)

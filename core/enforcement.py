"""Checked before every request: is the signed-in account still allowed to use the app?

- Banned users, and owners of a suspended or deleted organization, are signed out on their very next
  request, even if they were already signed in.
- Super admins are kept inside /superadmin (they have no lab of their own).
- While a super admin is logged in as someone else, a few account and payment actions are off limits.
- In maintenance mode everyone except super admins gets a "back soon" page.
- A suspended organization's own pages (any URL with its workspace_id) return 404 to its members.
"""
from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, logout_user

from core.db import db
from core.platform_settings import setting
from core.superadmin import IMPERSONATOR_KEY, block_reason, impersonator, stop_impersonation

# Super admins may use these outside /superadmin
# The app shell files too: a service worker whose script redirects fails to install
PWA_FILES = {'pwa.manifest', 'pwa.service_worker', 'pwa.offline'}
SUPER_ADMIN_OUTSIDE = {'static', 'logout', 'login', 'login_2fa'} | PWA_FILES

# Not even a super admin may do these on someone else's behalf
IMPERSONATION_BLOCKED = {'change_password', 'billing.checkout', 'billing.verify', 'billing.trial',
                         'billing.cancel_auto_renew', 'billing.details'}

# Still work in maintenance mode: signing in (for super admins), health checks, and payments already under way
MAINTENANCE_OPEN = {'login', 'login_2fa', 'logout', 'health_check', 'billing.razorpay_webhook', 'billing.verify',
                    'culture_reminders_task'} | PWA_FILES

PASSWORD_RESET_MESSAGE = ('An administrator has reset your password. Choose a new one with '
                          '"Forgot password" to sign in again.')


def _wants_json():
    return request.path.startswith('/api/') or request.accept_mimetypes.best == 'application/json' \
        or request.headers.get('X-Requested-With') == 'fetch'


def clear_auth_session():
    for key in (IMPERSONATOR_KEY, 'pending_2fa', 'totp_setup_secret'):
        session.pop(key, None)


def _maintenance_response(endpoint):
    if endpoint in MAINTENANCE_OPEN or endpoint.startswith('superadmin.') or not setting('maintenance'):
        return None
    if getattr(current_user, 'is_super_admin', False) or impersonator() is not None:
        return None
    message = setting('maintenance_message') or 'We are doing some maintenance. Your data is safe; please try again soon.'
    body = jsonify(error=message) if _wants_json() else render_template('errors/maintenance.html', message=message)
    return body, 503, {'Retry-After': '1800'}


def enforce_account_state():
    endpoint = request.endpoint or ''
    if endpoint == 'static' or request.routing_exception is not None:
        return None          # unknown URL or wrong method: let it 404 / 405 as usual
    closed = _maintenance_response(endpoint)
    if closed is not None:
        return closed
    if not current_user.is_authenticated:
        return None

    reason = block_reason(current_user)
    if reason is None and current_user.must_reset_password:
        reason = PASSWORD_RESET_MESSAGE
    if reason:
        if session.get(IMPERSONATOR_KEY) and stop_impersonation() is not None:
            flash(f'You were returned to your own account. The user you were signed in as is blocked: {reason}', 'warning')
            return redirect(url_for('superadmin.dashboard'))
        logout_user()
        clear_auth_session()
        if _wants_json():
            return jsonify(error=reason), 401
        flash(reason, 'danger')
        return redirect(url_for('login'))

    if current_user.is_super_admin:
        if not endpoint.startswith('superadmin.') and endpoint not in SUPER_ADMIN_OUTSIDE:
            return redirect(url_for('superadmin.dashboard'))
        return None

    if session.get(IMPERSONATOR_KEY) and endpoint in IMPERSONATION_BLOCKED:
        flash("That isn't allowed while you are signed in as someone else.", 'warning')
        return redirect(url_for('dashboard'))

    workspace_id = (request.view_args or {}).get('workspace_id')
    if workspace_id is not None and not endpoint.startswith('superadmin.'):
        from models import Workspace
        ws = db.session.get(Workspace, workspace_id)
        if ws is not None and not ws.is_active:
            abort(404)
    return None

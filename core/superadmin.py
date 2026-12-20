"""Super admin: the platform operator, above every lab and workspace.

A super admin is a User with role 'super_admin'. They own no workspace, belong to none, and can only be
created with `flask create-superadmin <email>`. Routes live in routes/superadmin_routes.py; everything that
changes data lives here, and every change writes an AuditLog row.
"""
import json
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import abort, current_app, request, session
from flask_login import current_user, login_user
from werkzeug.security import generate_password_hash

from core import razorpay
from core.db import db
from core.plans import PLANS, own_plan
from core.ratelimit import client_ip
from models import (SUPER_ADMIN_ROLE, AuditLog, AutoRenewal, Batch, CellLine, Culture, Document, PlanTrial,
                    StorageLocation, Subscription, User, Workspace, WorkspaceMember)

LIVE_RENEWAL = ('created', 'authenticated', 'active', 'pending', 'halted')   # can still charge the customer
MAX_EXTEND_DAYS = 3650


class ActionError(Exception):
    """An action the super admin asked for that can't be done; the message is shown to them."""


# ---------------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------------

def is_super_admin(user=None):
    user = user if user is not None else current_user
    return bool(getattr(user, 'is_authenticated', False) and getattr(user, 'is_super_admin', False))


def super_admin_required(view):
    """Like login_required, but anyone who is not a super admin (signed out included) gets a plain 404,
    so the console's existence is not revealed."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_super_admin():
            abort(404)
        return view(*args, **kwargs)
    return wrapped


def _protect(actor, target):
    """Super admins can't act on themselves or on each other through the console."""
    if target is None:
        raise ActionError('That account no longer exists.')
    if target.id == actor.id:
        raise ActionError("You can't do that to your own account.")
    if target.is_super_admin:
        raise ActionError("Super admin accounts can't be changed from the console.")


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------

def audit(action, target_type=None, target_id=None, actor=None, **details):
    """Add an audit row to the session; the caller's commit saves it with the change it describes."""
    actor = actor if actor is not None else current_user
    row = AuditLog(actor_id=getattr(actor, 'id', None), action=action, target_type=target_type, target_id=target_id,
                   details=json.dumps(details, default=str) if details else None,
                   ip_address=client_ip() if request else None)
    db.session.add(row)
    return row


AUDIT_ACTIONS = {
    'superadmin_login': 'Signed in', 'user_ban': 'Banned user', 'user_unban': 'Unbanned user',
    'user_force_reset': 'Forced password reset', 'workspace_suspend': 'Suspended organization',
    'workspace_reactivate': 'Reactivated organization', 'workspace_delete': 'Deleted organization',
    'workspace_restore': 'Restored organization', 'subscription_cancel': 'Cancelled subscription',
    'subscription_change_plan': 'Changed plan', 'subscription_extend': 'Extended subscription',
    'impersonate_start': 'Started impersonating', 'impersonate_stop': 'Stopped impersonating',
    'user_features': 'Changed user features', 'user_message': 'Sent message', 'user_verify_email': 'Verified email by hand',
    'pricing_update': 'Changed pricing', 'features_update': 'Changed platform features', 'settings_update': 'Changed platform settings',
    'offer_create': 'Created offer', 'offer_end': 'Ended offer',
    'totp_enable': 'Turned on 2FA', 'totp_disable': 'Turned off 2FA', 'superadmin_created': 'Super admin created',
    'feedback_update': 'Answered feedback',
    'community_hide': 'Hid community post', 'community_restore': 'Restored community post',
    'community_dismiss': 'Dismissed community reports', 'community_line_add': 'Added community line page',
    'community_mute': 'Muted in community', 'community_unmute': 'Unmuted in community',
    'community_words': 'Changed community word lists',
}


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

def ban_user(actor, user, reason):
    _protect(actor, user)
    reason = (reason or '').strip()[:255]
    if not reason:
        raise ActionError('Give a reason for the ban; the user sees it when they try to sign in.')
    if user.is_banned:
        raise ActionError(f'{user.email} is already banned.')
    user.is_banned, user.banned_reason = True, reason
    audit('user_ban', 'user', user.id, actor, email=user.email, reason=reason)
    db.session.commit()


def unban_user(actor, user):
    _protect(actor, user)
    if not user.is_banned:
        raise ActionError(f'{user.email} is not banned.')
    old = user.banned_reason
    user.is_banned, user.banned_reason = False, None
    audit('user_unban', 'user', user.id, actor, email=user.email, previous_reason=old)
    db.session.commit()


def force_password_reset(actor, user):
    """Replace the password with an unknown random one (which signs out every session, see
    User.session_stamp) and make the user choose a new one through 'Forgot password'."""
    _protect(actor, user)
    user.password = generate_password_hash(secrets.token_urlsafe(32))
    user.must_reset_password = True
    audit('user_force_reset', 'user', user.id, actor, email=user.email)
    db.session.commit()


# ---------------------------------------------------------------------------
# Organizations (workspaces)
# ---------------------------------------------------------------------------

def suspend_workspace(actor, ws, reason):
    reason = (reason or '').strip()[:255]
    if not reason:
        raise ActionError('Give a reason for the suspension; the owner sees it when they try to sign in.')
    if ws.owner and ws.owner.is_super_admin:
        raise ActionError("A super admin's workspace can't be suspended.")
    if not ws.is_active:
        raise ActionError(f'{ws.name} is already suspended.')
    ws.is_active, ws.suspended_reason = False, reason
    audit('workspace_suspend', 'workspace', ws.id, actor, name=ws.name, reason=reason)
    db.session.commit()


def reactivate_workspace(actor, ws):
    if ws.deleted_at:
        raise ActionError('This organization is deleted. Restore it instead.')
    if ws.is_active:
        raise ActionError(f'{ws.name} is already active.')
    ws.is_active, ws.suspended_reason = True, None
    audit('workspace_reactivate', 'workspace', ws.id, actor, name=ws.name)
    db.session.commit()


def delete_workspace(actor, ws):
    """Soft delete: the row and all its data stay, but it is hidden and its owner is blocked."""
    if ws.deleted_at:
        raise ActionError(f'{ws.name} is already deleted.')
    ws.deleted_at, ws.is_active = datetime.utcnow(), False
    ws.suspended_reason = ws.suspended_reason or 'Organization deleted'
    audit('workspace_delete', 'workspace', ws.id, actor, name=ws.name)
    db.session.commit()


def restore_workspace(actor, ws):
    if not ws.deleted_at:
        raise ActionError(f'{ws.name} is not deleted.')
    ws.deleted_at, ws.is_active, ws.suspended_reason = None, True, None
    audit('workspace_restore', 'workspace', ws.id, actor, name=ws.name)
    db.session.commit()


# ---------------------------------------------------------------------------
# Subscriptions (one per account; a workspace runs on its owner's)
# ---------------------------------------------------------------------------

def subscription_state(user, now=None):
    """'none' | 'active' | 'past_due' | 'cancelled' | 'expired', as shown in the console."""
    now = now or datetime.utcnow()
    sub = user.subscription
    if sub is None or sub.plan == 'bench':
        return 'cancelled' if sub is not None and sub.status == 'cancelled' else 'none'
    if sub.status == 'cancelled':
        return 'cancelled'
    if sub.expires_at is not None and sub.expires_at <= now:
        return 'expired'
    return sub.status or 'active'


def _stop_renewals(user, except_plan=None):
    """Cancel the account's auto-renewals at Razorpay first, then in the database.
    Raises ActionError (and changes nothing) if Razorpay can't be reached."""
    renewals = AutoRenewal.query.filter(AutoRenewal.user_id == user.id, AutoRenewal.status.in_(LIVE_RENEWAL)).all()
    stopped = []
    for r in renewals:
        if except_plan and r.plan == except_plan:
            continue
        if razorpay.configured():
            try:
                razorpay.cancel_subscription(r.razorpay_subscription_id)
            except razorpay.RazorpayError as e:
                current_app.logger.error('Cancelling %s at Razorpay failed: %s', r.razorpay_subscription_id, e)
                raise ActionError(f'Razorpay could not cancel the auto-renewal ({e}). Nothing was changed; try again.')
        else:
            current_app.logger.warning('Razorpay is not configured; auto-renewal %s marked cancelled locally only',
                                       r.razorpay_subscription_id)
        r.status, r.cancelled_at = 'cancelled', datetime.utcnow()
        stopped.append(r.razorpay_subscription_id)
    return stopped


def _subscription_for(user):
    sub = user.subscription
    if sub is None:
        sub = Subscription(user_id=user.id, plan='bench')
        db.session.add(sub)
        user.subscription = sub
    return sub


def cancel_subscription(actor, user):
    """Stop billing at Razorpay and drop the account to the free Bench plan straight away."""
    _protect(actor, user)
    sub = user.subscription
    if sub is None or (sub.status == 'cancelled') or (sub.plan == 'bench' and not _live_renewals(user)):
        raise ActionError(f'{user.email} has no subscription to cancel.')
    stopped = _stop_renewals(user)
    previous = {'plan': sub.plan, 'expires_at': sub.expires_at, 'status': sub.status}
    sub.status, sub.cancelled_at = 'cancelled', datetime.utcnow()
    audit('subscription_cancel', 'user', user.id, actor, email=user.email, previous=previous,
          razorpay_cancelled=stopped)
    db.session.commit()


def _live_renewals(user):
    return AutoRenewal.query.filter(AutoRenewal.user_id == user.id, AutoRenewal.status.in_(LIVE_RENEWAL)).count()


def change_plan(actor, user, plan, days):
    """Set the plan by hand. Bench never expires; a paid plan runs `days` from today.
    Auto-renewals for any other plan are cancelled, or their next charge would switch the plan back."""
    _protect(actor, user)
    if plan not in PLANS:
        raise ActionError('Unknown plan.')
    if plan != 'bench' and not (1 <= days <= MAX_EXTEND_DAYS):
        raise ActionError(f'Days must be between 1 and {MAX_EXTEND_DAYS}.')
    sub = _subscription_for(user)
    previous = {'plan': sub.plan, 'expires_at': sub.expires_at, 'status': sub.status}
    stopped = _stop_renewals(user, except_plan=plan if plan != 'bench' else None)
    sub.plan = plan
    sub.expires_at = None if plan == 'bench' else datetime.utcnow() + timedelta(days=days)
    sub.status, sub.cancelled_at = 'active', None
    audit('subscription_change_plan', 'user', user.id, actor, email=user.email, plan=plan,
          expires_at=sub.expires_at, previous=previous, razorpay_cancelled=stopped)
    db.session.commit()


def extend_subscription(actor, user, days):
    """Add days to the current paid plan (or trial). Counts from today if it has already run out."""
    _protect(actor, user)
    if not (1 <= days <= MAX_EXTEND_DAYS):
        raise ActionError(f'Days must be between 1 and {MAX_EXTEND_DAYS}.')
    sub = user.subscription
    if sub is None or sub.plan == 'bench':
        raise ActionError(f'{user.email} is on the free plan. Use "Change plan" to give them a paid plan.')
    if sub.expires_at is None:
        raise ActionError('This plan never expires; there is nothing to extend.')
    now = datetime.utcnow()
    previous = {'expires_at': sub.expires_at, 'status': sub.status}
    trial = PlanTrial.query.filter_by(user_id=user.id).first()
    on_trial = trial is not None and trial.plan == sub.plan and trial.ends_at == sub.expires_at
    sub.expires_at = max(sub.expires_at, now) + timedelta(days=days)
    sub.status, sub.cancelled_at = 'active', None
    if on_trial:
        trial.ends_at = sub.expires_at          # keeps the "trial ends ..." banner in step
    audit('subscription_extend', 'user', user.id, actor, email=user.email, days=days, trial=on_trial,
          expires_at=sub.expires_at, previous=previous)
    db.session.commit()


# ---------------------------------------------------------------------------
# Impersonation ("log in as")
# ---------------------------------------------------------------------------

IMPERSONATOR_KEY = 'impersonator_id'


def impersonator():
    """The super admin behind the current session, while they are logged in as someone else."""
    uid = session.get(IMPERSONATOR_KEY)
    if not uid:
        return None
    user = db.session.get(User, uid)
    return user if user and user.is_super_admin and not user.is_banned else None


def start_impersonation(actor, user):
    _protect(actor, user)
    if user.is_banned:
        raise ActionError('This user is banned; unban them first.')
    if blocking_workspace(user):
        raise ActionError("This user's organization is suspended; reactivate it first.")
    audit('impersonate_start', 'user', user.id, actor, email=user.email)
    db.session.commit()
    login_user(user)
    session[IMPERSONATOR_KEY] = actor.id


def stop_impersonation():
    """Back to the super admin's own session. Returns them, or None if there was nothing to return to."""
    admin = impersonator()
    target_id = current_user.id if current_user.is_authenticated else None
    session.pop(IMPERSONATOR_KEY, None)
    if admin is None:
        return None
    audit('impersonate_stop', 'user', target_id, admin)
    db.session.commit()
    login_user(admin)
    return admin


# ---------------------------------------------------------------------------
# Who may use the app (enforced in core/enforcement.py and at login)
# ---------------------------------------------------------------------------

def blocking_workspace(user):
    """A suspended or deleted workspace this user owns, if any: that blocks the owner entirely."""
    return (Workspace.query.filter(Workspace.owner_id == user.id, Workspace.is_active.is_(False))
            .order_by(Workspace.id).first())


def block_reason(user):
    """Why this account may not use the app right now, or None."""
    if user.is_banned:
        why = f' Reason: {user.banned_reason}.' if user.banned_reason else ''
        return f'This account has been suspended by Cell Vault.{why} Contact support if you think this is a mistake.'
    ws = blocking_workspace(user)
    if ws is not None:
        if ws.deleted_at:
            return f'The organization "{ws.name}" has been closed. Contact support to restore it.'
        why = f' Reason: {ws.suspended_reason}.' if ws.suspended_reason else ''
        return f'The organization "{ws.name}" has been suspended.{why} Contact support to reactivate it.'
    return None


# ---------------------------------------------------------------------------
# Creating a super admin (CLI only)
# ---------------------------------------------------------------------------

def create_super_admin(email, password):
    email = (email or '').strip().lower()
    if not email or '@' not in email:
        raise ActionError('Give a valid email address.')
    if User.query.filter(db.func.lower(User.email) == email).first():
        raise ActionError(f'An account with {email} already exists. A super admin must be a separate account '
                          'that belongs to no lab; use another address.')
    base = ''.join(c for c in email.split('@')[0] if c.isalnum())[:14] or 'admin'
    username, n = f'sa_{base}', 1
    while User.query.filter(db.func.lower(User.username) == username.lower()).first():
        n += 1
        username = f'sa_{base}{n}'[:20]
    user = User(username=username, email=email, password=generate_password_hash(password), role=SUPER_ADMIN_ROLE,
                role_id=None, workspace_id=None, is_email_verified=True, email_verified_at=datetime.utcnow(),
                full_name='Super admin', company='Cell Vault', designation='Platform administrator')
    db.session.add(user)
    db.session.flush()
    audit('superadmin_created', 'user', user.id, actor=user, email=email, via='cli')
    db.session.commit()
    return user


# ---------------------------------------------------------------------------
# Read side: numbers and lists for the console
# ---------------------------------------------------------------------------

def _regular_users():
    return User.query.filter(db.or_(User.role.is_(None), User.role != SUPER_ADMIN_ROLE))


def dashboard_stats(now=None):
    now = now or datetime.utcnow()
    paid_live = Subscription.query.filter(Subscription.plan != 'bench', Subscription.status != 'cancelled',
                                          db.or_(Subscription.expires_at.is_(None), Subscription.expires_at > now))
    return {
        'orgs': Workspace.query.filter(Workspace.deleted_at.is_(None)).count(),
        'orgs_suspended': Workspace.query.filter(Workspace.deleted_at.is_(None), Workspace.is_active.is_(False)).count(),
        'users': _regular_users().count(),
        'users_banned': _regular_users().filter(User.is_banned.is_(True)).count(),
        'subs_active': paid_live.count(),
        'subs_past_due': paid_live.filter(Subscription.status == 'past_due').count(),
        'subs_cancelled': Subscription.query.filter(Subscription.status == 'cancelled').count(),
        'trials_running': PlanTrial.query.filter(PlanTrial.ends_at > now).count(),
    }


def org_query(search='', state=''):
    q = Workspace.query.outerjoin(User, User.id == Workspace.owner_id)
    if state == 'deleted':
        q = q.filter(Workspace.deleted_at.isnot(None))
    else:
        q = q.filter(Workspace.deleted_at.is_(None))
        if state == 'active':
            q = q.filter(Workspace.is_active.is_(True))
        elif state == 'suspended':
            q = q.filter(Workspace.is_active.is_(False))
    if search:
        like = f'%{search.lower()}%'
        q = q.filter(db.or_(db.func.lower(Workspace.name).like(like), db.func.lower(User.email).like(like)))
    return q.order_by(Workspace.created_at.desc())


def member_counts(workspace_ids):
    if not workspace_ids:
        return {}
    rows = (db.session.query(WorkspaceMember.workspace_id, db.func.count(WorkspaceMember.id))
            .filter(WorkspaceMember.workspace_id.in_(workspace_ids)).group_by(WorkspaceMember.workspace_id).all())
    return dict(rows)


def org_user_ids(ws):
    ids = {ws.owner_id}
    ids.update(uid for (uid,) in db.session.query(WorkspaceMember.user_id).filter_by(workspace_id=ws.id))
    return ids


def inventory_counts(user_ids):
    user_ids = list(user_ids)
    if not user_ids:
        return dict(cell_lines=0, vials=0, batches=0, documents=0, cultures=0)
    line_ids = db.session.query(CellLine.id).filter(CellLine.user_id.in_(user_ids))
    return {
        'cell_lines': CellLine.query.filter(CellLine.user_id.in_(user_ids)).count(),
        'vials': StorageLocation.query.filter(StorageLocation.user_id.in_(user_ids)).count(),
        'batches': Batch.query.filter(Batch.cell_line_id.in_(line_ids)).count(),
        'documents': Document.query.filter(Document.user_id.in_(user_ids)).count(),
        'cultures': Culture.query.filter(Culture.user_id.in_(user_ids)).count(),
    }


def user_query(search='', workspace_id=None, role='', banned=''):
    q = User.query
    if search:
        like = f'%{search.lower()}%'
        q = q.filter(db.or_(db.func.lower(User.email).like(like), db.func.lower(User.username).like(like),
                            db.func.lower(db.func.coalesce(User.full_name, '')).like(like)))
    if workspace_id:
        member_ids = db.session.query(WorkspaceMember.user_id).filter(WorkspaceMember.workspace_id == workspace_id)
        owner_ids = db.session.query(Workspace.owner_id).filter(Workspace.id == workspace_id)
        q = q.filter(db.or_(User.id.in_(member_ids), User.id.in_(owner_ids)))
    if role:
        q = q.filter(User.role == role)
    if banned == 'yes':
        q = q.filter(User.is_banned.is_(True))
    elif banned == 'no':
        q = q.filter(User.is_banned.is_(False))
    return q.order_by(User.date_joined.desc())


def user_workspaces(user):
    owned = Workspace.query.filter_by(owner_id=user.id).all()
    owned_ids = {w.id for w in owned}
    rows = [dict(ws=w, role='owner') for w in owned]
    for m in WorkspaceMember.query.filter_by(user_id=user.id).all():
        if m.workspace_id not in owned_ids and m.workspace:
            rows.append(dict(ws=m.workspace, role=m.role.name if m.role else 'member'))
    return rows


def audit_query(actor_id=None, action='', date_from=None, date_to=None):
    q = AuditLog.query
    if actor_id:
        q = q.filter(AuditLog.actor_id == actor_id)
    if action:
        q = q.filter(AuditLog.action == action)
    if date_from:
        q = q.filter(AuditLog.created_at >= date_from)
    if date_to:
        q = q.filter(AuditLog.created_at < date_to + timedelta(days=1))
    return q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())


def plan_label(user):
    return PLANS[own_plan(user)]['name']

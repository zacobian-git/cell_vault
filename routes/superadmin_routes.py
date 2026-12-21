"""Super admin console at /superadmin: every lab, every user, billing state and the audit log.

Only super admins see it; everyone else gets a 404. Handlers parse the request and call core/superadmin.py,
which does the work and writes the audit log.
"""
from datetime import datetime, timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user
from markupsafe import Markup

from core import totp
from core.db import db
from core.helpers import is_safe_redirect
from core.plans import (CURRENCIES, FEATURE_LABELS, PLAN_ORDER, PLANS, PRICES, features_for, format_money, own_plan,
                        prices)
from core.platform_admin import (ANNOUNCEMENT_LEVELS, create_offer, end_offer, message_user, offer_rows, offers_for_user,
                                 payment_query, revenue, set_platform_features, set_platform_settings, set_pricing,
                                 set_user_features, user_overrides, verify_email)
from core.platform_settings import setting
from core.platform_stats import DEFAULT_RANGE, ENDING_SOON_DAYS, RANGES, overview
from core.ratelimit import client_ip, too_many
from core.superadmin import (AUDIT_ACTIONS, ActionError, audit, audit_query, ban_user, cancel_subscription, change_plan,
                             dashboard_stats, delete_workspace, extend_subscription, force_password_reset,
                             impersonator, inventory_counts, is_super_admin, member_counts, org_query, org_user_ids,
                             reactivate_workspace, restore_workspace, start_impersonation, stop_impersonation,
                             subscription_state, super_admin_required, suspend_workspace, unban_user, user_query,
                             user_workspaces)
from models import SUPER_ADMIN_ROLE, AuditLog, AutoRenewal, Offer, Role, User, Workspace

superadmin_bp = Blueprint('superadmin', __name__, url_prefix='/superadmin', template_folder='superadmin_templates')

PER_PAGE = 25
# Reachable while logged in as someone else (the session's user is then not a super admin)
OPEN_ENDPOINTS = {'superadmin.stop_impersonating'}
# All a super admin without two-factor authentication can open
TWO_FACTOR_SETUP = {'superadmin.security'}


@superadmin_bp.before_request
def _only_super_admins():
    """Second lock on the whole blueprint, in case a route ever misses its decorator. Also: only from the
    allowed IP addresses when SUPERADMIN_ALLOWED_IPS is set, and nothing but the Security page until the
    super admin has turned on two-factor authentication."""
    if request.endpoint in OPEN_ENDPOINTS:
        return None
    if not is_super_admin():
        abort(404)
    allowed = current_app.config.get('SUPERADMIN_ALLOWED_IPS')
    if allowed and client_ip() not in allowed:
        current_app.logger.warning('SECURITY: super admin %s refused from %s (not in SUPERADMIN_ALLOWED_IPS)',
                                   current_user.id, client_ip())
        abort(404)
    if (current_app.config.get('SUPERADMIN_REQUIRE_2FA', True) and not current_user.totp_secret
            and request.endpoint not in TWO_FACTOR_SETUP):
        flash('Turn on two-factor authentication before using the console.', 'warning')
        return redirect(url_for('superadmin.security'))
    return None


@superadmin_bp.context_processor
def _console_context():
    return {'AUDIT_ACTIONS': AUDIT_ACTIONS, 'PLAN_ORDER': PLAN_ORDER, 'PLANS': PLANS,
            'maintenance_on': setting('maintenance')}


def _back(default):
    target = request.form.get('next')
    return redirect(target if is_safe_redirect(target) else default)


def _do(action, *args, success, default):
    """Run one console action; ActionError becomes a red message instead of a crash."""
    try:
        action(current_user, *args)
    except ActionError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    else:
        flash(success, 'success')
    return _back(default)


def _int_arg(name, source=None):
    value = (source or request.args).get(name, '')
    return int(value) if str(value).isdigit() else None


def _date_arg(name):
    try:
        return datetime.strptime(request.args.get(name, ''), '%Y-%m-%d')
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@superadmin_bp.route('/')
@super_admin_required
def dashboard():
    recent = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(8).all()
    newest = (User.query.filter(User.role != SUPER_ADMIN_ROLE).order_by(User.date_joined.desc()).limit(6).all())
    range_key = request.args.get('range')
    data = overview(range_key if range_key in RANGES else DEFAULT_RANGE)
    return render_template('superadmin/dashboard.html', stats=dashboard_stats(), recent=recent, newest=newest, data=data,
                           RANGES=RANGES, ENDING_SOON_DAYS=ENDING_SOON_DAYS)


# ---------------------------------------------------------------------------
# Organizations
# ---------------------------------------------------------------------------

@superadmin_bp.route('/orgs')
@super_admin_required
def orgs():
    q = (request.args.get('q') or '').strip()[:100]
    state = request.args.get('state', '')
    page = org_query(q, state).paginate(page=_int_arg('page') or 1, per_page=PER_PAGE, error_out=False)
    counts = member_counts([w.id for w in page.items])
    rows = [dict(ws=w, plan=PLANS[own_plan(w.owner)]['name'] if w.owner else '-',
                 status=subscription_state(w.owner) if w.owner else 'none',
                 users=max(counts.get(w.id, 0), 1)) for w in page.items]
    return render_template('superadmin/orgs.html', page=page, rows=rows, q=q, state=state)


@superadmin_bp.route('/orgs/<int:workspace_id>')
@super_admin_required
def org_detail(workspace_id):
    ws = db.get_or_404(Workspace, workspace_id)
    ids = org_user_ids(ws)
    members = User.query.filter(User.id.in_(ids)).order_by(User.date_joined).all()
    roles = {m.user_id: (m.role.name if m.role else 'member') for m in ws.members}
    roles[ws.owner_id] = 'owner'
    return render_template('superadmin/org_detail.html', ws=ws, owner=ws.owner, members=members, roles=roles,
                           counts=inventory_counts(ids), status=subscription_state(ws.owner) if ws.owner else 'none',
                           plan=own_plan(ws.owner) if ws.owner else 'bench')


def _org_action(fn, workspace_id, success, *extra):
    ws = db.get_or_404(Workspace, workspace_id)
    return _do(fn, ws, *extra, success=success.format(name=ws.name),
               default=url_for('superadmin.org_detail', workspace_id=ws.id))


@superadmin_bp.route('/orgs/<int:workspace_id>/suspend', methods=['POST'])
@super_admin_required
def org_suspend(workspace_id):
    return _org_action(suspend_workspace, workspace_id, '{name} is suspended. Its owner has been signed out.',
                       request.form.get('reason'))


@superadmin_bp.route('/orgs/<int:workspace_id>/reactivate', methods=['POST'])
@super_admin_required
def org_reactivate(workspace_id):
    return _org_action(reactivate_workspace, workspace_id, '{name} is active again.')


@superadmin_bp.route('/orgs/<int:workspace_id>/delete', methods=['POST'])
@super_admin_required
def org_delete(workspace_id):
    return _org_action(delete_workspace, workspace_id, '{name} is deleted (its data is kept and can be restored).')


@superadmin_bp.route('/orgs/<int:workspace_id>/restore', methods=['POST'])
@super_admin_required
def org_restore(workspace_id):
    return _org_action(restore_workspace, workspace_id, '{name} is restored.')


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

@superadmin_bp.route('/users')
@super_admin_required
def users():
    q = (request.args.get('q') or '').strip()[:100]
    org = _int_arg('org')
    role = request.args.get('role', '')
    banned = request.args.get('banned', '')
    page = user_query(q, org, role, banned).paginate(page=_int_arg('page') or 1, per_page=PER_PAGE, error_out=False)
    roles = sorted({r.name for r in Role.query.all()} | {SUPER_ADMIN_ROLE})
    orgs = Workspace.query.filter(Workspace.deleted_at.is_(None)).order_by(Workspace.name).all()
    return render_template('superadmin/users.html', page=page, q=q, org=org, role=role, banned=banned,
                           roles=roles, orgs=orgs, subscription_state=subscription_state, own_plan=own_plan)


@superadmin_bp.route('/users/<int:user_id>')
@super_admin_required
def user_detail(user_id):
    user = db.get_or_404(User, user_id)
    renewals = AutoRenewal.query.filter_by(user_id=user.id).order_by(AutoRenewal.created_at.desc()).limit(5).all()
    history = (AuditLog.query.filter_by(target_type='user', target_id=user.id)
               .order_by(AuditLog.created_at.desc()).limit(20).all())
    return render_template('superadmin/user_detail.html', user=user, workspaces=user_workspaces(user),
                           plan=own_plan(user), status=subscription_state(user), renewals=renewals,
                           history=history, counts=inventory_counts([user.id]),
                           FEATURE_LABELS=FEATURE_LABELS, overrides=user_overrides(user), has=features_for(user),
                           features_off=setting('features_off'), user_offers=offer_rows(offers_for_user(user)),
                           now=datetime.utcnow(), last_day=lambda end: (end - timedelta(days=1)).strftime('%Y-%m-%d'),
                           protected=user.is_super_admin or user.id == current_user.id)


def _user_action(fn, user_id, success, *extra):
    user = db.get_or_404(User, user_id)
    return _do(fn, user, *extra, success=success.format(email=user.email),
               default=url_for('superadmin.user_detail', user_id=user.id))


@superadmin_bp.route('/users/<int:user_id>/ban', methods=['POST'])
@super_admin_required
def user_ban(user_id):
    return _user_action(ban_user, user_id, '{email} is banned and has been signed out.', request.form.get('reason'))


@superadmin_bp.route('/users/<int:user_id>/unban', methods=['POST'])
@super_admin_required
def user_unban(user_id):
    return _user_action(unban_user, user_id, '{email} can sign in again.')


@superadmin_bp.route('/users/<int:user_id>/force-reset', methods=['POST'])
@super_admin_required
def user_force_reset(user_id):
    return _user_action(force_password_reset, user_id,
                        '{email} has been signed out everywhere and must set a new password with "Forgot password".')


@superadmin_bp.route('/users/<int:user_id>/features', methods=['POST'])
@super_admin_required
def user_features(user_id):
    return _user_action(set_user_features, user_id, 'Features and limits of {email} saved.', request.form)


@superadmin_bp.route('/users/<int:user_id>/message', methods=['POST'])
@super_admin_required
def user_message(user_id):
    return _user_action(message_user, user_id, 'Message sent to the notifications of {email}.', request.form.get('message'))


@superadmin_bp.route('/users/<int:user_id>/verify-email', methods=['POST'])
@super_admin_required
def user_verify_email(user_id):
    return _user_action(verify_email, user_id, '{email} is marked as verified.')


@superadmin_bp.route('/users/<int:user_id>/subscription/cancel', methods=['POST'])
@super_admin_required
def subscription_cancel(user_id):
    return _user_action(cancel_subscription, user_id,
                        'Subscription of {email} cancelled; auto-renewal stopped at Razorpay. They are on Bench now.')


@superadmin_bp.route('/users/<int:user_id>/subscription/plan', methods=['POST'])
@super_admin_required
def subscription_plan(user_id):
    plan = request.form.get('plan', '')
    days = _int_arg('days', request.form) or 0
    return _user_action(change_plan, user_id, f'{{email}} is now on {PLANS.get(plan, {}).get("name", plan)}.', plan, days)


@superadmin_bp.route('/users/<int:user_id>/subscription/extend', methods=['POST'])
@super_admin_required
def subscription_extend(user_id):
    days = _int_arg('days', request.form) or 0
    return _user_action(extend_subscription, user_id, f'Plan of {{email}} extended by {days} days.', days)


# ---------------------------------------------------------------------------
# Platform: pricing, features, offers, payments, settings
# ---------------------------------------------------------------------------

@superadmin_bp.route('/pricing', methods=['GET', 'POST'])
@super_admin_required
def pricing():
    if request.method == 'POST':
        return _do(set_pricing, request.form, success='Pricing saved. New checkouts use it now.',
                   default=url_for('superadmin.pricing'))
    return render_template('superadmin/pricing.html', current=prices(), defaults=PRICES, currencies=CURRENCIES,
                           **{k: setting(k) for k in ('trial_enabled', 'trial_days', 'bench_cell_lines')})


@superadmin_bp.route('/features', methods=['GET', 'POST'])
@super_admin_required
def features():
    if request.method == 'POST':
        return _do(set_platform_features, request.form.getlist('enabled'), success='Feature switches saved.',
                   default=url_for('superadmin.features'))
    return render_template('superadmin/features.html', labels=FEATURE_LABELS, off=setting('features_off'))


@superadmin_bp.route('/offers', methods=['GET', 'POST'])
@super_admin_required
def offers():
    form = {'emails': (request.args.get('email') or '')[:120]}
    if request.method == 'POST':
        try:
            offer = create_offer(current_user, request.form)
        except ActionError as e:
            db.session.rollback()
            flash(str(e), 'danger')
            form = request.form             # keep what was typed
        else:
            flash(f'"{offer.title}" is live.', 'success')
            return redirect(url_for('superadmin.offers'))
    page = Offer.query.order_by(Offer.id.desc()).paginate(page=_int_arg('page') or 1, per_page=PER_PAGE, error_out=False)
    return render_template('superadmin/offers.html', page=page, rows=offer_rows(page.items), form=form, paid_plans=list(PRICES))


@superadmin_bp.route('/offers/<int:offer_id>/end', methods=['POST'])
@super_admin_required
def offer_end(offer_id):
    offer = db.get_or_404(Offer, offer_id)
    return _do(end_offer, offer, success=f'"{offer.title}" has ended.', default=url_for('superadmin.offers'))


@superadmin_bp.route('/payments')
@super_admin_required
def payments():
    q, status = (request.args.get('q') or '').strip()[:100], request.args.get('status', '')
    page = payment_query(q, status).paginate(page=_int_arg('page') or 1, per_page=PER_PAGE, error_out=False)
    return render_template('superadmin/payments.html', page=page, q=q, status=status, format_money=format_money,
                           recent=revenue(datetime.utcnow() - timedelta(days=30)), total=revenue())


# ---------------------------------------------------------------------------
# Feedback from users
# ---------------------------------------------------------------------------

@superadmin_bp.route('/feedback')
@super_admin_required
def feedback_list():
    from core.feedback import CATEGORIES, STATUSES
    from models import Feedback
    status, category = request.args.get('status', 'open'), request.args.get('category', '')
    q = Feedback.query
    if status == 'open':
        q = q.filter(Feedback.status != 'resolved')
    elif status in STATUSES:
        q = q.filter(Feedback.status == status)
    if category in CATEGORIES:
        q = q.filter(Feedback.category == category)
    page = q.order_by(Feedback.created_at.desc()).paginate(page=_int_arg('page') or 1, per_page=PER_PAGE, error_out=False)
    counts = dict(db.session.query(Feedback.status, db.func.count(Feedback.id)).group_by(Feedback.status).all())
    return render_template('superadmin/feedback.html', page=page, status=status, category=category, counts=counts,
                           CATEGORIES=CATEGORIES, STATUSES=STATUSES)


@superadmin_bp.route('/feedback/<int:feedback_id>', methods=['POST'])
@super_admin_required
def feedback_update(feedback_id):
    from core.feedback import FeedbackError, answer
    from models import Feedback
    fb = db.session.get(Feedback, feedback_id) or abort(404)
    try:
        changed = answer(current_user, fb, request.form.get('status'), request.form.get('reply'))
    except FeedbackError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    else:
        flash('Reply sent to ' + fb.user.email + '.' if 'reply' in changed else 'Status updated.', 'success')
    return _back(url_for('superadmin.feedback_list'))


# ---------------------------------------------------------------------------
# Community moderation
# ---------------------------------------------------------------------------

@superadmin_bp.route('/community')
@super_admin_required
def community():
    from core import community as cm
    from models import CommunityLine, CommunityPost, CommunityReport
    view = request.args.get('view', 'reported')
    if view == 'pending':
        q = CommunityPost.query.filter(CommunityPost.pending.is_(True))
    elif view == 'hidden':
        q = CommunityPost.query.filter(CommunityPost.hidden.is_(True))
    elif view == 'all':
        q = CommunityPost.query
    else:
        view = 'reported'
        reported = db.session.query(CommunityReport.post_id).filter(CommunityReport.status == 'open')
        q = CommunityPost.query.filter(CommunityPost.id.in_(reported))
    page = q.order_by(CommunityPost.created_at.desc()).paginate(page=_int_arg('page') or 1, per_page=PER_PAGE, error_out=False)
    counts = {
        'reported': db.session.query(db.func.count(db.distinct(CommunityReport.post_id))).filter(CommunityReport.status == 'open').scalar(),
        'pending': CommunityPost.query.filter(CommunityPost.pending.is_(True)).count(),
        'hidden': CommunityPost.query.filter(CommunityPost.hidden.is_(True)).count(),
        'all': CommunityPost.query.count(),
        'lines': CommunityLine.query.count(),
    }
    from core.community_filter import BLOCKED_WORDS, REVIEW_WORDS
    authors = {p.author_id for p in page.items}
    return render_template('superadmin/community.html', page=page, view=view, counts=counts,
                           profiles=cm.profiles_for(page.items), label=cm.author_label, TOPICS=cm.TOPICS,
                           strikes={a: cm.strike_count(a) for a in authors}, muted=cm.muted, STRIKES=cm.STRIKES_TO_MUTE,
                           extra_blocked=setting('community_blocked_words'), extra_review=setting('community_review_words'),
                           builtin_blocked=len(BLOCKED_WORDS), builtin_review=len(REVIEW_WORDS))


@superadmin_bp.route('/community/post/<int:post_id>', methods=['POST'])
@super_admin_required
def community_moderate(post_id):
    from core import community as cm
    from models import CommunityPost
    post = db.session.get(CommunityPost, post_id) or abort(404)
    action = request.form.get('action')
    if action == 'hide':
        strike = request.form.get('strike') == '1'
        now_muted = cm.hide(current_user, post, request.form.get('reason'), strike=strike)
        audit('community_hide', 'community_post', post.id, reason=post.hidden_reason, author_id=post.author_id, strike=strike)
        message = 'Post hidden' + (' and a strike given' if strike else '') + ('; the author is now muted.' if now_muted else '.')
    elif action == 'restore':
        approving = post.pending
        cm.restore(current_user, post)
        audit('community_restore', 'community_post', post.id, author_id=post.author_id, approved=approving)
        message = 'Approved; the post is live.' if approving else 'Post visible again.'
    elif action == 'dismiss':
        cm.dismiss_reports(current_user, post)
        audit('community_dismiss', 'community_post', post.id)
        message = 'Reports dismissed; the post stays as it is.'
    else:
        abort(400)
    db.session.commit()
    flash(message, 'success')
    return _back(url_for('superadmin.community'))


@superadmin_bp.route('/community/user/<int:user_id>/mute', methods=['POST'])
@super_admin_required
def community_mute(user_id):
    from core import community as cm
    if request.form.get('action') == 'unmute':
        cm.unmute(current_user, user_id)
        audit('community_unmute', 'user', user_id)
        db.session.commit()
        flash('They can post again.', 'success')
        return _back(url_for('superadmin.community'))
    days = _int_arg('days', request.form) or 7
    try:
        cm.mute(current_user, user_id, min(days, 365), request.form.get('reason'))
    except cm.CommunityError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    else:
        audit('community_mute', 'user', user_id, days=days, reason=request.form.get('reason'))
        db.session.commit()
        flash(f'Muted for {days} days.', 'success')
    return _back(url_for('superadmin.community'))


@superadmin_bp.route('/community/words', methods=['POST'])
@super_admin_required
def community_words():
    from core.platform_settings import save_settings

    def words(field):
        seen = []
        for w in (request.form.get(field) or '').replace(',', '\n').split('\n'):
            w = ' '.join(w.lower().split())[:60]
            if w and w not in seen:
                seen.append(w)
        return seen[:500]
    new = {'community_blocked_words': words('blocked'), 'community_review_words': words('review')}
    previous = {k: setting(k) for k in new}
    if new == previous:
        flash('Nothing was changed.', 'info')
        return _back(url_for('superadmin.community'))
    save_settings(new)
    audit('community_words', 'platform', None, new=new, previous=previous)
    db.session.commit()
    flash('Word lists saved. They apply to new posts from now on.', 'success')
    return _back(url_for('superadmin.community'))


@superadmin_bp.route('/community/lines', methods=['POST'])
@super_admin_required
def community_add_line():
    from core import community as cm
    try:
        line = cm.add_line(request.form.get('name'), request.form.get('aliases'), request.form.get('species'),
                           request.form.get('tissue'))
        db.session.flush()
    except cm.CommunityError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    else:
        audit('community_line_add', 'community_line', line.id, name=line.name)
        db.session.commit()
        flash(f'Page for {line.name} added.', 'success')
    return _back(url_for('superadmin.community'))


@superadmin_bp.route('/settings', methods=['GET', 'POST'])
@super_admin_required
def settings():
    if request.method == 'POST':
        return _do(set_platform_settings, request.form, success='Settings saved.', default=url_for('superadmin.settings'))
    keys = ('signups_open', 'maintenance', 'maintenance_message', 'announcement', 'announcement_level')
    return render_template('superadmin/settings.html', levels=ANNOUNCEMENT_LEVELS, **{k: setting(k) for k in keys})


# ---------------------------------------------------------------------------
# Impersonation
# ---------------------------------------------------------------------------

@superadmin_bp.route('/users/<int:user_id>/impersonate', methods=['POST'])
@super_admin_required
def impersonate(user_id):
    user = db.get_or_404(User, user_id)
    admin = current_user._get_current_object()
    try:
        start_impersonation(admin, user)
    except ActionError as e:
        db.session.rollback()
        flash(str(e), 'danger')
        return redirect(url_for('superadmin.user_detail', user_id=user.id))
    flash(f'You are now signed in as {user.email}. Everything you do is logged.', 'warning')
    return redirect(url_for('dashboard'))


@superadmin_bp.route('/stop-impersonating', methods=['POST'])
def stop_impersonating():
    target_id = current_user.id if current_user.is_authenticated else None
    if stop_impersonation() is None:
        abort(404)
    flash('Back to your super admin account.', 'success')
    return redirect(url_for('superadmin.user_detail', user_id=target_id) if target_id else url_for('superadmin.dashboard'))


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------

@superadmin_bp.route('/audit')
@super_admin_required
def audit_log():
    actor = _int_arg('actor')
    action = request.args.get('action', '')
    date_from, date_to = _date_arg('from'), _date_arg('to')
    page = audit_query(actor, action, date_from, date_to).paginate(page=_int_arg('page') or 1,
                       per_page=50, error_out=False)
    actors = User.query.filter(User.role == SUPER_ADMIN_ROLE).order_by(User.email).all()
    return render_template('superadmin/audit.html', page=page, actors=actors, actor=actor, action=action,
                           date_from=request.args.get('from', ''), date_to=request.args.get('to', ''))


# ---------------------------------------------------------------------------
# Two-factor authentication for the super admin's own account
# ---------------------------------------------------------------------------

@superadmin_bp.route('/security', methods=['GET', 'POST'])
@super_admin_required
def security():
    from routes.inventory_routes import _qr_svg
    if current_user.totp_secret:
        return render_template('superadmin/security.html', enabled=True, **_security_events())
    secret = session.get('totp_setup_secret') or totp.new_secret()
    session['totp_setup_secret'] = secret
    if request.method == 'POST':
        if too_many('totp-setup', str(current_user.id), 10, 900):
            abort(429)
        if totp.verify(secret, request.form.get('code')):
            current_user.totp_secret = secret
            session.pop('totp_setup_secret', None)
            audit('totp_enable', 'user', current_user.id)
            db.session.commit()
            flash('Two-factor authentication is on. You will need a code from your app every time you sign in.', 'success')
            return redirect(url_for('superadmin.security'))
        flash('That code did not match. Check the time on your phone and try the newest code.', 'danger')
    uri = totp.provisioning_uri(secret, current_user.email)
    return render_template('superadmin/security.html', enabled=False, secret=secret, qr=Markup(_qr_svg(uri)),
                           **_security_events())


def _security_events():
    """The notable sign-in events of the last 30 days (failures, locks, new devices, guessing), newest first."""
    from core.security import EVENT_LABELS, NOTABLE
    from models import SecurityEvent
    since = datetime.utcnow() - timedelta(days=30)
    events = (SecurityEvent.query.filter(SecurityEvent.kind.in_(NOTABLE), SecurityEvent.created_at >= since)
              .order_by(SecurityEvent.created_at.desc()).limit(100).all())
    day = datetime.utcnow() - timedelta(days=1)
    return {'events': events, 'event_labels': EVENT_LABELS,
            'failed_today': SecurityEvent.query.filter(SecurityEvent.kind == 'login_failed',
                                                       SecurityEvent.created_at >= day).count(),
            'alert_email': current_app.config.get('SECURITY_ALERT_EMAIL') or current_app.config.get('SUPPORT_EMAIL')}


@superadmin_bp.route('/security/disable', methods=['POST'])
@super_admin_required
def security_disable():
    if too_many('totp-setup', str(current_user.id), 10, 900):
        abort(429)
    if not current_user.totp_secret or not totp.verify(current_user.totp_secret, request.form.get('code')):
        flash('Enter a current code from your authenticator app to turn 2FA off.', 'danger')
        return redirect(url_for('superadmin.security'))
    current_user.totp_secret = None
    audit('totp_disable', 'user', current_user.id)
    db.session.commit()
    flash('Two-factor authentication is off.', 'warning')
    return redirect(url_for('superadmin.security'))


def impersonation_context():
    """For the banner in templates/base.html (registered on the app)."""
    admin = impersonator() if session.get('impersonator_id') else None
    return {'impersonator': admin}

"""Super admin: access control, ban and suspension enforcement, subscription cancellation, audit log."""
import json
from datetime import datetime, timedelta

import pytest

from core import razorpay, totp
from core.db import db
from core.plans import grant_plan, own_plan
from core.superadmin import ActionError, ban_user, cancel_subscription, suspend_workspace
from models import AuditLog, AutoRenewal, CellLine, Subscription, User, Workspace

CONSOLE_PAGES = ['/superadmin/', '/superadmin/orgs', '/superadmin/users', '/superadmin/audit', '/superadmin/security']


def audit_rows(action):
    db.session.expire_all()
    return AuditLog.query.filter_by(action=action).all()


# ---------------------------------------------------------------------------
# super_admin_required: 404 for everyone else
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('path', CONSOLE_PAGES)
def test_console_is_404_when_signed_out(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.parametrize('path', CONSOLE_PAGES)
def test_console_is_404_for_regular_users(client, helpers, path):
    helpers.sign_in(client, helpers.user())
    assert client.get(path).status_code == 404


def test_console_actions_are_404_for_regular_users(client, helpers):
    victim = helpers.user()
    helpers.sign_in(client, helpers.user())
    r = client.post(f'/superadmin/users/{victim.id}/ban', data={'reason': 'x'})
    assert r.status_code == 404
    assert helpers.fresh(User, victim.id).is_banned is False


def test_console_loads_for_super_admin(client, helpers):
    owner = helpers.user(plan='lab')
    ws = helpers.workspace(owner, [helpers.user()])
    helpers.sign_in(client, helpers.user(super_admin=True))
    for path in CONSOLE_PAGES + [f'/superadmin/orgs/{ws.id}', f'/superadmin/users/{owner.id}',
                                 '/superadmin/users?q=lab&banned=no', '/superadmin/orgs?state=suspended',
                                 '/superadmin/audit?action=user_ban&from=2020-01-01&to=2030-01-01']:
        assert client.get(path).status_code == 200, path


def test_super_admin_is_kept_in_the_console(client, helpers):
    helpers.sign_in(client, helpers.user(super_admin=True))
    for path in ['/dashboard', '/cell-lines', '/team/workspaces', '/billing/', '/culture/']:
        r = client.get(path)
        assert r.status_code == 302 and r.headers['Location'].endswith('/superadmin/'), path


def test_actions_require_post(client, helpers):
    target = helpers.user()
    helpers.sign_in(client, helpers.user(super_admin=True))
    assert client.get(f'/superadmin/users/{target.id}/ban').status_code == 405


def test_actions_require_csrf_token(app, client, helpers):
    target = helpers.user()
    helpers.sign_in(client, helpers.user(super_admin=True))
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        r = client.post(f'/superadmin/users/{target.id}/ban', data={'reason': 'spam'})
    finally:
        app.config['WTF_CSRF_ENABLED'] = False
    assert r.status_code == 302                  # sent back with "the form expired", nothing done
    assert helpers.fresh(User, target.id).is_banned is False


def test_super_admin_cannot_act_on_self_or_other_super_admins(client, helpers):
    me, other = helpers.user(super_admin=True), helpers.user(super_admin=True)
    helpers.sign_in(client, me)
    for target in (me, other):
        client.post(f'/superadmin/users/{target.id}/ban', data={'reason': 'x'})
        client.post(f'/superadmin/users/{target.id}/force-reset')
        client.post(f'/superadmin/users/{target.id}/impersonate')
        t = helpers.fresh(User, target.id)
        assert not t.is_banned and not t.must_reset_password and t.is_super_admin
    with pytest.raises(ActionError):
        ban_user(me, other, 'nope')


def test_cli_creates_super_admin_without_workspace(app):
    runner = app.test_cli_runner()
    result = runner.invoke(args=['create-superadmin', 'Root@cellvault-tests.org'], input='Very-Long-Pass-42\nVery-Long-Pass-42\n')
    assert result.exit_code == 0, result.output
    user = User.query.filter_by(email='root@cellvault-tests.org').one()
    assert user.is_super_admin and user.workspace_id is None and user.role_id is None
    assert Workspace.query.filter_by(owner_id=user.id).count() == 0
    again = runner.invoke(args=['create-superadmin', 'root@cellvault-tests.org'], input='Very-Long-Pass-42\nVery-Long-Pass-42\n')
    assert again.exit_code != 0


def test_registration_never_creates_a_super_admin(client):
    client.post('/register', data={'username': 'sneaky', 'email': 'sneaky@cellvault-tests.org', 'password': 'Correct-Horse-9',
                                   'confirm_password': 'Correct-Horse-9', 'role': 'super_admin'})
    user = User.query.filter_by(email='sneaky@cellvault-tests.org').first()
    assert user is not None and not user.is_super_admin


# ---------------------------------------------------------------------------
# Ban and suspension enforcement
# ---------------------------------------------------------------------------

def test_banned_user_is_signed_out_on_next_request(client, helpers):
    admin, user = helpers.user(super_admin=True), helpers.user()
    helpers.sign_in(client, user)
    assert client.get('/dashboard').status_code == 200
    ban_user(admin, user, 'Spam')
    r = client.get('/dashboard')
    assert r.status_code == 302 and '/login' in r.headers['Location']
    r = client.get('/dashboard')                      # stays signed out
    assert r.status_code == 302 and '/login' in r.headers['Location']


def test_banned_user_cannot_sign_in_and_sees_why(client, helpers):
    admin, user = helpers.user(super_admin=True), helpers.user()
    ban_user(admin, user, 'Payment fraud')
    r = client.post('/login', data={'email': user.email, 'password': helpers.password}, follow_redirects=True)
    assert b'has been suspended' in r.data and b'Payment fraud' in r.data
    assert client.get('/dashboard').status_code == 302


def test_wrong_password_for_banned_user_reveals_nothing(client, helpers):
    admin, user = helpers.user(super_admin=True), helpers.user()
    ban_user(admin, user, 'Payment fraud')
    r = client.post('/login', data={'email': user.email, 'password': 'wrong'}, follow_redirects=True)
    assert b'Payment fraud' not in r.data


def test_suspended_org_blocks_owner_and_cuts_member_access(client, helpers):
    admin = helpers.user(super_admin=True)
    owner, member = helpers.user(plan='lab'), helpers.user()
    ws = helpers.workspace(owner, [member])
    line = CellLine(name='HeLa', source='ATCC', species='human', cell_type='epithelial', passage_number=3,
                    contamination_status='negative', user_id=owner.id)
    db.session.add(line)
    db.session.commit()

    member_client = client.application.test_client()
    helpers.sign_in(member_client, member)
    assert member_client.get(f'/cell_line/{line.id}').status_code == 200

    helpers.sign_in(client, owner)
    suspend_workspace(admin, ws, 'Unpaid invoices')

    r = client.get('/dashboard')
    assert r.status_code == 302 and '/login' in r.headers['Location']
    r = client.post('/login', data={'email': owner.email, 'password': helpers.password}, follow_redirects=True)
    assert b'has been suspended' in r.data and b'Unpaid invoices' in r.data

    assert member_client.get('/dashboard').status_code == 200        # the member's own account still works
    assert member_client.get(f'/team/workspace/{ws.id}').status_code == 404
    assert member_client.get(f'/cell_line/{line.id}').status_code in (302, 403, 404)


def test_forced_password_reset_signs_out_and_blocks_old_password(client, helpers):
    admin, user = helpers.user(super_admin=True), helpers.user()
    helpers.sign_in(client, user)
    helpers.sign_in(admin_client := client.application.test_client(), admin)
    admin_client.post(f'/superadmin/users/{user.id}/force-reset')
    assert client.get('/dashboard').status_code == 302
    r = client.post('/login', data={'email': user.email, 'password': helpers.password}, follow_redirects=True)
    assert b'reset your password' in r.data
    assert helpers.fresh(User, user.id).must_reset_password


# ---------------------------------------------------------------------------
# Subscription cancellation
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_razorpay(monkeypatch):
    calls = []
    monkeypatch.setattr(razorpay, 'configured', lambda app=None: True)
    monkeypatch.setattr(razorpay, 'cancel_subscription', lambda sid: calls.append(sid) or {'status': 'cancelled'})
    return calls


def _with_renewal(user, plan='lab'):
    r = AutoRenewal(user_id=user.id, plan=plan, period='month', currency='INR', subtotal=199900, tax=35982,
                    amount=235882, razorpay_subscription_id=f'sub_{user.id}', status='active')
    db.session.add(r)
    db.session.commit()
    return r


def test_cancel_subscription_cancels_at_gateway_and_drops_to_bench(client, helpers, fake_razorpay):
    admin, owner, member = helpers.user(super_admin=True), helpers.user(plan='lab'), helpers.user()
    helpers.workspace(owner, [member])
    renewal = _with_renewal(owner)
    member_client = client.application.test_client()
    helpers.sign_in(member_client, member)
    assert member_client.get('/culture/').status_code == 200      # Lab feature, borrowed from the owner
    helpers.sign_in(client, admin)

    r = client.post(f'/superadmin/users/{owner.id}/subscription/cancel', follow_redirects=True)
    assert r.status_code == 200 and b'cancelled' in r.data

    assert fake_razorpay == [renewal.razorpay_subscription_id]
    assert helpers.fresh(AutoRenewal, renewal.id).status == 'cancelled'
    owner = helpers.fresh(User, owner.id)
    assert owner.subscription.status == 'cancelled' and owner.subscription.cancelled_at is not None
    assert own_plan(owner) == 'bench'

    assert member_client.get('/culture/').status_code == 302      # team features gone for the whole lab


def test_cancel_changes_nothing_when_gateway_fails(client, helpers, monkeypatch):
    admin, owner = helpers.user(super_admin=True), helpers.user(plan='lab')
    renewal = _with_renewal(owner)

    def boom(_):
        raise razorpay.RazorpayError('timeout')
    monkeypatch.setattr(razorpay, 'configured', lambda app=None: True)
    monkeypatch.setattr(razorpay, 'cancel_subscription', boom)
    with pytest.raises(ActionError):
        cancel_subscription(admin, owner)
    db.session.rollback()
    assert helpers.fresh(AutoRenewal, renewal.id).status == 'active'
    assert helpers.fresh(User, owner.id).subscription.status == 'active'
    assert audit_rows('subscription_cancel') == []


def test_cancelled_user_sees_notice_and_paying_again_reactivates(client, helpers, fake_razorpay):
    admin, owner = helpers.user(super_admin=True), helpers.user(plan='lab')
    cancel_subscription(admin, owner)
    helpers.sign_in(client, owner)
    assert b'subscription has been cancelled' in client.get('/dashboard').data
    grant_plan(owner, 'lab', 30)
    db.session.commit()
    assert helpers.fresh(Subscription, owner.subscription.id).status == 'active'
    assert own_plan(owner) == 'lab'


def test_change_plan_and_extend(client, helpers, fake_razorpay):
    admin, user = helpers.user(super_admin=True), helpers.user()
    helpers.sign_in(client, admin)
    client.post(f'/superadmin/users/{user.id}/subscription/plan', data={'plan': 'core', 'days': '10'})
    user = helpers.fresh(User, user.id)
    assert own_plan(user) == 'core'
    before = user.subscription.expires_at
    client.post(f'/superadmin/users/{user.id}/subscription/extend', data={'days': '5'})
    after = helpers.fresh(User, user.id).subscription.expires_at
    assert timedelta(days=4, hours=23) < after - before <= timedelta(days=5, seconds=1)


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------

def test_every_action_is_audited(client, helpers, fake_razorpay):
    admin = helpers.user(super_admin=True)
    owner = helpers.user(plan='lab')
    ws = helpers.workspace(owner)
    target = helpers.user()
    helpers.sign_in(client, admin)

    client.post(f'/superadmin/users/{target.id}/ban', data={'reason': 'spam'})
    client.post(f'/superadmin/users/{target.id}/unban')
    client.post(f'/superadmin/users/{target.id}/force-reset')
    client.post(f'/superadmin/orgs/{ws.id}/suspend', data={'reason': 'abuse'})
    client.post(f'/superadmin/orgs/{ws.id}/reactivate')
    client.post(f'/superadmin/orgs/{ws.id}/delete')
    client.post(f'/superadmin/orgs/{ws.id}/restore')
    client.post(f'/superadmin/users/{owner.id}/subscription/extend', data={'days': '7'})
    client.post(f'/superadmin/users/{owner.id}/subscription/plan', data={'plan': 'core', 'days': '30'})
    client.post(f'/superadmin/users/{owner.id}/subscription/cancel')

    for action in ('user_ban', 'user_unban', 'user_force_reset', 'workspace_suspend', 'workspace_reactivate',
                   'workspace_delete', 'workspace_restore', 'subscription_extend', 'subscription_change_plan',
                   'subscription_cancel'):
        rows = audit_rows(action)
        assert len(rows) == 1, action
        assert rows[0].actor_id == admin.id and rows[0].created_at is not None
    assert json.loads(audit_rows('user_ban')[0].details)['reason'] == 'spam'

    page = client.get('/superadmin/audit?action=workspace_suspend').data.decode()
    assert 'Suspended organization' in page and 'Banned user' not in page.split('<tbody>')[-1]


def test_failed_action_is_not_audited(client, helpers):
    admin, other = helpers.user(super_admin=True), helpers.user(super_admin=True)
    helpers.sign_in(client, admin)
    client.post(f'/superadmin/users/{other.id}/ban', data={'reason': 'x'})
    assert audit_rows('user_ban') == []


def test_soft_delete_keeps_the_organization(client, helpers):
    admin, owner = helpers.user(super_admin=True), helpers.user()
    ws = helpers.workspace(owner)
    helpers.sign_in(client, admin)
    client.post(f'/superadmin/orgs/{ws.id}/delete', follow_redirects=True)   # follow: shows the flash once
    ws = helpers.fresh(Workspace, ws.id)
    assert ws is not None and ws.deleted_at is not None and not ws.is_active
    listing = client.get('/superadmin/orgs').data
    assert ws.name.encode() not in listing and b'No organizations match' in listing
    assert ws.name.encode() in client.get('/superadmin/orgs?state=deleted').data


def test_impersonation_banner_return_and_audit(client, helpers):
    admin, user = helpers.user(super_admin=True), helpers.user()
    helpers.sign_in(client, admin)
    r = client.post(f'/superadmin/users/{user.id}/impersonate')
    assert r.status_code == 302 and r.headers['Location'].endswith('/dashboard')
    page = client.get('/dashboard').data
    assert b'You are signed in as' in page and user.email.encode() in page
    assert client.get('/superadmin/').status_code == 404                     # no console while impersonating
    assert client.post('/change_password', data={}).status_code == 302        # blocked action
    r = client.post('/superadmin/stop-impersonating')
    assert r.status_code == 302
    assert client.get('/superadmin/').status_code == 200
    start, stop = audit_rows('impersonate_start'), audit_rows('impersonate_stop')
    assert len(start) == 1 and start[0].actor_id == admin.id and start[0].target_id == user.id
    assert len(stop) == 1 and stop[0].actor_id == admin.id


def test_two_factor_login(client, helpers):
    admin = helpers.user(super_admin=True)
    admin.totp_secret = totp.new_secret()
    db.session.commit()
    r = client.post('/login', data={'email': admin.email, 'password': helpers.password})
    assert r.status_code == 302 and r.headers['Location'].endswith('/login/2fa')
    assert client.get('/superadmin/').status_code == 404                     # not signed in yet
    client.post('/login/2fa', data={'code': '000000' if totp.code_at(admin.totp_secret) != '000000' else '111111'})
    assert client.get('/superadmin/').status_code == 404
    r = client.post('/login/2fa', data={'code': totp.code_at(admin.totp_secret)})
    assert r.status_code == 302 and r.headers['Location'].endswith('/superadmin/')
    assert client.get('/superadmin/').status_code == 200
    rows = audit_rows('superadmin_login')
    assert rows and json.loads(rows[-1].details)['two_factor'] is True

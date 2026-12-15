"""Super admin platform controls: feature switches, pricing, offers, sign-ups, maintenance, messages."""
import json
from datetime import datetime, timedelta

import pytest

from core import razorpay
from core.db import db
from core.offers import best_offer
from core.plans import PRICES, account_features, can_start_trial, cell_line_limit, has_feature, price_breakdown, prices
from models import AuditLog, AutoRenewal, FeatureOverride, Offer, Payment, TeamNotification, User
from routes.billing_routes import activate

PAGES = ['/superadmin/pricing', '/superadmin/features', '/superadmin/offers', '/superadmin/payments', '/superadmin/settings']


@pytest.fixture
def admin_client(app, helpers):
    c = app.test_client()
    helpers.sign_in(c, helpers.user(super_admin=True))
    return c


@pytest.fixture
def gateway(monkeypatch):
    """Razorpay that accepts everything and remembers what it was asked to charge."""
    made = {'orders': [], 'plans': [], 'subscriptions': []}

    def create_order(amount, currency, receipt, notes=None):
        made['orders'].append(amount)
        return {'id': f'order_{len(made["orders"])}'}

    def create_plan(period, amount, currency, name, notes=None):
        made['plans'].append(amount)
        return {'id': f'plan_{len(made["plans"])}'}

    def create_subscription(plan_id, count, notes=None):
        made['subscriptions'].append(plan_id)
        return {'id': f'sub_{len(made["subscriptions"])}'}
    monkeypatch.setattr(razorpay, 'configured', lambda app=None: True)
    monkeypatch.setattr(razorpay, 'create_order', create_order)
    monkeypatch.setattr(razorpay, 'create_plan', create_plan)
    monkeypatch.setattr(razorpay, 'create_subscription', create_subscription)
    return made


def details(action):
    db.session.expire_all()
    return [json.loads(a.details) for a in AuditLog.query.filter_by(action=action).order_by(AuditLog.id)]


def price_form(**changes):
    form = {f'{p}_{c}_{t}': PRICES[p][c][t] for p in PRICES for c in PRICES[p] for t in PRICES[p][c]}
    return {**form, 'trial_enabled': '1', 'trial_days': '30', 'bench_cell_lines': '2', **changes}


def settings_form(**changes):
    return {'signups_open': '1', 'maintenance': '0', 'announcement_level': 'info', **changes}


def offer_form(**changes):
    return {'title': 'Academic', 'percent': '25', 'audience': 'users', 'recurring': '0', **changes}


def buy(client, plan='lab', period='month', auto_renew=False):
    return client.post('/billing/checkout', json=dict(plan=plan, period=period, currency='INR', auto_renew=auto_renew))


@pytest.mark.parametrize('path', PAGES)
def test_pages_are_for_super_admins_only(client, admin_client, helpers, path):
    assert client.get(path).status_code == 404
    helpers.sign_in(client, helpers.user())
    assert client.get(path).status_code == 404
    assert client.post(path, data={}).status_code in (404, 405)
    assert admin_client.get(path).status_code == 200


# --- Features --------------------------------------------------------------

def test_feature_on_and_off_for_one_user(client, admin_client, helpers):
    free, paid = helpers.user(), helpers.user(plan='lab')
    admin_client.post(f'/superadmin/users/{free.id}/features', data={'feature_cultures': 'on'})
    admin_client.post(f'/superadmin/users/{paid.id}/features', data={'feature_cultures': 'off'})
    helpers.sign_in(client, free)
    assert client.get('/culture/').status_code == 200
    helpers.sign_in(client, paid)
    r = client.get('/culture/', follow_redirects=True)
    assert b'switched off at the moment' in r.data
    assert has_feature(helpers.fresh(User, paid.id), 'documents')          # the rest of the plan is untouched
    assert details('user_features')[0]['changes'] == {'cultures': 'on'}

    admin_client.post(f'/superadmin/users/{paid.id}/features', data={'feature_cultures': ''})
    assert client.get('/culture/').status_code == 200                      # back to the plan


def test_feature_switch_runs_out(app, helpers):
    user = helpers.user()
    db.session.add(FeatureOverride(user_id=user.id, feature='documents', enabled=True, expires_at=datetime.utcnow() - timedelta(hours=1)))
    db.session.commit()
    assert not has_feature(user, 'documents')


def test_feature_date_survives_saving_the_page(admin_client, helpers):
    user = helpers.user()
    day = (datetime.utcnow() + timedelta(days=3)).strftime('%Y-%m-%d')
    url = f'/superadmin/users/{user.id}'
    admin_client.post(f'{url}/features', data={'feature_documents': 'on', 'until_documents': day})
    assert f'value="{day}"' in admin_client.get(url).data.decode()
    admin_client.post(f'{url}/features', data={'feature_documents': 'on', 'until_documents': day})
    assert len(details('user_features')) == 1                              # unchanged, so no second entry


def test_owner_switch_applies_to_the_workspace_and_member_switch_only_to_them(app, helpers):
    owner, a, b = helpers.user(plan='lab'), helpers.user(), helpers.user()
    helpers.workspace(owner, [a, b])
    db.session.add(FeatureOverride(user_id=a.id, feature='cultures', enabled=False))
    db.session.commit()
    assert not has_feature(a, 'cultures') and has_feature(b, 'cultures')
    db.session.add(FeatureOverride(user_id=owner.id, feature='documents', enabled=False))
    db.session.commit()
    assert not has_feature(owner, 'documents') and not has_feature(b, 'documents')


def test_feature_off_for_everyone_beats_a_personal_switch(client, admin_client, helpers):
    user = helpers.user(plan='lab')
    admin_client.post(f'/superadmin/users/{user.id}/features', data={'feature_export': 'on'})
    keep = ['import', 'analytics', 'team', 'cultures', 'growth', 'documents', 'activity', 'monitoring', 'permissions']
    admin_client.post('/superadmin/features', data={'enabled': keep})
    helpers.sign_in(client, user)
    assert client.get('/export/csv').status_code == 302
    assert client.get('/cell-lines?format=csv').status_code == 302
    assert 'export' not in account_features(helpers.fresh(User, user.id))
    admin_client.post('/superadmin/features', data={'enabled': keep + ['export']})
    assert client.get('/export/csv').status_code == 200


def test_cell_line_limit_per_user(admin_client, helpers):
    user = helpers.user()
    assert cell_line_limit(user) == 2
    for value, expected in (('7', 7), ('0', None), ('', 2)):
        admin_client.post(f'/superadmin/users/{user.id}/features', data={'cell_line_limit': value})
        assert cell_line_limit(helpers.fresh(User, user.id)) == expected


# --- Pricing ---------------------------------------------------------------

def test_new_price_reaches_home_page_billing_and_checkout(client, admin_client, helpers, gateway):
    user = helpers.user()
    renewal = AutoRenewal(user_id=user.id, plan='core', period='month', currency='INR', subtotal=1, tax=0, amount=1,
                          razorpay_subscription_id='sub_old', status='cancelled')
    db.session.add(renewal)
    db.session.commit()
    admin_client.post('/superadmin/pricing', data=price_form(lab_INR_month='2500', bench_cell_lines='5'))
    assert prices()['lab']['INR'] == {'month': 2500, 'year': 1599}
    home = client.get('/').data.decode()
    assert 'data-inr-month="2500"' in home and 'Up to 5 cell lines' in home
    helpers.sign_in(client, user)
    assert '₹2,500' in client.get('/billing/').data.decode()
    assert buy(client).get_json()['amount'] == 2500 * 118
    assert helpers.fresh(AutoRenewal, renewal.id).amount == 1
    change = details('pricing_update')[0]
    assert change['new']['prices']['lab']['INR']['month'] == 2500


@pytest.mark.parametrize('bad', [{'lab_INR_month': '0'}, {'lab_INR_month': '-5'}, {'lab_USD_month': 'abc'}, {'lab_USD_year': ''},
                                 {'lab_INR_year': '9999'}, {'trial_days': '0'}])
def test_bad_prices_are_refused(admin_client, bad):
    admin_client.post('/superadmin/pricing', data=price_form(**bad))
    assert prices() == PRICES and details('pricing_update') == []


def test_trial_can_be_switched_off(admin_client, helpers):
    user = helpers.user()
    assert can_start_trial(user)
    admin_client.post('/superadmin/pricing', data=price_form(trial_enabled='0'))
    assert not can_start_trial(helpers.fresh(User, user.id))


# --- Offers ----------------------------------------------------------------

def test_offer_for_one_user_is_charged_once(client, admin_client, helpers, gateway):
    lucky, other = helpers.user(), helpers.user()
    admin_client.post('/superadmin/offers', data=offer_form(emails=lucky.email.upper(), ends_on='2099-01-31'))
    assert TeamNotification.query.filter_by(user_id=lucky.id).count() == 1
    helpers.sign_in(client, other)
    assert buy(client).get_json()['amount'] == 199900 + 35982               # full price
    helpers.sign_in(client, lucky)
    page = client.get('/billing/').data
    assert b'25% off' in page and b'until 31 Jan 2099' in page
    first = buy(client, auto_renew=True).get_json()
    assert first['amount'] == 149925 + 26986 and 'order_id' in first  # a one-payment offer never auto-renews
    assert buy(client).get_json()['order_id'] == first['order_id']          # no second discounted order

    activate(Payment.query.filter_by(razorpay_order_id=first['order_id']).one(), 'pay_1')
    paid = Payment.query.filter_by(razorpay_payment_id='pay_1').one()
    assert '25% discount' in paid.invoice_data
    assert buy(client).get_json()['amount'] == 199900 + 35982               # used: full price again
    page = admin_client.get('/superadmin/payments').data.decode()
    assert lucky.email in page and 'Academic' in page


def test_recurring_offer_renews_at_the_discounted_price(client, admin_client, helpers, gateway):
    user = helpers.user()
    admin_client.post('/superadmin/offers', data=offer_form(emails=user.email, recurring='1', plan='lab'))
    helpers.sign_in(client, user)
    r = buy(client, auto_renew=True).get_json()
    assert r['subscription_id'] and gateway['plans'] == [149925 + 26986]
    renewal = AutoRenewal.query.filter_by(user_id=user.id).one()
    assert renewal.offer_id is not None and renewal.amount == gateway['plans'][0]
    assert best_offer(user, 'core', 'month') is None                        # only for Lab


def test_offer_limits_and_ending(admin_client, helpers):
    a, b = helpers.user(), helpers.user()
    admin_client.post('/superadmin/offers', data=offer_form(audience='everyone', max_users='1'))
    offer = Offer.query.one()
    assert best_offer(a, 'lab', 'month').id == offer.id
    db.session.add(Payment(user_id=a.id, plan='lab', period='month', currency='INR', amount=1, status='paid',
                           razorpay_order_id='o1', offer_id=offer.id))
    db.session.commit()
    assert best_offer(b, 'lab', 'month') is None                            # used up
    offer.max_users = None
    db.session.commit()
    assert best_offer(b, 'lab', 'month') is not None
    admin_client.post(f'/superadmin/offers/{offer.id}/end')
    db.session.expire_all()
    assert best_offer(b, 'lab', 'month') is None


@pytest.mark.parametrize('bad', [{'percent': '0'}, {'percent': '100'}, {'emails': 'nobody@cellvault-tests.org'}, {'emails': ''},
                                 {'audience': 'everyone', 'ends_on': '2020-01-01'}, {'audience': 'everyone', 'plan': 'bench'}])
def test_bad_offers_are_refused_and_the_form_is_kept(admin_client, bad):
    r = admin_client.post('/superadmin/offers', data=offer_form(**bad))
    assert r.status_code == 200 and b'value="Academic"' in r.data
    assert Offer.query.count() == 0 and details('offer_create') == []


def test_discount_never_goes_below_the_gateway_minimum(app):
    class Huge:
        percent = 100
    assert price_breakdown('lab', 'USD', 'month', Huge)[2] == 100


# --- Settings and messages -------------------------------------------------

def test_closed_signups(client, admin_client):
    admin_client.post('/superadmin/settings', data=settings_form(signups_open='0'))
    for path in ('/register', '/signup'):
        r = client.post(path, data={'username': 'newbie', 'email': 'newbie@cellvault-tests.org',
                                    'password': 'Correct-Horse-9', 'confirm_password': 'Correct-Horse-9'})
        assert r.status_code == 302 and '/login' in r.headers['Location']
    assert User.query.filter_by(email='newbie@cellvault-tests.org').first() is None


def test_maintenance_mode(client, admin_client, helpers):
    user = helpers.user()
    admin_client.post('/superadmin/settings', data=settings_form(maintenance='1', maintenance_message='Back at <5pm>'))
    assert client.get('/').status_code == 503
    helpers.sign_in(client, user)
    r = client.get('/dashboard')
    assert r.status_code == 503 and b'Back at &lt;5pm&gt;' in r.data
    assert client.get('/login').status_code in (200, 302)
    assert client.get('/health').status_code == 200
    assert client.post('/billing/webhook', data=b'{}').status_code == 400   # reaches the signature check
    assert client.get('/superadmin/').status_code == 404
    admin_client.post(f'/superadmin/users/{user.id}/impersonate')
    assert admin_client.get('/dashboard').status_code == 200                # a super admin can still look around
    admin_client.post('/superadmin/stop-impersonating')
    admin_client.post('/superadmin/settings', data=settings_form())
    assert client.get('/dashboard').status_code == 200


def test_announcement_message_and_verify(client, admin_client, helpers):
    user = helpers.user()
    user.is_email_verified = False
    db.session.commit()
    admin_client.post('/superadmin/settings', data=settings_form(announcement='New <b>logs</b>'))
    admin_client.post(f'/superadmin/users/{user.id}/message', data={'message': 'Hello there'})
    admin_client.post(f'/superadmin/users/{user.id}/verify-email')
    assert helpers.fresh(User, user.id).is_email_verified
    helpers.sign_in(client, user)
    assert b'New &lt;b&gt;logs&lt;/b&gt;' in client.get('/dashboard').data
    assert b'Hello there' in client.get('/team/notifications').data


def test_controls_do_not_touch_super_admins(admin_client, helpers):
    other = helpers.user(super_admin=True)
    for action, data in (('features', {'cell_line_limit': '5'}), ('message', {'message': 'x'}), ('verify-email', {})):
        admin_client.post(f'/superadmin/users/{other.id}/{action}', data=data)
    assert helpers.fresh(User, other.id).cell_line_limit is None
    assert TeamNotification.query.count() == 0

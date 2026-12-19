"""Switching plan: start now (unused paid time carried over at the value paid) or when the current plan ends."""
from datetime import datetime, timedelta

import pytest

from core import razorpay
from core.db import db
from core.plans import grant_plan, own_plan, scheduled_plan, switch_credit
from models import AutoRenewal, Payment, Subscription, User
from routes.billing_routes import activate, record_renewal_charge

DAY = 86400


@pytest.fixture
def gateway(monkeypatch):
    made = {'orders': 0, 'subscriptions': [], 'cancelled': []}

    def create_order(amount, currency, receipt, notes=None):
        made['orders'] += 1
        return {'id': f'order_{made["orders"]}'}

    def create_subscription(plan_id, count, notes=None, start_at=None):
        made['subscriptions'].append(start_at)
        return {'id': f'sub_{len(made["subscriptions"])}'}
    monkeypatch.setattr(razorpay, 'configured', lambda app=None: True)
    monkeypatch.setattr(razorpay, 'create_order', create_order)
    monkeypatch.setattr(razorpay, 'create_plan', lambda *a, **k: {'id': 'plan_x'})
    monkeypatch.setattr(razorpay, 'create_subscription', create_subscription)
    monkeypatch.setattr(razorpay, 'cancel_subscription', lambda sid: made['cancelled'].append(sid))
    monkeypatch.setattr(razorpay, 'subscription_signature_ok', lambda *a: True)
    monkeypatch.setattr(razorpay, 'payment_signature_ok', lambda *a: True)
    return made


def paid_lab(helpers, used_days=10, total_days=30, subtotal=199900, plan='lab', currency='INR'):
    """An account that paid for `plan` and has used `used_days` of it."""
    user = helpers.user()
    now = datetime.utcnow()
    start = now - timedelta(days=used_days)
    end = start + timedelta(days=total_days)
    db.session.add(Subscription(user_id=user.id, plan=plan, expires_at=end))
    db.session.add(Payment(user_id=user.id, plan=plan, period='month', currency=currency, amount=subtotal, subtotal=subtotal,
                           status='paid', razorpay_order_id=f'order_paid_{user.id}', paid_at=start,
                           plan_starts_at=start, plan_ends_at=end))
    db.session.commit()
    return user


def days(td):
    return td.total_seconds() / DAY


# --- Value carried over ----------------------------------------------------------------------------------------------

def test_credit_is_the_unused_amount_paid_at_the_new_plans_price(app, helpers):
    user = paid_lab(helpers)                        # 20 of 30 paid days left: Rs 1332.67 of Rs 1999
    credit, value = switch_credit(user, 'core', 'month')
    assert abs(value['INR'] - 199900 * 20 / 30) < 2
    assert abs(days(credit) - (199900 * 20 / 30) / (499900 / 30)) < 0.01        # ~8 days of Core monthly
    yearly, _ = switch_credit(user, 'core', 'year')
    assert abs(days(yearly) - (199900 * 20 / 30) / (3999 * 100 * 12 / 365)) < 0.01  # yearly Core is cheaper per day


def test_a_discount_is_counted_at_what_was_really_paid(app, helpers):
    full = switch_credit(paid_lab(helpers), 'core')[0]
    half = switch_credit(paid_lab(helpers, subtotal=99950), 'core')[0]
    assert abs(days(half) - days(full) / 2) < 0.01


def test_value_survives_switching_twice(app, helpers):
    user = paid_lab(helpers)
    pay = Payment(user_id=user.id, plan='core', period='month', currency='INR', amount=499900, subtotal=499900,
                  razorpay_order_id='order_core')
    db.session.add(pay)
    db.session.commit()
    activate(pay, 'pay_core')
    db.session.expire_all()
    pay = db.session.get(Payment, pay.id)
    assert abs(pay.carried_value - 199900 * 20 / 30) < 50
    credit, value = switch_credit(db.session.get(User, user.id), 'lab', 'month')
    assert abs(value['INR'] - (499900 + 199900 * 20 / 30)) < 100            # nothing lost on the way back
    assert abs(days(credit) - value['INR'] / (199900 / 30)) < 0.01


def test_nothing_carries_from_the_same_plan_bench_or_a_plan_given_free(app, helpers):
    user = paid_lab(helpers)
    assert switch_credit(user, 'lab')[0] == timedelta(0)
    assert switch_credit(helpers.user(), 'core')[0] == timedelta(0)
    gift = helpers.user(plan='lab', days=30)          # given by a super admin: no payment, list prices are used
    assert abs(days(switch_credit(gift, 'core')[0]) - 30 * 1999 / 4999) < 0.01


# --- Starting when the current plan ends ----------------------------------------------------------------------------

def test_later_waits_and_then_takes_over(app, helpers):
    user = helpers.user(plan='core', days=10)
    old_end = user.subscription.expires_at
    start, end = grant_plan(user, 'lab', 30, later=True)
    assert (start, end) == (old_end, old_end + timedelta(days=30))
    assert own_plan(user) == 'core' and scheduled_plan(user)[0] == 'lab'
    assert own_plan(user, now=old_end + timedelta(hours=1)) == 'lab'
    assert user.subscription.expires_at == end and scheduled_plan(user) is None


def test_checkout_defaults_upgrade_now_and_downgrade_later(client, helpers, gateway):
    user = helpers.user(plan='lab', days=20)
    helpers.sign_in(client, user)
    assert client.post('/billing/checkout', json=dict(plan='core', period='month', currency='INR')).status_code == 200
    assert client.post('/billing/checkout', json=dict(plan='core', period='year', currency='INR', start='later')).status_code == 200
    rich = helpers.user(plan='core', days=20)
    helpers.sign_in(client, rich)
    assert client.post('/billing/checkout', json=dict(plan='lab', period='month', currency='INR')).status_code == 200
    db.session.expire_all()
    mine = {(p.user_id, p.period): p.starts_later for p in Payment.query.all()}
    assert mine == {(user.id, 'month'): False, (user.id, 'year'): True, (rich.id, 'month'): True}


def test_later_is_ignored_where_it_makes_no_sense(client, helpers, gateway):
    same = helpers.user(plan='lab', days=20)
    helpers.sign_in(client, same)
    client.post('/billing/checkout', json=dict(plan='lab', period='month', currency='INR', start='later'))
    free = helpers.user()
    helpers.sign_in(client, free)
    client.post('/billing/checkout', json=dict(plan='lab', period='month', currency='INR', start='later'))
    db.session.expire_all()
    assert {p.starts_later for p in Payment.query.all()} == {False}


def test_paid_later_plan_is_scheduled_stops_old_renewal_and_blocks_another(client, helpers, gateway):
    user = helpers.user(plan='core', days=20)
    db.session.add(AutoRenewal(user_id=user.id, plan='core', period='month', currency='INR', subtotal=1, tax=0, amount=1,
                               razorpay_subscription_id='sub_old', status='active'))
    db.session.commit()
    helpers.sign_in(client, user)
    order = client.post('/billing/checkout', json=dict(plan='lab', period='month', currency='INR')).get_json()['order_id']
    client.post('/billing/verify', json=dict(razorpay_order_id=order, razorpay_payment_id='pay_1', razorpay_signature='x'))
    db.session.expire_all()
    u = db.session.get(User, user.id)
    assert u.subscription.plan == 'core' and u.subscription.next_plan == 'lab'
    assert gateway['cancelled'] == ['sub_old']                  # Core would otherwise charge again at its end
    r = client.post('/billing/checkout', json=dict(plan='core', period='month', currency='INR'))
    assert r.status_code == 400 and 'already set to start' in r.get_json()['error']
    assert 'Next: <b>Lab</b>' in client.get('/billing/').get_data(as_text=True)


def test_renewal_that_starts_later_is_charged_only_when_it_starts(client, helpers, gateway):
    user = helpers.user(plan='core', days=20)
    ends = user.subscription.expires_at
    helpers.sign_in(client, user)
    sid = client.post('/billing/checkout', json=dict(plan='lab', period='month', currency='INR', auto_renew=True)).get_json()['subscription_id']
    assert gateway['subscriptions'] == [ends]                   # Razorpay is told to start then
    client.post('/billing/verify', json=dict(razorpay_subscription_id=sid, razorpay_payment_id='pay_auth', razorpay_signature='x'))
    db.session.expire_all()
    assert Payment.query.filter_by(user_id=user.id).count() == 0     # the card was only authorised
    u = db.session.get(User, user.id)
    assert (u.subscription.next_plan, u.subscription.next_starts_at, u.subscription.next_ends_at) == ('lab', ends, None)
    assert own_plan(u, now=ends + timedelta(hours=1)) == 'bench'    # not before the charge

    u.subscription.expires_at = datetime.utcnow() - timedelta(minutes=5)   # Core has ended; Razorpay charges
    db.session.commit()
    renewal = AutoRenewal.query.filter_by(razorpay_subscription_id=sid).first()
    record_renewal_charge(renewal, 'pay_first')
    db.session.expire_all()
    u = db.session.get(User, user.id)
    assert own_plan(u) == 'lab' and u.subscription.next_plan is None
    assert abs(days(u.subscription.expires_at - datetime.utcnow()) - 30) < 0.01   # nothing converted


def test_cancelling_a_renewal_that_has_not_started_drops_the_scheduled_plan(client, helpers, gateway):
    user = helpers.user(plan='core', days=20)
    helpers.sign_in(client, user)
    sid = client.post('/billing/checkout', json=dict(plan='lab', period='month', currency='INR', auto_renew=True)).get_json()['subscription_id']
    client.post('/billing/verify', json=dict(razorpay_subscription_id=sid, razorpay_payment_id='pay_auth', razorpay_signature='x'))
    html = client.post('/billing/auto-renew/cancel', follow_redirects=True).get_data(as_text=True)
    assert 'You were not charged' in html
    db.session.expire_all()
    assert db.session.get(User, user.id).subscription.next_plan is None
    assert own_plan(db.session.get(User, user.id)) == 'core'


def test_billing_page_offers_the_choice_with_the_right_default(client, helpers, gateway):
    helpers.sign_in(client, paid_lab(helpers))
    html = client.get('/billing/').get_data(as_text=True)
    core = html[html.index('data-start-for="core"'):]
    core = core[:core.index('</fieldset>')]
    assert 'value="now" checked' in core and 'days for the paid time left on Lab' in core
    rich = paid_lab(helpers, plan='core', subtotal=499900)
    helpers.sign_in(client, rich)
    html = client.get('/billing/').get_data(as_text=True)
    lab = html[html.index('data-start-for="lab"'):]
    assert 'value="later" checked' in lab[:lab.index('</fieldset>')]
    assert 'Switch · pay' in html

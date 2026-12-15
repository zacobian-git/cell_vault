"""The numbers behind the graphs on the super admin Overview."""
from datetime import datetime, timedelta

import pytest

from core.db import db
from core.platform_stats import RANGES, buckets, overview
from models import AutoRenewal, CellLine, Payment, PlanTrial, Subscription

NOW = datetime(2027, 3, 10, 15, 0)


def pay(user, amount, when, currency='INR', status='paid'):
    db.session.add(Payment(user_id=user.id, plan='lab', period='month', currency=currency, amount=amount, status=status,
                           razorpay_order_id=f'order_{Payment.query.count()}', created_at=when,
                           paid_at=when if status == 'paid' else None))
    db.session.commit()


def joined(helpers, when, **kw):
    user = helpers.user(**kw)
    user.date_joined = when
    db.session.commit()
    return user


def values(data, key):
    return next(c['values'] for c in data['charts'] if c['key'] == key)


def numbers(data, key):
    return [r['n'] for r in data[key]]


def test_bars_cover_the_range_without_gaps():
    assert [len(buckets(k, NOW)) for k in RANGES] == [7, 30, 13, 12]
    months = buckets('12m', NOW)
    assert (str(months[0]['start']), str(months[-1]['start'])) == ('2026-04-01', '2027-03-01')
    weeks = [b['start'] for b in buckets('13w', NOW)]
    assert {(b - a).days for a, b in zip(weeks, weeks[1:])} == {7}
    assert (NOW.date() - weeks[-1]).days == 6                    # the last week ends today


def test_revenue_lands_on_the_right_day_and_currency(app, helpers):
    u = helpers.user()
    pay(u, 10000, NOW)
    pay(u, 5000, NOW.replace(hour=0))                            # midnight belongs to today
    pay(u, 7000, NOW - timedelta(days=2))
    pay(u, 900, NOW - timedelta(days=2), currency='USD')
    pay(u, 99900, NOW, status='failed')
    pay(u, 5500, NOW - timedelta(days=9))                        # the period before
    data = overview('7d', NOW)
    assert values(data, 'revenue_inr') == [0, 0, 0, 0, 70, 0, 150]
    assert values(data, 'revenue_usd') == [0, 0, 0, 0, 9, 0, 0]
    assert data['headline'][0][2]['text'] == '300% more than the period before'
    assert numbers(data, 'checkouts') == [4, 0, 1]               # paid, not completed, failed


def test_no_dollar_graph_until_someone_pays_in_dollars(app):
    assert [c['key'] for c in overview('30d', NOW)['charts']] == ['revenue_inr', 'signups', 'growth', 'active']


def test_signups_and_growth_leave_super_admins_out(app, helpers):
    joined(helpers, NOW - timedelta(days=100))
    joined(helpers, NOW - timedelta(days=1))
    joined(helpers, NOW, super_admin=True)
    data = overview('7d', NOW)
    assert values(data, 'signups') == [0, 0, 0, 0, 0, 1, 0]
    assert values(data, 'growth') == [1, 1, 1, 1, 1, 2, 2]
    assert values(overview('12m', NOW), 'signups') == [0] * 7 + [1, 0, 0, 0, 1]      # 30 Nov falls in the 8th month


def test_active_accounts_count_once_per_bar(app, helpers):
    a, b = helpers.user(), helpers.user()
    for user, when in ((a, NOW), (a, NOW), (b, NOW), (a, NOW - timedelta(days=1))):
        db.session.add(CellLine(name='HeLa', source='ATCC', species='Human', cell_type='Epithelial', passage_number=3,
                                contamination_status='Negative', user_id=user.id, date_created=when))
    db.session.commit()
    data = overview('7d', NOW)
    assert values(data, 'active') == [0, 0, 0, 0, 0, 1, 2]
    assert data['records'][0]['label'] == 'Cell lines' and data['records'][0]['n'] == 4
    assert [(u.id, n) for u, n in data['busiest']] == [(a.id, 3), (b.id, 1)]


def test_plan_mix_and_ending_soon(app, helpers):
    def on(plan, days, **kw):
        user = helpers.user()
        db.session.add(Subscription(user_id=user.id, plan=plan, expires_at=NOW + timedelta(days=days), **kw))
        db.session.commit()
        return user
    helpers.user()
    on('lab', -1)                                                # ran out: free again
    on('core', 5, status='cancelled')
    on('core', 100)
    soon, trial, renewing = on('lab', 5), on('lab', 3), on('lab', 4)
    db.session.add(PlanTrial(user_id=trial.id, plan='lab', started_at=NOW, ends_at=NOW + timedelta(days=3)))
    db.session.add(AutoRenewal(user_id=renewing.id, plan='lab', period='month', currency='INR', subtotal=100, amount=118,
                               status='active', razorpay_subscription_id='sub_1'))
    db.session.commit()
    data = overview('30d', NOW)
    assert {r['label']: r['n'] for r in data['plans']} == {'Bench (free)': 3, 'Free trial': 1, 'Lab': 2, 'Core facility': 1}
    assert [(r['user'].id, r['trial']) for r in data['ending']['rows']] == [(trial.id, True), (soon.id, False)]


def test_last_sign_in_groups_do_not_overlap(app, helpers):
    for days in (1, 20, 60, 200, None):
        helpers.user().last_login_at = None if days is None else NOW - timedelta(days=days)
    db.session.commit()
    assert numbers(overview('30d', NOW), 'last_seen') == [1, 1, 1, 1, 1]


@pytest.mark.parametrize('query', ['', '?range=7d', '?range=13w', '?range=12m', '?range=nonsense'])
def test_the_page_opens_empty_and_with_data(app, helpers, query):
    c = app.test_client()
    helpers.sign_in(c, helpers.user(super_admin=True))
    assert c.get('/superadmin/' + query).status_code == 200
    u = helpers.user(plan='lab', days=5)
    pay(u, 10000, datetime.utcnow())
    page = c.get('/superadmin/' + query)
    assert page.status_code == 200 and b'data-chart="revenue_inr"' in page.data and u.email.encode() in page.data

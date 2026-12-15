"""Numbers behind the graphs on the super admin Overview. Read only.

Days are UTC, like every date in the console. Counting happens in the database, one row per day; the days are then
added up into the bars of the chosen range.
"""
from collections import Counter
from datetime import date, datetime, timedelta

from core.db import db
from core.plans import CURRENCIES, PLANS, format_money
from core.superadmin import _regular_users
from models import (SUPER_ADMIN_ROLE, AutoRenewal, Batch, CellLine, Culture, Document, Payment, PlanTrial, Protocol,
                    StorageLocation, Subscription, User)

RANGES = {'7d': '7 days', '30d': '30 days', '13w': '13 weeks', '12m': '12 months'}
DEFAULT_RANGE = '30d'
ENDING_SOON_DAYS = 14

_REGULAR = db.or_(User.role.is_(None), User.role != SUPER_ADMIN_ROLE)

# What customers put into the app: (label, the row's date, the row's user)
RECORDS = [
    ('Cell lines', CellLine.date_created, CellLine.user_id),
    ('Vials', StorageLocation.date_added, StorageLocation.user_id),
    ('Batches', Batch.date_added, Batch.user_id),
    ('Cultures', Culture.date_created, Culture.user_id),
    ('Documents', Document.upload_date, Document.user_id),
    ('Protocols', Protocol.date_created, Protocol.user_id),
]


# ---------------------------------------------------------------------------
# Time buckets: one per bar
# ---------------------------------------------------------------------------

def _day(value):
    """DATE() gives a date on Postgres and text on SQLite."""
    return date.fromisoformat(str(value)[:10])


def _nice(d):
    return f'{d.day} {d:%b}'


def buckets(range_key, now):
    """[{'start': date, 'label': axis text, 'title': tooltip text}], oldest first, the last one holding today."""
    today = now.date()
    if range_key == '12m':
        first = today.year * 12 + today.month - 1 - 11
        starts = [date(m // 12, m % 12 + 1, 1) for m in range(first, first + 12)]
        out = [{'start': s, 'label': f'{s:%b}', 'title': f'{s:%B %Y}'} for s in starts]
    elif range_key == '13w':
        starts = [today - timedelta(days=7 * i + 6) for i in reversed(range(13))]
        out = [{'start': s, 'label': _nice(s), 'title': f'{_nice(s)} to {_nice(s + timedelta(days=6))}'} for s in starts]
    else:
        starts = [today - timedelta(days=i) for i in reversed(range(7 if range_key == '7d' else 30))]
        out = [{'start': s, 'label': _nice(s), 'title': f'{s:%a} {_nice(s)}'} for s in starts]
    out[-1]['title'] += ' (so far)'
    return out


def _bar_of(bars, day):
    return max(i for i, b in enumerate(bars) if b['start'] <= day)


def _fill(bars, per_day):
    """Add {date: number} up into one number per bar."""
    totals = [0] * len(bars)
    for day, n in per_day.items():
        totals[_bar_of(bars, day)] += n
    return totals


def _per_day(column, since, value, *filters):
    day = db.func.date(column)
    rows = db.session.query(day, value).filter(column >= since, *filters).group_by(day)
    return {_day(d): int(n or 0) for d, n in rows}


# ---------------------------------------------------------------------------
# The numbers
# ---------------------------------------------------------------------------

def _share(rows):
    """Rows of a horizontal bar list, from [(label, n)]: width is of the longest bar, percent is of the total."""
    top, total = max((n for _, n in rows), default=0), sum(n for _, n in rows)
    return [dict(label=label, n=n, width=round(100 * n / top, 1) if top else 0,
                 percent=round(100 * n / total) if total else 0) for label, n in rows]


def _plan_mix(now):
    """Accounts by the plan they are on now; running trials are counted apart from the plan they try out."""
    is_trial = PlanTrial.id.isnot(None)
    rows = (db.session.query(Subscription.plan, is_trial, db.func.count())
            .join(User, User.id == Subscription.user_id)
            .outerjoin(PlanTrial, db.and_(PlanTrial.user_id == Subscription.user_id, PlanTrial.plan == Subscription.plan,
                                          PlanTrial.ends_at == Subscription.expires_at))
            .filter(_REGULAR, Subscription.plan != 'bench', Subscription.status != 'cancelled',
                    db.or_(Subscription.expires_at.is_(None), Subscription.expires_at > now))
            .group_by(Subscription.plan, is_trial).all())
    on = Counter()
    for plan, trial, n in rows:
        on['trial' if trial else plan] += n
    free = _regular_users().count() - sum(on.values())
    return _share([(f"{PLANS['bench']['name']} (free)", free), ('Free trial', on['trial'])]
                  + [(PLANS[p]['name'], on[p]) for p in PLANS if p != 'bench'])


def _last_seen(now):
    """Accounts by how long ago they last signed in."""
    rows, newer = [], 0
    for label, days in (('Last 7 days', 7), ('8 to 30 days ago', 30), ('31 to 90 days ago', 90)):
        upto = _regular_users().filter(User.last_login_at >= now - timedelta(days=days)).count()
        rows.append((label, upto - newer))
        newer = upto
    ever = _regular_users().filter(User.last_login_at.isnot(None)).count()
    return _share(rows + [('Longer ago', ever - newer), ('Never recorded', _regular_users().count() - ever)])


def _progress(since):
    """What the accounts created in the range have done so far. Each step is counted on its own."""
    new = _regular_users().filter(User.date_joined >= since)
    total = new.count()
    steps = [
        ('Signed up', total),
        ('Verified email', new.filter(User.is_email_verified.is_(True)).count()),
        ('Added a cell line', new.filter(User.id.in_(db.session.query(CellLine.user_id))).count()),
        ('Started the trial', new.filter(User.id.in_(db.session.query(PlanTrial.user_id))).count()),
        ('Paid', new.filter(User.id.in_(db.session.query(Payment.user_id).filter(Payment.status == 'paid'))).count()),
    ]
    return [dict(label=label, n=n, width=round(100 * n / total, 1) if total else 0,
                 percent=round(100 * n / total) if total else 0) for label, n in steps]


def _checkouts(since):
    counts = {s: n for s, n in db.session.query(Payment.status, db.func.count())
              .filter(Payment.created_at >= since).group_by(Payment.status)}
    return _share([('Paid', counts.get('paid', 0)), ('Not completed', counts.get('created', 0)),
                   ('Failed', counts.get('failed', 0))])


def _ending_soon(now, limit=6):
    """Plans and trials that run out within ENDING_SOON_DAYS and will not renew themselves."""
    renewing = db.session.query(AutoRenewal.user_id).filter(AutoRenewal.status == 'active')
    q = (Subscription.query.join(User, User.id == Subscription.user_id)
         .filter(_REGULAR, Subscription.plan != 'bench', Subscription.status != 'cancelled', Subscription.expires_at > now,
                 Subscription.expires_at <= now + timedelta(days=ENDING_SOON_DAYS), Subscription.user_id.notin_(renewing)))
    subs = q.order_by(Subscription.expires_at).limit(limit).all()
    trials = {uid: ends for uid, ends in db.session.query(PlanTrial.user_id, PlanTrial.ends_at)
              .filter(PlanTrial.user_id.in_([s.user_id for s in subs]))}
    return {'total': q.count(),
            'rows': [dict(user=s.user, plan=PLANS.get(s.plan, {}).get('name', s.plan), ends=s.expires_at,
                          trial=trials.get(s.user_id) == s.expires_at) for s in subs]}


def _money(since, until):
    rows = (db.session.query(Payment.currency, db.func.sum(Payment.amount))
            .filter(Payment.status == 'paid', Payment.paid_at >= since, Payment.paid_at < until).group_by(Payment.currency))
    return {c: int(n or 0) for c, n in rows}


def _change(now_n, before_n):
    """The line under a number: how it compares with the same length of time just before."""
    if not before_n:
        return {'text': 'None in the period before', 'way': ''}
    pct = round(100 * (now_n - before_n) / before_n)
    if pct >= 900:
        return {'text': f'{round(now_n / before_n):,} times the period before', 'way': 'up'}
    if pct == 0:
        return {'text': 'Same as the period before', 'way': ''}
    return {'text': f"{abs(pct):,}% {'more' if pct > 0 else 'less'} than the period before", 'way': 'up' if pct > 0 else 'down'}


def _records(bars, since, limit=6):
    """(accounts adding records per bar, [(type, records)], [(user, records)] for the busiest accounts)."""
    active, by_type, by_user = set(), [], Counter()
    for label, when, owner in RECORDS:
        day = db.func.date(when)
        rows = (db.session.query(day, owner, db.func.count()).join(User, User.id == owner)
                .filter(when >= since, _REGULAR).group_by(day, owner).all())
        by_type.append((label, sum(n for _, _, n in rows)))
        for d, uid, n in rows:
            active.add((_bar_of(bars, _day(d)), uid))
            by_user[uid] += n
    per_bar = Counter(i for i, _ in active)
    top = by_user.most_common(limit)
    users = {u.id: u for u in User.query.filter(User.id.in_([uid for uid, _ in top]))}
    return [per_bar[i] for i in range(len(bars))], by_type, [(users[uid], n) for uid, n in top]


def overview(range_key, now=None):
    """Everything the Overview draws for one date range."""
    now = now or datetime.utcnow()
    bars = buckets(range_key, now)
    since = datetime.combine(bars[0]['start'], datetime.min.time())
    before = since - (now - since)
    later = now + timedelta(days=1)              # no upper limit for the current period
    count = db.func.count()

    def change(query, column):
        current = query.filter(column >= since).count()
        return f'{current:,}', _change(current, query.filter(column >= before, column < since).count())

    signups = _fill(bars, _per_day(User.date_joined, since, count, _REGULAR))
    running = _regular_users().count() - sum(signups)
    growth = []
    for n in signups:
        running += n
        growth.append(running)
    active, by_type, busiest = _records(bars, since)

    def chart(key, title, note, values, kind='bar', prefix='', unit=('account', 'accounts')):
        return dict(key=key, title=title, note=note, kind=kind, prefix=prefix, unit=unit, values=values)

    ever_paid = {c for (c,) in db.session.query(Payment.currency).filter(Payment.status == 'paid').distinct()}
    currencies = [c for c in CURRENCIES if c == 'INR' or c in ever_paid]
    charts = []
    for c in currencies:                         # rupees and dollars never share a graph
        per_day = _per_day(Payment.paid_at, since, db.func.sum(Payment.amount), Payment.status == 'paid', Payment.currency == c)
        charts.append(chart(f'revenue_{c.lower()}', f'Revenue in {c}',
                            'Paid payments, including GST' if c == 'INR' else 'Paid payments',
                            [n / 100 for n in _fill(bars, per_day)], prefix='₹' if c == 'INR' else '$', unit=('', '')))
    charts += [
        chart('signups', 'New sign-ups', 'Accounts created', signups),
        chart('growth', 'Total accounts', 'Accounts that exist today, by the date they joined', growth, kind='line'),
        chart('active', 'Accounts adding records', 'Accounts that added at least one lab record', active),
    ]

    money, money_before = _money(since, later), _money(before, since)
    headline = [(f'Revenue {c}', format_money(c, money.get(c, 0)), _change(money.get(c, 0), money_before.get(c, 0)))
                for c in currencies]
    headline += [
        ('Payments received', *change(Payment.query.filter(Payment.status == 'paid'), Payment.paid_at)),
        ('New sign-ups', *change(_regular_users(), User.date_joined)),
        ('Trials started', *change(PlanTrial.query, PlanTrial.started_at)),
    ]
    return {
        'range': range_key, 'headline': headline, 'charts': charts,
        'labels': [b['label'] for b in bars], 'titles': [b['title'] for b in bars],
        'records': _share(by_type), 'busiest': busiest, 'progress': _progress(since), 'checkouts': _checkouts(since),
        'plans': _plan_mix(now), 'last_seen': _last_seen(now), 'ending': _ending_soon(now),
    }

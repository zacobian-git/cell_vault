"""Plans (Bench, Lab, Core facility): prices, limits and which features each one unlocks.

PLANS and PRICES are the defaults. A super admin can change prices, the trial and the Bench limit, and switch
features on or off, from the console, so read them through prices(), plan_info(), has_feature() and so on.
"""
from datetime import datetime, timedelta
from functools import wraps

from flask import flash, redirect, request, url_for
from flask_login import current_user

from core.db import db
from core.platform_settings import setting

PLAN_ORDER = ['bench', 'lab', 'core']

PLANS = {
    'bench': {
        'name': 'Bench',
        'tagline': 'One researcher keeping their own lines in order.',
        'max_cell_lines': 2,
        'features': {'storage', 'usage', 'export', 'import', 'analytics'},
        'bullets': ['1 user', 'Up to 2 cell lines', 'Freezer map & storage tracking',
                    'Usage logs & low-stock alerts', 'CSV export'],
    },
    'lab': {
        'name': 'Lab',
        'tagline': 'A shared workspace for the whole group, with roles.',
        'max_cell_lines': None,
        'features': {'storage', 'usage', 'export', 'import', 'analytics',
                     'team', 'cultures', 'growth', 'documents', 'activity', 'monitoring', 'community_tips'},
        'bullets': ['Unlimited cell lines & boxes', 'Workspace with admin, member & viewer roles',
                    'Culture, passaging & cryo/thaw logs', 'Growth curves, forecasts & observation reminders',
                    'Freezer temperature & LN2 level logs with alerts',
                    'Document vault for STR & mycoplasma', 'Activity log & notifications'],
    },
    'core': {
        'name': 'Core facility',
        'tagline': 'Shared biobanks and cores that serve several groups.',
        'max_cell_lines': None,
        'features': {'storage', 'usage', 'export', 'import', 'analytics',
                     'team', 'cultures', 'growth', 'documents', 'activity', 'monitoring', 'permissions',
                     'community_tips'},
        'bullets': ['Everything in Lab', 'Per-member permission control',
                    'Custom roles', 'Help importing existing spreadsheets', 'Priority support'],
    },
}

# Price per month, in whole rupees / dollars. Yearly plans are charged 12 x the yearly monthly rate up front.
PRICES = {
    'lab':  {'INR': {'month': 1999, 'year': 1599}, 'USD': {'month': 24, 'year': 19}},
    'core': {'INR': {'month': 4999, 'year': 3999}, 'USD': {'month': 59, 'year': 49}},
}
CURRENCIES = ('INR', 'USD')
PERIODS = {'month': 30, 'year': 365}           # days of access bought

# Which plan first unlocks each feature, for "upgrade to ..." messages
FEATURE_LABELS = {
    'import': 'Importing cell lines', 'export': 'CSV export', 'analytics': 'Analytics',
    'team': 'Team workspaces', 'cultures': 'Culture tracking', 'growth': 'Growth curves', 'documents': 'The document vault',
    'activity': 'The activity log', 'monitoring': 'Freezer temperature and LN2 logs', 'permissions': 'Per-member permissions and custom roles',
    'community_tips': 'Community tips on your own cell lines',
}


def prices():
    """PRICES with the super admin's changes applied."""
    saved = setting('prices')
    return {plan: {cur: {period: saved.get(plan, {}).get(cur, {}).get(period, amount) for period, amount in by_period.items()}
                   for cur, by_period in by_currency.items()}
            for plan, by_currency in PRICES.items()}


def monthly_price(plan, currency, period):
    return prices()[plan][currency][period]


def yearly_saving(currency=None):
    """Percent saved by paying yearly: the smallest saving of any plan, so the claim holds for all of them."""
    current = prices()
    return max(min(round(100 - 100 * p[c]['year'] / p[c]['month'])
                   for p in current.values() for c in ([currency] if currency else CURRENCIES)), 0)


def plan_limit(plan):
    """Cell lines included in a plan; None means no limit."""
    return setting('bench_cell_lines') if plan == 'bench' else PLANS[plan]['max_cell_lines']


def plan_info():
    """PLANS with the current Bench limit filled in, for display."""
    limit = plan_limit('bench')
    bench = dict(PLANS['bench'], max_cell_lines=limit)
    bench['bullets'] = [f'Up to {limit} cell lines' if b.startswith('Up to ') else b for b in bench['bullets']]
    return dict(PLANS, bench=bench)


GST_RATE = 18          # percent, added on top of rupee prices; dollar prices (customers abroad) carry none


def price_breakdown(plan, currency, period, offer=None):
    """(subtotal, gst, total) in the smallest currency unit (paise / cents), after the offer's discount."""
    months = 12 if period == 'year' else 1
    subtotal = monthly_price(plan, currency, period) * months * 100
    if offer is not None:
        subtotal = max(round(subtotal * (100 - offer.percent) / 100), 100)      # never below 1 rupee / dollar
    tax = round(subtotal * GST_RATE / 100) if currency == 'INR' else 0
    return subtotal, tax, subtotal + tax


def format_money(currency, amount_minor):
    value = amount_minor / 100
    whole = f'{value:,.0f}' if value == int(value) else f'{value:,.2f}'
    return ('₹' if currency == 'INR' else '$') + whole


def plan_rank(plan):
    return PLAN_ORDER.index(plan) if plan in PLAN_ORDER else 0


def lowest_plan_with(feature):
    return next((p for p in PLAN_ORDER if feature in PLANS[p]['features']), 'core')


# ---------------------------------------------------------------------------
# Which plan applies to a user
# ---------------------------------------------------------------------------

def own_plan(user, now=None):
    """The plan this account has paid for (Bench when there is none or it has run out). A plan bought to start
    when the previous one ends takes over here once its day comes."""
    sub = getattr(user, 'subscription', None)
    roll_over(sub, now)
    if not sub or sub.plan not in PLANS or sub.status == 'cancelled':     # cancelled by a super admin
        return 'bench'
    if sub.expires_at is not None and sub.expires_at <= (now or datetime.utcnow()):
        return 'bench'
    return sub.plan


def effective_plan(user):
    """A member of someone's workspace gets the workspace owner's plan if it is better than their own."""
    if not getattr(user, 'is_authenticated', False):
        return 'bench'
    best = own_plan(user)
    if best == PLAN_ORDER[-1]:
        return best
    for owner in _lab_owners(user):
        p = own_plan(owner)
        if plan_rank(p) > plan_rank(best):
            best = p
    return best


def _lab_owners(user):
    """Owners of the active workspaces this user belongs to (not counting their own)."""
    from models import Workspace, WorkspaceMember
    rows = (Workspace.query.join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .filter(WorkspaceMember.user_id == user.id, Workspace.owner_id != user.id,
                    Workspace.is_active.is_(True)).all())
    return [ws.owner for ws in rows if ws.owner]


# ---------------------------------------------------------------------------
# Which features an account has: its plan, then the super admin's switches
# ---------------------------------------------------------------------------

def _overrides(user_ids, now=None):
    """{user_id: {feature: on?}} for switches that have not run out."""
    from models import FeatureOverride
    now = now or datetime.utcnow()
    found = {}
    for o in FeatureOverride.query.filter(FeatureOverride.user_id.in_(list(user_ids)),
                                          db.or_(FeatureOverride.expires_at.is_(None), FeatureOverride.expires_at > now)):
        found.setdefault(o.user_id, {})[o.feature] = o.enabled
    return found


def _apply(features, switches):
    on = {f for f, enabled in switches.items() if enabled}
    off = set(switches) - on
    return (set(features) | on) - off - set(setting('features_off'))


def account_features(user):
    """What this account has by itself. A workspace runs on its owner's."""
    return _apply(PLANS[own_plan(user)]['features'], _overrides([user.id]).get(user.id, {}))


def features_for(user):
    """What this user can use: their own features plus those of the labs they belong to. A feature
    switched off for the user stays off even if their lab has it."""
    if not getattr(user, 'is_authenticated', False):
        return _apply(PLANS['bench']['features'], {})
    owners = _lab_owners(user)
    switches = _overrides([user.id] + [o.id for o in owners])
    features = set(PLANS[own_plan(user)]['features'])
    for owner in owners:
        features |= _apply(PLANS[own_plan(owner)]['features'], switches.get(owner.id, {}))
    return _apply(features, switches.get(user.id, {}))


def has_feature(user, feature):
    return feature in features_for(user)


def feature_blocked(user, feature):
    """Switched off by a super admin, for everyone or for this account: upgrading would not help."""
    return feature in setting('features_off') or _overrides([user.id]).get(user.id, {}).get(feature) is False


def cell_line_limit(user):
    if user.cell_line_limit is not None:            # set for this account by a super admin
        return user.cell_line_limit or None         # 0 = unlimited
    return plan_limit(effective_plan(user))


def cell_lines_left(user):
    """How many more cell lines this user may register; None means no limit."""
    limit = cell_line_limit(user)
    if limit is None:
        return None
    from models import CellLine
    return max(limit - CellLine.query.filter_by(user_id=user.id).count(), 0)


def workspace_has(workspace_id, feature):
    """Workspace features follow the plan of the workspace's owner."""
    from models import Workspace
    ws = db.session.get(Workspace, workspace_id)
    return bool(ws) and ws.is_active and feature in account_features(ws.owner)


def requires_workspace_feature(feature):
    """Like requires_feature, but checks the plan of the owner of the workspace in the URL."""
    def deco(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if current_user.is_authenticated and feature_blocked(current_user, feature):
                return redirect_to_upgrade(feature)
            if current_user.is_authenticated and not workspace_has(kwargs.get('workspace_id'), feature):
                from models import Workspace
                ws = db.session.get(Workspace, kwargs.get('workspace_id'))
                if ws and ws.owner_id != current_user.id:
                    if feature_blocked(ws.owner, feature):
                        flash(f'{FEATURE_LABELS.get(feature, "This feature")}: not available in this workspace.', 'warning')
                        return redirect(url_for('team.workspace_detail', workspace_id=ws.id))
                    flash(f'{FEATURE_LABELS.get(feature, "This feature")} needs the workspace owner to upgrade '
                          f'to the {PLANS[lowest_plan_with(feature)]["name"]} plan.', 'warning')
                    return redirect(url_for('team.workspace_detail', workspace_id=ws.id))
                return redirect_to_upgrade(feature)
            return view(*args, **kwargs)
        return wrapped
    return deco


def requires_own_feature(feature):
    """For actions on the user's own workspace: their own plan counts, not one borrowed from another lab."""
    def deco(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if current_user.is_authenticated and feature not in account_features(current_user):
                return redirect_to_upgrade(feature)
            return view(*args, **kwargs)
        return wrapped
    return deco


def upgrade_message(feature):
    plan = PLANS[lowest_plan_with(feature)]['name']
    return f'{FEATURE_LABELS.get(feature, "This feature")} is part of the {plan} plan. Upgrade to unlock it.'


def requires_feature(feature):
    """Route decorator: send users whose plan lacks the feature to the billing page."""
    def deco(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if current_user.is_authenticated and not has_feature(current_user, feature):
                return redirect_to_upgrade(feature)
            return view(*args, **kwargs)
        return wrapped
    return deco


def redirect_to_upgrade(feature):
    if feature_blocked(current_user, feature):
        message = f'{FEATURE_LABELS.get(feature, "This feature")}: switched off at the moment. Contact support if you need it.'
        if request.accept_mimetypes.best == 'application/json' or request.is_json:
            from flask import jsonify
            return jsonify(error=message), 403
        flash(message, 'warning')
        return redirect(url_for('dashboard'))
    flash(upgrade_message(feature), 'warning')
    if request.accept_mimetypes.best == 'application/json' or request.is_json:
        from flask import jsonify
        return jsonify(error=upgrade_message(feature), upgrade_url=url_for('billing.billing')), 402
    return redirect(url_for('billing.billing', need=lowest_plan_with(feature)))


# ---------------------------------------------------------------------------
# Granting a plan
# ---------------------------------------------------------------------------

def can_buy(user, plan):
    """Any paid plan can be bought: a higher one usually starts now, a lower one when the current plan ends.
    Only one plan can wait in line, so nothing else is sold while one is scheduled."""
    return plan in PRICES and scheduled_plan(user) is None


# --- Plans that start when the current one ends ---------------------------------------------------------------

def roll_over(sub, now=None):
    """Start the scheduled plan once its day has come. Safe to call often; returns True if it changed anything.
    A renewal that starts later only rolls over after its first charge has filled in next_ends_at."""
    now = now or datetime.utcnow()
    if (sub is None or not sub.next_plan or sub.next_ends_at is None or sub.next_starts_at is None
            or sub.next_starts_at > now or sub.status == 'cancelled'):
        return False
    sub.plan, sub.expires_at = sub.next_plan, sub.next_ends_at
    sub.status = 'active'
    clear_scheduled(sub)
    return True


def clear_scheduled(sub):
    if sub is not None:
        sub.next_plan = sub.next_starts_at = sub.next_ends_at = None


def scheduled_plan(user, now=None):
    """(plan, starts_at, ends_at or None) of the plan waiting to start, else None."""
    sub = getattr(user, 'subscription', None)
    if sub is None:
        return None
    roll_over(sub, now)
    return (sub.next_plan, sub.next_starts_at, sub.next_ends_at) if sub.next_plan else None


def can_start_later(user, plan, now=None):
    """'When the current plan ends' makes sense only while a paid plan with an end date runs and the new plan
    is a different one (the same plan always adds its time to the end)."""
    now = now or datetime.utcnow()
    sub = getattr(user, 'subscription', None)
    current = own_plan(user, now)
    return (plan in PRICES and current in PRICES and current != plan and sub is not None
            and sub.expires_at is not None and sub.expires_at > now)


def default_start(user, plan):
    """Upgrades start now, downgrades when the current plan ends."""
    if not can_start_later(user, plan):
        return 'now'
    return 'later' if plan_rank(plan) < plan_rank(own_plan(user)) else 'now'


# --- Value of the unused paid time ------------------------------------------------------------------------------

def _rate_per_second(plan, currency, period):
    """List price of `plan` bought for `period`, per second, in the smallest unit of `currency`."""
    months = 12 if period == 'year' else 1
    return monthly_price(plan, currency, period) * 100 * months / (PERIODS[period] * 86400)


def switch_credit(user, new_plan, period='month', now=None):
    """Extra time on `new_plan` (bought for `period`) worth what is left of the current plan, and that value in
    the smallest unit of each currency paid: (timedelta, {currency: amount}).

    The value is what was really paid (after any discount, before GST) for the part not used yet, so nobody gets
    more or less than they paid for. Time not covered by a payment (a plan given by a super admin) is converted
    by the plans' list prices instead. Nothing carries over from Bench, a free trial or the same plan."""
    from models import Payment
    now = now or datetime.utcnow()
    sub = getattr(user, 'subscription', None)
    old = own_plan(user, now)
    nothing = (timedelta(0), {})
    if (not sub or old == new_plan or old not in PRICES or new_plan not in PRICES or on_trial(user, now)
            or sub.expires_at is None or sub.expires_at <= now):
        return nothing
    left = (sub.expires_at - now).total_seconds()
    seconds, covered, value = 0.0, 0.0, {}
    paid = Payment.query.filter(Payment.user_id == user.id, Payment.status == 'paid', Payment.plan == old,
                                Payment.plan_starts_at.isnot(None), Payment.plan_ends_at > now).all()
    for p in paid:
        span = (p.plan_ends_at - p.plan_starts_at).total_seconds()
        remaining = (p.plan_ends_at - max(now, p.plan_starts_at)).total_seconds()
        if span <= 0 or remaining <= 0:
            continue
        worth = ((p.subtotal if p.subtotal is not None else p.amount) + (p.carried_value or 0)) * remaining / span
        seconds += worth / _rate_per_second(new_plan, p.currency, period)
        covered += remaining
        value[p.currency] = value.get(p.currency, 0) + worth
    uncovered = max(0.0, left - covered)
    if uncovered:
        old_price, new_price = monthly_price(old, 'INR', 'month'), monthly_price(new_plan, 'INR', 'month')
        if old_price and new_price:
            seconds += uncovered * old_price / new_price
    return timedelta(seconds=int(seconds)), {c: int(round(v)) for c, v in value.items()}


def grant_plan(user, plan, days, now=None, period='month', later=False, payment=None):
    """Give `user` the plan for `days` more days and return (start, end).

    - The plan you already have: the days are added to its end date.
    - Another plan, `later`: it starts when the current plan ends (nothing is converted) and waits in
      next_plan until then.
    - Another plan, now: it starts straight away, and the unused paid time of the old plan is added to it at
      the value that was paid (see switch_credit). Free trial time is not converted.
    """
    from models import Subscription
    now = now or datetime.utcnow()
    sub = user.subscription
    if sub is None:
        sub = Subscription(user_id=user.id, plan='bench')
        db.session.add(sub)
        user.subscription = sub
    roll_over(sub, now)
    current = own_plan(user, now)
    running = sub.expires_at is not None and sub.expires_at > now
    if current == plan and running:
        start = sub.expires_at
        end = start + timedelta(days=days)
        sub.expires_at = end
    elif later and current in PRICES and running:
        start = sub.expires_at
        end = start + timedelta(days=days)
        sub.next_plan, sub.next_starts_at, sub.next_ends_at = plan, start, end
        return start, end
    else:
        credit, _ = switch_credit(user, plan, period, now)
        start, end = now, now + timedelta(days=days) + credit
        if payment is not None and credit:
            payment.carried_value = int(round(credit.total_seconds() * _rate_per_second(plan, payment.currency, period)))
        sub.plan, sub.expires_at = plan, end
        clear_scheduled(sub)     # a renewal that was waiting to start has now started
    sub.status, sub.cancelled_at = 'active', None        # paying again lifts a cancellation
    return start, end


# ---------------------------------------------------------------------------
# Free trial: Lab, once per account, no card (its length and on/off are platform settings)
# ---------------------------------------------------------------------------

TRIAL_PLAN = 'lab'


def trial_of(user):
    from models import PlanTrial
    return PlanTrial.query.filter_by(user_id=user.id).first()


def can_start_trial(user):
    """Only for accounts that never had a trial or a paid plan, and are on Bench now."""
    from models import Payment
    if not setting('trial_enabled') or own_plan(user) != 'bench' or trial_of(user) is not None:
        return False
    if user.subscription is not None and user.subscription.plan != 'bench':
        return False        # had a plan before (expired, or granted by an admin)
    return Payment.query.filter_by(user_id=user.id, status='paid').first() is None


def start_trial(user, now=None):
    from models import PlanTrial
    now = now or datetime.utcnow()
    start, end = grant_plan(user, TRIAL_PLAN, setting('trial_days'), now=now)
    db.session.add(PlanTrial(user_id=user.id, plan=TRIAL_PLAN, started_at=start, ends_at=end))
    return end


def on_trial(user, now=None):
    """The trial's end date while the account is still running on it, else None."""
    now = now or datetime.utcnow()
    sub = user.subscription
    if not sub or sub.plan != TRIAL_PLAN or sub.status == 'cancelled' or not sub.expires_at or sub.expires_at <= now:
        return None                     # skip the lookup on most pages
    trial = trial_of(user)
    if trial and sub and sub.plan == trial.plan and sub.expires_at == trial.ends_at and trial.ends_at > now:
        return trial.ends_at
    return None


def plan_context():
    """Template helpers: plan_name, has_feature(...), cell_lines_left, etc."""
    if not current_user.is_authenticated:
        return {}
    plan = effective_plan(current_user)
    sub = getattr(current_user, 'subscription', None)
    features = features_for(current_user)
    return {
        'current_plan': plan,
        'current_plan_name': PLANS[plan]['name'],
        'plan_expires_at': sub.expires_at if sub and own_plan(current_user) != 'bench' else None,
        'plan_has': lambda f: f in features,
        'cell_line_quota': _quota,
        'trial_ends_at': on_trial(current_user),
        'subscription_status': sub.status if sub else None,
    }


def platform_context():
    """Template values from the platform settings, for signed-out pages too."""
    return {
        'PLAN_PRICES': prices(), 'PLAN_INFO': plan_info(), 'YEARLY_SAVING': yearly_saving(),
        'TRIAL_DAYS': setting('trial_days') if setting('trial_enabled') else None,
        'announcement': setting('announcement'), 'announcement_level': setting('announcement_level'),
    }


def _quota():
    """(used, limit) for the cell line cap, or None when the plan has no cap. Called only where shown."""
    limit = cell_line_limit(current_user)
    if limit is None:
        return None
    from models import CellLine
    return CellLine.query.filter_by(user_id=current_user.id).count(), limit

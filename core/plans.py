"""Plans (Bench, Lab, Core facility): prices, limits and which features each one unlocks.

Change prices and limits here; the billing page, the landing page and checkout all read them.
"""
from datetime import datetime, timedelta
from functools import wraps

from flask import flash, redirect, request, url_for
from flask_login import current_user

from core.db import db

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
                     'team', 'cultures', 'growth', 'documents', 'activity', 'monitoring'},
        'bullets': ['Unlimited cell lines & boxes', 'Workspace with admin, member & viewer roles',
                    'Culture, passaging & cryo/thaw logs', 'Growth curves & doubling time per cell line',
                    'Freezer temperature & LN2 level logs with alerts',
                    'Document vault for STR & mycoplasma', 'Activity log & notifications'],
    },
    'core': {
        'name': 'Core facility',
        'tagline': 'Shared biobanks and cores that serve several groups.',
        'max_cell_lines': None,
        'features': {'storage', 'usage', 'export', 'import', 'analytics',
                     'team', 'cultures', 'growth', 'documents', 'activity', 'monitoring', 'permissions'},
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
    'team': 'Team workspaces', 'cultures': 'Culture tracking', 'growth': 'Growth curves', 'documents': 'The document vault',
    'activity': 'The activity log', 'monitoring': 'Freezer temperature and LN2 logs', 'permissions': 'Per-member permissions and custom roles',
}


def monthly_price(plan, currency, period):
    return PRICES[plan][currency][period]


GST_RATE = 18          # percent, added on top of rupee prices; dollar prices (customers abroad) carry none


def price_breakdown(plan, currency, period):
    """(subtotal, gst, total) in the smallest currency unit (paise / cents)."""
    months = 12 if period == 'year' else 1
    subtotal = monthly_price(plan, currency, period) * months * 100
    tax = round(subtotal * GST_RATE / 100) if currency == 'INR' else 0
    return subtotal, tax, subtotal + tax


def charge_amount(plan, currency, period):
    """What checkout charges, GST included, in the smallest currency unit."""
    return price_breakdown(plan, currency, period)[2]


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
    """The plan this account has paid for (Bench when there is none or it has run out)."""
    sub = getattr(user, 'subscription', None)
    if not sub or sub.plan not in PLANS:
        return 'bench'
    if sub.expires_at is not None and sub.expires_at <= (now or datetime.utcnow()):
        return 'bench'
    return sub.plan


def effective_plan(user):
    """A member of someone's workspace gets the workspace owner's plan if it is better than their own."""
    if not getattr(user, 'is_authenticated', False):
        return 'bench'
    from models import Workspace, WorkspaceMember
    best = own_plan(user)
    if best == PLAN_ORDER[-1]:
        return best
    owners = (Workspace.query.join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
              .filter(WorkspaceMember.user_id == user.id, Workspace.owner_id != user.id).all())
    for ws in owners:
        p = own_plan(ws.owner)
        if plan_rank(p) > plan_rank(best):
            best = p
    return best


def has_feature(user, feature):
    return feature in PLANS[effective_plan(user)]['features']


def cell_line_limit(user):
    return PLANS[effective_plan(user)]['max_cell_lines']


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
    return bool(ws) and feature in PLANS[own_plan(ws.owner)]['features']


def requires_workspace_feature(feature):
    """Like requires_feature, but checks the plan of the owner of the workspace in the URL."""
    def deco(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if current_user.is_authenticated and not workspace_has(kwargs.get('workspace_id'), feature):
                from models import Workspace
                ws = db.session.get(Workspace, kwargs.get('workspace_id'))
                if ws and ws.owner_id != current_user.id:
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
            if current_user.is_authenticated and feature not in PLANS[own_plan(current_user)]['features']:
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
    flash(upgrade_message(feature), 'warning')
    if request.accept_mimetypes.best == 'application/json' or request.is_json:
        from flask import jsonify
        return jsonify(error=upgrade_message(feature), upgrade_url=url_for('billing.billing')), 402
    return redirect(url_for('billing.billing', need=lowest_plan_with(feature)))


# ---------------------------------------------------------------------------
# Granting a plan
# ---------------------------------------------------------------------------

def can_buy(user, plan):
    """A lower plan can't be bought while a higher one is still running (it would be wasted)."""
    return plan in PRICES and plan_rank(plan) >= plan_rank(own_plan(user))


def grant_plan(user, plan, days, now=None):
    """Give `user` the plan for `days` more days and return (start, end).

    Renewing the plan you already have adds the days to its end date; upgrading
    starts the new plan straight away.
    """
    from models import Subscription
    now = now or datetime.utcnow()
    sub = user.subscription
    if sub is None:
        sub = Subscription(user_id=user.id, plan='bench')
        db.session.add(sub)
        user.subscription = sub
    renewing = own_plan(user, now) == plan and sub.expires_at is not None and sub.expires_at > now
    start = sub.expires_at if renewing else now
    end = start + timedelta(days=days)
    sub.plan, sub.expires_at = plan, end
    return start, end


# ---------------------------------------------------------------------------
# Free trial: Lab for 30 days, once per account, no card
# ---------------------------------------------------------------------------

TRIAL_PLAN = 'lab'
TRIAL_DAYS = 30


def trial_of(user):
    from models import PlanTrial
    return PlanTrial.query.filter_by(user_id=user.id).first()


def can_start_trial(user):
    """Only for accounts that never had a trial or a paid plan, and are on Bench now."""
    from models import Payment
    if own_plan(user) != 'bench' or trial_of(user) is not None:
        return False
    if user.subscription is not None and user.subscription.plan != 'bench':
        return False        # had a plan before (expired, or granted by an admin)
    return Payment.query.filter_by(user_id=user.id, status='paid').first() is None


def start_trial(user, now=None):
    from models import PlanTrial
    now = now or datetime.utcnow()
    start, end = grant_plan(user, TRIAL_PLAN, TRIAL_DAYS, now=now)
    db.session.add(PlanTrial(user_id=user.id, plan=TRIAL_PLAN, started_at=start, ends_at=end))
    return end


def on_trial(user, now=None):
    """The trial's end date while the account is still running on it, else None."""
    now = now or datetime.utcnow()
    sub = user.subscription
    if not sub or sub.plan != TRIAL_PLAN or not sub.expires_at or sub.expires_at <= now:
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
    return {
        'current_plan': plan,
        'current_plan_name': PLANS[plan]['name'],
        'plan_expires_at': sub.expires_at if sub and own_plan(current_user) != 'bench' else None,
        'plan_has': lambda f: f in PLANS[plan]['features'],
        'cell_line_quota': _quota,
        'trial_ends_at': on_trial(current_user),
    }


def _quota():
    """(used, limit) for the cell line cap, or None when the plan has no cap. Called only where shown."""
    limit = cell_line_limit(current_user)
    if limit is None:
        return None
    from models import CellLine
    return CellLine.query.filter_by(user_id=current_user.id).count(), limit

"""Super admin actions on the platform itself: prices, features, offers, sign-ups, maintenance, messages.

Like core/superadmin.py (accounts and labs), every change writes an AuditLog row in the same commit.
"""
from datetime import datetime, timedelta

from core.db import db
from core.offers import offer_state, users_who_used
from core.plans import CURRENCIES, FEATURE_LABELS, PERIODS, PRICES, prices
from core.platform_settings import save_settings, setting
from core.superadmin import ActionError, _protect, audit
from models import SUPER_ADMIN_ROLE, FeatureOverride, Offer, OfferRecipient, Payment, TeamNotification, User

MAX_PRICE = 1_000_000          # per month, whole rupees / dollars
MAX_PERCENT = 90               # give a plan for free with "Change plan" instead: Razorpay can't charge zero
ANNOUNCEMENT_LEVELS = {'info': 'Information', 'success': 'Good news', 'warning': 'Warning', 'danger': 'Urgent'}


def _number(text, label, low, high):
    text = str(text or '').strip()
    if not (text.isascii() and text.isdigit()) or not low <= int(text) <= high:
        raise ActionError(f'{label} must be a whole number between {low:,} and {high:,}.')
    return int(text)


def _last_day(text, label='End date'):
    """A 'YYYY-MM-DD' last day -> the moment it is over (UTC); empty -> None."""
    if not (text or '').strip():
        return None
    try:
        end = datetime.strptime(text.strip(), '%Y-%m-%d') + timedelta(days=1)
    except (ValueError, OverflowError):
        raise ActionError(f'{label} is not a valid date.')
    if end <= datetime.utcnow():
        raise ActionError(f'{label} is in the past.')
    return end


def _save(actor, action, values):
    """Save the settings that differ, with one audit row showing old and new. Returns what changed."""
    changed = {k: v for k, v in values.items() if setting(k) != v}
    if not changed:
        raise ActionError('Nothing was changed.')
    previous = {k: setting(k) for k in changed}
    save_settings(changed)
    audit(action, 'platform', None, actor, new=changed, previous=previous)
    db.session.commit()
    return changed


# ---------------------------------------------------------------------------
# Prices, trial, Bench limit
# ---------------------------------------------------------------------------

def set_pricing(actor, form):
    """Prices apply to new checkouts. Running auto-renewals keep the amount the customer agreed to."""
    wanted = {plan: {cur: {period: _number(form.get(f'{plan}_{cur}_{period}'), f'{plan.title()} {cur} price per {period}', 1, MAX_PRICE)
                           for period in PERIODS} for cur in CURRENCIES} for plan in PRICES}
    for plan, by_currency in wanted.items():
        for cur, p in by_currency.items():
            if p['year'] > p['month']:
                raise ActionError(f'{plan.title()} {cur}: the yearly plan costs more per month than the monthly plan.')
    values = {'trial_enabled': form.get('trial_enabled') == '1',
              'trial_days': _number(form.get('trial_days'), 'Trial length', 1, 365),
              'bench_cell_lines': _number(form.get('bench_cell_lines'), 'Bench cell lines', 1, 10_000)}
    if wanted != prices():
        values['prices'] = wanted
    _save(actor, 'pricing_update', values)


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------

def set_platform_features(actor, enabled):
    """Switch features off for everyone; `enabled` holds the ones that stay on."""
    _save(actor, 'features_update', {'features_off': [f for f in FEATURE_LABELS if f not in enabled]})


def user_overrides(user):
    return {o.feature: o for o in FeatureOverride.query.filter_by(user_id=user.id)}


def set_user_features(actor, user, form):
    """Per feature: 'on', 'off' or '' (follow the plan), with an optional last day. Also the cell line limit."""
    _protect(actor, user)
    current, changes = user_overrides(user), {}
    now = datetime.utcnow()
    for feature, label in FEATURE_LABELS.items():
        choice = form.get(f'feature_{feature}', '')
        if choice not in ('', 'on', 'off'):
            raise ActionError('Choose on, off or the plan default.')
        row = current.get(feature)
        until_text = (form.get(f'until_{feature}') or '').strip()
        # A switch that has already run out comes back with its old date; saving the form must not fail on it
        unchanged_past = row is not None and row.expires_at is not None and row.expires_at <= now \
            and until_text == (row.expires_at - timedelta(days=1)).strftime('%Y-%m-%d')
        if choice == '' or unchanged_past:
            if row is not None:
                db.session.delete(row)
                changes[feature] = 'plan default'
            continue
        until = _last_day(until_text, f'The date for "{label}"')
        enabled = choice == 'on'
        if row is not None and row.enabled == enabled and row.expires_at == until:
            continue
        if row is None:
            row = FeatureOverride(user_id=user.id, feature=feature)
            db.session.add(row)
        row.enabled, row.expires_at = enabled, until
        changes[feature] = choice + (f' until {until_text}' if until else '')

    text = (form.get('cell_line_limit') or '').strip()
    limit = _number(text, 'Cell line limit', 0, 1_000_000) if text else None
    if limit != user.cell_line_limit:
        changes['cell_line_limit'] = 'plan default' if limit is None else limit or 'unlimited'
        user.cell_line_limit = limit
    if not changes:
        raise ActionError('Nothing was changed.')
    audit('user_features', 'user', user.id, actor, email=user.email, changes=changes)
    db.session.commit()


# ---------------------------------------------------------------------------
# Offers
# ---------------------------------------------------------------------------

def _recipients(text):
    emails = list(dict.fromkeys(e for e in (text or '').lower().replace(',', ' ').replace(';', ' ').split() if e))
    if not emails:
        raise ActionError('Enter at least one email address, or make the offer for everyone.')
    found = {u.email.lower(): u for u in User.query.filter(db.func.lower(User.email).in_(emails)).all()
             if u.role != SUPER_ADMIN_ROLE}
    missing = [e for e in emails if e not in found]
    if missing:
        more = f' and {len(missing) - 5} more' if len(missing) > 5 else ''
        raise ActionError(f'No customer account with this email: {", ".join(missing[:5])}{more}. Nothing was created.')
    return [found[e] for e in emails]


def create_offer(actor, form):
    title = (form.get('title') or '').strip()[:100]
    if not title:
        raise ActionError('Give the offer a name; customers see it on the billing page.')
    percent = _number(form.get('percent'), 'Discount', 1, MAX_PERCENT)
    plan, period = form.get('plan') or None, form.get('period') or None
    if plan is not None and plan not in PRICES or period is not None and period not in PERIODS:
        raise ActionError('Choose a plan and a billing period from the list.')
    audience = form.get('audience')
    if audience not in ('users', 'everyone'):
        raise ActionError('Choose who gets the offer.')
    users = [] if audience == 'everyone' else _recipients(form.get('emails'))
    max_users = _number(form.get('max_users'), 'Maximum accounts', 1, 1_000_000) if (form.get('max_users') or '').strip() else None
    offer = Offer(title=title, percent=percent, plan=plan, period=period, recurring=form.get('recurring') == '1',
                  everyone=audience == 'everyone', max_users=max_users, ends_at=_last_day(form.get('ends_on')))
    offer.recipients = [OfferRecipient(user_id=u.id) for u in users]
    db.session.add(offer)
    for u in users:
        db.session.add(TeamNotification(user_id=u.id, message=f'You have an offer from Cell Vault: {title}, {percent}% off. '
                                                              'See Plan & billing.'))
    db.session.flush()
    audit('offer_create', 'offer', offer.id, actor, title=title, percent=percent, plan=plan or 'any', period=period or 'any',
          recurring=offer.recurring, ends_at=offer.ends_at, max_users=max_users,
          recipients='everyone' if offer.everyone else [u.email for u in users])
    db.session.commit()
    return offer


def end_offer(actor, offer):
    """No new checkouts get the discount. Auto-renewals already started with it keep their price."""
    if not offer.is_active:
        raise ActionError('This offer has already ended.')
    offer.is_active = False
    audit('offer_end', 'offer', offer.id, actor, title=offer.title)
    db.session.commit()


def offer_rows(offers):
    """Offers with how many accounts used each and their state, for the console."""
    rows = []
    for offer in offers:
        used = len(users_who_used(offer))
        rows.append(dict(offer=offer, used=used, state=offer_state(offer, used)))
    return rows


def offers_for_user(user):
    mine = db.session.query(OfferRecipient.offer_id).filter(OfferRecipient.user_id == user.id)
    return Offer.query.filter(Offer.id.in_(mine)).order_by(Offer.id.desc()).all()


# ---------------------------------------------------------------------------
# Sign-ups, maintenance, announcement, messages
# ---------------------------------------------------------------------------

def set_platform_settings(actor, form):
    level = form.get('announcement_level')
    if level not in ANNOUNCEMENT_LEVELS:
        raise ActionError('Choose a style for the announcement.')
    _save(actor, 'settings_update', {
        'signups_open': form.get('signups_open') == '1',
        'maintenance': form.get('maintenance') == '1',
        'maintenance_message': (form.get('maintenance_message') or '').strip()[:300],
        'announcement': (form.get('announcement') or '').strip()[:300],
        'announcement_level': level,
    })


def message_user(actor, user, text):
    _protect(actor, user)
    text = (text or '').strip()[:500]
    if not text:
        raise ActionError('Write a message first.')
    db.session.add(TeamNotification(user_id=user.id, message=f'Message from Cell Vault: {text}'))
    audit('user_message', 'user', user.id, actor, email=user.email, message=text)
    db.session.commit()


def verify_email(actor, user):
    _protect(actor, user)
    if user.is_email_verified:
        raise ActionError(f'{user.email} is already verified.')
    user.is_email_verified, user.email_verified_at = True, datetime.utcnow()
    audit('user_verify_email', 'user', user.id, actor, email=user.email)
    db.session.commit()


# ---------------------------------------------------------------------------
# Payments (read only)
# ---------------------------------------------------------------------------

def payment_query(search='', status=''):
    q = Payment.query.join(User, User.id == Payment.user_id)
    if search:
        like = f'%{search.lower()}%'
        q = q.filter(db.or_(db.func.lower(User.email).like(like), db.func.lower(Payment.invoice_number).like(like),
                            db.func.lower(Payment.razorpay_payment_id).like(like)))
    if status:
        q = q.filter(Payment.status == status)
    return q.order_by(Payment.created_at.desc(), Payment.id.desc())


def revenue(since=None):
    """[(currency, payments, total, tax)] of paid payments, in the smallest unit."""
    q = db.session.query(Payment.currency, db.func.count(Payment.id), db.func.sum(Payment.amount), db.func.sum(Payment.tax)) \
        .filter(Payment.status == 'paid')
    if since is not None:
        q = q.filter(Payment.paid_at >= since)
    return [tuple(row) for row in q.group_by(Payment.currency).order_by(Payment.currency)]

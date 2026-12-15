"""Which discount an account gets at checkout. Offers are made in the super admin console."""
from datetime import datetime

from core.db import db


def users_who_used(offer):
    """Ids of the accounts that have paid with this offer."""
    from models import Payment
    return {uid for (uid,) in db.session.query(Payment.user_id).filter(
        Payment.offer_id == offer.id, Payment.status == 'paid').distinct()}


def offer_state(offer, used, now=None):
    """'live' | 'ended' | 'expired' | 'used up', given how many accounts have used it."""
    if not offer.is_active:
        return 'ended'
    if offer.ends_at is not None and offer.ends_at <= (now or datetime.utcnow()):
        return 'expired'
    if offer.max_users is not None and used >= offer.max_users:
        return 'used up'
    return 'live'


def usable_offers(user, now=None):
    """Offers this account can still use, best discount first."""
    from models import Offer, OfferRecipient
    now = now or datetime.utcnow()
    mine = db.session.query(OfferRecipient.offer_id).filter(OfferRecipient.user_id == user.id)
    rows = (Offer.query.filter(Offer.is_active.is_(True), db.or_(Offer.ends_at.is_(None), Offer.ends_at > now),
                               db.or_(Offer.everyone.is_(True), Offer.id.in_(mine)))
            .order_by(Offer.percent.desc(), Offer.id).all())
    usable = []
    for offer in rows:
        used = users_who_used(offer)
        if user.id in used:
            if not offer.recurring:
                continue
        elif offer.max_users is not None and len(used) >= offer.max_users:
            continue
        usable.append(offer)
    return usable


def best_offer(user, plan, period, offers=None):
    """The biggest discount this account can use on this plan and billing period, or None."""
    for offer in (usable_offers(user) if offers is None else offers):
        if offer.plan in (None, plan) and offer.period in (None, period):
            return offer
    return None

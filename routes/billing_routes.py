"""Plans page, free trial, Razorpay checkout (one-off or auto-renewing), and invoices.

One-off: the browser asks /billing/checkout for an order, opens Razorpay Checkout, and posts the signed
result to /billing/verify, which unlocks the plan. Razorpay also calls /billing/webhook when the payment
is captured, so the plan unlocks even if the browser closes before /verify.

Auto-renewing: /billing/checkout makes a Razorpay subscription instead of an order. The first charge is
confirmed the same way; every later charge arrives as a subscription.charged webhook and extends the plan.
"""
import json
import re
import uuid
from datetime import datetime

from flask import Blueprint, Response, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from core import razorpay
from core.helpers import external_url
from core.db import db
from core.invoices import GSTIN_PATTERN, STATES, issue_invoice, render_pdf
from core.offers import best_offer, usable_offers
from core.plans import (CURRENCIES, GST_RATE, PERIODS, PLAN_ORDER, PLANS, PRICES, TRIAL_PLAN, can_buy,
                        can_start_later, can_start_trial, clear_scheduled, default_start, effective_plan,
                        format_money, grant_plan, monthly_price, on_trial, own_plan, plan_info, plan_rank,
                        price_breakdown, scheduled_plan, start_trial, switch_credit, yearly_saving)
from core.platform_settings import setting
from models import AutoRenewal, BillingProfile, Payment, RazorpayPlanRef, User

billing_bp = Blueprint('billing', __name__, url_prefix='/billing')

LIVE_RENEWAL = ('created', 'authenticated', 'active', 'pending')   # still able to charge
RENEWAL_COUNT = {'month': 120, 'year': 10}                         # Razorpay needs an end; ten years


def _active_renewal(user_id):
    return (AutoRenewal.query.filter(AutoRenewal.user_id == user_id, AutoRenewal.status.in_(('active', 'authenticated', 'pending', 'halted')))
            .order_by(AutoRenewal.created_at.desc()).first())


@billing_bp.route('/')
@login_required
def billing():
    mine = own_plan(current_user)
    sub = current_user.subscription
    payments = (Payment.query.filter_by(user_id=current_user.id, status='paid')
                .order_by(Payment.paid_at.desc()).limit(20).all())
    currency = request.args.get('currency', '').upper()
    if currency not in CURRENCIES:
        currency = 'INR'
    period = request.args.get('period') if request.args.get('period') in PERIODS else 'month'
    usable = usable_offers(current_user)
    starts = {p: {'later_ok': can_start_later(current_user, p), 'default': default_start(current_user, p),
                  'credit': switch_credit(current_user, p, period)[0]} for p in PRICES}
    return render_template(
        'billing/index.html',
        offers={p: best_offer(current_user, p, period, usable) for p in PRICES}, yearly_saving=yearly_saving(currency),
        plans=plan_info(), plan_order=PLAN_ORDER, prices=PRICES, currency=currency, period=period,
        own=mine, effective=effective_plan(current_user),
        expires_at=sub.expires_at if sub and mine != 'bench' else None,
        need=request.args.get('need'), payments=payments, format_money=format_money,
        monthly_price=monthly_price, price_breakdown=price_breakdown, plan_rank=plan_rank,
        gst_rate=GST_RATE, can_buy=lambda p: can_buy(current_user, p),
        trial_available=can_start_trial(current_user), trial_ends_at=on_trial(current_user),
        trial_plan=TRIAL_PLAN, trial_days=setting('trial_days'),
        renewal=_active_renewal(current_user.id), starts=starts, scheduled=scheduled_plan(current_user),
        profile=BillingProfile.query.filter_by(user_id=current_user.id).first(), states=STATES,
        payments_on=razorpay.configured(), key_id=current_app.config.get('RAZORPAY_KEY_ID'))


# ---------------------------------------------------------------------------
# Free trial and invoice details
# ---------------------------------------------------------------------------

@billing_bp.route('/trial', methods=['POST'])
@login_required
def trial():
    if not can_start_trial(current_user):
        flash('The free trial is for accounts that have not had a trial or a paid plan before.', 'warning')
        return redirect(url_for('billing.billing'))
    ends = start_trial(current_user)
    db.session.commit()
    flash(f'Your {PLANS[TRIAL_PLAN]["name"]} trial is on until {ends:%d %b %Y}. No card needed: afterwards you go back '
          f'to Bench and keep all your data.', 'success')
    return redirect(url_for('dashboard'))


@billing_bp.route('/details', methods=['POST'])
@login_required
def details():
    f = request.form
    gstin = re.sub(r'\s', '', f.get('gstin') or '').upper()
    state = (f.get('state_code') or '').strip()
    if gstin and not re.match(GSTIN_PATTERN, gstin):
        flash('That GSTIN does not look right. It has 15 characters, e.g. 29ABCDE1234F1Z5.', 'warning')
        return redirect(url_for('billing.billing') + '#details')
    if gstin:
        state = gstin[:2]            # a GSTIN starts with its state code
    if state and state not in STATES:
        flash('Pick your state from the list.', 'warning')
        return redirect(url_for('billing.billing') + '#details')
    profile = BillingProfile.query.filter_by(user_id=current_user.id).first() or BillingProfile(user_id=current_user.id)
    profile.legal_name = (f.get('legal_name') or '').strip()[:150] or None
    profile.address = (f.get('address') or '').strip()[:300] or None
    profile.country = (f.get('country') or '').strip()[:60] or None
    profile.gstin, profile.state_code = gstin or None, state or None
    db.session.add(profile)
    db.session.commit()
    flash('Invoice details saved. They are used on your next invoices.', 'success')
    return redirect(url_for('billing.billing') + '#details')


# ---------------------------------------------------------------------------
# Checkout
# ---------------------------------------------------------------------------

def _razorpay_plan_id(plan, period, currency, amount):
    """The Razorpay plan for this exact price, made on first use."""
    ref = RazorpayPlanRef.query.filter_by(plan=plan, period=period, currency=currency, amount=amount).first()
    if ref:
        return ref.razorpay_plan_id
    created = razorpay.create_plan(period, amount, currency, f'Cell Vault {PLANS[plan]["name"]} ({period}ly)',
                                   notes={'plan': plan, 'period': period})
    ref = RazorpayPlanRef(plan=plan, period=period, currency=currency, amount=amount, razorpay_plan_id=created['id'])
    db.session.add(ref)
    try:
        db.session.commit()
    except IntegrityError:          # made by a parallel checkout; use theirs
        db.session.rollback()
        ref = RazorpayPlanRef.query.filter_by(plan=plan, period=period, currency=currency, amount=amount).first()
    return ref.razorpay_plan_id


@billing_bp.route('/checkout', methods=['POST'])
@login_required
def checkout():
    data = request.get_json(silent=True) or request.form
    plan, period, currency = data.get('plan'), data.get('period'), (data.get('currency') or '').upper()
    auto_renew = str(data.get('auto_renew', '')).lower() in ('1', 'true', 'on', 'yes')
    if plan not in PRICES or period not in PERIODS or currency not in CURRENCIES:
        return jsonify(error='Choose a plan, a billing period and a currency.'), 400
    if not can_buy(current_user, plan):
        nxt = scheduled_plan(current_user)
        return jsonify(error=f'Your {PLANS[nxt[0]]["name"]} plan is already set to start on {nxt[1]:%d %b %Y}. '
                             'You can buy another plan once it has started.'), 400
    start = data.get('start') if data.get('start') in ('now', 'later') else default_start(current_user, plan)
    later = start == 'later' and can_start_later(current_user, plan)
    starts_at = current_user.subscription.expires_at if later else None
    if not razorpay.configured():
        return jsonify(error='Payments are not set up yet. Please contact us to upgrade.'), 503

    offer = best_offer(current_user, plan, period)
    subtotal, tax, amount = price_breakdown(plan, currency, period, offer)
    if offer and not offer.recurring:
        auto_renew = False          # a renewal would repeat the discounted amount every period
    description = f'{PLANS[plan]["name"]} plan · 1 {period}' + (f' incl. {GST_RATE}% GST' if tax else '') \
        + (f' · {offer.percent}% off' if offer else '') + (f' · starts {starts_at:%d %b %Y}' if later else '')
    common = dict(key=current_app.config['RAZORPAY_KEY_ID'], amount=amount, currency=currency, name='Cell Vault',
                  prefill={'name': current_user.full_name or current_user.username, 'email': current_user.email})

    if auto_renew:
        live = _active_renewal(current_user.id)
        if live and live.plan == plan and live.period == period:
            return jsonify(error='This plan already renews automatically. Turn that off first to change how you pay.'), 400
        try:
            plan_id = _razorpay_plan_id(plan, period, currency, amount)
            created = razorpay.create_subscription(plan_id, RENEWAL_COUNT[period], notes={
                'user_id': str(current_user.id), 'plan': plan, 'period': period},
                **({'start_at': starts_at} if later else {}))
        except razorpay.RazorpayError as e:
            current_app.logger.error('Razorpay subscription failed for user %s: %s', current_user.id, e)
            return jsonify(error=f'Could not set up automatic renewal: {e}. You can pay once instead.'), 502
        db.session.add(AutoRenewal(user_id=current_user.id, plan=plan, period=period, currency=currency, subtotal=subtotal,
                                   tax=tax, amount=amount, razorpay_subscription_id=created['id'],
                                   offer_id=offer.id if offer else None, starts_at=starts_at))
        db.session.commit()
        note = ' · first charge then, renews automatically' if later else ' · renews automatically'
        return jsonify(subscription_id=created['id'], description=description + note, **common)

    if offer and not offer.recurring:
        # Reopen the unpaid order instead of making another, so a one-time discount isn't collected several times
        again = (Payment.query.filter_by(user_id=current_user.id, offer_id=offer.id, plan=plan, period=period,
                                         currency=currency, amount=amount, starts_later=later)
                 .filter(Payment.status != 'paid').order_by(Payment.id.desc()).first())
        if again:
            return jsonify(order_id=again.razorpay_order_id, description=description, **common)

    receipt = f'cv-{current_user.id}-{uuid.uuid4().hex[:12]}'
    try:
        order = razorpay.create_order(amount, currency, receipt, notes={
            'user_id': str(current_user.id), 'plan': plan, 'period': period})
    except razorpay.RazorpayError as e:
        current_app.logger.error('Razorpay order failed for user %s: %s', current_user.id, e)
        return jsonify(error=f'Could not start the payment: {e}'), 502

    db.session.add(Payment(user_id=current_user.id, plan=plan, period=period, currency=currency,
                           amount=amount, subtotal=subtotal, tax=tax, razorpay_order_id=order['id'],
                           offer_id=offer.id if offer else None, starts_later=later))
    db.session.commit()
    return jsonify(order_id=order['id'], description=description, **common)


@billing_bp.route('/verify', methods=['POST'])
@login_required
def verify():
    data = request.get_json(silent=True) or request.form
    payment_id = data.get('razorpay_payment_id')
    subscription_id = data.get('razorpay_subscription_id')
    sorry = ('We could not confirm this payment. If you were charged, it will be applied automatically within '
             'a few minutes, or contact us.')

    if subscription_id:
        if not razorpay.subscription_signature_ok(payment_id, subscription_id, data.get('razorpay_signature')):
            current_app.logger.warning('Bad Razorpay subscription signature %s (user %s)', subscription_id, current_user.id)
            return jsonify(error=sorry), 400
        renewal = AutoRenewal.query.filter_by(razorpay_subscription_id=subscription_id).with_for_update().first()
        if renewal is None or renewal.user_id != current_user.id:
            return jsonify(error='Unknown subscription.'), 404
        if renewal.starts_at and renewal.starts_at > datetime.utcnow() and not _charged(renewal):
            _schedule_renewal(renewal)
            flash(f'Done. Your {PLANS[renewal.plan]["name"]} plan starts on {renewal.starts_at:%d %b %Y}, when your current '
                  f'plan ends. The first charge is on that day, then every {renewal.period}.', 'success')
            return jsonify(ok=True, redirect=url_for('billing.billing'))
        if renewal.status in ('created', 'authenticated', 'pending'):
            renewal.status = 'active'
        payment = record_renewal_charge(renewal, payment_id)
        flash(_paid_message(payment) + ' It renews automatically; you can turn that off here any time.', 'success')
        return jsonify(ok=True, redirect=url_for('billing.billing'))

    order_id = data.get('razorpay_order_id')
    if not razorpay.payment_signature_ok(order_id, payment_id, data.get('razorpay_signature')):
        current_app.logger.warning('Bad Razorpay signature for order %s (user %s)', order_id, current_user.id)
        return jsonify(error=sorry), 400
    payment = _locked_payment(order_id)
    if payment is None or payment.user_id != current_user.id:
        return jsonify(error='Unknown order.'), 404
    activate(payment, payment_id)
    flash(_paid_message(payment), 'success')
    return jsonify(ok=True, redirect=url_for('billing.billing'))


@billing_bp.route('/auto-renew/cancel', methods=['POST'])
@login_required
def cancel_auto_renew():
    renewal = _active_renewal(current_user.id)
    if renewal is None:
        flash('Automatic renewal is already off.', 'info')
        return redirect(url_for('billing.billing'))
    try:
        razorpay.cancel_subscription(renewal.razorpay_subscription_id)
    except razorpay.RazorpayError as e:
        current_app.logger.error('Cancelling subscription %s failed: %s', renewal.razorpay_subscription_id, e)
        flash(f'Could not reach Razorpay to stop the renewal ({e}). Please try again in a minute.', 'danger')
        return redirect(url_for('billing.billing'))
    renewal.status, renewal.cancelled_at = 'cancelled', datetime.utcnow()
    sub = current_user.subscription
    if renewal.starts_at and not _charged(renewal):
        if sub is not None and sub.next_plan == renewal.plan and sub.next_ends_at is None:
            clear_scheduled(sub)
        db.session.commit()
        flash(f'The {PLANS[renewal.plan]["name"]} plan that was set to start on {renewal.starts_at:%d %b %Y} is cancelled. '
              'You were not charged for it.', 'success')
        return redirect(url_for('billing.billing'))
    db.session.commit()
    until = f' You keep your plan until {sub.expires_at:%d %b %Y}.' if sub and sub.expires_at else ''
    flash('Automatic renewal is off. You will not be charged again.' + until, 'success')
    return redirect(url_for('billing.billing'))


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------

@billing_bp.route('/webhook', methods=['POST'])
def razorpay_webhook():
    body = request.get_data()
    if not razorpay.webhook_signature_ok(body, request.headers.get('X-Razorpay-Signature')):
        return jsonify(error='bad signature'), 400
    try:
        event = json.loads(body)
    except ValueError:
        return jsonify(error='bad json'), 400

    kind = event.get('event') or ''
    payload = event.get('payload') or {}
    entity = (payload.get('payment') or {}).get('entity') or {}

    if kind.startswith('subscription.'):
        return _subscription_event(kind, (payload.get('subscription') or {}).get('entity') or {}, entity)

    order_id = entity.get('order_id') or ((payload.get('order') or {}).get('entity') or {}).get('id')
    payment = _locked_payment(order_id) if order_id else None
    if payment is None:
        return jsonify(ok=True, ignored='unknown order')        # not ours (or a subscription charge)

    if kind in ('payment.captured', 'order.paid'):
        # The amount must be the one we priced on the server, from the payment or else the order entity.
        # Without either there is nothing to check, so nothing is unlocked.
        order = (payload.get('order') or {}).get('entity') or {}
        paid = entity.get('amount') if entity else order.get('amount_paid')
        currency = (entity or order).get('currency') or ''
        if paid != payment.amount or currency.upper() != payment.currency:
            current_app.logger.error('Webhook amount mismatch on %s: %s', order_id, entity or order)
            return jsonify(error='amount mismatch'), 400
        activate(payment, entity.get('id'))
    elif kind == 'payment.failed' and payment.status != 'paid':
        payment.status = 'failed'
        db.session.commit()
    return jsonify(ok=True)


def _subscription_event(kind, sub, pay):
    renewal = (AutoRenewal.query.filter_by(razorpay_subscription_id=sub.get('id')).with_for_update().first()
               if sub.get('id') else None)
    if renewal is None:
        return jsonify(ok=True, ignored='unknown subscription')
    if kind == 'subscription.charged':
        if pay.get('amount') != renewal.amount or (pay.get('currency') or '').upper() != renewal.currency:
            current_app.logger.error('Subscription charge mismatch on %s: %s', renewal.razorpay_subscription_id, pay)
            return jsonify(error='amount mismatch'), 400
        if renewal.status != 'cancelled':
            renewal.status = 'active'
        record_renewal_charge(renewal, pay.get('id'), pay.get('order_id'))
    elif (kind == 'subscription.authenticated' and renewal.status != 'cancelled' and renewal.starts_at
          and renewal.starts_at > datetime.utcnow() and not _charged(renewal)):
        _schedule_renewal(renewal)           # same as /verify, in case the browser closed before it
    elif kind in ('subscription.activated', 'subscription.authenticated', 'subscription.resumed'):
        if renewal.status != 'cancelled':
            renewal.status = 'active'
        db.session.commit()
    elif kind in ('subscription.halted', 'subscription.paused', 'subscription.pending'):
        renewal.status = kind.split('.')[1]
        sub = renewal_owner_subscription(renewal)
        if kind == 'subscription.halted' and sub is not None and sub.status == 'active':
            sub.status = 'past_due'          # Razorpay gave up retrying the card; shown in the super admin console
        db.session.commit()
    elif kind in ('subscription.cancelled', 'subscription.completed'):
        renewal.status = kind.split('.')[1]
        renewal.cancelled_at = renewal.cancelled_at or datetime.utcnow()
        db.session.commit()
    else:
        db.session.commit()
    return jsonify(ok=True)


def renewal_owner_subscription(renewal):
    user = db.session.get(User, renewal.user_id)
    return user.subscription if user else None


# ---------------------------------------------------------------------------
# Applying payments
# ---------------------------------------------------------------------------

def _locked_payment(order_id):
    """The payment row for an order, locked so /verify and the webhook can't both apply it."""
    return Payment.query.filter_by(razorpay_order_id=order_id).with_for_update().first()


def _charged(renewal):
    return Payment.query.filter_by(razorpay_subscription_id=renewal.razorpay_subscription_id, status='paid').first() is not None


def _schedule_renewal(renewal):
    """The card is authorised for a renewal that starts when the current plan ends: put the plan in line and stop
    the renewals it replaces, so the old plan isn't charged again at its end."""
    from models import Subscription
    renewal.status = 'authenticated'
    user = db.session.get(User, renewal.user_id)
    sub = user.subscription or Subscription(user_id=user.id, plan='bench')
    db.session.add(sub)
    sub.next_plan, sub.next_starts_at, sub.next_ends_at = renewal.plan, renewal.starts_at, None
    older = AutoRenewal.query.filter(AutoRenewal.user_id == user.id, AutoRenewal.status.in_(LIVE_RENEWAL),
                                     AutoRenewal.id < renewal.id).all()
    _cancel_renewals(older)
    db.session.commit()


def _cancel_renewals(renewals):
    for r in renewals:
        try:
            razorpay.cancel_subscription(r.razorpay_subscription_id)
            r.status, r.cancelled_at = 'cancelled', datetime.utcnow()
        except razorpay.RazorpayError as e:
            current_app.logger.error('Could not stop old renewal %s: %s', r.razorpay_subscription_id, e)


def _paid_message(payment):
    name = PLANS[payment.plan]['name']
    if payment.starts_later and payment.plan_starts_at and payment.plan_starts_at > datetime.utcnow():
        return (f'Payment received. Your {name} plan starts on {payment.plan_starts_at:%d %b %Y}, when your current plan '
                f'ends, and runs until {payment.plan_ends_at:%d %b %Y}.')
    return f'Payment received. Your {name} plan is active until {payment.plan_ends_at:%d %b %Y}.'


def record_renewal_charge(renewal, payment_id, order_id=None):
    """One charge of an auto-renewal: a Payment row (once per Razorpay payment) that extends the plan."""
    existing = Payment.query.filter_by(razorpay_payment_id=payment_id).with_for_update().first()
    if existing:
        activate(existing, payment_id)
        return existing
    payment = Payment(user_id=renewal.user_id, plan=renewal.plan, period=renewal.period, currency=renewal.currency,
                      amount=renewal.amount, subtotal=renewal.subtotal, tax=renewal.tax,
                      razorpay_order_id=order_id or f'sub_{payment_id}', razorpay_payment_id=payment_id,
                      razorpay_subscription_id=renewal.razorpay_subscription_id, offer_id=renewal.offer_id,
                      starts_later=bool(renewal.starts_at) and not _charged(renewal))
    db.session.add(payment)
    try:
        db.session.flush()
    except IntegrityError:           # /verify and the webhook raced; the other one recorded it
        db.session.rollback()
        payment = Payment.query.filter_by(razorpay_payment_id=payment_id).first()
        db.session.commit()
        return payment
    activate(payment, payment_id)
    return payment


def activate(payment, razorpay_payment_id=None):
    """Mark the payment paid, unlock its plan and issue its invoice. Safe to call more than once."""
    if payment.status == 'paid':
        db.session.commit()      # release the row lock
        return False
    user = db.session.get(User, payment.user_id)
    start, end = grant_plan(user, payment.plan, PERIODS[payment.period], period=payment.period,
                            later=bool(payment.starts_later), payment=payment)
    payment.status = 'paid'
    payment.razorpay_payment_id = razorpay_payment_id or payment.razorpay_payment_id
    payment.paid_at = datetime.utcnow()
    payment.plan_starts_at, payment.plan_ends_at = start, end
    issue_invoice(payment, user)
    db.session.commit()
    current_app.logger.info('Plan %s unlocked for user %s until %s (order %s)',
                            payment.plan, user.id, end, payment.razorpay_order_id)
    _stop_other_renewals(user, payment)
    _send_receipt(user, payment)
    return True


def _stop_other_renewals(user, payment):
    """Stop renewals this payment replaces, so the customer is never charged twice.

    A charge of an auto-renewal replaces every older renewal of the account, whatever its plan or period
    (switching Lab monthly to Lab yearly must stop the monthly one). A one-off purchase of another plan stops
    the renewals of the old plan; a one-off purchase of the same plan only adds time and keeps its renewal."""
    live = AutoRenewal.query.filter(AutoRenewal.user_id == user.id, AutoRenewal.status.in_(LIVE_RENEWAL))
    current = (AutoRenewal.query.filter_by(razorpay_subscription_id=payment.razorpay_subscription_id).first()
               if payment.razorpay_subscription_id else None)
    if current is not None:
        others = live.filter(AutoRenewal.id < current.id).all()
    else:
        others = live.filter(AutoRenewal.plan != payment.plan).all()
    _cancel_renewals(others)
    if others:
        db.session.commit()


def _send_receipt(user, payment):
    try:
        from core.email_utils import send_templated_email
        tax_line = (f' (incl. {format_money(payment.currency, payment.tax)} GST)' if payment.tax else '')
        send_templated_email(
            'Your Cell Vault payment receipt', user.email, 'Thank you for your payment',
            [_paid_message(payment).replace('Payment received. ', '')
             + (' It renews automatically; you can turn that off on the billing page.' if payment.razorpay_subscription_id else ''),
             f'Amount: {format_money(payment.currency, payment.amount)}{tax_line} for 1 {payment.period}.',
             f'Invoice {payment.invoice_number} · Payment ID {payment.razorpay_payment_id or "-"}'],
            button=('Download invoice (PDF)', external_url('billing.invoice', payment_id=payment.id)))
    except Exception as e:  # a receipt that can't be sent must never undo the payment
        current_app.logger.warning('Receipt email failed for payment %s: %s', payment.id, e)


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------

@billing_bp.route('/invoice/<int:payment_id>.pdf')
@login_required
def invoice(payment_id):
    payment = db.session.get(Payment, payment_id)
    if payment is None or payment.user_id != current_user.id or payment.status != 'paid':
        abort(404)
    if not payment.invoice_number:          # paid before invoices existed
        issue_invoice(payment, current_user)
        db.session.commit()
    pdf = render_pdf(payment)
    name = payment.invoice_number.replace('/', '-')
    return Response(pdf, mimetype='application/pdf',
                    headers={'Content-Disposition': f'inline; filename="Invoice-{name}.pdf"'})

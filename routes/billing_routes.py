"""Plans page and Razorpay checkout.

Flow: the browser asks /billing/checkout for an order, opens Razorpay Checkout, and posts the
signed result to /billing/verify, which unlocks the plan. Razorpay also calls /billing/webhook
when the payment is captured, so the plan unlocks even if the browser closes before /verify.
"""
import json
import uuid
from datetime import datetime

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from core import razorpay
from core.db import db
from core.plans import (CURRENCIES, PERIODS, PLAN_ORDER, PLANS, PRICES, can_buy, charge_amount, effective_plan,
                        format_money, grant_plan, monthly_price, own_plan, plan_rank)
from models import Payment, User

billing_bp = Blueprint('billing', __name__, url_prefix='/billing')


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
    return render_template(
        'billing/index.html',
        plans=PLANS, plan_order=PLAN_ORDER, prices=PRICES, currency=currency, period=period,
        own=mine, effective=effective_plan(current_user),
        expires_at=sub.expires_at if sub and mine != 'bench' else None,
        need=request.args.get('need'), payments=payments, format_money=format_money,
        charge_amount=charge_amount, monthly_price=monthly_price, plan_rank=plan_rank,
        can_buy=lambda p: can_buy(current_user, p),
        payments_on=razorpay.configured(), key_id=current_app.config.get('RAZORPAY_KEY_ID'))


@billing_bp.route('/checkout', methods=['POST'])
@login_required
def checkout():
    data = request.get_json(silent=True) or request.form
    plan, period, currency = data.get('plan'), data.get('period'), (data.get('currency') or '').upper()
    if plan not in PRICES or period not in PERIODS or currency not in CURRENCIES:
        return jsonify(error='Choose a plan, a billing period and a currency.'), 400
    if not can_buy(current_user, plan):
        return jsonify(error=f'You already have the {PLANS[own_plan(current_user)]["name"]} plan. '
                             'You can buy a lower plan once it ends.'), 400
    if not razorpay.configured():
        return jsonify(error='Payments are not set up yet. Please contact us to upgrade.'), 503

    amount = charge_amount(plan, currency, period)
    receipt = f'cv-{current_user.id}-{uuid.uuid4().hex[:12]}'
    try:
        order = razorpay.create_order(amount, currency, receipt, notes={
            'user_id': str(current_user.id), 'plan': plan, 'period': period})
    except razorpay.RazorpayError as e:
        current_app.logger.error('Razorpay order failed for user %s: %s', current_user.id, e)
        return jsonify(error=f'Could not start the payment: {e}'), 502

    db.session.add(Payment(user_id=current_user.id, plan=plan, period=period, currency=currency,
                           amount=amount, razorpay_order_id=order['id']))
    db.session.commit()
    return jsonify(
        key=current_app.config['RAZORPAY_KEY_ID'], order_id=order['id'], amount=amount, currency=currency,
        name='Cell Vault', description=f'{PLANS[plan]["name"]} plan · 1 {period}',
        prefill={'name': current_user.full_name or current_user.username, 'email': current_user.email})


@billing_bp.route('/verify', methods=['POST'])
@login_required
def verify():
    data = request.get_json(silent=True) or request.form
    order_id = data.get('razorpay_order_id')
    payment_id = data.get('razorpay_payment_id')
    if not razorpay.payment_signature_ok(order_id, payment_id, data.get('razorpay_signature')):
        current_app.logger.warning('Bad Razorpay signature for order %s (user %s)', order_id, current_user.id)
        return jsonify(error='We could not confirm this payment. If you were charged, it will be applied '
                             'automatically within a few minutes, or contact us.'), 400
    payment = _locked_payment(order_id)
    if payment is None or payment.user_id != current_user.id:
        return jsonify(error='Unknown order.'), 404
    activate(payment, payment_id)
    flash(f'Payment received. Your {PLANS[payment.plan]["name"]} plan is active until '
          f'{payment.plan_ends_at:%d %b %Y}.', 'success')
    return jsonify(ok=True, redirect=url_for('billing.billing'))


@billing_bp.route('/webhook', methods=['POST'])
def razorpay_webhook():
    body = request.get_data()
    if not razorpay.webhook_signature_ok(body, request.headers.get('X-Razorpay-Signature')):
        return jsonify(error='bad signature'), 400
    try:
        event = json.loads(body)
    except ValueError:
        return jsonify(error='bad json'), 400

    kind = event.get('event')
    entity = (event.get('payload', {}).get('payment') or {}).get('entity') or {}
    order_id = entity.get('order_id') or ((event.get('payload', {}).get('order') or {}).get('entity') or {}).get('id')
    payment = _locked_payment(order_id) if order_id else None
    if payment is None:
        return jsonify(ok=True, ignored='unknown order')        # not ours (or created elsewhere)

    if kind in ('payment.captured', 'order.paid'):
        if entity and (entity.get('amount') != payment.amount or (entity.get('currency') or '').upper() != payment.currency):
            current_app.logger.error('Webhook amount mismatch on %s: %s', order_id, entity)
            return jsonify(error='amount mismatch'), 400
        activate(payment, entity.get('id'))
    elif kind == 'payment.failed' and payment.status != 'paid':
        payment.status = 'failed'
        db.session.commit()
    return jsonify(ok=True)


def _locked_payment(order_id):
    """The payment row for an order, locked so /verify and the webhook can't both apply it."""
    return Payment.query.filter_by(razorpay_order_id=order_id).with_for_update().first()


def activate(payment, razorpay_payment_id=None):
    """Mark the payment paid and unlock its plan. Safe to call more than once."""
    if payment.status == 'paid':
        db.session.commit()      # release the row lock
        return False
    user = db.session.get(User, payment.user_id)
    start, end = grant_plan(user, payment.plan, PERIODS[payment.period])
    payment.status = 'paid'
    payment.razorpay_payment_id = razorpay_payment_id or payment.razorpay_payment_id
    payment.paid_at = datetime.utcnow()
    payment.plan_starts_at, payment.plan_ends_at = start, end
    db.session.commit()
    current_app.logger.info('Plan %s unlocked for user %s until %s (order %s)',
                            payment.plan, user.id, end, payment.razorpay_order_id)
    _send_receipt(user, payment)
    return True


def _send_receipt(user, payment):
    try:
        from core.email_utils import send_templated_email
        send_templated_email(
            'Your Cell Vault payment receipt', user.email, 'Thank you for your payment',
            [f'Your {PLANS[payment.plan]["name"]} plan is active until {payment.plan_ends_at:%d %B %Y}.',
             f'Amount: {format_money(payment.currency, payment.amount)} for 1 {payment.period}.',
             f'Payment ID: {payment.razorpay_payment_id or "-"} · Order ID: {payment.razorpay_order_id}'],
            button=('Open Cell Vault', url_for('billing.billing', _external=True)))
    except Exception as e:  # a receipt that can't be sent must never undo the payment
        current_app.logger.warning('Receipt email failed for payment %s: %s', payment.id, e)

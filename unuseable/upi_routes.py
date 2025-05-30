from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify
from flask_login import login_required, current_user
from datetime import datetime, timedelta
import razorpay
from db import db
from models_subscription import SubscriptionPlan, UserSubscription, PaymentHistory

# Create blueprint for UPI routes
upi_bp = Blueprint('upi', __name__)

# Initialize Razorpay client
razorpay_client = razorpay.Client(
    auth=('your_razorpay_key_id', 'your_razorpay_key_secret')
)

@upi_bp.route('/upi/payment', methods=['POST'])
@login_required
def create_upi_payment():
    """Create a Razorpay UPI payment order"""
    plan_id = request.form.get('plan_id')
    plan = SubscriptionPlan.query.get(plan_id)
    
    if not plan:
        return jsonify({'error': 'Invalid plan selected'}), 400
    
    # Create Razorpay order
    order_data = {
        'amount': int(plan.price * 100),  # Amount in paise
        'currency': 'INR',
        'payment_capture': '1',
        'method': 'upi',
        'notes': {
            'plan_id': plan.id,
            'user_id': current_user.id
        }
    }
    
    try:
        order = razorpay_client.order.create(data=order_data)
        return jsonify({
            'id': order['id'],
            'amount': order['amount'],
            'currency': order['currency'],
            'key': 'your_razorpay_key_id'
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@upi_bp.route('/upi/verify', methods=['POST'])
@login_required
def verify_upi_payment():
    """Verify Razorpay UPI payment"""
    payment_id = request.form.get('razorpay_payment_id')
    order_id = request.form.get('razorpay_order_id')
    signature = request.form.get('razorpay_signature')
    plan_id = request.form.get('plan_id')
    
    # Verify payment signature
    params = {
        'razorpay_order_id': order_id,
        'razorpay_payment_id': payment_id,
        'razorpay_signature': signature
    }
    
    try:
        razorpay_client.utility.verify_payment_signature(params)
        
        # Get plan details
        plan = SubscriptionPlan.query.get(plan_id)
        
        # Create subscription
        end_date = datetime.utcnow() + timedelta(days=30 if plan.billing_cycle == 'monthly' else 365)
        new_subscription = UserSubscription(
            user_id=current_user.id,
            plan_id=plan.id,
            end_date=end_date,
            is_active=True,
            payment_status='paid',
            payment_id=payment_id,
            last_payment_date=datetime.utcnow(),
            auto_renew=True
        )
        
        db.session.add(new_subscription)
        db.session.commit()
        
        # Create payment history
        payment = PaymentHistory(
            user_id=current_user.id,
            subscription_id=new_subscription.id,
            amount=plan.price,
            payment_date=datetime.utcnow(),
            payment_method='upi',
            transaction_id=payment_id,
            status='success'
        )
        
        db.session.add(payment)
        db.session.commit()
        
        return jsonify({'status': 'success'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
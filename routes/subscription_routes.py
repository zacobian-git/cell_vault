from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app, jsonify
from flask_login import login_required, current_user
from flask_wtf import FlaskForm
from wtforms import StringField, BooleanField, SubmitField, SelectField
from wtforms.validators import DataRequired, Email, Length
from datetime import datetime, timedelta
import stripe
import paypalrestsdk
import json
from core.db import db
from models.models_subscription import SubscriptionPlan, UserSubscription, PaymentHistory
from models import CellLine, StorageLocation, Document

# Create blueprint for subscription routes
subscription_bp = Blueprint('subscription', __name__)

# Initialize Stripe with your secret key from app config
def init_payment_gateways(app):
    # Initialize Stripe
    stripe.api_key = app.config['STRIPE_SECRET_KEY']
    
    # Initialize PayPal
    paypalrestsdk.configure({
        "mode": "sandbox",  # sandbox or live
        "client_id": app.config.get('PAYPAL_CLIENT_ID', 'your_paypal_client_id'),
        "client_secret": app.config.get('PAYPAL_SECRET', 'your_paypal_secret')
    })

# Initialize subscription plans
def init_subscription_plans():
    """Initialize default subscription plans if they don't exist"""
    default_plans = [
        {
            'name': 'Basic',
            'price': 0,
            'billing_cycle': 'monthly',
            'features': json.dumps([
                'Up to 2 cell lines',
                'Basic storage location tracking',
                '200MB document storage',
                'Basic analytics',
                'Maximum 2 team members (including admin)'
            ]),
            'max_cell_lines': 2,
            'max_storage_locations': 5,
            'max_file_storage_mb': 200,
            'max_team_members': 2  # Admin + 1 member
        },
        {
            'name': 'Professional',
            'price': 29,
            'billing_cycle': 'monthly',
            'features': json.dumps([
                'Up to 10 cell lines',
                'Advanced storage mapping',
                '1GB document storage',
                'Advanced analytics',
                'Advanced search features',
                'Team collaboration (up to 5 users)'
            ]),
            'max_cell_lines': 10,
            'max_storage_locations': 20,
            'max_file_storage_mb': 1024,
            'max_team_members': 5
        },
        {
            'name': 'Enterprise',
            'price': 99,
            'billing_cycle': 'monthly',
            'features': json.dumps([
                'Unlimited cell lines',
                'Advanced storage mapping',
                '10GB document storage',
                'Advanced analytics with custom reports',
                'Advanced search features',
                'Team collaboration (unlimited users)',
                'API access'
            ]),
            'max_cell_lines': 0,  # 0 means unlimited
            'max_storage_locations': 0,  # 0 means unlimited
            'max_file_storage_mb': 10240,
            'max_team_members': 0  # 0 means unlimited
        }
    ]
    
    for plan_data in default_plans:
        plan = SubscriptionPlan.query.filter_by(name=plan_data['name']).first()
        if not plan:
            plan = SubscriptionPlan(**plan_data)
            db.session.add(plan)
        else:
            # Update existing plan with new values
            plan.max_team_members = plan_data['max_team_members']
            # Update features to include team member limit
            plan.features = plan_data['features']
    
    db.session.commit()

# Function to assign basic plan to new users
def assign_basic_plan(user_id):
    """Assign the Basic subscription plan to a new user"""
    # Get the Basic plan
    basic_plan = SubscriptionPlan.query.filter_by(name='Basic').first()
    
    if not basic_plan:
        # Create Basic plan if it doesn't exist
        init_subscription_plans()
        basic_plan = SubscriptionPlan.query.filter_by(name='Basic').first()
    
    # Check if user already has a subscription
    existing_subscription = UserSubscription.query.filter_by(user_id=user_id).first()
    if existing_subscription:
        return
    
    # Create a new subscription with the Basic plan
    end_date = datetime.utcnow() + timedelta(days=365)  # 1 year from now
    new_subscription = UserSubscription(
        user_id=user_id,
        plan_id=basic_plan.id,
        end_date=end_date,
        is_active=True,
        payment_status='free',
        auto_renew=True
    )
    
    db.session.add(new_subscription)
    db.session.commit()
    
    # Log the assignment of the Basic plan
    from models import User
    user = User.query.get(user_id)
    if user:
        print(f"User {user.username} (ID: {user_id}) assigned to Basic plan with max {basic_plan.max_team_members} team members")

# Subscription form
class SubscriptionForm(FlaskForm):
    payment_method = SelectField('Payment Method', choices=[
        ('credit_card', 'Credit Card'),
        ('paypal', 'PayPal')
    ], validators=[DataRequired()])
    first_name = StringField('First Name', validators=[DataRequired(), Length(min=2, max=50)])
    last_name = StringField('Last Name', validators=[DataRequired(), Length(min=2, max=50)])
    email = StringField('Email', validators=[DataRequired(), Email()])
    address = StringField('Address', validators=[DataRequired()])
    city = StringField('City', validators=[DataRequired()])
    state = StringField('State/Province', validators=[DataRequired()])
    zip_code = StringField('ZIP/Postal Code', validators=[DataRequired()])
    country = SelectField('Country', choices=[
        ('US', 'United States'),
        ('IN', 'INDIA'),
        ('CA', 'Canada'),
        ('UK', 'United Kingdom'),
        ('AU', 'Australia'),
        ('DE', 'Germany'),
        ('FR', 'France'),
        ('JP', 'Japan'),
        ('OTHER', 'Other')
    ], validators=[DataRequired()])
    auto_renew = BooleanField('Auto-renew my subscription', default=True)
    terms = BooleanField('I agree to the Terms of Service and Privacy Policy', validators=[DataRequired()])
    submit = SubmitField('Complete Subscription')

# Routes
@subscription_bp.route('/pricing')
def pricing():
    """Display pricing plans"""
    return render_template('pricing.html')

@subscription_bp.route('/subscription')
@login_required
def subscription():
    """Display user's current subscription"""
    # Get user's current subscription
    user_subscription = UserSubscription.query.filter_by(user_id=current_user.id, is_active=True).first()
    
    if user_subscription:
        plan = SubscriptionPlan.query.get(user_subscription.plan_id)
        payment_history = PaymentHistory.query.filter_by(user_id=current_user.id).order_by(PaymentHistory.payment_date.desc()).limit(5).all()
        
        # Get user's cell line count
        cell_line_count = CellLine.query.filter_by(user_id=current_user.id).count()
        
        # Get user's storage location count
        storage_location_count = StorageLocation.query.filter_by(user_id=current_user.id).count()
        
        # Calculate file storage usage (in MB)
        file_storage_used = Document.query.filter_by(user_id=current_user.id).count() * 5  # Assuming 5MB per document
        
        return render_template(
            'subscription.html',
            subscription=user_subscription,
            plan=plan,
            payment_history=payment_history,
            cell_line_count=cell_line_count,
            storage_location_count=storage_location_count,
            file_storage_used=file_storage_used
        )
    else:
        # No active subscription, redirect to pricing page
        flash('You don\'t have an active subscription. Choose a plan to subscribe.', 'info')
        return redirect(url_for('subscription.pricing'))

@subscription_bp.route('/subscribe/<plan>', methods=['GET', 'POST'])
@login_required
def subscribe(plan):
    """Handle subscription to a specific plan"""
    # Get plan details from database
    plan_obj = SubscriptionPlan.query.filter_by(name=plan.capitalize()).first()
    
    if not plan_obj:
        flash('Invalid plan selected.', 'danger')
        return redirect(url_for('subscription.pricing'))
    
    form = SubscriptionForm()
    
    # Pre-fill email with user's email
    if request.method == 'GET':
        form.email.data = current_user.email
    
    if form.validate_on_submit():
        try:
            # In a real implementation, you would process the payment with Stripe
            # For demonstration purposes, we'll simulate a successful payment
            
            # Create a new subscription
            end_date = datetime.utcnow() + timedelta(days=30 if plan_obj.billing_cycle == 'monthly' else 365)
            new_subscription = UserSubscription(
                user_id=current_user.id,
                plan_id=plan_obj.id,
                end_date=end_date,
                is_active=True,
                payment_status='paid',
                payment_id='sim_' + datetime.utcnow().strftime('%Y%m%d%H%M%S'),
                last_payment_date=datetime.utcnow(),
                auto_renew=form.auto_renew.data
            )
            
            # Add to database and commit to get subscription_id
            db.session.add(new_subscription)
            db.session.commit()
            
            # Create payment history record with valid subscription_id
            payment = PaymentHistory(
                user_id=current_user.id,
                subscription_id=new_subscription.id,
                amount=plan_obj.price,
                payment_date=datetime.utcnow(),
                payment_method='credit_card',  # or 'paypal' based on form data
                transaction_id='txn_' + datetime.utcnow().strftime('%Y%m%d%H%M%S'),
                status='success'
            )
            
            db.session.add(payment)
            db.session.commit()
            
            flash(f'Successfully subscribed to the {plan_obj.name} plan!', 'success')
            return redirect(url_for('subscription.subscription'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Error processing subscription: {str(e)}', 'danger')
    
    # Parse features from JSON string
    features = json.loads(plan_obj.features) if plan_obj.features else []
    
    return render_template(
        'subscribe.html',
        form=form,
        plan_name=plan_obj.name,
        plan_price=plan_obj.price,
        billing_cycle=plan_obj.billing_cycle,
        plan_description=f"Perfect for {plan.lower()} users with {2 if plan.lower() == 'basic' else plan_obj.max_cell_lines} cell lines.",
        plan_features=features
    )

@subscription_bp.route('/cancel_subscription', methods=['POST'])
@login_required
def cancel_subscription():
    """Cancel user's subscription"""
    subscription = UserSubscription.query.filter_by(user_id=current_user.id, is_active=True).first()
    
    if not subscription:
        flash('No active subscription found.', 'warning')
        return redirect(url_for('subscription.subscription'))
    
    # Update subscription status
    subscription.is_active = False
    subscription.auto_renew = False
    db.session.commit()
    
    flash('Your subscription has been canceled. You will have access until the end of your billing period.', 'info')
    return redirect(url_for('subscription.subscription'))

@subscription_bp.route('/paypal/create_payment', methods=['POST'])
@login_required
def create_paypal_payment():
    plan_obj = SubscriptionPlan.query.filter_by(name=request.json['plan'].capitalize()).first()
    if not plan_obj:
        return jsonify({'error': 'Invalid plan selected'}), 400

    payment = paypalrestsdk.Payment({
        "intent": "sale",
        "payer": {
            "payment_method": "paypal"
        },
        "transactions": [{
            "amount": {
                "total": str(plan_obj.price),
                "currency": "USD"
            },
            "description": f"Subscription to {plan_obj.name} plan"
        }],
        "redirect_urls": {
            "return_url": url_for('subscription.paypal_execute', _external=True),
            "cancel_url": url_for('subscription.pricing', _external=True)
        }
    })

    if payment.create():
        return jsonify({'paymentID': payment.id})
    else:
        return jsonify({'error': payment.error}), 400

@subscription_bp.route('/paypal/execute', methods=['GET'])
@login_required
def paypal_execute():
    payment_id = request.args.get('paymentId')
    payer_id = request.args.get('PayerID')
    plan_name = request.args.get('plan')

    payment = paypalrestsdk.Payment.find(payment_id)
    if payment.execute({'payer_id': payer_id}):
        # Get plan details
        plan_obj = SubscriptionPlan.query.filter_by(name=plan_name.capitalize()).first()
        if not plan_obj:
            flash('Invalid plan selected', 'danger')
            return redirect(url_for('subscription.pricing'))
            
        # Create subscription record
        end_date = datetime.utcnow() + timedelta(days=30 if plan_obj.billing_cycle == 'monthly' else 365)
        new_subscription = UserSubscription(
            user_id=current_user.id,
            plan_id=plan_obj.id,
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
        payment_record = PaymentHistory(
            user_id=current_user.id,
            subscription_id=new_subscription.id,
            amount=plan_obj.price,
            payment_date=datetime.utcnow(),
            payment_method='paypal',
            transaction_id=payment_id,
            status='success'
        )
        
        db.session.add(payment_record)
        db.session.commit()
        
        flash(f'Successfully subscribed to the {plan_obj.name} plan!', 'success')
        return redirect(url_for('subscription.subscription'))
    else:
        flash('Payment execution failed', 'danger')
        return redirect(url_for('subscription.pricing'))

@subscription_bp.route('/paypal/webhook', methods=['POST'])
def paypal_webhook():
    webhook_event = request.json
    
    # Verify webhook signature
    try:
        webhook_id = current_app.config['PAYPAL_WEBHOOK_ID']
        valid = paypalrestsdk.WebhookEvent.verify(
            request.headers['PAYPAL-AUTH-ALGO'],
            request.headers['PAYPAL-AUTH-SIGNATURE'],
            request.headers['PAYPAL-TRANSMISSION-ID'],
            webhook_id,
            request.data,
            current_app.config['PAYPAL_SECRET']
        )
        if not valid:
            return jsonify({'status': 'invalid signature'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 400
    
    # Process payment events
    event_type = webhook_event.get('event_type')
    if event_type == 'PAYMENT.SALE.COMPLETED':
        # Handle successful payment
        payment_id = webhook_event.get('resource', {}).get('parent_payment')
        # Update subscription status
        
    return jsonify({'status': 'success'})

@subscription_bp.route('/webhook', methods=['POST'])
def webhook():
    """Handle Stripe webhook events"""
    payload = request.get_data(as_text=True)
    sig_header = request.headers.get('Stripe-Signature')
    
    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, 'whsec_your_webhook_secret'
        )
    except ValueError as e:
        # Invalid payload
        return jsonify({'error': str(e)}), 400
    except stripe.error.SignatureVerificationError as e:
        # Invalid signature
        return jsonify({'error': str(e)}), 400
    
    # Handle the event
    if event['type'] == 'invoice.payment_succeeded':
        # Payment was successful, update subscription
        invoice = event['data']['object']
        customer_id = invoice['customer']
        subscription_id = invoice['subscription']
        
        # Update subscription in database
        # This is simplified - in a real app you would look up the user by Stripe customer ID
        # and update their subscription details
        
    elif event['type'] == 'invoice.payment_failed':
        # Payment failed, notify user
        invoice = event['data']['object']
        customer_id = invoice['customer']
        
        # Update subscription status and notify user
        
    # Return a 200 response to acknowledge receipt of the event
    return jsonify({'status': 'success'})

# Function to initialize subscription plans in the database
def init_subscription_plans():
    """Initialize subscription plans if they don't exist"""
    # Check if plans already exist
    if SubscriptionPlan.query.count() > 0:
        return
    
    # Create basic plan
    basic_plan = SubscriptionPlan(
        name='Basic',
        price=0,
        billing_cycle='monthly',
        features=json.dumps([
            'Up to 2 cell lines',
            'Basic storage location tracking',
            '200MB document storage',
            'Basic analytics',
            '2 team member'
        ]),
        max_cell_lines=2,
        max_storage_locations=20,
        max_file_storage_mb=200,
        max_team_members=2,
        is_active=True
    )
    
    # Create professional plan
    professional_plan = SubscriptionPlan(
        name='Professional',
        price=29,
        billing_cycle='monthly',
        features=json.dumps([
            'Up to 10 cell lines',
            'Advanced storage mapping',
            '1GB document storage',
            'Advanced analytics',
            'Advanced search features',
            'Team collaboration (up to 5 users)'
        ]),
        max_cell_lines=10,
        max_storage_locations=200,
        max_file_storage_mb=1024,
        max_team_members=10,
        is_active=True
    )
    
    # Create enterprise plan
    enterprise_plan = SubscriptionPlan(
        name='Enterprise',
        price=99,
        billing_cycle='monthly',
        features=json.dumps([
            'Unlimited cell lines',
            'Advanced storage mapping',
            '10GB document storage',
            'Advanced analytics with custom reports',
            'Advanced search features',
            'Team collaboration (unlimited users)',
            'API access'
        ]),
        max_cell_lines=0,  # 0 means unlimited
        max_storage_locations=0,  # 0 means unlimited
        max_file_storage_mb=10240,
        max_team_members=0,
        is_active=True
    )
    
    # Add plans to database
    db.session.add(basic_plan)
    db.session.add(professional_plan)
    db.session.add(enterprise_plan)
    db.session.commit()
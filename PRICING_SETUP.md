# Cell Vault Pricing System Setup

## Overview
This document provides information about the pricing system implementation for Cell Vault. The pricing system allows users to choose between different subscription plans with varying features and capabilities.

## Subscription Plans

### Basic Plan (Free)
- Up to 10 cell lines
- Basic storage location tracking
- 100MB document storage
- Basic analytics

### Professional Plan ($29/month)
- Up to 100 cell lines
- Advanced storage mapping
- 1GB document storage
- Advanced analytics
- Advanced search features
- Team collaboration (up to 5 users)

### Enterprise Plan ($99/month)
- Unlimited cell lines
- Advanced storage mapping
- 10GB document storage
- Advanced analytics with custom reports
- Advanced search features
- Team collaboration (unlimited users)
- API access

## Implementation Details

### Database Models
- `SubscriptionPlan`: Stores information about available plans
- `UserSubscription`: Tracks user subscriptions, including start/end dates and payment status
- `PaymentHistory`: Records payment transactions

### Payment Integration
- Stripe integration for credit card payments
- PayPal integration for alternative payment method

### User Interface
- Pricing page: Displays available plans and features
- Subscription page: Allows users to manage their current subscription
- Payment page: Handles the checkout process

## Setup Instructions

1. Install required dependencies:
   ```
   pip install -r requirements.txt
   ```

2. Set up Stripe API keys in your environment:
   ```
   export STRIPE_SECRET_KEY="your_stripe_secret_key"
   export STRIPE_PUBLISHABLE_KEY="your_stripe_publishable_key"
   ```

3. Initialize the database with subscription plans:
   ```
   flask db upgrade
   ```

4. Start the application:
   ```
   flask run
   ```

## Testing Payment Integration

For testing purposes, you can use Stripe's test credit card numbers:

- Successful payment: 4242 4242 4242 4242
- Failed payment: 4000 0000 0000 0002

Expiration date: Any future date
CVC: Any 3 digits
ZIP: Any 5 digits

## Production Considerations

1. Use environment variables for all API keys and secrets
2. Set up webhook endpoints for handling payment events
3. Implement proper error handling for payment failures
4. Consider adding a subscription management dashboard for administrators
5. Implement email notifications for subscription events (renewal, expiration, etc.)

## Authentication Features

### Email Verification
- OTP-based email verification for new user registrations
- Secure verification process with time-limited codes
- Resend verification option for user convenience

### Password Management
- Forgot password functionality with OTP verification
- Secure password reset process
- Email notifications for password changes

### Google Authentication
- Login with Google option for simplified authentication
- Automatic account creation for new Google users
- Linking existing accounts with Google login

## Email Configuration

### Gmail SMTP Setup
1. Configure Gmail SMTP settings in environment variables:
   ```
   export MAIL_USERNAME="your-email@gmail.com"
   export MAIL_PASSWORD="your-app-password"
   ```

2. Generate an App Password for Gmail:
   - Go to your Google Account > Security
   - Enable 2-Step Verification if not already enabled
   - Create an App Password for the application
   - Use this password in your environment variables

### Google OAuth Setup
1. Create a project in Google Cloud Console
2. Configure OAuth consent screen
3. Create OAuth client ID credentials
4. Set authorized redirect URIs
5. Configure environment variables:
   ```
   export GOOGLE_CLIENT_ID="your-client-id"
   export GOOGLE_CLIENT_SECRET="your-client-secret"
   ```
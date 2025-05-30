# Email Verification and Authentication Features

## Overview
This document provides information about the email verification and authentication features implemented for Cell Vault. These features enhance security by verifying user email addresses and providing alternative login methods.

## Features Implemented

### Email Verification
- OTP (One-Time Password) based verification for new user registrations
- 6-digit verification codes sent via email
- 10-minute expiration time for security
- Resend verification option for user convenience

### Password Recovery
- Forgot password functionality with OTP verification
- Secure password reset process
- Email notifications for password changes

### Google Authentication
- "Login with Google" option for simplified authentication
- Automatic account creation for new Google users
- Linking existing accounts with Google login

## Setup Instructions

### Prerequisites
1. Gmail account for sending verification emails
2. Google Cloud Platform account for OAuth integration

### Email Configuration
1. Create a `.env` file based on the provided `.env.example`
2. Configure Gmail SMTP settings:
   ```
   MAIL_USERNAME=your-email@gmail.com
   MAIL_PASSWORD=your-app-password
   ```

3. Generate an App Password for Gmail:
   - Go to your Google Account > Security
   - Enable 2-Step Verification if not already enabled
   - Create an App Password for the application
   - Use this password in your environment variables

### Google OAuth Setup
1. Create a project in Google Cloud Console
2. Configure OAuth consent screen
3. Create OAuth client ID credentials
4. Set authorized redirect URIs (including `http://localhost:5000/login/google/callback` for development)
5. Configure environment variables:
   ```
   GOOGLE_CLIENT_ID=your-client-id
   GOOGLE_CLIENT_SECRET=your-client-secret
   ```

## Database Migration

Run the following commands to update your database schema:

```
flask db upgrade
```

This will apply the migration that adds email verification fields to the User model and creates the OTPVerification table.

## Testing

### Email Verification Testing
1. Register a new account
2. Check your email for the verification code
3. Enter the code on the verification page

### Password Reset Testing
1. Click "Forgot Password" on the login page
2. Enter your email address
3. Check your email for the reset code
4. Enter the code and your new password

### Google Login Testing
1. Click "Login with Google" on the login page
2. Complete the Google authentication flow
3. Verify you are redirected to the dashboard

## Security Considerations

- OTP codes expire after 10 minutes for security
- Failed verification attempts are logged
- Google authentication uses OAuth 2.0 protocol for secure authentication
- Passwords are securely hashed using Werkzeug's password hashing
- Email verification status is tracked in the database
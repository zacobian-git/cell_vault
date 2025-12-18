# Cell Vault Deployment Checklist

## Pre-Deployment
- [ ] Code committed and pushed to GitHub
- [ ] All sensitive data removed from code
- [ ] Environment variables documented
- [ ] Database schema reviewed

## Render.com Setup
- [ ] Render account created
- [ ] PostgreSQL database service created
- [ ] Database connection details noted
- [ ] Web service connected to GitHub repo

## Configuration
- [ ] Build command set to `./build.sh`
- [ ] Start command set to `gunicorn app:app --bind 0.0.0.0:$PORT`
- [ ] Python version set to 3.11.9

## Environment Variables
- [ ] `DATABASE_URL` (auto-configured from PostgreSQL service)
- [ ] `SECRET_KEY` (generate secure random string)
- [ ] `FLASK_ENV=production`
- [ ] `MAIL_USERNAME` (Gmail address)
- [ ] `MAIL_PASSWORD` (Gmail app password)
- [ ] `STRIPE_PUBLIC_KEY` (if using Stripe)
- [ ] `STRIPE_SECRET_KEY` (if using Stripe)
- [ ] `GOOGLE_CLIENT_ID` (if using Google OAuth)
- [ ] `GOOGLE_CLIENT_SECRET` (if using Google OAuth)

## Post-Deployment Testing
- [ ] Health check endpoint: `/health`
- [ ] User registration works
- [ ] Email verification works
- [ ] Login/logout functionality
- [ ] Database operations work
- [ ] File uploads work (note: ephemeral on Render)
- [ ] Payment integration (if configured)

## Monitoring
- [ ] Check application logs
- [ ] Monitor database performance
- [ ] Set up alerts (optional)
- [ ] Test backup/restore procedures

## Production Considerations
- [ ] Consider cloud storage for file uploads (AWS S3, Cloudinary)
- [ ] Set up proper logging
- [ ] Configure monitoring and alerts
- [ ] Plan backup strategy
- [ ] Document maintenance procedures

## Troubleshooting Commands
```bash
# Check database connection
python -c "from app import app, db; app.app_context().push(); print('DB connected:', db.session.execute(db.text('SELECT 1')).scalar())"

# Reinitialize database
python init_db.py

# Check environment variables
python -c "import os; print('DATABASE_URL:', bool(os.environ.get('DATABASE_URL')))"
```
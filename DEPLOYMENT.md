# Cell Vault - Render.com Deployment Guide

## Prerequisites
1. A Render.com account
2. Your code pushed to a GitHub repository
3. Environment variables configured

## Deployment Steps

### 1. Create a PostgreSQL Database
1. Go to your Render dashboard
2. Click "New" → "PostgreSQL"
3. Configure the database:
   - **Name**: `cell-vault-db`
   - **Database Name**: `cell_vault`
   - **User**: `cell_vault_user`
   - **Region**: Choose same region as your web service
4. Click "Create Database"
5. Note the **Internal Database URL** from the database info page

### 2. Deploy the Web Service
1. Click "New" → "Web Service"
2. Connect your GitHub repository
3. Configure the service:
   - **Name**: `cell-vault-app`
   - **Environment**: `Python 3`
   - **Build Command**: `./build.sh`
   - **Start Command**: `gunicorn app:app --bind 0.0.0.0:$PORT`
   - **Region**: Choose same region as your database

### 3. Connect Database to Web Service
1. In your web service settings, go to "Environment"
2. Add environment variable:
   - **Key**: `DATABASE_URL`
   - **Value**: Copy the **Internal Database URL** from your PostgreSQL service
3. Or use Render's database connection feature:
   - Go to "Environment" → "Add from Database"
   - Select your `cell-vault-db` database
   - This automatically adds the `DATABASE_URL` variable

### 4. Environment Variables
Add these environment variables in Render:

**Required:**
- `DATABASE_URL`: (Auto-filled from PostgreSQL service)
  - Format: `postgresql://username:password@hostname:port/database_name`
  - Render automatically provides this when you connect a PostgreSQL database
- `SECRET_KEY`: Generate a secure random string (use: `python -c "import secrets; print(secrets.token_hex(32))"`)
- `FLASK_ENV`: `production`
- `PORT`: (Auto-set by Render, usually 10000)

**Email Configuration:**
- `MAIL_USERNAME`: Your Gmail address
- `MAIL_PASSWORD`: Your Gmail app password

**Payment Integration:**
- `STRIPE_PUBLIC_KEY`: Your Stripe public key
- `STRIPE_SECRET_KEY`: Your Stripe secret key

**OAuth (Optional):**
- `GOOGLE_CLIENT_ID`: Your Google OAuth client ID
- `GOOGLE_CLIENT_SECRET`: Your Google OAuth client secret

### 5. Database Migration
The build script automatically handles database initialization. If you need to manually run it:
1. Go to your web service shell in Render dashboard
2. Run: `python init_db.py`

Or if the automatic initialization fails, you can run:
```bash
python -c "from app import app, db; from routes.subscription_routes import init_subscription_plans; app.app_context().push(); db.create_all(); init_subscription_plans()"
```

### 6. Custom Domain (Optional)
1. Go to Settings → Custom Domains
2. Add your domain
3. Configure DNS records as instructed

## Important Notes

- **File Uploads**: Render's ephemeral filesystem means uploaded files will be lost on redeploy. Consider using cloud storage (AWS S3, Cloudinary) for production.
- **Database**: Always use the PostgreSQL service for production, not SQLite.
- **Environment Variables**: Never commit sensitive data to your repository.
- **SSL**: Render provides free SSL certificates automatically.

## Troubleshooting

### Common Issues:
1. **Database Connection**: Ensure DATABASE_URL is correctly set
2. **Static Files**: Make sure static files are properly served
3. **Environment Variables**: Double-check all required variables are set
4. **Build Failures**: Check the build logs for missing dependencies

### Logs:
- View logs in the Render dashboard under your service
- Use `print()` statements for debugging (they'll appear in logs)

## Production Checklist
- [ ] PostgreSQL database created and connected
- [ ] All environment variables configured
- [ ] Database tables created
- [ ] Email configuration tested
- [ ] Payment integration tested (if applicable)
- [ ] Custom domain configured (if applicable)
- [ ] SSL certificate active
- [ ] Backup strategy in place
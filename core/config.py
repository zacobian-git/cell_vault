import os
import re


def _bool_env(name, default=False):
    val = os.environ.get(name)
    if val is None or val.strip() == '':
        return default
    return val.strip().lower() in ('1', 'true', 'yes', 'on')


def _int_env(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _sender_env():
    """MAIL_DEFAULT_SENDER, falling back to the SMTP username; MAIL_SENDER_NAME adds a display name."""
    address = os.environ.get('MAIL_DEFAULT_SENDER') or os.environ.get('MAIL_USERNAME') or None
    name = os.environ.get('MAIL_SENDER_NAME', 'Cell Vault')
    if address and '<' not in address and name:
        return (name, address)
    return address

# ---- Where are we running? ------------------------------------------------
ON_RENDER = bool(os.environ.get('RENDER'))
ON_VERCEL = bool(os.environ.get('VERCEL'))
IS_PRODUCTION = ON_RENDER or ON_VERCEL or os.environ.get('FLASK_ENV') == 'production'


def _database_url():
    """DATABASE_URL, normalised for SQLAlchemy (some hosts still hand out postgres://)."""
    url = (os.environ.get('DATABASE_URL') or '').strip()
    if url.startswith('postgres://'):
        url = 'postgresql://' + url[len('postgres://'):]
    return url or None


def _secret_key():
    key = os.environ.get('SECRET_KEY')
    if key:
        return key
    # The well-known development key only when this is explicitly a development or test run. A server whose
    # .env lacks both SECRET_KEY and FLASK_ENV must not start with a key anyone can read in this file.
    if IS_PRODUCTION or os.environ.get('FLASK_ENV') not in ('development', 'testing'):
        raise RuntimeError('SECRET_KEY is not set. Add a long random value to .env (or your hosting dashboard), '
                           'or set FLASK_ENV=development for a local run.')
    return 'dev_key_for_cell_vault'


def _engine_options():
    if ON_VERCEL:
        # Serverless: each invocation may be a fresh process, so don't keep idle connections around
        from sqlalchemy.pool import NullPool
        return {'poolclass': NullPool, 'pool_pre_ping': True}
    return {'pool_pre_ping': True, 'pool_recycle': 280}


def _upload_folder():
    if os.environ.get('UPLOAD_FOLDER'):
        return os.environ['UPLOAD_FOLDER']
    if ON_VERCEL:
        return '/tmp/uploads'      # the only writable place on Vercel (not persistent)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static', 'uploads')


def _ga_measurement_id():
    """Google Analytics 4 measurement id (G-XXXXXXX); anything else turns analytics off."""
    value = (os.environ.get('GA_MEASUREMENT_ID') or '').strip().upper()
    return value if re.fullmatch(r'G-[A-Z0-9]{4,20}', value) else ''


class Config:
    SECRET_KEY = _secret_key()
    SQLALCHEMY_DATABASE_URI = _database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Our other products, linked from the landing page's Tools menu. Empty = shown as "Coming soon".
    LABCORE_URL = (os.environ.get('LABCORE_URL', 'https://labcore.co.in') or '').strip().rstrip('/')
    # Google Analytics 4, loaded for signed-out visitors only. Empty = off.
    GA_MEASUREMENT_ID = _ga_measurement_id()
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options()

    UPLOAD_FOLDER = _upload_folder()
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024        # largest upload accepted (16 MB)

    # Cookies only over HTTPS in production
    SESSION_COOKIE_SECURE = IS_PRODUCTION
    REMEMBER_COOKIE_SECURE = IS_PRODUCTION
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    PREFERRED_URL_SCHEME = 'https' if IS_PRODUCTION else 'http'
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'pdf', 'doc', 'docx'}

    # ---- Outgoing email (SMTP) -------------------------------------------
    # Every value comes from the environment (.env). Typical setups:
    #   Gmail:       smtp.gmail.com : 587, TLS on  (use an App Password)
    #   Outlook:     smtp.office365.com : 587, TLS on
    #   Zoho:        smtp.zoho.in : 465, SSL on
    #   SendGrid:    smtp.sendgrid.net : 587, TLS on, username "apikey"
    #   Amazon SES:  email-smtp.<region>.amazonaws.com : 587, TLS on
    MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
    MAIL_PORT = _int_env('MAIL_PORT', 587)
    MAIL_USE_TLS = _bool_env('MAIL_USE_TLS', True)
    MAIL_USE_SSL = _bool_env('MAIL_USE_SSL', False)
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME') or None
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD') or None
    MAIL_DEFAULT_SENDER = _sender_env()
    MAIL_REPLY_TO = os.environ.get('MAIL_REPLY_TO') or None
    MAIL_TIMEOUT = _int_env('MAIL_TIMEOUT', 15)
    # True = never talk to the SMTP server (emails are written to the log instead).
    MAIL_SUPPRESS_SEND = _bool_env('MAIL_SUPPRESS_SEND', False)
    # Resend (https://resend.com): when set, email goes through Resend's HTTPS API and the
    # SMTP settings above are not used. Works on hosts that block SMTP ports (e.g. Render free).
    RESEND_API_KEY = (os.environ.get('RESEND_API_KEY') or '').strip() or None
    # Used for links inside emails when there is no request (e.g. CLI). Optional.
    APP_BASE_URL = (os.environ.get('APP_BASE_URL') or os.environ.get('RENDER_EXTERNAL_URL')
                    or (('https://' + os.environ['VERCEL_URL']) if os.environ.get('VERCEL_URL') else '')).rstrip('/') or None
    # Lets a cron call /tasks/culture-reminders (header "Authorization: Bearer <CRON_SECRET>").
    # Vercel sends this header by itself for the cron in vercel.json. Empty = the endpoint is off.
    CRON_SECRET = (os.environ.get('CRON_SECRET') or '').strip() or None
    # Push notifications (phone app / browser). Make a key pair once with:  flask --app app generate-vapid-keys
    # Empty = push is off and the app page only offers installing. VAPID_SUBJECT is a mailto: or https: contact
    # the push services can reach if something goes wrong.
    VAPID_PUBLIC_KEY = (os.environ.get('VAPID_PUBLIC_KEY') or '').strip() or None
    VAPID_PRIVATE_KEY = (os.environ.get('VAPID_PRIVATE_KEY') or '').strip() or None
    VAPID_SUBJECT = (os.environ.get('VAPID_SUBJECT') or '').strip() or None
    # Where new feedback from the Help & feedback page is emailed. Empty = only kept in the super admin console.
    SUPPORT_EMAIL = (os.environ.get('SUPPORT_EMAIL') or '').strip() or None


    # ---- Payments (Razorpay) ----------------------------------------------
    # Dashboard > Account & Settings > API Keys. Test keys start rzp_test_, live keys rzp_live_.
    RAZORPAY_KEY_ID = (os.environ.get('RAZORPAY_KEY_ID') or '').strip() or None
    RAZORPAY_KEY_SECRET = (os.environ.get('RAZORPAY_KEY_SECRET') or '').strip() or None
    # Dashboard > Webhooks: the secret you type when adding https://<your-app>/billing/webhook
    RAZORPAY_WEBHOOK_SECRET = (os.environ.get('RAZORPAY_WEBHOOK_SECRET') or '').strip() or None

    # ---- Invoices (GST) ---------------------------------------------------
    # Printed on every invoice. With a GSTIN set, invoices are "Tax invoices" with CGST+SGST (same state
    # as the customer) or IGST (other state); without one they are plain invoices.
    GST_SELLER_NAME = (os.environ.get('GST_SELLER_NAME') or '').strip() or 'Cell Vault'
    GST_SELLER_GSTIN = (os.environ.get('GST_SELLER_GSTIN') or '').strip().upper() or None
    GST_SELLER_ADDRESS = (os.environ.get('GST_SELLER_ADDRESS') or '').strip() or None
    GST_SELLER_STATE = (os.environ.get('GST_SELLER_STATE') or '').strip() or None   # 2-digit state code, e.g. 29
    GST_SAC = (os.environ.get('GST_SAC') or '').strip() or '998315'
    INVOICE_PREFIX = (os.environ.get('INVOICE_PREFIX') or '').strip() or 'CV'

    DEBUG = os.environ.get('FLASK_ENV') == 'development' and not IS_PRODUCTION

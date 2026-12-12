import os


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

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev_key_for_cell_vault')
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL')
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static', 'uploads')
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
    # Used for links inside emails when there is no request (e.g. CLI). Optional.
    APP_BASE_URL = (os.environ.get('APP_BASE_URL') or '').rstrip('/') or None


    DEBUG = os.environ.get('FLASK_ENV') == 'development'

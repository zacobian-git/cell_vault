"""Test setup: a throwaway SQLite database (or TEST_DATABASE_URL), rebuilt for every test.

Run:  pip install -r requirements-dev.txt  then  python -m pytest
"""
import os
import sys
import tempfile
import uuid
from datetime import datetime, timedelta

import pytest
from flask.testing import FlaskClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Must be set before app.py is imported: it connects and creates tables at import time
_DB = os.path.join(tempfile.mkdtemp(prefix='cellvault-tests-'), 'test.db')
# TEST_DATABASE_URL=postgresql://... runs the suite against PostgreSQL (the production database) instead
os.environ['DATABASE_URL'] = os.environ.get('TEST_DATABASE_URL') or 'sqlite:///' + _DB.replace('\\', '/')
os.environ.setdefault('SECRET_KEY', 'test-secret')
os.environ['MAIL_SUPPRESS_SEND'] = 'true'
for key in ('RAZORPAY_KEY_ID', 'RAZORPAY_KEY_SECRET', 'RESEND_API_KEY', 'RENDER', 'VERCEL'):
    os.environ.pop(key, None)

import app as app_module                      # noqa: E402
from core import ratelimit                    # noqa: E402
from core.db import db                        # noqa: E402
from werkzeug.security import generate_password_hash   # noqa: E402

PASSWORD = 'Correct-Horse-9'


class IsolatedClient(FlaskClient):
    """Each request gets a fresh app context. Otherwise requests would reuse the test's own context, and with it
    `g` (where Flask-Login caches current_user) and the database session, hiding real behaviour."""
    def open(self, *args, **kwargs):
        with self.application.app_context():
            return super().open(*args, **kwargs)


@pytest.fixture
def app():
    flask_app = app_module.app
    # SUPERADMIN_REQUIRE_2FA off: most console tests are not about two-factor (test_security.py turns it on)
    flask_app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, MAIL_SUPPRESS_SEND=True, SUPERADMIN_REQUIRE_2FA=False)
    flask_app.test_client_class = IsolatedClient
    with flask_app.app_context():
        db.drop_all()
        db.create_all()
        app_module.Role.query.delete()
        for name in ('admin', 'member', 'viewer'):
            db.session.add(app_module.Role(name=name))
        db.session.commit()
    ratelimit._hits.clear()
    with flask_app.app_context():           # tests create rows directly; requests get their own context
        yield flask_app
        db.session.remove()


def fresh(model, id_):
    """Re-read a row after a request changed it (requests use their own session)."""
    db.session.expire_all()
    return db.session.get(model, id_)


@pytest.fixture
def client(app):
    return app.test_client()


def make_user(email=None, role='admin', super_admin=False, plan=None, days=30):
    """A verified user with a complete profile (so login goes straight to the app)."""
    from models import Subscription, User
    email = email or f'{uuid.uuid4().hex[:10]}@cellvault-tests.org'
    user = User(username=email.split('@')[0][:20], email=email, password=generate_password_hash(PASSWORD),
                role='super_admin' if super_admin else role, is_email_verified=True,
                full_name='Test Person', company='Test Lab', designation='Scientist',
                workspace_id=None if super_admin else str(uuid.uuid4()))
    db.session.add(user)
    db.session.flush()
    if plan:
        db.session.add(Subscription(user_id=user.id, plan=plan, expires_at=datetime.utcnow() + timedelta(days=days)))
    db.session.commit()
    return user


def make_workspace(owner, members=()):
    from models import Role, Workspace, WorkspaceMember
    ws = Workspace(name=f'{owner.username} lab', owner_id=owner.id, uuid=owner.workspace_id or str(uuid.uuid4()))
    db.session.add(ws)
    db.session.flush()
    admin, member = Role.query.filter_by(name='admin').first(), Role.query.filter_by(name='member').first()
    db.session.add(WorkspaceMember(workspace_id=ws.id, user_id=owner.id, role_id=admin.id))
    for m in members:
        db.session.add(WorkspaceMember(workspace_id=ws.id, user_id=m.id, role_id=member.id))
    db.session.commit()
    return ws


def sign_in(client, user):
    """Put the user in the session directly (skips the login form and its rate limit)."""
    with client.session_transaction() as sess:
        sess['_user_id'] = user.get_id()
        sess['_fresh'] = True


@pytest.fixture
def helpers():
    class H:
        user = staticmethod(make_user)
        workspace = staticmethod(make_workspace)
        sign_in = staticmethod(sign_in)
        fresh = staticmethod(fresh)
        password = PASSWORD
    return H

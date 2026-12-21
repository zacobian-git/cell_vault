"""Security hardening, December 2026: each test is an attack that must fail, or a protection that must hold.

Sign-in lockout and alerts, super admin lock-down, HTTPS, headers and CSP, CORS, cookies, uploads, webhooks,
forged GET requests, cross-lab access, and the environment check.
"""
import glob
import hashlib
import hmac
import io
import json
import re
import zipfile

import pytest

from core import ratelimit, security, totp
from core.config import check_environment
from core.db import db
from models import (CellLine, Document, Payment, SecurityEvent, StorageLocation, Batch, TeamNotification, User,
                    UsageLog)

UA_LAPTOP = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36'
UA_PHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1'


@pytest.fixture
def mails(monkeypatch, app):
    """Every templated email sent, as (subject, to)."""
    sent = []
    import core.email_utils as eu
    monkeypatch.setattr(eu, 'send_templated_email', lambda subject, to, *a, **k: sent.append((subject, to)) or True)
    app.config['SECURITY_ALERT_EMAIL'] = 'owner@cellvault-tests.org'
    yield sent
    app.config['SECURITY_ALERT_EMAIL'] = None


def login(client, email, password, ip='203.0.113.7', ua=UA_LAPTOP, **extra):
    return client.post('/login', data={'email': email, 'password': password, **extra},
                       environ_overrides={'REMOTE_ADDR': ip}, headers={'User-Agent': ua})


def _line(owner, name='HeLa'):
    line = CellLine(name=name, source='ATCC', species='human', cell_type='epithelial', passage_number=5,
                    contamination_status='not_tested', user_id=owner.id)
    db.session.add(line)
    db.session.commit()
    return line


# ---------------------------------------------------------------------------
# Sign-in: lockout in the database, alerts
# ---------------------------------------------------------------------------

def test_ten_wrong_passwords_lock_the_account_even_on_another_worker(client, helpers, mails):
    user = helpers.user()
    for _ in range(security.LOCK_FAILURES):
        assert login(client, user.email, 'wrong-password-1').status_code == 200
    ratelimit._hits.clear()                   # another gunicorn worker / serverless instance: empty memory
    r = login(client, user.email, helpers.password)
    assert r.status_code == 429 and b'Too many failed sign-ins' in r.data
    assert client.get('/dashboard').status_code == 302          # still signed out
    assert SecurityEvent.query.filter_by(kind='account_locked', user_id=user.id).count() == 1
    subjects = [s for s, _ in mails]
    assert any('trying to sign in to your' in s for s in subjects)                       # the user is told
    assert any(s.startswith('[Cell Vault security] Account locked') for s in subjects)   # and so is the site owner


def test_lock_is_per_address_and_a_password_reset_lifts_it(client, helpers, app):
    user, other = helpers.user(), helpers.user()
    for _ in range(security.LOCK_FAILURES):
        login(client, user.email, 'wrong-password-1', ip='198.51.100.1')
    ratelimit._hits.clear()
    assert login(app.test_client(), other.email, helpers.password, ip='198.51.100.2').status_code == 302
    # the owner resets the password with an email code: the lock no longer applies
    with app.test_request_context(environ_base={'REMOTE_ADDR': '198.51.100.1'}):
        security.password_changed(db.session.get(User, user.id), 'reset')
    assert login(client, user.email, helpers.password, ip='198.51.100.1').status_code == 302


def test_one_ip_guessing_many_accounts_is_reported_and_blocked(client, helpers, mails):
    for i in range(security.SPRAY_ADDRESSES):
        login(client, f'nobody{i}@cellvault-tests.org', 'Password123')
    assert SecurityEvent.query.filter_by(kind='ip_spray').count() == 1
    assert any('Account guessing from 203.0.113.7' in s for s, _ in mails)
    for i in range(security.IP_FAILURES):
        login(client, f'more{i}@cellvault-tests.org', 'Password123')
    ratelimit._hits.clear()
    victim = helpers.user()
    assert login(client, victim.email, helpers.password).status_code == 429   # the IP itself is blocked now


def test_alerts_are_not_repeated_so_they_cannot_flood_an_inbox(client, helpers, mails):
    for i in range(security.SPRAY_ADDRESSES + 6):
        login(client, f'spray{i}@cellvault-tests.org', 'Password123')
    assert sum('Account guessing' in s for s, _ in mails) == 1


def test_sign_in_from_a_new_device_emails_the_user(client, helpers, app, mails):
    user = helpers.user()
    assert login(client, user.email, helpers.password).status_code == 302      # first sign-in: nothing to compare
    assert not any('New sign-in' in s for s, _ in mails)
    assert login(app.test_client(), user.email, helpers.password).status_code == 302   # same device and network
    assert not any('New sign-in' in s for s, _ in mails)
    assert login(app.test_client(), user.email, helpers.password, ip='192.0.2.99', ua=UA_PHONE).status_code == 302
    assert ('New sign-in to your Cell Vault account', user.email) in mails
    assert SecurityEvent.query.filter_by(kind='login_new_device', user_id=user.id).one().detail == 'Safari on iOS'


def test_unknown_address_and_wrong_password_look_the_same(client, helpers):
    user = helpers.user()
    a = login(client, 'nobody@cellvault-tests.org', 'Password123')
    b = login(client, user.email, 'Password123')
    assert a.status_code == b.status_code == 200
    assert b'Login unsuccessful' in a.data and b'Login unsuccessful' in b.data
    assert SecurityEvent.query.filter_by(kind='login_failed').count() == 2


def test_password_change_and_reset_email_the_user(client, helpers, mails):
    user = helpers.user()
    helpers.sign_in(client, user)
    client.post('/change_password', data={'current_password': helpers.password, 'new_password': 'Another-Pass-77',
                                          'confirm_password': 'Another-Pass-77'})
    assert ('Your Cell Vault password was changed', user.email) in mails
    assert SecurityEvent.query.filter_by(kind='password_changed', user_id=user.id).count() == 1


# ---------------------------------------------------------------------------
# Super admin area
# ---------------------------------------------------------------------------

def test_super_admin_must_turn_on_two_factor_before_the_console_opens(client, helpers, app):
    app.config['SUPERADMIN_REQUIRE_2FA'] = True
    try:
        admin = helpers.user(super_admin=True)
        helpers.sign_in(client, admin)
        r = client.get('/superadmin/users')
        assert r.status_code == 302 and r.headers['Location'].endswith('/superadmin/security')
        assert client.get('/superadmin/security').status_code == 200
        admin.totp_secret = totp.new_secret()
        db.session.commit()
        assert client.get('/superadmin/users').status_code == 200
    finally:
        app.config['SUPERADMIN_REQUIRE_2FA'] = False


def test_console_only_from_allowed_ips(client, helpers, app):
    admin = helpers.user(super_admin=True)
    helpers.sign_in(client, admin)
    app.config['SUPERADMIN_ALLOWED_IPS'] = ('10.0.0.5',)
    try:
        assert client.get('/superadmin/', environ_overrides={'REMOTE_ADDR': '203.0.113.9'}).status_code == 404
        assert client.get('/superadmin/', environ_overrides={'REMOTE_ADDR': '10.0.0.5'}).status_code == 200
    finally:
        app.config['SUPERADMIN_ALLOWED_IPS'] = ()


def test_console_is_invisible_to_regular_users(client, helpers):
    helpers.sign_in(client, helpers.user())
    for path in ('/superadmin/', '/superadmin/users', '/superadmin/security', '/superadmin/settings'):
        assert client.get(path).status_code == 404


def test_super_admin_is_never_remembered_and_the_owner_is_told(client, helpers, mails):
    admin = helpers.user(super_admin=True)
    r = login(client, admin.email, helpers.password, remember='y')
    assert r.status_code == 302 and r.headers['Location'].endswith('/superadmin/')
    assert not any('remember' in c.lower() for c in r.headers.getlist('Set-Cookie'))
    assert any(s.startswith('[Cell Vault security] Super admin sign-in') for s, _ in mails)


def test_wrong_two_factor_code_is_reported(client, helpers, mails):
    admin = helpers.user(super_admin=True)
    admin.totp_secret = totp.new_secret()
    db.session.commit()
    login(client, admin.email, helpers.password)
    wrong = '000000' if totp.code_at(admin.totp_secret) != '000000' else '111111'
    client.post('/login/2fa', data={'code': wrong})
    assert SecurityEvent.query.filter_by(kind='2fa_failed', user_id=admin.id).count() == 1
    assert any('Wrong two-factor code' in s for s, _ in mails)


def test_email_verification_is_no_shortcut_past_two_factor(client, helpers):
    from core.email_utils import save_otp
    admin = helpers.user(super_admin=True)
    admin.totp_secret, admin.is_email_verified = totp.new_secret(), False
    db.session.commit()
    save_otp(admin.email, '123456', 'verification')
    with client.session_transaction() as sess:
        sess['email_for_verification'] = admin.email
    r = client.post('/verify-email', data={'otp': '123456'})
    assert r.status_code == 302 and r.headers['Location'].endswith('/login')
    assert client.get('/superadmin/').status_code == 404       # verified, but not signed in


# ---------------------------------------------------------------------------
# HTTPS, headers, CSP, CORS, cookies
# ---------------------------------------------------------------------------

def test_plain_http_is_redirected_to_https_in_production(client, app):
    app.config['FORCE_HTTPS'] = True
    try:
        r = client.get('/login?x=1')
        assert r.status_code == 301 and r.headers['Location'] == 'https://localhost/login?x=1'
        assert client.post('/login').status_code == 308                        # keeps the method and body
        assert client.get('/login', headers={'X-Forwarded-Proto': 'https'}).status_code == 200   # behind the proxy
        assert client.get('/health').status_code in (200, 500)                 # the host's health check stays on http
    finally:
        app.config['FORCE_HTTPS'] = False


def test_security_headers_and_a_nonce_on_every_script(client, app):
    app.config['SESSION_COOKIE_SECURE'] = True
    try:
        r = client.get('/login')
    finally:
        app.config['SESSION_COOKIE_SECURE'] = False
    csp = r.headers['Content-Security-Policy']
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert "'strict-dynamic'" in csp and "object-src 'none'" in csp and "base-uri 'self'" in csp
    assert "frame-ancestors 'self'" in csp
    scripts = re.findall(rb'<script\b[^>]*>', r.data)
    assert scripts and all(f'nonce="{nonce}"'.encode() in s for s in scripts)
    assert r.headers['X-Frame-Options'] == 'SAMEORIGIN' and r.headers['X-Content-Type-Options'] == 'nosniff'
    assert r.headers['Referrer-Policy'] == 'strict-origin-when-cross-origin'
    assert 'geolocation=()' in r.headers['Permissions-Policy']
    assert r.headers['Strict-Transport-Security'].startswith('max-age=31536000')
    assert client.get('/login').headers['Content-Security-Policy'] != csp     # a new nonce every time


def test_signed_in_pages_are_not_cached(client, helpers):
    helpers.sign_in(client, helpers.user())
    assert client.get('/dashboard').headers['Cache-Control'] == 'no-store'


def test_templates_have_no_inline_handlers_and_pinned_cdn_scripts():
    files = glob.glob('templates/**/*.html', recursive=True) + glob.glob('routes/superadmin_templates/**/*.html', recursive=True)
    for f in files:
        text = open(f, encoding='utf-8').read()
        assert not re.search(r'\son[a-z]+\s*=\s*["\']', text), f'{f}: inline event handler (blocked by the CSP)'
        assert 'javascript:' not in text, f
        for tag in re.findall(r'<script\b[^>]*>', text):
            assert 'nonce="{{ csp_nonce() }}"' in tag, f'{f}: {tag}'
            if 'cdn.jsdelivr.net' in tag:
                assert 'integrity="sha384-' in tag and '@' in tag, f'{f}: unpinned CDN script {tag}'
        for tag in re.findall(r'<link\b[^>]*cdn\.jsdelivr\.net[^>]*>', text):
            assert 'integrity="sha384-' in tag, f'{f}: {tag}'


def test_cors_only_for_listed_origins(client, app):
    app.config['ALLOWED_ORIGINS'] = ('https://cellvault.example',)
    try:
        evil = client.get('/health', headers={'Origin': 'https://evil.example'})
        assert 'Access-Control-Allow-Origin' not in evil.headers
        ok = client.get('/health', headers={'Origin': 'https://cellvault.example'})
        assert ok.headers['Access-Control-Allow-Origin'] == 'https://cellvault.example'
        null = client.get('/health', headers={'Origin': 'null'})
        assert 'Access-Control-Allow-Origin' not in null.headers
    finally:
        app.config['ALLOWED_ORIGINS'] = ()


def test_session_cookie_is_httponly_lax_and_secure_in_production(client, helpers, app):
    user = helpers.user()
    app.config.update(SESSION_COOKIE_SECURE=True, REMEMBER_COOKIE_SECURE=True)
    try:
        r = login(client, user.email, helpers.password, remember='y')
    finally:
        app.config.update(SESSION_COOKIE_SECURE=False, REMEMBER_COOKIE_SECURE=False)
    cookies = r.headers.getlist('Set-Cookie')
    for name in (app.config['SESSION_COOKIE_NAME'], app.config['REMEMBER_COOKIE_NAME']):
        c = next(c for c in cookies if c.startswith(name + '='))
        assert 'HttpOnly' in c and 'Secure' in c and 'SameSite=Lax' in c, c
    assert app.config['REMEMBER_COOKIE_DURATION'].days == 30


def test_forms_need_a_csrf_token(client, helpers, app):
    user = helpers.user()
    helpers.sign_in(client, user)
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        r = client.post('/update_profile', data={'full_name': 'Hacked'})
    finally:
        app.config['WTF_CSRF_ENABLED'] = False
    assert r.status_code in (302, 400)
    assert helpers.fresh(User, user.id).full_name == 'Test Person'


def test_old_get_links_no_longer_change_anything(client, helpers):
    user = helpers.user()
    note = TeamNotification(user_id=user.id, message='hello')
    db.session.add(note)
    db.session.commit()
    helpers.sign_in(client, user)
    client.get('/team/notifications/mark-all-read')            # what an <img src=...> on another site would do
    client.get(f'/team/notifications/mark-read/{note.id}')
    assert helpers.fresh(TeamNotification, note.id).is_read is False
    client.post(f'/team/notifications/mark-read/{note.id}')
    assert helpers.fresh(TeamNotification, note.id).is_read is True


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------

def _docx():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('[Content_Types].xml', '<Types/>')
        z.writestr('word/document.xml', '<w:document/>')
    return buf.getvalue()


@pytest.mark.parametrize('name,content,ok', [
    ('report.pdf', b'%PDF-1.7 real enough', True),
    ('scan.png', b'\x89PNG\r\n\x1a\n' + b'0' * 20, True),
    ('report.docx', _docx(), True),
    ('report.pdf', b'<html><script>alert(document.cookie)</script></html>', False),   # a web page renamed .pdf
    ('scan.jpg', b'<svg onload=alert(1)>', False),
    ('report.docx', b'PK\x03\x04' + b'not really a zip', False),
    ('evil.html', b'<script>alert(1)</script>', False),
    ('evil.svg', b'<svg/>', False),
    ('big.pdf', b'%PDF-' + b'0' * (10 * 1024 * 1024), False),                          # over the 10 MB limit
])
def test_documents_are_checked_by_their_content_and_size(client, helpers, app, tmp_path, name, content, ok):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = helpers.user(plan='lab')
    line = _line(user)
    helpers.sign_in(client, user)
    r = client.post(f'/cell_line/{line.id}/document/new', content_type='multipart/form-data',
                    data={'title': 'Report', 'document_type': 'other', 'file': (io.BytesIO(content), name)})
    assert (Document.query.count() == 1) is ok, r.data[:300]


def test_documents_are_served_as_downloads_in_a_sandbox(client, helpers, app, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = helpers.user(plan='lab')
    line = _line(user)
    helpers.sign_in(client, user)
    client.post(f'/cell_line/{line.id}/document/new', content_type='multipart/form-data',
                data={'title': 'Word', 'document_type': 'other', 'file': (io.BytesIO(_docx()), 'notes.docx')})
    doc = Document.query.one()
    r = client.get(f'/uploads/{doc.file_path}')
    assert r.status_code == 200
    assert r.headers['Content-Disposition'].startswith('attachment')
    assert 'sandbox' in r.headers['Content-Security-Policy']
    assert r.mimetype == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    # someone in another lab gets nothing
    helpers.sign_in(stranger := app.test_client(), helpers.user(plan='lab'))
    assert stranger.get(f'/uploads/{doc.file_path}').status_code in (302, 403, 404)


def test_upload_paths_cannot_escape_the_folder(client, helpers):
    helpers.sign_in(client, helpers.user())
    for path in ('/static/uploads/..%2f..%2fapp.py', '/static/uploads/../../.env', '/uploads/..%2f.env',
                 '/static/uploads/%2e%2e/%2e%2e/requirements.txt', '/static/../app.py'):
        r = client.get(path)
        assert r.status_code in (302, 404), path
        assert b'SECRET_KEY' not in r.data and b'import' not in r.data


@pytest.mark.parametrize('path', ['/.env', '/.git/config', '/.git/HEAD', '/app.py', '/requirements.txt',
                                  '/static/../.env', '/instance/cell_vault.db', '/config.py', '/.env.example'])
def test_project_files_are_not_served(client, path):
    r = client.get(path)
    assert r.status_code == 404, path


# ---------------------------------------------------------------------------
# Payments
# ---------------------------------------------------------------------------

def _signed(app, body):
    return hmac.new(app.config['RAZORPAY_WEBHOOK_SECRET'].encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def pending_payment(app, helpers):
    app.config['RAZORPAY_WEBHOOK_SECRET'] = 'whsec-test'
    user = helpers.user()
    pay = Payment(user_id=user.id, plan='lab', period='month', currency='INR', amount=118000, subtotal=100000,
                  tax=18000, razorpay_order_id='order_TEST1')
    db.session.add(pay)
    db.session.commit()
    yield pay
    app.config['RAZORPAY_WEBHOOK_SECRET'] = None


def test_unsigned_or_forged_webhooks_are_refused(client, app, pending_payment):
    body = json.dumps({'event': 'payment.captured', 'payload': {'payment': {'entity': {
        'id': 'pay_1', 'order_id': 'order_TEST1', 'amount': 118000, 'currency': 'INR'}}}}).encode()
    assert client.post('/billing/webhook', data=body).status_code == 400
    assert client.post('/billing/webhook', data=body, headers={'X-Razorpay-Signature': '0' * 64}).status_code == 400
    assert Payment.query.get(pending_payment.id).status != 'paid'


def test_webhook_with_the_wrong_amount_or_no_amount_unlocks_nothing(client, app, pending_payment):
    for payload in ({'payment': {'entity': {'id': 'pay_1', 'order_id': 'order_TEST1', 'amount': 100, 'currency': 'INR'}}},
                    {'order': {'entity': {'id': 'order_TEST1'}}}):
        body = json.dumps({'event': 'order.paid', 'payload': payload}).encode()
        r = client.post('/billing/webhook', data=body, headers={'X-Razorpay-Signature': _signed(app, body)})
        assert r.status_code == 400
    db.session.expire_all()
    assert db.session.get(Payment, pending_payment.id).status != 'paid'


def test_price_comes_from_the_server_not_the_browser(client, helpers, app, monkeypatch):
    from core import razorpay
    asked = []
    monkeypatch.setattr(razorpay, 'configured', lambda app=None: True)
    monkeypatch.setattr(razorpay, 'create_order', lambda amount, currency, receipt, notes=None:
                        asked.append(amount) or {'id': 'order_X'})
    app.config['RAZORPAY_KEY_ID'] = 'rzp_test_x'
    try:
        helpers.sign_in(client, helpers.user())
        r = client.post('/billing/checkout', json={'plan': 'lab', 'period': 'month', 'currency': 'INR',
                                                    'amount': 1, 'price': 1, 'subtotal': 1, 'tax': 0})
    finally:
        app.config['RAZORPAY_KEY_ID'] = None
    assert r.status_code == 200 and asked and asked[0] > 1
    assert r.get_json()['amount'] == asked[0] == Payment.query.one().amount


# ---------------------------------------------------------------------------
# Everyone only sees what is theirs
# ---------------------------------------------------------------------------

def test_another_lab_cannot_read_or_change_anything(client, helpers, app):
    owner, intruder = helpers.user(plan='lab'), helpers.user(plan='lab')
    line = _line(owner, 'SecretLine-7781')
    loc = StorageLocation(cell_line_id=line.id, user_id=owner.id, room_number='R1', freezer_name='F1',
                          rack_shelf_box='Rack 1, Box 1', vial_position='A1')
    batch = Batch(cell_line_id=line.id, user_id=owner.id, batch_number='B-1', vial_count=5)
    log = UsageLog(cell_line_id=line.id, user_id=owner.id, vials_used=1, purpose='x')
    db.session.add_all([loc, batch, log])
    db.session.commit()
    helpers.sign_in(client, intruder)
    reads = [f'/cell_line/{line.id}', f'/cell_line/{line.id}/edit', f'/storage/{loc.id}/edit', f'/batch/{batch.id}/edit',
             f'/usage/{log.id}/edit', f'/cell_line/{line.id}/labels', f'/v/{loc.id}', f'/cell_line/{line.id}/usage/new',
             '/api/cell_lines', '/api/storage_locations', '/dashboard', '/cell-lines', '/export/csv', '/search?q=SecretLine',
             '/freezer_map']
    for path in reads:
        r = client.get(path)
        assert b'SecretLine-7781' not in r.data, path
    writes = [f'/cell_line/{line.id}/delete', f'/storage/{loc.id}/delete', f'/batch/{batch.id}/delete',
              f'/usage/{log.id}/delete', f'/cell_line/{line.id}/edit', f'/batch/{batch.id}/edit']
    for path in writes:
        client.post(path, data={'name': 'Owned', 'batch_number': 'Owned', 'vial_count': '0', 'source': 'x',
                                'species': 'human', 'cell_type': 'x', 'passage_number': '1',
                                'contamination_status': 'negative', 'cell_line_ids': str(line.id)})
    client.post('/cell-lines/delete', data={'cell_line_ids': str(line.id), 'ids': str(line.id)})
    db.session.expire_all()
    assert db.session.get(CellLine, line.id).name == 'SecretLine-7781'
    assert db.session.get(StorageLocation, loc.id) and db.session.get(UsageLog, log.id)
    assert db.session.get(Batch, batch.id).batch_number == 'B-1'


# ---------------------------------------------------------------------------
# Scripts hidden in comments
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('payload', [
    '<script>alert(1)</script>',
    '<img src=x onerror=alert(1)>',
    'https://example.org/"onmouseover="alert(1)',
    "https://example.org/'><script>alert(1)</script>",
    'javascript:alert(1)',
    '[x](javascript:alert(1))',
    '**<svg onload=alert(1)>**',
    '`</code><script>alert(1)</script>`',
    'https://example.org/**x**"onclick=alert(1)//',
])
def test_community_text_never_becomes_markup(payload):
    from core.community import render_text
    html = str(render_text(payload))
    assert '<script' not in html and '<img' not in html and '<svg' not in html
    assert not re.search(r'<a [^>]*\son\w+=', html)                 # no event handler inside a link tag
    assert 'href="javascript' not in html
    for href in re.findall(r'href="([^"]*)"', html):
        assert href.startswith(('http://', 'https://'))


def test_cell_line_notes_are_escaped_on_the_page(client, helpers):
    user = helpers.user()
    line = _line(user)
    line.description = '<script>alert("pwned")</script><img src=x onerror=alert(1)>'
    db.session.commit()
    helpers.sign_in(client, user)
    r = client.get(f'/cell_line/{line.id}')
    assert b'<script>alert("pwned")' not in r.data and b'<img src=x onerror' not in r.data
    assert b'&lt;script&gt;' in r.data


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

def test_production_refuses_weak_settings():
    bad = {'SECRET_KEY': 'change-me-to-a-long-random-string', 'SQLALCHEMY_DATABASE_URI': '', 'DEBUG': True,
           'SESSION_COOKIE_SECURE': True}
    errors = [m for level, m in check_environment(bad, production=True) if level == 'error']
    assert any('SECRET_KEY' in m for m in errors) and any('DATABASE_URL' in m for m in errors)
    assert any('Debug mode' in m for m in errors)
    good = {'SECRET_KEY': 'a' * 16 + 'f3c9' * 8, 'SQLALCHEMY_DATABASE_URI': 'postgresql://u:p@h/db', 'DEBUG': False,
            'SESSION_COOKIE_SECURE': True, 'SECURITY_ALERT_EMAIL': 'x@y.z', 'APP_BASE_URL': 'https://x.y'}
    assert [p for p in check_environment(good, production=True) if p[0] == 'error'] == []


def test_debug_is_off_unless_explicitly_developing(app):
    from core import config
    assert not (config.IS_PRODUCTION and app.debug)
    assert app.config['DEBUG'] is False or not config.IS_PRODUCTION


# ---------------------------------------------------------------------------
# Found by the live attack run
# ---------------------------------------------------------------------------

def test_email_links_ignore_a_forged_host_header(client, helpers, app, monkeypatch):
    """Failing sign-ins with Host: evil.example must not make the app email the victim a link to evil.example."""
    import core.email_utils as eu
    buttons = []
    monkeypatch.setattr(eu, 'send_templated_email', lambda *a, **k: buttons.append(k.get('button')) or True)
    app.config['APP_BASE_URL'] = 'https://cellvault.example'
    try:
        user = helpers.user()
        for _ in range(security.LOCK_FAILURES):
            client.post('/login', data={'email': user.email, 'password': 'wrong-password-1'},
                        headers={'Host': 'evil.example', 'X-Forwarded-Host': 'evil.example'})
    finally:
        app.config['APP_BASE_URL'] = None
    links = [b[1] for b in buttons if b]
    assert links and all(link.startswith('https://cellvault.example/') for link in links), links


def test_unknown_hosts_are_refused_when_trusted_hosts_is_set(client, app):
    app.config['TRUSTED_HOSTS'] = ['cellvault.example']
    try:
        app.config['PROPAGATE_EXCEPTIONS'] = False      # handle it as production does (TESTING re-raises)
        r = client.get('/login', headers={'Host': 'evil.example'})
        assert r.status_code == 400
        assert client.get('/login', headers={'Host': 'cellvault.example'}).status_code == 200
    finally:
        app.config['TRUSTED_HOSTS'] = None
        app.config['PROPAGATE_EXCEPTIONS'] = None


def test_odd_input_to_secret_checks_is_refused_not_a_crash(client, helpers):
    from core.email_utils import save_otp
    user = helpers.user()
    save_otp(user.email, '123456', 'reset_password')
    with client.session_transaction() as sess:
        sess['email_for_reset'] = user.email
    r = client.post('/reset-password', data={'otp': 'é١٢٣٤٥', 'password': 'Another-Pass-77', 'confirm_password': 'Another-Pass-77'})
    assert r.status_code == 200 and b'Invalid or expired' in r.data
    assert client.get('/tasks/culture-reminders?key=%C3%A9').status_code == 404
    helpers.sign_in(client, user)
    for sig in ('0' * 64, 'é' * 64, 12345, ['x']):        # Razorpay not configured, and junk signatures
        r = client.post('/billing/verify', json={'razorpay_order_id': 'order_x', 'razorpay_payment_id': 'pay_x',
                                                 'razorpay_signature': sig})
        assert r.status_code == 400, sig

"""Cell Vault as a phone app: manifest, service worker, offline page, Phone app page and push notifications."""
import json
import os
from datetime import timedelta

import pytest

from core import push
from core.db import db
from core.reminders import send_culture_reminders
from models import PushSubscription
from tests.test_culture_growth import NOW, make_culture, make_line

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FCM = 'https://fcm.googleapis.com/fcm/send/'


def subscription(n=1, endpoint=None):
    return {'endpoint': endpoint or f'{FCM}device-{n}', 'keys': {'p256dh': 'B' + 'a' * 86, 'auth': 'authsecret123'}}


@pytest.fixture
def keys(app):
    public, private = push.generate_keys()
    app.config.update(VAPID_PUBLIC_KEY=public, VAPID_PRIVATE_KEY=private, VAPID_SUBJECT='mailto:ops@example.org')
    yield public
    app.config.update(VAPID_PUBLIC_KEY=None, VAPID_PRIVATE_KEY=None, VAPID_SUBJECT=None)


@pytest.fixture
def sent(monkeypatch):
    """Record what would go to the push services instead of sending it."""
    calls = []

    def fake_webpush(subscription_info, data, **kwargs):
        calls.append({'endpoint': subscription_info['endpoint'], 'data': json.loads(data), **kwargs})
    monkeypatch.setattr('pywebpush.webpush', fake_webpush)
    return calls


# ---- App shell -------------------------------------------------------------------------------

def test_manifest_describes_an_installable_app(client):
    r = client.get('/manifest.webmanifest')
    assert r.status_code == 200 and r.mimetype == 'application/manifest+json'
    data = json.loads(r.data)
    assert data['display'] == 'standalone' and data['scope'] == '/' and data['start_url'].startswith('/dashboard')
    sizes = {(i['sizes'], i.get('purpose')) for i in data['icons']}
    assert ('192x192', 'any') in sizes and ('512x512', 'any') in sizes and ('512x512', 'maskable') in sizes
    for icon in data['icons']:
        assert os.path.isfile(os.path.join(ROOT, icon['src'].lstrip('/')))
    assert any(s['url'].startswith('/scan') for s in data['shortcuts'])


def test_service_worker_is_served_from_the_root_and_never_cached(client):
    r = client.get('/sw.js')
    assert r.status_code == 200 and r.mimetype == 'application/javascript'
    assert r.headers['Cache-Control'] == 'no-cache' and r.headers['Service-Worker-Allowed'] == '/'
    assert b"addEventListener('push'" in r.data


def test_service_worker_never_caches_pages_or_uploads():
    with open(os.path.join(ROOT, 'static', 'js', 'sw.js'), encoding='utf-8') as fh:
        sw = fh.read()
    assert "request.method !== 'GET'" in sw
    assert "!url.pathname.startsWith('/static/uploads/')" in sw
    navigate = sw[sw.index("request.mode === 'navigate'"):sw.index('if (isAsset(url))')]
    assert 'cache.put' not in navigate                     # pages are never stored on the phone


def test_offline_page_works_without_signing_in(client):
    r = client.get('/offline')
    assert r.status_code == 200 and b'You are offline' in r.data


def test_pages_link_the_manifest_and_register_the_worker(client, helpers):
    assert b'rel="manifest"' in client.get('/').data
    helpers.sign_in(client, helpers.user())
    page = client.get('/dashboard').data
    assert b'rel="manifest"' in page and b"register('/sw.js'" in page and b'apple-touch-icon' in page
    assert b'Phone app' in page


def test_app_shell_still_loads_in_maintenance_and_for_super_admins(client, helpers):
    from core.platform_settings import save_settings
    save_settings({'maintenance': '1'})
    db.session.commit()
    for path in ('/sw.js', '/manifest.webmanifest', '/offline'):
        assert client.get(path).status_code == 200
    save_settings({'maintenance': '0'})
    db.session.commit()
    helpers.sign_in(client, helpers.user(super_admin=True))
    assert client.get('/sw.js').status_code == 200


# ---- Phone app page --------------------------------------------------------------------------

def test_app_page_needs_sign_in(client):
    assert client.get('/app').status_code == 302


def test_app_page_without_keys_says_notifications_are_not_on(client, helpers):
    helpers.sign_in(client, helpers.user())
    r = client.get('/app')
    assert r.status_code == 200 and b'Install the app' in r.data
    assert b'const PUSH_KEY = null' in r.data


def test_app_page_with_keys_hands_the_public_key_to_the_browser(client, helpers, keys):
    helpers.sign_in(client, helpers.user())
    assert f'const PUSH_KEY = "{keys}"'.encode() in client.get('/app').data


# ---- Subscribing -----------------------------------------------------------------------------

def test_subscribe_is_refused_without_keys(client, helpers):
    helpers.sign_in(client, helpers.user())
    r = client.post('/push/subscribe', json={'subscription': subscription()})
    assert r.status_code == 400 and PushSubscription.query.count() == 0


def test_subscribe_and_unsubscribe(client, helpers, keys):
    user = helpers.user()
    helpers.sign_in(client, user)
    r = client.post('/push/subscribe', json={'subscription': subscription()})
    assert r.status_code == 200 and r.json['devices'] == 1
    client.post('/push/subscribe', json={'subscription': subscription()})          # same device again: no duplicate
    assert PushSubscription.query.filter_by(user_id=user.id).count() == 1
    r = client.post('/push/unsubscribe', json={'endpoint': subscription()['endpoint']})
    assert r.json['devices'] == 0


def test_only_real_push_services_are_accepted(client, helpers, keys):
    helpers.sign_in(client, helpers.user())
    for endpoint in ('http://fcm.googleapis.com/x', 'https://169.254.169.254/latest', 'https://evil.example/fcm.googleapis.com',
                     'https://fcm.googleapis.com.evil.example/x', 'https://localhost:8001/admin'):
        r = client.post('/push/subscribe', json={'subscription': subscription(endpoint=endpoint)})
        assert r.status_code == 400, endpoint
    for bad in ({}, {'endpoint': FCM + 'x'}, {'endpoint': FCM + 'x', 'keys': {'p256dh': 'a'}}, 'nonsense'):
        assert client.post('/push/subscribe', json={'subscription': bad}).status_code == 400
    assert PushSubscription.query.count() == 0


def test_a_user_keeps_at_most_ten_devices(client, helpers, keys):
    user = helpers.user()
    helpers.sign_in(client, user)
    for n in range(13):
        client.post('/push/subscribe', json={'subscription': subscription(n)})
    endpoints = {s.endpoint for s in PushSubscription.query.filter_by(user_id=user.id)}
    assert len(endpoints) == push.MAX_PER_USER and f'{FCM}device-12' in endpoints and f'{FCM}device-0' not in endpoints


def test_someone_else_cannot_remove_my_device(client, helpers, keys):
    me, other = helpers.user(), helpers.user()
    helpers.sign_in(client, me)
    client.post('/push/subscribe', json={'subscription': subscription()})
    helpers.sign_in(client, other)
    client.post('/push/unsubscribe', json={'endpoint': subscription()['endpoint']})
    assert PushSubscription.query.filter_by(user_id=me.id).count() == 1


def test_subscribe_needs_the_csrf_token(app, client, helpers, keys):
    helpers.sign_in(client, helpers.user())
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        r = client.post('/push/subscribe', json={'subscription': subscription()}, headers={'X-Requested-With': 'fetch'})
    finally:
        app.config['WTF_CSRF_ENABLED'] = False
    assert r.status_code == 400 and PushSubscription.query.count() == 0


# ---- Sending ---------------------------------------------------------------------------------

def test_test_notification_goes_to_every_device(client, helpers, keys, sent):
    user = helpers.user()
    helpers.sign_in(client, user)
    client.post('/push/subscribe', json={'subscription': subscription(1)})
    client.post('/push/subscribe', json={'subscription': subscription(2)})
    r = client.post('/push/test')
    assert r.status_code == 200 and r.json['sent'] == 2
    assert {c['endpoint'] for c in sent} == {f'{FCM}device-1', f'{FCM}device-2'}
    assert sent[0]['data']['url'] == '/app' and sent[0]['vapid_claims']['sub'] == 'mailto:ops@example.org'
    assert sent[0]['timeout'] == push.SEND_TIMEOUT


def test_test_without_devices_explains(client, helpers, keys, sent):
    helpers.sign_in(client, helpers.user())
    r = client.post('/push/test')
    assert r.status_code == 400 and 'No device' in r.json['error']


def test_a_device_that_is_gone_is_forgotten(app, helpers, keys, monkeypatch):
    from pywebpush import WebPushException

    class Gone:
        status_code = 410
        text = 'gone'

    def fake_webpush(**kwargs):
        raise WebPushException('gone', response=Gone())
    monkeypatch.setattr('pywebpush.webpush', fake_webpush)
    user = helpers.user()
    push.save_subscription(user, subscription())
    db.session.commit()
    assert push.send_to_user(user.id, 'Hi', 'there') == 0
    assert PushSubscription.query.count() == 0


def test_nothing_is_sent_without_keys(app, helpers, sent):
    user = helpers.user()
    db.session.add(PushSubscription(user_id=user.id, endpoint=FCM + 'x', endpoint_hash=PushSubscription.hash_endpoint(FCM + 'x'),
                                    p256dh='p', auth='a'))
    db.session.commit()
    assert push.send_to_user(user.id, 'Hi', 'there') == 0 and sent == []


def test_culture_reminder_also_goes_to_the_phone(client, helpers, keys, sent, monkeypatch):
    owner = helpers.user(plan='lab')
    culture = make_culture(owner, make_line(owner), NOW - timedelta(days=2), next_observation=NOW + timedelta(hours=3))
    push.save_subscription(owner, subscription())
    db.session.commit()
    monkeypatch.setattr('core.reminders.send_templated_email', lambda *a, **k: True)
    with client.application.test_request_context():
        assert send_culture_reminders(now=NOW) == (1, 0)
    assert len(sent) == 1
    assert sent[0]['data']['title'] == 'Due: observe HeLa'
    assert sent[0]['data']['url'] == f'/culture/{culture.id}/observation/new'
    assert sent[0]['data']['tag'] == f'culture-{culture.id}'


def test_vapid_keys_have_the_shape_browsers_expect():
    public, private = push.generate_keys()
    assert len(public) == 87 and len(private) == 43 and '=' not in public + private

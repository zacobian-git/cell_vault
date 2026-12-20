"""Cell Vault as an installable phone app (PWA): manifest, service worker, offline page, the "Phone app" page
and push notification subscriptions."""
import json
import os

from flask import Blueprint, current_app, jsonify, render_template, request, url_for
from flask_login import current_user, login_required

from core import push
from core.db import db

pwa_bp = Blueprint('pwa', __name__)

THEME = '#0E6B66'
BACKGROUND = '#F3F0E8'


@pwa_bp.route('/manifest.webmanifest')
def manifest():
    icon = lambda name: url_for('static', filename=f'icons/{name}')
    data = {
        'id': '/',
        'name': 'Cell Vault',
        'short_name': 'Cell Vault',
        'description': 'Cell lines, vials, cultures and freezers for your lab.',
        'start_url': url_for('dashboard', source='app'),
        'scope': '/',
        'display': 'standalone',
        'orientation': 'any',
        'background_color': BACKGROUND,
        'theme_color': THEME,
        'categories': ['productivity', 'medical', 'education'],
        'icons': [
            {'src': icon('icon-192.png'), 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
            {'src': icon('icon-512.png'), 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
            {'src': icon('icon-maskable-512.png'), 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
        ],
        'shortcuts': [
            {'name': 'Scan a vial', 'short_name': 'Scan', 'url': url_for('inventory.scan', source='app'),
             'icons': [{'src': icon('icon-192.png'), 'sizes': '192x192'}]},
            {'name': 'Cultures', 'url': url_for('culture.cultures', source='app'),
             'icons': [{'src': icon('icon-192.png'), 'sizes': '192x192'}]},
            {'name': 'Freezer map', 'url': url_for('freezer_map', source='app'),
             'icons': [{'src': icon('icon-192.png'), 'sizes': '192x192'}]},
        ],
    }
    response = current_app.response_class(json.dumps(data), mimetype='application/manifest+json')
    response.headers['Cache-Control'] = 'public, max-age=3600'
    return response


@pwa_bp.route('/sw.js')
def service_worker():
    """Served from the site root so it controls every page (a worker under /static/ would only see /static/)."""
    path = os.path.join(current_app.static_folder, 'js', 'sw.js')
    with open(path, encoding='utf-8') as fh:
        body = fh.read()
    response = current_app.response_class(body, mimetype='application/javascript')
    response.headers['Cache-Control'] = 'no-cache'          # browsers must see a new version right after a deploy
    response.headers['Service-Worker-Allowed'] = '/'
    return response


@pwa_bp.route('/offline')
def offline():
    return render_template('offline.html')


@pwa_bp.route('/app')
@login_required
def app_page():
    return render_template('app.html', title='Phone app', push_key=push.public_key(),
                           devices=push.count_for(current_user))


def _json_body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@pwa_bp.route('/push/subscribe', methods=['POST'])
@login_required
def subscribe():
    try:
        push.save_subscription(current_user, _json_body().get('subscription'), request.headers.get('User-Agent'))
    except push.PushError as e:
        db.session.rollback()
        return jsonify(ok=False, error=str(e)), 400
    db.session.commit()
    return jsonify(ok=True, devices=push.count_for(current_user))


@pwa_bp.route('/push/unsubscribe', methods=['POST'])
@login_required
def unsubscribe():
    push.remove_subscription(current_user, _json_body().get('endpoint'))
    db.session.commit()
    return jsonify(ok=True, devices=push.count_for(current_user))


@pwa_bp.route('/push/test', methods=['POST'])
@login_required
def test():
    from core.ratelimit import too_many
    if too_many('push-test', str(current_user.id), 5, 600):
        return jsonify(ok=False, error='Please wait a few minutes before sending another test.'), 429
    sent = push.send_to_user(current_user.id, 'Cell Vault notifications work',
                             'You will get culture observation reminders here.', url_for('pwa.app_page'), tag='test')
    if not sent:
        return jsonify(ok=False, error='No device accepted the test. Turn notifications off and on again on this device.'), 400
    return jsonify(ok=True, sent=sent)

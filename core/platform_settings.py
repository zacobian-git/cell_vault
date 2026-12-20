"""Platform-wide settings a super admin can change without a deploy: prices, trial, feature switches,
sign-ups, maintenance mode and the announcement bar.

Only values that were changed have a row. They are read once per request.
"""
import copy
import json

from flask import current_app, g, has_request_context
from sqlalchemy.exc import SQLAlchemyError

from core.db import db

DEFAULTS = {
    'prices': {},                 # changes to core.plans.PRICES, same shape
    'trial_enabled': True,
    'trial_days': 30,
    'bench_cell_lines': 2,
    'features_off': [],           # switched off for everyone
    'signups_open': True,
    'maintenance': False,
    'maintenance_message': '',
    'announcement': '',
    'announcement_level': 'info',
    'community_blocked_words': [],   # added to core.community_filter.BLOCKED_WORDS
    'community_review_words': [],    # added to core.community_filter.REVIEW_WORDS
}


def _load():
    from models import PlatformSetting
    try:
        return {row.key: json.loads(row.value) for row in PlatformSetting.query.all()}
    except SQLAlchemyError as e:          # database not reachable: the public pages still work, on defaults
        current_app.logger.error('Platform settings could not be read, using defaults: %s', e)
        db.session.rollback()
        return {}


def setting(key):
    if has_request_context():
        if 'platform_settings' not in g:
            g.platform_settings = _load()
        saved = g.platform_settings
    else:
        saved = _load()
    return copy.deepcopy(saved.get(key, DEFAULTS[key]))


def save_settings(values):
    """Store settings; the caller commits."""
    from models import PlatformSetting
    for key, value in values.items():
        if key not in DEFAULTS:
            raise KeyError(key)
        row = db.session.get(PlatformSetting, key)
        if row is None:
            row = PlatformSetting(key=key)
            db.session.add(row)
        row.value = json.dumps(value)
    if has_request_context():
        g.pop('platform_settings', None)

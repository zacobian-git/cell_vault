"""Checks from the December 2026 audit: long input, redirects, error pages, indexes and double clicks.

The long-input tests matter most on PostgreSQL, where a value longer than its column is an error
(SQLite stores it anyway). Run them there with TEST_DATABASE_URL=postgresql://... python -m pytest
"""
from models import CellLine, CommunityLine, CommunityPost, CommunityVote, Culture, Document, TeamNotification

LONG = 'x' * 400


def _cell_line(owner, **extra):
    data = dict(name='HeLa', source='ATCC', species='human', cell_type='epithelial', passage_number=5,
                contamination_status='not_tested', user_id=owner.id)
    data.update(extra)
    line = CellLine(**data)
    from core.db import db
    db.session.add(line)
    db.session.commit()
    return line


# ---- Long input is refused with a message, never a server error -------------------------------

def test_new_cell_line_with_too_long_name_shows_a_form_error(client, helpers):
    user = helpers.user(plan='lab')
    helpers.sign_in(client, user)
    r = client.post('/cell_line/new', data={'name': LONG, 'source': 'ATCC', 'species': 'human', 'cell_type': 'epi',
                                            'passage_number': '3', 'contamination_status': 'not_tested'})
    assert r.status_code == 200
    assert b'at most 100' in r.data or b'longer than 100' in r.data
    assert CellLine.query.count() == 0


def test_edit_cell_line_with_too_long_fields_shows_a_form_error(client, helpers):
    user = helpers.user(plan='lab')
    line = _cell_line(user)
    helpers.sign_in(client, user)
    r = client.post(f'/cell_line/{line.id}/edit', data={'name': 'HeLa', 'source': LONG, 'species': 'human',
                                                       'cell_type': 'epi', 'passage_number': '3',
                                                       'contamination_status': 'not_tested', 'growth_medium': LONG,
                                                       'doubling_time': LONG})
    assert r.status_code == 200
    assert helpers.fresh(CellLine, line.id).source == 'ATCC'


def test_document_with_too_long_title_shows_a_form_error(client, helpers):
    user = helpers.user(plan='lab')
    line = _cell_line(user)
    helpers.sign_in(client, user)
    r = client.post(f'/cell_line/{line.id}/document/new', data={'title': LONG, 'document_type': 'other'})
    assert r.status_code == 200
    assert Document.query.count() == 0


def test_document_with_a_very_long_file_name_is_stored(client, helpers, tmp_path, app):
    import io
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    user = helpers.user(plan='lab')
    line = _cell_line(user)
    helpers.sign_in(client, user)
    r = client.post(f'/cell_line/{line.id}/document/new', content_type='multipart/form-data',
                    data={'title': 'STR', 'document_type': 'str_auth',
                          'file': (io.BytesIO(b'%PDF-1.4 test'), 'a' * 300 + '.pdf')})
    assert r.status_code == 302
    doc = Document.query.one()
    assert len(doc.file_path) <= 255 and doc.file_path.endswith('.pdf')


def test_culture_with_too_long_fields_shows_a_form_error(client, helpers):
    user = helpers.user(plan='lab')
    line = _cell_line(user)
    helpers.sign_in(client, user)
    r = client.post('/culture/new', data={'cell_line_id': str(line.id), 'start_date': '2026-12-01T10:00', 'media_composition': 'DMEM',
                                          'seeding_density': LONG, 'flask_type': LONG, 'flask_size': LONG,
                                          'co2_conditions': '5%', 'temperature': '37', 'passage_number': '4'})
    assert r.status_code == 200
    assert Culture.query.count() == 0


# ---- Redirects stay on this site ---------------------------------------------------------------

def test_notification_links_do_not_redirect_off_site(client, helpers):
    from core.db import db
    user = helpers.user()
    note = TeamNotification(user_id=user.id, message='hello')
    db.session.add(note)
    db.session.commit()
    helpers.sign_in(client, user)
    r = client.get(f'/team/notifications/mark-read/{note.id}?next=https://evil.example/phish')
    assert r.status_code == 302 and 'evil.example' not in r.headers['Location']
    r = client.get('/team/notifications/mark-all-read?next=//evil.example')
    assert r.status_code == 302 and 'evil.example' not in r.headers['Location']
    r = client.get(f'/team/notifications/mark-read/{note.id}', headers={'Referer': 'https://evil.example/'})
    assert 'evil.example' not in r.headers['Location']


# ---- Friendly error pages ----------------------------------------------------------------------

def test_missing_page_uses_the_cell_vault_error_page(client):
    r = client.get('/this-page-does-not-exist')
    assert r.status_code == 404
    assert b'Cell Vault' in r.data and b'Werkzeug' not in r.data and b'<h1>Not Found</h1>' not in r.data


def test_api_404_is_json(client):
    r = client.get('/api/nothing-here')
    assert r.status_code == 404 and r.is_json


def test_wrong_method_uses_the_error_page(client):
    r = client.get('/logout')
    assert r.status_code == 405 and b'Cell Vault' in r.data


def test_expired_form_token_sends_the_user_back_with_a_message(client, app):
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        r = client.post('/login', data={'email': 'a@b.org', 'password': 'x'})
    finally:
        app.config['WTF_CSRF_ENABLED'] = False
    assert r.status_code in (302, 400)
    assert b'CSRF token' not in r.data
    if r.status_code == 400:
        assert b'Cell Vault' in r.data


# ---- Search treats % and _ as plain text --------------------------------------------------------

def test_search_percent_is_not_a_wildcard(client, helpers):
    user = helpers.user()
    _cell_line(user, name='HeLa')
    helpers.sign_in(client, user)
    r = client.get('/search?query=%25')
    assert b'HeLa' not in r.data


# ---- Indexes on the columns every page filters by ---------------------------------------------

def test_hot_foreign_keys_are_indexed(app):
    from core.db import db
    inspector = db.inspect(db.engine)
    wanted = {'cell_line': 'user_id', 'storage_location': 'cell_line_id', 'batch': 'cell_line_id',
              'usage_log': 'cell_line_id', 'team_notification': 'user_id', 'culture_observation': 'culture_id',
              'workspace_member': 'user_id'}
    for table, column in wanted.items():
        indexed = {c for ix in inspector.get_indexes(table) for c in ix['column_names']}
        assert column in indexed, f'{table}.{column} has no index'


# ---- A double-clicked vote does not crash ------------------------------------------------------

def test_vote_that_loses_a_race_is_not_a_server_error(client, helpers, monkeypatch):
    from core import community as cm
    from core.db import db
    from datetime import datetime
    from models import PublicProfile
    author, voter = helpers.user(), helpers.user()
    for u in (author, voter):
        db.session.add(PublicProfile(user_id=u.id, display_name=u.username, guidelines_accepted_at=datetime.utcnow()))
    line = CommunityLine.query.first() or CommunityLine(slug='hela', name='HeLa')
    db.session.add(line)
    db.session.flush()
    post = CommunityPost(kind='tip', line_id=line.id, author_id=author.id, body='Split at 80% confluence.')
    db.session.add(post)
    db.session.commit()
    # Simulate the other click winning: the vote row appears between our check and our insert
    real_query = CommunityVote.query

    class Racing:
        def filter_by(self, **kw):
            class Empty:
                def first(self_inner):
                    return None
            return Empty()
    monkeypatch.setattr(CommunityVote, 'query', Racing())
    db.session.add(CommunityVote(user_id=voter.id, post_id=post.id, value=1))
    db.session.commit()
    helpers.sign_in(client, voter)
    r = client.post(f'/community/post/{post.id}/vote', data={'value': 'up'})
    monkeypatch.setattr(CommunityVote, 'query', real_query)
    assert r.status_code == 302
    assert CommunityVote.query.filter_by(post_id=post.id).count() == 1

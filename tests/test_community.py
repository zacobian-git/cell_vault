"""Community: line pages, questions and answers, tips, votes, reports and moderation (docs/COMMUNITY_PLAN.md)."""
from core import community as cm
from core.db import db
from models import AuditLog, CommunityLine, CommunityPost, PublicProfile, TeamNotification
from tests.test_logic_fixes import line


def _setup(helpers, plan=None, name='Priya Sharma', anonymous=False):
    cm.seed_lines()
    user = helpers.user(plan=plan)
    db.session.add(PublicProfile(user_id=user.id, display_name=name, institution=None if anonymous else 'Institute of Cell Biology',
                                 anonymous=anonymous))
    db.session.commit()
    return user


def _hela():
    return CommunityLine.query.filter_by(slug='hela').one()


def _question(author, title='Why do my HeLa detach unevenly?', body='They come off in sheets after 3 min of trypsin.'):
    post = cm.ask(author, title, body, 'passaging', _hela())
    db.session.commit()
    return post


def test_seeding_is_idempotent_and_aliases_match(app):
    assert cm.seed_lines() > 50
    assert cm.seed_lines() == 0
    index = cm.alias_index()
    assert cm.match_line('HEK-293', index).slug == 'hek293'
    assert cm.match_line('hek 293', index).slug == 'hek293'
    assert cm.match_line('HEK293T', index).slug == 'hek293t'          # a variant is its own line
    assert cm.match_line('RAW264.7', index).slug == 'raw-264-7'
    assert cm.match_line('My odd clone', index) is None


def test_feed_lists_only_the_lines_of_my_own_lab(client, helpers):
    me = _setup(helpers)
    stranger = helpers.user()
    line(me, 'Hela'), line(me, 'HEK-293'), line(stranger, 'A549')
    helpers.sign_in(client, me)
    html = client.get('/community/').get_data(as_text=True)
    side = html.split('Your lines', 1)[1].split('How you appear', 1)[0]
    assert '/community/lines/hela' in side and '/community/lines/hek293' in side
    assert '/community/lines/a549' not in side


def test_writing_needs_a_public_profile_first(client, helpers):
    cm.seed_lines()
    user = helpers.user()
    helpers.sign_in(client, user)
    r = client.get('/community/ask')
    assert r.status_code == 302 and '/community/profile' in r.headers['Location']
    r = client.post('/community/profile', data={'identity': 'anonymous', 'display_name': 'Researcher at a university lab',
                                                'institution': 'Hidden Univ', 'next': '/community/ask'})
    assert r.status_code == 302 and r.headers['Location'].endswith('/community/ask')
    prof = helpers.fresh(PublicProfile, user.id)
    assert prof.anonymous and prof.institution is None
    r = client.post('/community/ask', data={'title': 'Best freezing medium for HeLa?', 'body': 'We use 10% DMSO in FBS, is that enough?',
                                            'topic': 'freezing', 'line': 'hela'})
    assert r.status_code == 302
    post = CommunityPost.query.one()
    page = client.get(f'/community/q/{post.id}').get_data(as_text=True)
    assert 'Researcher at a university lab' in page
    assert user.email not in page and 'Hidden Univ' not in page


def test_public_name_cannot_hold_an_email(client, helpers):
    user = helpers.user()
    helpers.sign_in(client, user)
    client.post('/community/profile', data={'identity': 'named', 'display_name': 'me@example-lab.org', 'institution': ''})
    assert helpers.fresh(PublicProfile, user.id) is None


def test_answer_notifies_the_asker_and_only_the_asker_can_accept(client, helpers):
    asker, helper = _setup(helpers), _setup(helpers, name='Ravi Kumar')
    q = _question(asker)
    helpers.sign_in(client, helper)
    client.post(f'/community/q/{q.id}/answer', data={'body': 'Try 0.05% trypsin and tap the flask gently.'})
    answer = CommunityPost.query.filter_by(kind='answer').one()
    assert TeamNotification.query.filter_by(user_id=asker.id).count() == 1
    client.post(f'/community/post/{answer.id}/accept')
    assert helpers.fresh(CommunityPost, q.id).accepted_answer_id is None
    helpers.sign_in(client, asker)
    client.post(f'/community/post/{answer.id}/accept')
    assert helpers.fresh(CommunityPost, q.id).accepted_answer_id == answer.id
    assert 'Accepted answer' in client.get(f'/community/q/{q.id}').get_data(as_text=True)
    assert cm.helpful_count(helper.id) == 2


def test_votes_toggle_and_no_one_votes_for_themselves(client, helpers):
    author, voter = _setup(helpers), _setup(helpers, name='Anita')
    q = _question(author)
    helpers.sign_in(client, author)
    client.post(f'/community/post/{q.id}/vote', data={'value': 'up'})
    assert helpers.fresh(CommunityPost, q.id).score == 0
    helpers.sign_in(client, voter)
    client.post(f'/community/post/{q.id}/vote', data={'value': 'up'})
    assert helpers.fresh(CommunityPost, q.id).score == 1
    client.post(f'/community/post/{q.id}/vote', data={'value': 'down'})
    assert helpers.fresh(CommunityPost, q.id).score == -1
    client.post(f'/community/post/{q.id}/vote', data={'value': 'down'})        # same again takes it back
    assert helpers.fresh(CommunityPost, q.id).score == 0


def test_three_reports_hide_a_post_until_a_moderator_restores_it(client, helpers):
    author = _setup(helpers)
    q = _question(author)
    for i in range(3):
        helpers.sign_in(client, _setup(helpers, name=f'Reader {i}'))
        client.post(f'/community/post/{q.id}/report', data={'reason': 'Spam'})
    assert helpers.fresh(CommunityPost, q.id).hidden
    assert client.get(f'/community/q/{q.id}').status_code == 404
    helpers.sign_in(client, author)
    assert client.get('/superadmin/community').status_code == 404            # not for ordinary users
    admin = helpers.user(super_admin=True)
    helpers.sign_in(client, admin)
    page = client.get('/superadmin/community?view=hidden').get_data(as_text=True)
    assert 'Why do my HeLa detach unevenly?' in page and '3 open reports' in page
    client.post(f'/superadmin/community/post/{q.id}', data={'action': 'restore'})
    post = helpers.fresh(CommunityPost, q.id)
    assert not post.hidden and all(r.status == 'resolved' for r in post.reports)
    assert AuditLog.query.filter_by(action='community_restore').count() == 1


def test_moderator_hides_and_adds_a_line(client, helpers):
    author = _setup(helpers)
    q = _question(author)
    helpers.sign_in(client, helpers.user(super_admin=True))
    client.post(f'/superadmin/community/post/{q.id}', data={'action': 'hide', 'reason': 'Off topic'})
    assert helpers.fresh(CommunityPost, q.id).hidden_reason == 'Off topic'
    client.post('/superadmin/community/lines', data={'name': 'HEK293F', 'aliases': '293F', 'species': 'Human'})
    assert CommunityLine.query.filter_by(slug='hek293f').count() == 1
    client.post('/superadmin/community/lines', data={'name': 'Hela'})                    # already has a page
    assert CommunityLine.query.filter(db.func.lower(CommunityLine.name) == 'hela').count() == 1


def test_people_remove_only_their_own_posts(client, helpers):
    author, other = _setup(helpers), _setup(helpers, name='Other')
    q = _question(author)
    helpers.sign_in(client, other)
    client.post(f'/community/post/{q.id}/remove')
    assert not helpers.fresh(CommunityPost, q.id).hidden
    helpers.sign_in(client, author)
    client.post(f'/community/post/{q.id}/remove')
    assert helpers.fresh(CommunityPost, q.id).hidden


def test_text_is_escaped_and_only_safe_formatting_comes_back():
    html = str(cm.render_text('<script>alert(1)</script>\n**bold** and *it* `<b>x</b>`\n\n- one\n- two\n\n'
                              'see https://example.org/a?b=1&c=2. or javascript:alert(1)'))
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert '<strong>bold</strong>' in html and '<em>it</em>' in html and '<code>&lt;b&gt;x&lt;/b&gt;</code>' in html
    assert '<ul><li>one</li><li>two</li></ul>' in html
    assert 'href="https://example.org/a?b=1&amp;c=2"' in html and 'rel="nofollow ugc noopener"' in html
    assert 'href="javascript' not in html
    mixed = str(cm.render_text('Already tried:\n- trypsin\n- PBS'))
    assert mixed == '<p>Already tried:</p><ul><li>trypsin</li><li>PBS</li></ul>'
    assert cm.plain_text('They come off after **3 min**.\n- one') == 'They come off after 3 min. one'


def test_lab_counts_stay_hidden_below_the_floor(client, helpers):
    me = _setup(helpers)
    owners = [helpers.user() for _ in range(4)]
    for o in owners:
        line(o, 'HeLa')
    assert cm.labs_using(_hela()) is None
    line(me, 'hela')
    assert cm.labs_using(_hela()) == 5
    helpers.sign_in(client, me)
    assert 'Kept by 5 Cell Vault labs' in client.get('/community/lines/hela').get_data(as_text=True)


def test_tips_box_on_my_cell_line_needs_the_lab_plan(client, helpers):
    lab_user, bench_user, tipper = _setup(helpers, plan='lab'), _setup(helpers, name='Bench'), _setup(helpers, name='Tipper')
    cm.add_tip(tipper, _hela(), 'Never let HeLa go past 90% confluence.', 'passaging')
    db.session.commit()
    mine, theirs = line(lab_user, 'HeLa'), line(bench_user, 'HeLa')
    helpers.sign_in(client, lab_user)
    html = client.get(f'/cell_line/{mine.id}').get_data(as_text=True)
    assert 'Community tips for HeLa' in html and 'Never let HeLa go past 90% confluence.' in html
    helpers.sign_in(client, bench_user)
    html = client.get(f'/cell_line/{theirs.id}').get_data(as_text=True)
    assert 'Community tips for HeLa' in html and 'part of the Lab plan' in html
    assert 'Never let HeLa go past 90% confluence.' not in html


def test_pages_render_for_a_signed_in_user(client, helpers):
    me = _setup(helpers)
    q = _question(me)
    cm.add_tip(me, _hela(), 'Use pre-warmed medium.', 'media')
    db.session.commit()
    helpers.sign_in(client, me)
    for url in ('/community/', '/community/?show=unanswered', '/community/?q=trypsin', '/community/?topic=passaging',
                '/community/lines', '/community/lines?q=kidney', '/community/lines/hela',
                '/community/lines/hela?tab=questions', f'/community/q/{q.id}', '/community/ask', '/community/profile'):
        r = client.get(url)
        assert r.status_code == 200, url
    assert 'Why do my HeLa detach unevenly?' in client.get('/community/?q=sheets').get_data(as_text=True)
    assert 'Why do my HeLa detach unevenly?' not in client.get('/community/?q=mycoplasma').get_data(as_text=True)

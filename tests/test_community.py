"""Community: line pages, questions and answers, tips, votes, reports and moderation (docs/COMMUNITY_PLAN.md)."""
from datetime import datetime, timedelta

from core import community as cm
from core import community_filter as cf
from core.db import db
from models import AuditLog, CommunityLine, CommunityPost, CommunityStrike, PublicProfile, TeamNotification
from tests.test_logic_fixes import line


def _setup(helpers, plan=None, name='Priya Sharma', anonymous=False):
    cm.seed_lines()
    user = helpers.user(plan=plan)
    db.session.add(PublicProfile(user_id=user.id, display_name=name, institution=None if anonymous else 'Institute of Cell Biology',
                                 anonymous=anonymous, guidelines_accepted_at=datetime.utcnow()))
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
    assert r.status_code == 200 and helpers.fresh(PublicProfile, user.id) is None     # guidelines not accepted
    r = client.post('/community/profile', data={'identity': 'anonymous', 'display_name': 'Researcher at a university lab',
                                                'institution': 'Hidden Univ', 'next': '/community/ask', 'guidelines': 'yes'})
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
    for name in ('me@example-lab.org', 'Chutiya Lab', 'f u c k'):
        client.post('/community/profile', data={'identity': 'named', 'display_name': name, 'institution': '', 'guidelines': 'yes'})
        assert helpers.fresh(PublicProfile, user.id) is None, name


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


# ---------------------------------------------------------------------------
# Guidelines, word filter, blocking and strikes
# ---------------------------------------------------------------------------

def test_word_filter_catches_disguised_abuse_but_not_lab_words(app):
    for text in ('f u c k this', 'fuuuuck', 'F.U.C.K', 'sh1t protocol', 'you are a chutiya', 'bhenchod',
                 'तुम चूतिया हो', 'what a motherfucking mess'):
        assert cf.check(text).action == 'block', text
    for text in ('Passage HeLa at 80%, never above P30.', 'MC-38 and A549 in the assay, Lund University protocol',
                 'BC subtype cells', 'Scunthorpe class', 'I used A, B and C', '2-3 million cells/ml, 1500 rpm, 5% CO2',
                 'Lot 12345, catalog 30-2003'):
        assert cf.check(text).action == 'ok', text


def test_word_filter_refuses_contacts_and_shouting_and_holds_sales_talk(app):
    assert cf.check('Call me on +91 98765 43210').action == 'block'
    assert cf.check('write to someone@example-lab.org').action == 'block'
    assert cf.check('WHY ARE ALL MY CELLS DYING AFTER THAWING THEM TODAY').action == 'block'
    assert cf.check(' '.join(['https://a.org/x'] * 4)).action == 'block'
    assert cf.check('Join our whatsapp group for reagents').action == 'review'
    assert cf.check('Best price, buy now!').action == 'review'


def test_super_admin_words_apply_without_a_deploy(app):
    from core.platform_settings import save_settings
    assert cf.check('this zorblax line').action == 'ok'
    save_settings({'community_blocked_words': ['zorblax'], 'community_review_words': ['fooreagent']})
    db.session.commit()
    assert cf.check('this zorblax line').action == 'block'
    assert cf.check('try fooreagent').action == 'review'


def test_abusive_post_is_refused_and_sales_post_waits_for_review(client, helpers):
    me = _setup(helpers)
    helpers.sign_in(client, me)
    client.post('/community/ask', data={'title': 'Why are these HeLa so shitty?', 'body': 'They keep dying after thaw, any idea?',
                                        'topic': 'freezing', 'line': 'hela'})
    assert CommunityPost.query.count() == 0
    client.post('/community/lines/hela/tip', data={'body': 'Cheap FBS, contact me on whatsapp for the best price', 'topic': 'media'})
    tip = CommunityPost.query.one()
    assert tip.pending and tip.hidden
    assert 'Cheap FBS' not in client.get('/community/lines/hela').get_data(as_text=True)
    helpers.sign_in(client, helpers.user(super_admin=True))
    assert 'Cheap FBS' in client.get('/superadmin/community?view=pending').get_data(as_text=True)
    client.post(f'/superadmin/community/post/{tip.id}', data={'action': 'restore'})
    tip = helpers.fresh(CommunityPost, tip.id)
    assert not tip.pending and not tip.hidden


def test_reviewed_answer_notifies_only_when_approved(client, helpers):
    asker, helper = _setup(helpers), _setup(helpers, name='Ravi')
    q = _question(asker)
    helpers.sign_in(client, helper)
    client.post(f'/community/q/{q.id}/answer', data={'body': 'Buy now from my shop, best price.'})
    ans = CommunityPost.query.filter_by(kind='answer').one()
    assert ans.pending and TeamNotification.query.filter_by(user_id=asker.id).count() == 0
    helpers.sign_in(client, helpers.user(super_admin=True))
    client.post(f'/superadmin/community/post/{ans.id}', data={'action': 'restore'})
    assert TeamNotification.query.filter_by(user_id=asker.id).count() == 1


def test_repeated_refused_posts_mute_for_a_day(client, helpers):
    me = _setup(helpers)
    helpers.sign_in(client, me)
    for _ in range(cm.BLOCKED_TRIES + 1):
        client.post('/community/lines/hela/tip', data={'body': 'this is fucking useless', 'topic': 'other'})
    prof = helpers.fresh(PublicProfile, me.id)
    assert prof.muted_until and prof.muted_until > datetime.utcnow()
    client.post('/community/lines/hela/tip', data={'body': 'A perfectly fine tip about passaging.', 'topic': 'other'})
    assert CommunityPost.query.count() == 0
    assert 'You cannot post in Community until' in client.get('/community/lines/hela', follow_redirects=True).get_data(as_text=True)


def test_duplicate_posts_are_refused(client, helpers):
    me = _setup(helpers)
    helpers.sign_in(client, me)
    for _ in range(2):
        client.post('/community/lines/hela/tip', data={'body': 'Warm the medium to 37 C before use.', 'topic': 'media'})
    assert CommunityPost.query.count() == 1


def test_strikes_tell_the_author_and_three_mute_them(client, helpers):
    author = _setup(helpers)
    admin = helpers.user(super_admin=True)
    posts = []
    for i in range(cm.STRIKES_TO_MUTE):
        posts.append(cm.add_tip(author, _hela(), f'Tip number {i} that turned out rude.', 'other'))
    db.session.commit()
    helpers.sign_in(client, admin)
    for p in posts:
        client.post(f'/superadmin/community/post/{p.id}', data={'action': 'hide', 'reason': 'Rude', 'strike': '1'})
    assert CommunityStrike.query.filter_by(user_id=author.id).count() == cm.STRIKES_TO_MUTE
    prof = helpers.fresh(PublicProfile, author.id)
    assert prof.muted_until > datetime.utcnow() + timedelta(days=29)
    notes = [n.message for n in TeamNotification.query.filter_by(user_id=author.id)]
    assert any('strike 1 of 3' in n for n in notes) and any('cannot post for 30 days' in n for n in notes)
    client.post(f'/superadmin/community/user/{author.id}/mute', data={'action': 'unmute'})
    assert helpers.fresh(PublicProfile, author.id).muted_until is None


def test_moderator_can_mute_by_hand_with_a_reason(client, helpers):
    author = _setup(helpers)
    _question(author)
    helpers.sign_in(client, helpers.user(super_admin=True))
    client.post(f'/superadmin/community/user/{author.id}/mute', data={'days': '7', 'reason': ''})
    assert helpers.fresh(PublicProfile, author.id).muted_until is None            # a reason is required
    client.post(f'/superadmin/community/user/{author.id}/mute', data={'days': '7', 'reason': 'Repeated ads'})
    assert helpers.fresh(PublicProfile, author.id).mute_reason == 'Repeated ads'
    assert AuditLog.query.filter_by(action='community_mute').count() == 1


def test_blocking_hides_a_person_for_me_only(client, helpers):
    me, rude, other = _setup(helpers), _setup(helpers, name='Rude Person'), _setup(helpers, name='Other')
    q = _question(rude, title='A question from the rude person?')
    cm.add_tip(rude, _hela(), 'Tip from the rude person here.', 'other')
    db.session.commit()
    helpers.sign_in(client, me)
    client.post(f'/community/post/{q.id}/block')
    assert 'A question from the rude person?' not in client.get('/community/').get_data(as_text=True)
    assert 'Tip from the rude person here.' not in client.get('/community/lines/hela').get_data(as_text=True)
    assert 'Rude Person' in client.get('/community/profile').get_data(as_text=True)
    helpers.sign_in(client, other)
    assert 'A question from the rude person?' in client.get('/community/').get_data(as_text=True)
    helpers.sign_in(client, me)
    client.post(f'/community/unblock/{rude.id}')
    assert 'A question from the rude person?' in client.get('/community/').get_data(as_text=True)


def test_blocked_person_answers_do_not_notify_me(client, helpers):
    me, rude = _setup(helpers), _setup(helpers, name='Rude')
    q = _question(me)
    a = cm.answer(rude, q, 'First answer from rude.')
    db.session.commit()
    helpers.sign_in(client, me)
    client.post(f'/community/post/{a.id}/block')
    before = TeamNotification.query.filter_by(user_id=me.id).count()
    cm.answer(rude, q, 'Second answer from rude.')
    db.session.commit()
    assert TeamNotification.query.filter_by(user_id=me.id).count() == before


def test_report_reasons_and_guidelines_page(client, helpers):
    author, reader = _setup(helpers), _setup(helpers, name='Reader')
    q = _question(author)
    helpers.sign_in(client, reader)
    client.post(f'/community/post/{q.id}/report', data={'category': 'personal_data', 'reason': 'Has a patient name'})
    from models import CommunityReport
    assert CommunityReport.query.one().reason == 'Patient or personal data: Has a patient name'
    html = client.get('/community/guidelines').get_data(as_text=True)
    assert 'No abuse, insults, slurs or harassment' in html and 'Strikes.' in html

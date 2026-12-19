"""Help and feedback pages: signed-in users only; feedback is answered from the super admin console."""
from core.db import db
from models import AuditLog, Feedback, TeamNotification


def test_help_and_feedback_need_sign_in(client):
    for url in ('/help', '/feedback'):
        r = client.get(url)
        assert r.status_code == 302 and '/login' in r.headers['Location']
    assert client.post('/feedback', data={'subject': 'x', 'message': 'long enough message'}).status_code == 302
    assert Feedback.query.count() == 0


def test_signed_in_user_sees_help_and_sends_feedback(client, helpers):
    user = helpers.user()
    helpers.sign_in(client, user)
    page = client.get('/help').get_data(as_text=True)
    assert 'How can we' in page and 'observation reminders' in page
    assert client.get('/feedback?category=bug&from=/culture/').status_code == 200

    r = client.post('/feedback', data=dict(category='bug', subject='Chart is empty', message='The growth chart shows nothing.',
                                           rating='4', page='/culture/3'))
    assert r.status_code == 302
    fb = Feedback.query.one()
    assert (fb.user_id, fb.category, fb.rating, fb.page, fb.status) == (user.id, 'bug', 4, '/culture/3', 'new')
    assert 'Chart is empty' in client.get('/feedback').get_data(as_text=True)


def test_feedback_is_validated(client, helpers):
    helpers.sign_in(client, helpers.user())
    client.post('/feedback', data=dict(category='idea', subject='', message='A message that is long enough'))
    client.post('/feedback', data=dict(category='idea', subject='Hi', message='short'))
    assert Feedback.query.count() == 0
    client.post('/feedback', data=dict(category='nonsense', subject='Hi', message='Long enough message here',
                                       rating='9', page='https://evil.example'))
    fb = Feedback.query.one()
    assert (fb.category, fb.rating, fb.page) == ('other', None, None)


def test_users_only_see_their_own_feedback(client, helpers):
    a, b = helpers.user(), helpers.user()
    db.session.add(Feedback(user_id=a.id, subject='Secret of A', message='Only A should see this'))
    db.session.commit()
    helpers.sign_in(client, b)
    assert 'Secret of A' not in client.get('/feedback').get_data(as_text=True)


def test_super_admin_replies_and_user_is_told(client, helpers):
    admin, user = helpers.user(super_admin=True), helpers.user()
    fb = Feedback(user_id=user.id, category='question', subject='How to export?', message='Where is CSV export?')
    db.session.add(fb)
    db.session.commit()

    helpers.sign_in(client, user)
    assert client.get('/superadmin/feedback').status_code == 404          # not for customers

    admin_client = client.application.test_client()
    helpers.sign_in(admin_client, admin)
    assert 'How to export?' in admin_client.get('/superadmin/feedback').get_data(as_text=True)
    r = admin_client.post(f'/superadmin/feedback/{fb.id}', data=dict(status='resolved', reply='Cell lines page, Export button.'))
    assert r.status_code == 302
    fb = helpers.fresh(Feedback, fb.id)
    assert fb.status == 'resolved' and fb.reply.startswith('Cell lines page') and fb.replied_by == admin.id
    assert TeamNotification.query.filter_by(user_id=user.id).count() == 1
    assert AuditLog.query.filter_by(action='feedback_update').count() == 1
    assert 'Cell lines page, Export button.' in client.get('/feedback').get_data(as_text=True)
    assert 'No feedback here' in admin_client.get('/superadmin/feedback').get_data(as_text=True)   # open filter hides resolved

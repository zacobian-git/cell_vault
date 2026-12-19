"""Culture start date, growth forecast on the culture page, next observation and its email reminder."""
from datetime import datetime, timedelta

import pytest

from core.db import db
from core.growth import culture_forecast, parse_doubling_hours, suggest_next_observation
from core.reminders import send_culture_reminders
from models import CellLine, Culture, CultureObservation

NOW = datetime(2026, 12, 19, 7, 0)


def make_line(owner, doubling=None):
    line = CellLine(name='HeLa', source='ATCC', species='human', cell_type='epithelial', passage_number=3,
                    contamination_status='negative', user_id=owner.id, doubling_time=doubling)
    db.session.add(line)
    db.session.commit()
    return line


def make_culture(owner, line, start, seed='1e5', **kw):
    c = Culture(cell_line_id=line.id, start_date=start, seeding_density=seed, flask_type='T-flask', flask_size='T25',
                media_composition='DMEM', co2_conditions='5%', temperature='37', user_id=owner.id, **kw)
    db.session.add(c)
    db.session.commit()
    return c


def observe(culture, owner, hours, count=None, confluency=None):
    db.session.add(CultureObservation(culture_id=culture.id, user_id=owner.id, cell_count=count, confluency=confluency,
                                      observation_date=culture.start_date + timedelta(hours=hours)))
    db.session.commit()


@pytest.mark.parametrize('text, hours', [('24 h', 24), ('~36 hours', 36), ('20-24h', 22), ('1.5 days', 36), ('', None), ('fast', None)])
def test_parse_doubling_hours(text, hours):
    assert parse_doubling_hours(text) == hours


def test_forecast_projects_to_next_observation_and_checks_past_predictions(app, helpers):
    owner = helpers.user(plan='lab')
    start = NOW - timedelta(hours=72)
    c = make_culture(owner, make_line(owner), start, seed='1e5', next_observation=start + timedelta(hours=96))
    observe(c, owner, 24, count='2e5', confluency='20%')
    observe(c, owner, 48, count='4e5', confluency='35%')
    observe(c, owner, 72, count='8e5', confluency='55%')
    fc = culture_forecast(c, now=NOW)
    assert fc['source'] == 'this culture'
    assert fc['doubling'] == pytest.approx(24, rel=1e-6)
    assert fc['at_next']['count'] == pytest.approx(1.6e6, rel=1e-6)          # one more doubling by 96 h
    assert 55 < fc['at_next']['confluency'] < 100
    counts = [x for x in fc['checks'] if x['metric'] == 'count']
    assert counts and all(abs(x['error']) < 1 for x in counts)               # perfect doubling: forecasts were right
    assert fc['reach'] and not fc['reach']['already'] and fc['reach']['date'] > c.start_date + timedelta(hours=72)
    assert NOW + timedelta(hours=12) <= suggest_next_observation(c, fc, NOW) <= NOW + timedelta(days=3)


def test_forecast_falls_back_to_the_doubling_time_on_the_line(app, helpers):
    from core.reminders import fallback_doubling
    owner = helpers.user(plan='lab')
    line = make_line(owner, doubling='30 h')
    c = make_culture(owner, line, NOW - timedelta(hours=10), seed='1e5', next_observation=NOW + timedelta(hours=20))
    fc = culture_forecast(c, fallback_doubling(c), now=NOW)
    assert fc['source'] == 'recorded on the cell line' and fc['doubling'] == 30
    assert fc['at_next']['count'] == pytest.approx(2e5, rel=1e-6)            # 30 h after seeding


def test_new_culture_takes_start_date_and_first_observation(client, helpers):
    owner = helpers.user(plan='lab')
    line = make_line(owner)
    helpers.sign_in(client, owner)
    r = client.post('/culture/new', data=dict(
        cell_line_id=line.id, start_date='2026-12-15T09:30', seeding_density='2e5', flask_type='T-flask', flask_size='T75',
        media_composition='DMEM', co2_conditions='5%', temperature='37', next_observation='2026-12-16T09:30',
        reminder_email='y'))
    assert r.status_code == 302
    c = Culture.query.one()
    assert c.start_date == datetime(2026, 12, 15, 9, 30)
    assert c.next_observation == datetime(2026, 12, 16, 9, 30) and c.reminder_email


def test_observation_moves_the_schedule_and_rearms_the_reminder(client, helpers):
    owner = helpers.user(plan='lab')
    c = make_culture(owner, make_line(owner), NOW - timedelta(days=1), next_observation=NOW,
                     reminder_sent_for=NOW)
    helpers.sign_in(client, owner)
    r = client.post(f'/culture/{c.id}/observation/new', data=dict(
        observation_date=NOW.strftime('%Y-%m-%dT%H:%M'), cell_count='3e5', next_observation='2026-12-20T10:00', reminder_email='y'))
    assert r.status_code == 302
    c = helpers.fresh(Culture, c.id)
    assert c.next_observation == datetime(2026, 12, 20, 10, 0) and c.reminder_sent_for is None


def test_culture_page_shows_growth_curve_and_cell_line_page_no_longer_does(client, helpers):
    owner = helpers.user(plan='lab')
    line = make_line(owner)
    c = make_culture(owner, line, datetime.utcnow() - timedelta(hours=48), next_observation=datetime.utcnow() + timedelta(hours=24))
    observe(c, owner, 24, count='2e5', confluency='30%')
    observe(c, owner, 40, count='3.5e5', confluency='45%')
    helpers.sign_in(client, owner)
    page = client.get(f'/culture/{c.id}').get_data(as_text=True)
    assert 'cultureGrowth' in page and 'Forecast at next observation' in page and 'Predicted vs real' in page
    assert 'data-bs-target="#growth"' not in client.get(f'/cell_line/{line.id}').get_data(as_text=True)
    assert client.get(f'/culture/{c.id}/observation/new').status_code == 200
    assert client.get(f'/culture/{c.id}/edit').status_code == 200
    assert client.get('/culture/').status_code == 200


def test_schedule_form_on_culture_page(client, helpers):
    owner = helpers.user(plan='lab')
    c = make_culture(owner, make_line(owner), NOW - timedelta(days=1))
    helpers.sign_in(client, owner)
    client.post(f'/culture/{c.id}/schedule', data=dict(next_observation='2026-12-21T08:00'))
    c = helpers.fresh(Culture, c.id)
    assert c.next_observation == datetime(2026, 12, 21, 8, 0) and c.reminder_email is False   # box left unticked
    client.post(f'/culture/{c.id}/schedule', data=dict(action='clear'))
    assert helpers.fresh(Culture, c.id).next_observation is None


def test_reminders_go_once_per_planned_observation(client, helpers, monkeypatch):
    owner = helpers.user(plan='lab')
    line = make_line(owner)
    due = make_culture(owner, line, NOW - timedelta(days=2), next_observation=NOW + timedelta(hours=3))
    later = make_culture(owner, line, NOW - timedelta(days=2), next_observation=NOW + timedelta(days=3))
    off = make_culture(owner, line, NOW - timedelta(days=2), next_observation=NOW + timedelta(hours=3), reminder_email=False)
    ended = make_culture(owner, line, NOW - timedelta(days=2), next_observation=NOW + timedelta(hours=3), is_active=False)
    sent = []
    monkeypatch.setattr('core.reminders.send_templated_email', lambda subject, to, *a, **k: sent.append((subject, to)) or True)
    with client.application.test_request_context():
        assert send_culture_reminders(now=NOW) == (1, 0)
        assert sent == [('Due: observe HeLa culture', owner.email)]
        assert send_culture_reminders(now=NOW) == (0, 0)                     # not twice
        due.next_observation = NOW + timedelta(hours=5)                       # rescheduled: reminds again
        db.session.commit()
        assert send_culture_reminders(now=NOW) == (1, 0)
    assert later.reminder_sent_for is None and off.reminder_sent_for is None and ended.reminder_sent_for is None


def test_reminder_endpoint_needs_the_cron_secret(client, app, helpers, monkeypatch):
    app.config['CRON_SECRET'] = 'cron-test-secret'
    try:
        assert client.get('/tasks/culture-reminders').status_code == 404
        assert client.get('/tasks/culture-reminders', headers={'Authorization': 'Bearer wrong'}).status_code == 404
        r = client.get('/tasks/culture-reminders', headers={'Authorization': 'Bearer cron-test-secret'})
        assert r.status_code == 200 and r.get_json()['sent'] == 0
    finally:
        app.config['CRON_SECRET'] = None

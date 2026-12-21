"""Email reminders for planned culture observations.

Nothing in the app runs on a timer, so something outside has to call send_culture_reminders():
- Vercel: the cron in vercel.json calls /tasks/culture-reminders once a day.
- Render or anywhere else: point an external cron (cron-job.org, GitHub Actions, a Render cron job) at
  /tasks/culture-reminders with the header "Authorization: Bearer <CRON_SECRET>", or run
  `flask --app app send-culture-reminders`.

Each planned observation gets one email. Changing the planned time arms a new reminder.
"""
from datetime import datetime, timedelta

from flask import current_app, url_for

from core import push
from core.helpers import external_url
from core.db import db
from core.email_utils import send_templated_email
from core.growth import culture_forecast, format_cells, growth_summary, parse_doubling_hours
from models import Culture, CultureObservation, User

DEFAULT_LEAD_HOURS = 18      # a daily run at 07:00 covers everything due until early the next morning
OVERDUE_HOURS = 48           # still remind about a look that was due up to two days ago


def schedule(culture, when, remind=None):
    """Set (or clear) a culture's next planned observation. A new time arms a fresh reminder."""
    if when != culture.next_observation:
        culture.reminder_sent_for = None
    culture.next_observation = when
    if remind is not None:
        culture.reminder_email = bool(remind)


def fallback_doubling(culture):
    """Doubling time to forecast with when this culture has too few counts: the line's other cultures,
    else the doubling time typed on the cell line. Returns (hours, source) or None."""
    others = [c for c in Culture.query.filter(Culture.cell_line_id == culture.cell_line_id, Culture.id != culture.id).all()]
    median = growth_summary(others)['median_doubling'] if others else None
    if median:
        return median, 'other cultures of this line'
    typed = parse_doubling_hours(culture.cell_line.doubling_time if culture.cell_line else None)
    if typed:
        return typed, 'recorded on the cell line'
    return None


def due_cultures(now=None, lead_hours=None):
    now = now or datetime.utcnow()
    lead = DEFAULT_LEAD_HOURS if lead_hours is None else lead_hours
    return Culture.query.filter(
        Culture.is_active.is_(True), Culture.reminder_email.is_(True),
        Culture.next_observation.isnot(None),
        Culture.next_observation <= now + timedelta(hours=lead),
        Culture.next_observation >= now - timedelta(hours=OVERDUE_HOURS),
        db.or_(Culture.reminder_sent_for.is_(None), Culture.reminder_sent_for != Culture.next_observation),
    ).all()


def recipients(culture):
    """The culture's owner, and whoever planned the observation (the author of the latest one)."""
    ids = {culture.user_id}
    last = CultureObservation.query.filter_by(culture_id=culture.id) \
        .order_by(CultureObservation.observation_date.desc()).first()
    if last:
        ids.add(last.user_id)
    users = User.query.filter(User.id.in_(ids)).all()
    return [u for u in users if u.email and not getattr(u, 'is_banned', False)]


def _send_one(culture, now):
    from core.plans import has_feature
    owner = db.session.get(User, culture.user_id)
    if not owner or not has_feature(owner, 'cultures'):
        return False
    name = culture.cell_line.name if culture.cell_line else 'Culture'
    flask = ' · '.join(x for x in (culture.flask_type, culture.flask_size) if x)
    when = culture.next_observation
    overdue = when < now
    day = (when - culture.start_date).days + 1
    lines = [f"{name}{f' ({flask})' if flask else ''} is due for its next observation "
             f"{'since' if overdue else 'on'} {when:%a %d %b %Y, %H:%M} (day {day} of the culture)."]
    try:
        fc = culture_forecast(culture, fallback_doubling(culture), now=now)
        at = fc['at_next']
        guess = []
        if at and at['count']:
            guess.append(f"about {format_cells(at['count'])} cells")
        if at and at['confluency'] is not None:
            guess.append(f"about {at['confluency']:.0f}% confluent")
        if guess:
            lines.append('Forecast from the growth so far: ' + ' and '.join(guess) + '. Log the real numbers to see how close it was.')
        if fc['reach'] and not fc['reach']['already']:
            lines.append(f"It should reach {fc['reach']['target']}% confluency around {fc['reach']['date']:%d %b, %H:%M}.")
    except Exception as e:  # a forecast is a nice-to-have; never let it block the reminder
        current_app.logger.warning('Forecast for culture %s failed: %s', culture.id, e)
    link = external_url('culture.new_observation', culture_id=culture.id)
    sent = False
    for user in recipients(culture):
        # Phone / browser notification for whoever turned them on (core/push.py); does nothing without VAPID keys
        sent |= push.send_to_user(user.id, f"{'Overdue' if overdue else 'Due'}: observe {name}",
                                  f"{'Was due' if overdue else 'Due'} {when:%a %d %b, %H:%M}"
                                  f"{f' · {flask}' if flask else ''}. Tap to log the observation.",
                                  url_for('culture.new_observation', culture_id=culture.id),
                                  tag=f'culture-{culture.id}') > 0
        sent |= send_templated_email(
            f"{'Overdue' if overdue else 'Due'}: observe {name} culture", user.email,
            f"Time to check {name}", lines, button=('Log the observation', link),
            footer='You get this because an observation was planned on this culture in Cell Vault. '
                   'Turn reminders off on the culture page.')
    return sent


def send_culture_reminders(now=None, lead_hours=None):
    """Email every reminder that is due. Returns (sent, failed)."""
    now = now or datetime.utcnow()
    sent = failed = 0
    for culture in due_cultures(now, lead_hours):
        ok = False
        try:
            ok = _send_one(culture, now)
        except Exception as e:
            current_app.logger.exception('Reminder for culture %s failed: %s', culture.id, e)
        if ok:
            culture.reminder_sent_for = culture.next_observation
            db.session.commit()
            sent += 1
        else:
            failed += 1
    return sent, failed

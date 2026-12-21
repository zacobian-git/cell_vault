"""User feedback: saving it, telling the team, and answering it."""
from datetime import datetime

from flask import current_app, url_for

from core.db import db
from core.helpers import external_url
from core.email_utils import send_templated_email
from models import Feedback, TeamNotification

CATEGORIES = {'bug': 'Something is broken', 'idea': 'Idea or feature request', 'question': 'Question', 'other': 'Other'}
STATUSES = {'new': 'New', 'in_progress': 'In progress', 'resolved': 'Resolved'}
SUBJECT_MAX, MESSAGE_MAX, REPLY_MAX = 150, 5000, 5000


class FeedbackError(ValueError):
    pass


def submit(user, category, subject, message, rating=None, page=None):
    category = category if category in CATEGORIES else 'other'
    subject = (subject or '').strip()[:SUBJECT_MAX]
    message = (message or '').strip()
    if not subject:
        raise FeedbackError('Add a short subject.')
    if len(message) < 10:
        raise FeedbackError('Tell us a little more (at least 10 characters).')
    if len(message) > MESSAGE_MAX:
        raise FeedbackError(f'Keep the message under {MESSAGE_MAX} characters.')
    try:
        rating = int(rating) if rating not in (None, '') else None
    except (TypeError, ValueError):
        rating = None
    if rating is not None and not 1 <= rating <= 5:
        rating = None
    page = (page or '').strip()[:255] or None
    if page and not page.startswith('/'):
        page = None                         # only our own paths
    fb = Feedback(user_id=user.id, category=category, subject=subject, message=message, rating=rating, page=page)
    db.session.add(fb)
    db.session.commit()
    _tell_team(fb, user)
    return fb


def _tell_team(fb, user):
    to = current_app.config.get('SUPPORT_EMAIL')
    if not to:
        return
    try:
        lines = [f"From: {user.full_name or user.username} <{user.email}>",
                 f"Type: {CATEGORIES[fb.category]}" + (f" · rating {fb.rating}/5" if fb.rating else ''),
                 f"Subject: {fb.subject}", fb.message]
        if fb.page:
            lines.append(f"Page: {fb.page}")
        send_templated_email(f"[Cell Vault feedback] {fb.subject}", to, 'New feedback', lines,
                             button=('Open in the console', external_url('superadmin.feedback_list')),
                             footer='Sent to the SUPPORT_EMAIL address set for this Cell Vault server.')
    except Exception as e:  # the feedback is saved; a failed email must not lose it or show an error
        current_app.logger.warning('Could not email feedback %s: %s', fb.id, e)


def answer(actor, fb, status, reply):
    """Change the status and/or send a reply. The user gets the reply in the app and by email."""
    from core.superadmin import audit
    status = status if status in STATUSES else fb.status
    reply = (reply or '').strip()[:REPLY_MAX]
    changed = {}
    if status != fb.status:
        changed['status'] = status
        fb.status = status
    if reply and reply != (fb.reply or ''):
        fb.reply, fb.replied_at, fb.replied_by = reply, datetime.utcnow(), actor.id
        changed['reply'] = reply
        db.session.add(TeamNotification(user_id=fb.user_id, message=f'Cell Vault replied to your feedback "{fb.subject}": {reply[:300]}'))
    if not changed:
        raise FeedbackError('Nothing changed.')
    audit('feedback_update', 'user', fb.user_id, actor, feedback_id=fb.id, **changed)
    db.session.commit()
    if 'reply' in changed and fb.user and fb.user.email:
        send_templated_email(f'Re: {fb.subject}', fb.user.email, 'We replied to your feedback',
                             [f'You wrote: "{fb.subject}"', reply],
                             button=('See your feedback', external_url('support.feedback')))
    return changed

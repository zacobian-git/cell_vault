"""Help and feedback pages. Signed-in users only."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from core.feedback import CATEGORIES, MESSAGE_MAX, STATUSES, SUBJECT_MAX, FeedbackError, submit
from core.helpers import is_safe_redirect
from core.ratelimit import too_many
from models import Feedback

support_bp = Blueprint('support', __name__)


@support_bp.route('/help')
@login_required
def help_page():
    return render_template('support/help.html', title='Help')


@support_bp.route('/feedback', methods=['GET', 'POST'])
@login_required
def feedback():
    form = {'category': request.args.get('category', 'idea'), 'subject': '', 'message': '', 'rating': '',
            'page': request.args.get('from', '')}
    if request.method == 'POST':
        form = {k: request.form.get(k, '') for k in ('category', 'subject', 'message', 'rating', 'page')}
        if too_many('feedback', str(current_user.id), 10, 3600):
            flash('That is a lot of feedback in one hour. Please try again a little later.', 'warning')
        else:
            try:
                submit(current_user, form['category'], form['subject'], form['message'], form['rating'], form['page'])
            except FeedbackError as e:
                flash(str(e), 'danger')
            else:
                flash('Thank you! Your feedback reached the Cell Vault team. Replies show up below and in your email.', 'success')
                return redirect(url_for('support.feedback'))
    if not is_safe_redirect(form.get('page')):
        form['page'] = ''
    mine = Feedback.query.filter_by(user_id=current_user.id).order_by(Feedback.created_at.desc()).limit(50).all()
    return render_template('support/feedback.html', title='Feedback', form=form, mine=mine, CATEGORIES=CATEGORIES,
                           STATUSES=STATUSES, SUBJECT_MAX=SUBJECT_MAX, MESSAGE_MAX=MESSAGE_MAX)

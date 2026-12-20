"""Community pages for signed-in users: the feed, cell line pages, questions, answers and tips.

Everyone can read, ask, answer, share tips and vote. Moderation lives in the super admin console.
"""
from functools import wraps

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from core import community as cm
from core.db import db
from core.helpers import is_safe_redirect, lab_user_ids
from core.ratelimit import too_many
from models import CommunityLine, CommunityPost

community_bp = Blueprint('community', __name__, url_prefix='/community')

PER_PAGE = 20
# (bucket, limit, seconds): how often one person may do each thing
LIMITS = {'question': (10, 3600), 'tip': (30, 3600), 'answer': (30, 3600), 'vote': (200, 3600), 'report': (20, 3600)}


def _limited(kind):
    limit, window = LIMITS[kind]
    if too_many('community_' + kind, str(current_user.id), limit, window):
        flash('That is a lot in a short time. Please wait a little and try again.', 'warning')
        return True
    return False


def needs_profile(view):
    """Before someone writes for the first time, they choose how they appear and accept the guidelines.
    A muted person can still read, but not write or vote."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        problem = cm.write_block(current_user)
        if problem in ('profile', 'guidelines'):
            flash('First choose how other people will see you in Community, and accept the guidelines.', 'info')
            return redirect(url_for('community.profile', next=request.full_path if request.method == 'GET' else request.referrer))
        if problem:
            flash(problem, 'warning')
            return _back(url_for('community.feed'))
        return view(*args, **kwargs)
    return wrapper


def _writer_context():
    problem = cm.write_block(current_user)
    return {'has_profile': problem is None, 'write_problem': problem}


def _back(default):
    target = request.form.get('next') or request.referrer
    return redirect(target if is_safe_redirect(target) else default)


def _post_or_404(post_id):
    post = db.session.get(CommunityPost, post_id)
    if post is None or post.hidden:
        abort(404)
    return post


def _line_or_404(slug):
    return CommunityLine.query.filter_by(slug=slug).first_or_404()


def _question_url(post):
    if post.kind == 'question':
        return url_for('community.question', post_id=post.id)
    if post.kind == 'answer':
        return url_for('community.question', post_id=post.parent_id, _anchor=f'post-{post.id}')
    return url_for('community.line_page', slug=post.line.slug, _anchor=f'post-{post.id}') if post.line else url_for('community.feed')


def _page_arg():
    value = request.args.get('page', '')
    return int(value) if value.isdigit() and int(value) > 0 else 1


@community_bp.app_context_processor
def _community_helpers():
    return {'community_text': cm.render_text, 'community_plain': cm.plain_text, 'COMMUNITY_TOPICS': cm.TOPICS,
            'REPORT_REASONS': cm.REPORT_REASONS}


WAITING = 'Thanks. Your {} will appear once a moderator has looked at it, usually within a day.'


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

@community_bp.route('/')
@login_required
def feed():
    text, topic = request.args.get('q', '').strip(), request.args.get('topic', '')
    show = request.args.get('show', 'latest')
    mine = cm.lines_for_user(lab_user_ids(current_user.id))
    page = cm.search_questions(text, topic, unanswered=show == 'unanswered', hide_authors=cm.blocked_ids(current_user)) \
        .paginate(page=_page_arg(), per_page=PER_PAGE, error_out=False)
    questions = page.items
    return render_template('community/feed.html', title='Community', mine=mine, new=cm.new_counts(mine),
                           page=page, questions=questions, answers=cm.answer_counts(questions),
                           profiles=cm.profiles_for(questions), label=cm.author_label, q=text, topic=topic, show=show,
                           **_writer_context())


@community_bp.route('/lines')
@login_required
def lines():
    text = request.args.get('q', '').strip()
    all_lines = CommunityLine.query.order_by(db.func.lower(CommunityLine.name)).all()
    if text:
        key = cm.normalise(text)
        all_lines = [l for l in all_lines if key in cm.normalise(l.name) or key in cm.normalise(l.aliases)
                     or text.lower() in (l.tissue or '').lower() or text.lower() in (l.species or '').lower()]
    mine = {l.id for l in cm.lines_for_user(lab_user_ids(current_user.id))}
    counts = dict(db.session.query(CommunityPost.line_id, db.func.count(CommunityPost.id))
                  .filter(CommunityPost.hidden.is_(False), CommunityPost.kind.in_(('question', 'tip')))
                  .group_by(CommunityPost.line_id).all())
    return render_template('community/lines.html', title='Cell line pages', lines=all_lines, mine=mine, counts=counts, q=text)


@community_bp.route('/lines/<slug>')
@login_required
def line_page(slug):
    line = _line_or_404(slug)
    tab = request.args.get('tab', 'tips')
    hidden_people = list(cm.blocked_ids(current_user))
    tips = cm.visible().filter(CommunityPost.kind == 'tip', CommunityPost.line_id == line.id,
                               CommunityPost.author_id.notin_(hidden_people)) \
        .order_by(CommunityPost.score.desc(), CommunityPost.created_at.desc()).all()
    questions = cm.search_questions(line=line, hide_authors=hidden_people).limit(100).all()
    posts = tips + questions
    keeps_it = line in cm.lines_for_user(lab_user_ids(current_user.id))
    return render_template('community/line.html', title=line.name, line=line, tab=tab, tips=tips, questions=questions,
                           answers=cm.answer_counts(questions), profiles=cm.profiles_for(posts), votes=cm.my_votes(current_user, tips),
                           label=cm.author_label, used_by=cm.labs_using(line), keeps_it=keeps_it,
                           floor=cm.SMALL_COUNT_FLOOR, **_writer_context())


@community_bp.route('/q/<int:post_id>')
@login_required
def question(post_id):
    post = _post_or_404(post_id)
    if post.kind != 'question':
        return redirect(_question_url(post))
    answers = cm.visible().filter(CommunityPost.parent_id == post.id,
                                  CommunityPost.author_id.notin_(list(cm.blocked_ids(current_user)))) \
        .order_by(CommunityPost.score.desc(), CommunityPost.created_at.asc()).all()
    answers.sort(key=lambda a: a.id != post.accepted_answer_id)          # the accepted answer first, rest keep order
    everything = [post] + answers
    return render_template('community/question.html', title=post.title, post=post, answers=answers,
                           profiles=cm.profiles_for(everything), votes=cm.my_votes(current_user, everything),
                           label=cm.author_label, **_writer_context())


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

@community_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    existing = cm.profile_of(current_user)
    nxt = request.values.get('next', '')
    nxt = nxt if is_safe_redirect(nxt) else ''
    form = ({'display_name': existing.display_name, 'institution': existing.institution or '', 'anonymous': existing.anonymous}
            if existing else cm.default_profile(current_user))
    if request.method == 'POST':
        form = {'display_name': request.form.get('display_name', ''), 'institution': request.form.get('institution', ''),
                'anonymous': request.form.get('identity') == 'anonymous'}
        try:
            cm.save_profile(current_user, accept_guidelines=request.form.get('guidelines') == 'yes', **form)
        except cm.CommunityError as e:
            flash(str(e), 'danger')
        else:
            db.session.commit()
            flash('Saved. This is how you appear in Community.', 'success')
            return redirect(nxt or url_for('community.feed'))
    return render_template('community/profile.html', title='Your public profile', form=form, existing=existing, next=nxt,
                           helpful=cm.helpful_count(current_user.id) if existing else 0,
                           needs_guidelines=not (existing and existing.guidelines_accepted_at),
                           muted=cm.muted(existing), strikes=cm.strike_count(current_user.id),
                           STRIKES=cm.STRIKES_TO_MUTE, blocked=cm.blocked_people(current_user))


@community_bp.route('/ask', methods=['GET', 'POST'])
@login_required
@needs_profile
def ask():
    all_lines = CommunityLine.query.order_by(db.func.lower(CommunityLine.name)).all()
    form = {'title': '', 'body': '', 'topic': request.args.get('topic', 'other'), 'line': request.args.get('line', '')}
    if request.method == 'POST':
        form = {k: request.form.get(k, '') for k in ('title', 'body', 'topic', 'line')}
        line = CommunityLine.query.filter_by(slug=form['line']).first() if form['line'] else None
        if not _limited('question'):
            try:
                post = cm.ask(current_user, form['title'], form['body'], form['topic'], line)
            except cm.CommunityError as e:
                flash(str(e), 'danger')
            else:
                db.session.commit()
                if post.pending:
                    flash(WAITING.format('question'), 'info')
                    return redirect(url_for('community.feed'))
                flash('Your question is up. You will get a notification when someone answers.', 'success')
                return redirect(url_for('community.question', post_id=post.id))
    return render_template('community/ask.html', title='Ask the community', form=form, lines=all_lines,
                           TITLE_MAX=cm.TITLE_MAX, BODY_MAX=cm.BODY_MAX['question'])


@community_bp.route('/lines/<slug>/tip', methods=['POST'])
@login_required
@needs_profile
def add_tip(slug):
    line = _line_or_404(slug)
    if not _limited('tip'):
        try:
            post = cm.add_tip(current_user, line, request.form.get('body'), request.form.get('topic'))
        except cm.CommunityError as e:
            flash(str(e), 'danger')
        else:
            db.session.commit()
            if post.pending:
                flash(WAITING.format('tip'), 'info')
                return redirect(url_for('community.line_page', slug=slug))
            flash('Thanks for the tip.', 'success')
            return redirect(url_for('community.line_page', slug=slug, _anchor=f'post-{post.id}'))
    return redirect(url_for('community.line_page', slug=slug))


@community_bp.route('/q/<int:post_id>/answer', methods=['POST'])
@login_required
@needs_profile
def add_answer(post_id):
    question = _post_or_404(post_id)
    if not _limited('answer'):
        try:
            post = cm.answer(current_user, question, request.form.get('body'))
        except cm.CommunityError as e:
            flash(str(e), 'danger')
        else:
            db.session.commit()
            if post.pending:
                flash(WAITING.format('answer'), 'info')
                return redirect(url_for('community.question', post_id=question.id))
            return redirect(url_for('community.question', post_id=question.id, _anchor=f'post-{post.id}'))
    return redirect(url_for('community.question', post_id=question.id))


def _act(post_id, action, success=None):
    post = _post_or_404(post_id)
    try:
        action(post)
        db.session.flush()
    except cm.CommunityError as e:
        db.session.rollback()
        flash(str(e), 'danger')
    except IntegrityError:
        db.session.rollback()          # a double click: the other request already saved the same vote
    else:
        db.session.commit()
        if success:
            flash(success, 'success')
    return _back(_question_url(post))


@community_bp.route('/post/<int:post_id>/vote', methods=['POST'])
@login_required
@needs_profile
def vote(post_id):
    if _limited('vote'):
        return _back(url_for('community.feed'))
    value = {'up': 1, 'down': -1}.get(request.form.get('value'), 0)
    return _act(post_id, lambda p: cm.vote(current_user, p, value))


@community_bp.route('/post/<int:post_id>/accept', methods=['POST'])
@login_required
def accept(post_id):
    return _act(post_id, lambda p: cm.accept(current_user, p))


@community_bp.route('/post/<int:post_id>/report', methods=['POST'])
@login_required
def report(post_id):
    if _limited('report'):
        return _back(url_for('community.feed'))
    return _act(post_id, lambda p: cm.report(current_user, p, request.form.get('reason'), request.form.get('category')),
                'Thanks. A moderator will look at it.')


@community_bp.route('/post/<int:post_id>/remove', methods=['POST'])
@login_required
def remove(post_id):
    post = _post_or_404(post_id)
    try:
        cm.remove_own(current_user, post)
    except cm.CommunityError as e:
        flash(str(e), 'danger')
        return _back(_question_url(post))
    db.session.commit()
    flash('Removed.', 'success')
    if post.kind == 'question':
        return redirect(url_for('community.feed'))
    return redirect(_question_url(post).split('#')[0])


@community_bp.route('/post/<int:post_id>/block', methods=['POST'])
@login_required
def block(post_id):
    """Stop seeing this person's posts. They are not told."""
    post = _post_or_404(post_id)
    try:
        cm.block_author(current_user, post)
    except cm.CommunityError as e:
        flash(str(e), 'danger')
        return _back(_question_url(post))
    db.session.commit()
    flash('Blocked. You will no longer see posts from this person; they are not told. Undo it from your public profile.', 'success')
    return redirect(url_for('community.feed') if post.kind == 'question' else _question_url(post).split('#')[0])


@community_bp.route('/unblock/<int:user_id>', methods=['POST'])
@login_required
def unblock(user_id):
    cm.unblock(current_user, user_id)
    db.session.commit()
    flash('Unblocked.', 'success')
    return redirect(url_for('community.profile'))


@community_bp.route('/guidelines')
@login_required
def guidelines():
    from core.community_filter import MAX_LINKS
    return render_template('community/guidelines.html', title='Community guidelines', STRIKES=cm.STRIKES_TO_MUTE,
                           STRIKE_DAYS=cm.STRIKE_MUTE.days, WINDOW_DAYS=cm.STRIKE_WINDOW.days,
                           AUTO_HIDE=cm.AUTO_HIDE_REPORTS, MAX_LINKS=MAX_LINKS)

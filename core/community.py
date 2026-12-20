"""Community: public cell line pages, tips, questions and answers (docs/COMMUNITY_PLAN.md, stages 1 and 2).

Rules that must hold:
- Posts are written on purpose. Nothing is generated from a lab's inventory, and vials, stock, freezers,
  locations and documents never appear here.
- People appear under the name or handle they chose in their public profile, never their email.
- "Used by N labs" shows only from SMALL_COUNT_FLOOR up, so no lab can be picked out.
- Text is escaped first and only a little formatting is added back, so nobody can inject HTML or scripts.
"""
import re
from datetime import datetime, timedelta

from markupsafe import Markup, escape

from core import community_filter
from core.db import db
from core.ratelimit import too_many
from models import (CellLine, CommunityBlock, CommunityLine, CommunityPost, CommunityReport, CommunityStrike, CommunityVote,
                    PublicProfile,
                    TeamNotification)

TOPICS = {'contamination': 'Contamination', 'media': 'Media', 'passaging': 'Passaging', 'freezing': 'Freezing & thawing',
          'transfection': 'Transfection', 'other': 'Other'}
KINDS = ('question', 'tip', 'answer')

TITLE_MIN, TITLE_MAX = 10, 150
BODY_MIN = {'question': 20, 'tip': 10, 'answer': 5}
BODY_MAX = {'question': 10000, 'tip': 3000, 'answer': 10000}
REPORT_MAX = 500
SMALL_COUNT_FLOOR = 5          # hide "used by N labs" below this
AUTO_HIDE_REPORTS = 3          # this many people reporting a post hides it until a moderator looks
NEW_WINDOW = timedelta(days=14)

REPORT_REASONS = {'abuse': 'Abusive, rude or harassing', 'spam': 'Spam or advertising',
                  'personal_data': 'Patient or personal data', 'unsafe': 'Unsafe or clearly wrong advice',
                  'other': 'Something else'}
STRIKES_TO_MUTE = 3                    # strikes within STRIKE_WINDOW mute the person for STRIKE_MUTE
STRIKE_WINDOW = timedelta(days=90)
STRIKE_MUTE = timedelta(days=30)
BLOCKED_TRIES = 5                      # refused posts within a day mute the person for a day
BLOCKED_TRIES_MUTE = timedelta(days=1)
DUPLICATE_WINDOW = timedelta(hours=24)

# (name, aliases, species, tissue). Variants such as HEK293T are lines of their own.
SEED_LINES = [
    ('HeLa', 'Hela, HELA', 'Human', 'Cervix, adenocarcinoma'),
    ('HEK293', 'HEK-293, HEK 293, 293', 'Human', 'Embryonic kidney'),
    ('HEK293T', 'HEK-293T, 293T', 'Human', 'Embryonic kidney'),
    ('CHO-K1', 'CHO K1, CHOK1', 'Chinese hamster', 'Ovary'),
    ('MCF-7', 'MCF7', 'Human', 'Breast, adenocarcinoma'),
    ('MDA-MB-231', 'MDA231, MDA-231, MDAMB231', 'Human', 'Breast, adenocarcinoma'),
    ('T-47D', 'T47D', 'Human', 'Breast, ductal carcinoma'),
    ('SK-BR-3', 'SKBR3', 'Human', 'Breast, adenocarcinoma'),
    ('A549', 'A-549', 'Human', 'Lung, carcinoma'),
    ('BEAS-2B', 'BEAS2B', 'Human', 'Bronchial epithelium'),
    ('MRC-5', 'MRC5', 'Human', 'Lung fibroblast'),
    ('IMR-90', 'IMR90', 'Human', 'Lung fibroblast'),
    ('WI-38', 'WI38', 'Human', 'Lung fibroblast'),
    ('HepG2', 'Hep G2, Hep-G2', 'Human', 'Liver, hepatocellular carcinoma'),
    ('Hep 3B', 'Hep3B, Hep-3B', 'Human', 'Liver, hepatocellular carcinoma'),
    ('Huh-7', 'Huh7, HuH-7', 'Human', 'Liver, hepatocellular carcinoma'),
    ('Caco-2', 'Caco2', 'Human', 'Colon, colorectal adenocarcinoma'),
    ('HCT116', 'HCT-116, HCT 116', 'Human', 'Colon, colorectal carcinoma'),
    ('HT-29', 'HT29', 'Human', 'Colon, colorectal adenocarcinoma'),
    ('SW480', 'SW-480', 'Human', 'Colon, colorectal adenocarcinoma'),
    ('LoVo', 'LOVO', 'Human', 'Colon, colorectal adenocarcinoma'),
    ('PANC-1', 'PANC1, Panc-1', 'Human', 'Pancreas, carcinoma'),
    ('MIA PaCa-2', 'MIAPaCa2, MIA-PaCa-2', 'Human', 'Pancreas, carcinoma'),
    ('U-87 MG', 'U87, U87MG, U-87MG, U87-MG', 'Human', 'Brain, glioblastoma'),
    ('SH-SY5Y', 'SHSY5Y, SH SY5Y', 'Human', 'Neuroblastoma'),
    ('U2OS', 'U-2 OS, U2-OS, U-2OS', 'Human', 'Bone, osteosarcoma'),
    ('PC-3', 'PC3', 'Human', 'Prostate, adenocarcinoma'),
    ('LNCaP', 'LNCAP, LNCaP clone FGC', 'Human', 'Prostate, carcinoma'),
    ('DU145', 'DU-145, DU 145', 'Human', 'Prostate, carcinoma'),
    ('SK-OV-3', 'SKOV3, SKOV-3', 'Human', 'Ovary, adenocarcinoma'),
    ('OVCAR-3', 'OVCAR3', 'Human', 'Ovary, adenocarcinoma'),
    ('A431', 'A-431', 'Human', 'Skin, epidermoid carcinoma'),
    ('HaCaT', 'HACAT', 'Human', 'Skin, keratinocyte'),
    ('hTERT RPE-1', 'RPE-1, RPE1, hTERT-RPE1', 'Human', 'Retinal pigment epithelium'),
    ('HUVEC', 'HUVECs', 'Human', 'Umbilical vein endothelium (primary)'),
    ('Jurkat', 'JURKAT', 'Human', 'T cell leukaemia'),
    ('MOLT-4', 'MOLT4', 'Human', 'T cell leukaemia'),
    ('K-562', 'K562', 'Human', 'Chronic myelogenous leukaemia'),
    ('THP-1', 'THP1', 'Human', 'Acute monocytic leukaemia'),
    ('HL-60', 'HL60', 'Human', 'Acute promyelocytic leukaemia'),
    ('U-937', 'U937', 'Human', 'Histiocytic lymphoma'),
    ('Raji', 'RAJI', 'Human', 'Burkitt lymphoma'),
    ('Daudi', 'DAUDI', 'Human', 'Burkitt lymphoma'),
    ('Vero', 'VERO', 'African green monkey', 'Kidney'),
    ('Vero E6', 'VeroE6, Vero-E6', 'African green monkey', 'Kidney'),
    ('COS-7', 'COS7', 'African green monkey', 'Kidney'),
    ('MDCK', 'MDCK cells', 'Dog', 'Kidney'),
    ('BHK-21', 'BHK21, BHK', 'Syrian hamster', 'Kidney'),
    ('NIH/3T3', 'NIH3T3, NIH-3T3, NIH 3T3, 3T3', 'Mouse', 'Embryonic fibroblast'),
    ('3T3-L1', '3T3L1', 'Mouse', 'Embryonic fibroblast, preadipocyte'),
    ('C2C12', 'C2C12 myoblasts', 'Mouse', 'Skeletal muscle myoblast'),
    ('RAW 264.7', 'RAW264.7, RAW-264.7, RAW', 'Mouse', 'Macrophage'),
    ('B16-F10', 'B16F10, B16 F10', 'Mouse', 'Skin, melanoma'),
    ('MC38', 'MC-38', 'Mouse', 'Colon, adenocarcinoma'),
    ('CT26', 'CT26.WT, CT-26', 'Mouse', 'Colon, carcinoma'),
    ('4T1', '4T-1', 'Mouse', 'Mammary carcinoma'),
    ('PC-12', 'PC12', 'Rat', 'Adrenal pheochromocytoma'),
    ('Sf9', 'SF9, Sf-9', 'Fall armyworm (insect)', 'Ovary'),
]


class CommunityError(Exception):
    """A request we refuse, with a message fit to show the user."""


# ---------------------------------------------------------------------------
# Line pages and matching a lab's lines to them
# ---------------------------------------------------------------------------

def normalise(name):
    """'HEK-293', 'hek 293' and 'HEK.293' all become 'hek293'."""
    return re.sub(r'[^a-z0-9]', '', (name or '').lower())


def slugify(name):
    return re.sub(r'-+', '-', re.sub(r'[^a-z0-9]+', '-', (name or '').lower())).strip('-')[:60]


def seed_lines():
    """Add the common lines that are missing. Safe to run on every start."""
    have = {s for (s,) in db.session.query(CommunityLine.slug)}
    added = 0
    for name, aliases, species, tissue in SEED_LINES:
        slug = slugify(name)
        if slug not in have:
            db.session.add(CommunityLine(slug=slug, name=name, aliases=aliases, species=species, tissue=tissue))
            have.add(slug)
            added += 1
    if added:
        db.session.commit()
    return added


def add_line(name, aliases='', species='', tissue=''):
    name = (name or '').strip()[:80]
    slug = slugify(name)
    if not slug:
        raise CommunityError('Give the line a name.')
    if CommunityLine.query.filter_by(slug=slug).first() or alias_index().get(normalise(name)):
        raise CommunityError(f'{name} already has a page.')
    line = CommunityLine(slug=slug, name=name, aliases=(aliases or '').strip() or None,
                         species=(species or '').strip()[:60] or None, tissue=(tissue or '').strip()[:120] or None)
    db.session.add(line)
    return line


def alias_index(lines=None):
    """normalised name or alias -> CommunityLine. The line's own name wins over another line's alias."""
    lines = lines if lines is not None else CommunityLine.query.all()
    index = {}
    for line in lines:
        for alias in (line.aliases or '').split(','):
            index.setdefault(normalise(alias), line)
    for line in lines:
        index[normalise(line.name)] = line
    index.pop('', None)
    return index


def match_line(name, index=None):
    return (index if index is not None else alias_index()).get(normalise(name))


def lines_for_user(user_ids):
    """The community pages for the lines a lab keeps, A to Z. Computed for the signed-in user only."""
    index = alias_index()
    names = {n for (n,) in db.session.query(CellLine.name).filter(CellLine.user_id.in_(list(user_ids)))}
    found = {match_line(n, index) for n in names} - {None}
    return sorted(found, key=lambda l: l.name.lower())


def labs_using(line):
    """How many accounts keep this line, or None when it is too few to show without pointing at a lab."""
    keys = {normalise(line.name)} | {normalise(a) for a in (line.aliases or '').split(',')}
    keys.discard('')
    owners = {uid for (name, uid) in db.session.query(CellLine.name, CellLine.user_id) if normalise(name) in keys}
    return len(owners) if len(owners) >= SMALL_COUNT_FLOOR else None


def new_counts(lines, since=None):
    """{line_id: {'question': n, 'tip': n}} for posts in the last NEW_WINDOW."""
    since = since or datetime.utcnow() - NEW_WINDOW
    counts = {l.id: {'question': 0, 'tip': 0} for l in lines}
    if not counts:
        return counts
    rows = db.session.query(CommunityPost.line_id, CommunityPost.kind, db.func.count(CommunityPost.id)) \
        .filter(CommunityPost.line_id.in_(list(counts)), CommunityPost.kind.in_(('question', 'tip')),
                CommunityPost.hidden.is_(False), CommunityPost.created_at >= since) \
        .group_by(CommunityPost.line_id, CommunityPost.kind).all()
    for line_id, kind, n in rows:
        counts[line_id][kind] = n
    return counts


# ---------------------------------------------------------------------------
# Public identity
# ---------------------------------------------------------------------------

def profile_of(user):
    return db.session.get(PublicProfile, user.id)


def default_profile(user):
    """What the setup form starts with: the account's name and organisation, which the user can change."""
    return {'display_name': (user.full_name or '').strip()[:60], 'institution': (user.company or '').strip()[:100],
            'anonymous': False}


def save_profile(user, display_name, institution, anonymous, accept_guidelines=False):
    display_name = re.sub(r'\s+', ' ', (display_name or '')).strip()
    institution = re.sub(r'\s+', ' ', (institution or '')).strip()
    if anonymous and not display_name:
        display_name = 'Anonymous researcher'
    if len(display_name) < 2:
        raise CommunityError('Choose the name other people will see (at least 2 characters).')
    if len(display_name) > 60 or len(institution) > 100:
        raise CommunityError('The name can be up to 60 characters and the institution up to 100.')
    if '@' in display_name or '@' in institution:
        raise CommunityError('Leave email addresses out of your public name; anyone can read it.')
    problem = community_filter.clean_name(display_name) or community_filter.clean_name(institution)
    if problem:
        raise CommunityError(problem)
    profile = profile_of(user) or PublicProfile(user_id=user.id)
    if not profile.guidelines_accepted_at:
        if not accept_guidelines:
            raise CommunityError('Please read and accept the Community guidelines.')
        profile.guidelines_accepted_at = datetime.utcnow()
    profile.display_name, profile.anonymous = display_name, bool(anonymous)
    profile.institution = None if anonymous else (institution or None)
    db.session.add(profile)
    return profile


def author_label(profile):
    if profile is None:
        return 'Cell Vault user'
    if profile.anonymous or not profile.institution:
        return profile.display_name
    return f'{profile.display_name} · {profile.institution}'


def profiles_for(posts):
    ids = {p.author_id for p in posts}
    if not ids:
        return {}
    return {p.user_id: p for p in PublicProfile.query.filter(PublicProfile.user_id.in_(ids))}


def helpful_count(user_id):
    """Upvotes on everything the person wrote, plus 2 for each answer someone accepted."""
    ups = db.session.query(db.func.count(CommunityVote.id)).join(CommunityPost, CommunityPost.id == CommunityVote.post_id) \
        .filter(CommunityPost.author_id == user_id, CommunityVote.value > 0, CommunityPost.hidden.is_(False)).scalar() or 0
    answer_ids = db.session.query(CommunityPost.id).filter(CommunityPost.author_id == user_id, CommunityPost.kind == 'answer',
                                                           CommunityPost.hidden.is_(False))
    accepted = CommunityPost.query.filter(CommunityPost.accepted_answer_id.in_(answer_ids)).count()
    return ups + 2 * accepted


# ---------------------------------------------------------------------------
# Who may write, and blocking people
# ---------------------------------------------------------------------------

def muted(profile, now=None):
    return bool(profile and profile.muted_until and profile.muted_until > (now or datetime.utcnow()))


def write_block(user):
    """Why this person cannot write right now: 'profile', 'guidelines', a mute message, or None."""
    profile = profile_of(user)
    if profile is None:
        return 'profile'
    if not profile.guidelines_accepted_at:
        return 'guidelines'
    if muted(profile):
        until = profile.muted_until.strftime('%d %b %Y, %H:%M UTC')
        return f'You cannot post in Community until {until}.' + (f' Reason: {profile.mute_reason}' if profile.mute_reason else '')
    return None


def _mute(profile, length, reason):
    until = datetime.utcnow() + length
    if not profile.muted_until or profile.muted_until < until:
        profile.muted_until = until
    profile.mute_reason = reason[:255]


def blocked_ids(user):
    return {b for (b,) in db.session.query(CommunityBlock.blocked_id).filter(CommunityBlock.user_id == user.id)}


def block_author(user, post):
    if post.author_id == user.id:
        raise CommunityError('You cannot block yourself.')
    if not CommunityBlock.query.filter_by(user_id=user.id, blocked_id=post.author_id).first():
        db.session.add(CommunityBlock(user_id=user.id, blocked_id=post.author_id))


def unblock(user, blocked_id):
    CommunityBlock.query.filter_by(user_id=user.id, blocked_id=blocked_id).delete()


def blocked_people(user):
    """[(user_id, public label)] of the people this user blocked."""
    ids = sorted(blocked_ids(user))
    profiles = {p.user_id: p for p in PublicProfile.query.filter(PublicProfile.user_id.in_(ids))} if ids else {}
    return [(i, author_label(profiles.get(i))) for i in ids]


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def _screen(author, kind, text, body):
    """Run the word filter. Refuses the post (and counts the try), or returns why it must wait for review."""
    verdict = community_filter.check(text, author)
    if verdict.action == 'block':
        if too_many('community_refused', str(author.id), BLOCKED_TRIES, 86400):
            profile = profile_of(author)
            if profile:
                _mute(profile, BLOCKED_TRIES_MUTE, 'Several posts were refused by the word filter.')
                db.session.commit()
        raise CommunityError(verdict.reason)
    since = datetime.utcnow() - DUPLICATE_WINDOW
    if CommunityPost.query.filter(CommunityPost.author_id == author.id, CommunityPost.kind == kind,
                                  CommunityPost.body == body, CommunityPost.created_at >= since).first():
        raise CommunityError('You already posted this.')
    return verdict.reason if verdict.action == 'review' else None


def _hold(post, why):
    """Save the post but keep it hidden until a moderator approves it."""
    if why:
        post.hidden, post.pending, post.hidden_reason = True, True, f'Waiting for review: {why}'[:255]
    return post

def _clean_text(value):
    return (value or '').replace('\r\n', '\n').replace('\r', '\n').strip()


def _check_body(kind, body):
    if len(body) < BODY_MIN[kind]:
        raise CommunityError({'question': 'Describe the problem in a little more detail.',
                              'tip': 'The tip is too short to help anyone.', 'answer': 'The answer is empty.'}[kind])
    if len(body) > BODY_MAX[kind]:
        raise CommunityError(f'Keep it under {BODY_MAX[kind]:,} characters.')


def ask(author, title, body, topic, line=None):
    title, body = re.sub(r'\s+', ' ', title or '').strip(), _clean_text(body)
    if len(title) < TITLE_MIN or len(title) > TITLE_MAX:
        raise CommunityError(f'The title should be {TITLE_MIN} to {TITLE_MAX} characters, written as a question.')
    _check_body('question', body)
    why = _screen(author, 'question', title + '\n' + body, body)
    post = CommunityPost(kind='question', title=title, body=body, topic=topic if topic in TOPICS else 'other',
                         line_id=line.id if line else None, author_id=author.id)
    db.session.add(_hold(post, why))
    return post


def add_tip(author, line, body, topic):
    body = _clean_text(body)
    _check_body('tip', body)
    why = _screen(author, 'tip', body, body)
    post = CommunityPost(kind='tip', body=body, topic=topic if topic in TOPICS else 'other', line_id=line.id,
                         author_id=author.id)
    db.session.add(_hold(post, why))
    return post


def answer(author, question, body):
    if question.kind != 'question' or question.hidden:
        raise CommunityError('This question is closed.')
    body = _clean_text(body)
    _check_body('answer', body)
    why = _screen(author, 'answer', body, body)
    post = CommunityPost(kind='answer', body=body, parent_id=question.id, line_id=question.line_id,
                         topic=question.topic, author_id=author.id)
    db.session.add(_hold(post, why))
    if not why:
        _notify_answer(question, author)
    return post


def _notify_answer(question, author):
    if question.author_id == author.id:
        return
    if CommunityBlock.query.filter_by(user_id=question.author_id, blocked_id=author.id).first():
        return
    db.session.add(TeamNotification(user_id=question.author_id,
                                    message=f'Community: someone answered your question "{question.title[:80]}".'))


def vote(user, post, value):
    """+1 or -1. Voting the same way again takes the vote back. Returns the new score."""
    if value not in (1, -1):
        raise CommunityError('Unknown vote.')
    if post.author_id == user.id:
        raise CommunityError('You cannot vote on your own post.')
    if post.hidden:
        raise CommunityError('This post is hidden.')
    existing = CommunityVote.query.filter_by(user_id=user.id, post_id=post.id).first()
    if existing and existing.value == value:
        db.session.delete(existing)
    elif existing:
        existing.value = value
    else:
        db.session.add(CommunityVote(user_id=user.id, post_id=post.id, value=value))
    db.session.flush()
    post.score = db.session.query(db.func.coalesce(db.func.sum(CommunityVote.value), 0)) \
        .filter(CommunityVote.post_id == post.id).scalar()
    return post.score


def accept(user, answer_post):
    """The person who asked marks the answer that worked. Marking it again takes the mark back."""
    question = answer_post.parent
    if answer_post.kind != 'answer' or question is None:
        raise CommunityError('Only answers can be accepted.')
    if question.author_id != user.id:
        raise CommunityError('Only the person who asked can accept an answer.')
    if answer_post.hidden:
        raise CommunityError('This answer is hidden.')
    question.accepted_answer_id = None if question.accepted_answer_id == answer_post.id else answer_post.id
    return question


def remove_own(user, post):
    if post.author_id != user.id:
        raise CommunityError('You can only remove your own posts.')
    post.hidden, post.hidden_reason = True, 'Removed by the author'
    if post.kind == 'answer' and post.parent and post.parent.accepted_answer_id == post.id:
        post.parent.accepted_answer_id = None


def report(user, post, reason, category=None):
    reason = re.sub(r'\s+', ' ', reason or '').strip()
    if category in REPORT_REASONS:
        reason = REPORT_REASONS[category] + (f': {reason}' if reason else '')
    if len(reason) < 3:
        raise CommunityError('Say briefly what is wrong with the post.')
    if post.author_id == user.id:
        raise CommunityError('You cannot report your own post. Remove it instead.')
    if CommunityReport.query.filter_by(post_id=post.id, reporter_id=user.id, status='open').first():
        raise CommunityError('You have already reported this post. A moderator will look at it.')
    db.session.add(CommunityReport(post_id=post.id, reporter_id=user.id, reason=reason[:REPORT_MAX]))
    db.session.flush()
    open_reports = db.session.query(db.func.count(db.distinct(CommunityReport.reporter_id))) \
        .filter(CommunityReport.post_id == post.id, CommunityReport.status == 'open').scalar()
    if open_reports >= AUTO_HIDE_REPORTS and not post.hidden:
        post.hidden, post.hidden_reason = True, f'Hidden after {open_reports} reports, waiting for a moderator'


# ---------------------------------------------------------------------------
# Moderation (super admins, from the console)
# ---------------------------------------------------------------------------

def _resolve_reports(post, actor):
    now = datetime.utcnow()
    for r in post.reports:
        if r.status == 'open':
            r.status, r.resolved_by, r.resolved_at = 'resolved', actor.id, now


def hide(actor, post, reason, strike=False):
    """Hide a post. With a strike the author is told why, and enough strikes mute them for a while.
    Returns True when this strike muted the author."""
    reason = (reason or '').strip()[:255] or 'Hidden by a moderator'
    post.hidden, post.pending, post.hidden_reason = True, False, reason
    _resolve_reports(post, actor)
    if not strike:
        return False
    db.session.add(CommunityStrike(user_id=post.author_id, post_id=post.id, reason=reason, given_by=actor.id))
    db.session.flush()
    count = strike_count(post.author_id)
    message = (f'Community: a moderator removed your {post.kind} because it breaks the Community guidelines ({reason}). '
               f'This is strike {count} of {STRIKES_TO_MUTE}.')
    now_muted = False
    if count >= STRIKES_TO_MUTE:
        profile = db.session.get(PublicProfile, post.author_id)
        if profile:
            _mute(profile, STRIKE_MUTE, f'{count} posts removed for breaking the guidelines.')
            message += f' You cannot post for {STRIKE_MUTE.days} days.'
            now_muted = True
    db.session.add(TeamNotification(user_id=post.author_id, message=message))
    return now_muted


def strike_count(user_id, now=None):
    since = (now or datetime.utcnow()) - STRIKE_WINDOW
    return CommunityStrike.query.filter(CommunityStrike.user_id == user_id, CommunityStrike.created_at >= since).count()


def restore(actor, post):
    """Show a hidden post again. For a post waiting for review this is the approval."""
    was_pending = post.pending
    post.hidden, post.pending, post.hidden_reason = False, False, None
    _resolve_reports(post, actor)
    if was_pending and post.kind == 'answer' and post.parent:
        _notify_answer(post.parent, post.author)


def mute(actor, user_id, days, reason):
    profile = db.session.get(PublicProfile, user_id)
    if profile is None:
        raise CommunityError('This person has no Community profile.')
    reason = (reason or '').strip()
    if not reason:
        raise CommunityError('Give a reason; the person sees it.')
    profile.muted_until, profile.mute_reason = datetime.utcnow() + timedelta(days=days), reason[:255]
    db.session.add(TeamNotification(user_id=user_id, message=f'Community: you cannot post for {days} days. Reason: {reason}'))
    return profile


def unmute(actor, user_id):
    profile = db.session.get(PublicProfile, user_id)
    if profile:
        profile.muted_until, profile.mute_reason = None, None


def dismiss_reports(actor, post):
    _resolve_reports(post, actor)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def visible():
    return CommunityPost.query.filter(CommunityPost.hidden.is_(False))


def search_questions(text='', topic='', line=None, unanswered=False, hide_authors=()):
    q = visible().filter(CommunityPost.kind == 'question')
    if hide_authors:
        q = q.filter(CommunityPost.author_id.notin_(list(hide_authors)))
    if topic in TOPICS:
        q = q.filter(CommunityPost.topic == topic)
    if line is not None:
        q = q.filter(CommunityPost.line_id == line.id)
    text = (text or '').strip()[:100]
    if text:
        like = '%' + text.replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_') + '%'
        q = q.filter(db.or_(CommunityPost.title.ilike(like, escape='\\'), CommunityPost.body.ilike(like, escape='\\')))
    if unanswered:
        has_answer = db.session.query(CommunityPost.parent_id).filter(CommunityPost.kind == 'answer',
                                                                      CommunityPost.hidden.is_(False),
                                                                      CommunityPost.parent_id.isnot(None))
        q = q.filter(CommunityPost.id.notin_(has_answer))
    return q.order_by(CommunityPost.created_at.desc())


def answer_counts(questions):
    ids = [q.id for q in questions]
    if not ids:
        return {}
    return dict(db.session.query(CommunityPost.parent_id, db.func.count(CommunityPost.id))
                .filter(CommunityPost.parent_id.in_(ids), CommunityPost.hidden.is_(False))
                .group_by(CommunityPost.parent_id).all())


def my_votes(user, posts):
    ids = [p.id for p in posts]
    if not ids:
        return {}
    return {v.post_id: v.value for v in CommunityVote.query.filter(CommunityVote.user_id == user.id,
                                                                   CommunityVote.post_id.in_(ids))}


def top_tips(line, limit=3):
    return visible().filter(CommunityPost.kind == 'tip', CommunityPost.line_id == line.id) \
        .order_by(CommunityPost.score.desc(), CommunityPost.created_at.desc()).limit(limit).all()


# ---------------------------------------------------------------------------
# Showing what people wrote
# ---------------------------------------------------------------------------

_URL = re.compile(r'https?://[^\s<>"\']+[^\s<>"\'.,;:!?)\]]')


def _inline(escaped):
    """Bold, italic, `code` and links, applied to text that is already HTML-escaped."""
    parts = re.split(r'(`[^`\n]+`)', escaped)
    out = []
    for part in parts:
        if len(part) > 1 and part.startswith('`') and part.endswith('`'):
            out.append(f'<code>{part[1:-1]}</code>')
            continue
        part = _URL.sub(lambda m: f'<a href="{m.group(0)}" rel="nofollow ugc noopener" target="_blank">{m.group(0)}</a>', part)
        part = re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', r'<strong>\1</strong>', part)
        part = re.sub(r'(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])', r'<em>\1</em>', part)
        out.append(part)
    return ''.join(out)


_BULLET, _NUMBER = re.compile(r'^\s*[-*] '), re.compile(r'^\s*\d+[.)] ')


def render_text(text):
    """A small, safe subset of Markdown: paragraphs, line breaks, - lists, 1. lists, **bold**, *italic*, `code`,
    and plain links. Everything else shows as typed."""
    html = []
    for block in re.split(r'\n\s*\n', _clean_text(text)):
        lines = [str(escape(l.rstrip())) for l in block.split('\n') if l.strip()]
        run, run_kind = [], None

        def flush():
            if not run:
                return
            if run_kind == 'p':
                html.append('<p>' + '<br>'.join(_inline(l) for l in run) + '</p>')
            else:
                pattern = _BULLET if run_kind == 'ul' else _NUMBER
                html.append(f'<{run_kind}>' + ''.join(f'<li>{_inline(pattern.sub("", l))}</li>' for l in run) + f'</{run_kind}>')
            run.clear()

        for l in lines:
            kind = 'ul' if _BULLET.match(l) else 'ol' if _NUMBER.match(l) else 'p'
            if kind != run_kind:
                flush()
                run_kind = kind
            run.append(l)
        flush()
    return Markup(''.join(html))


def plain_text(text, length=160):
    """A one-line preview without the formatting marks."""
    flat = re.sub(r'\s+', ' ', re.sub(r'(\*\*|`|^\s*[-*] |^\s*\d+[.)] )', '', _clean_text(text), flags=re.M)).strip()
    return flat if len(flat) <= length else flat[:length].rsplit(' ', 1)[0] + '…'

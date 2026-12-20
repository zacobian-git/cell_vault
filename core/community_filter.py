"""Checks every Community post before it goes up: abusive words, spam, personal data and shouting.

Three outcomes:
- ok: the post goes up.
- review: the post is saved but hidden until a super admin approves it (sales talk, a link from a brand-new
  account, words that are often fine but sometimes not).
- block: the post is refused with a message saying why (abuse, slurs, phone numbers, email addresses).

Words are matched as whole words after undoing common disguises: capitals, l33t digits, stretched letters
("fuuuck") and letters split by spaces or dots ("f u c k"). So "assay" or "Scunthorpe" are not caught.
Super admins add their own words from the console (platform settings community_blocked_words and
community_review_words) without a deploy.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from core.platform_settings import setting

# Abuse and slurs, English and Hindi/Hinglish (romanised). Matched as whole words.
BLOCKED_WORDS = {
    'fuck', 'fucker', 'fucking', 'fucked', 'fck', 'fuk', 'fuking', 'motherfucker', 'shit', 'shitty', 'bullshit',
    'bitch', 'bitches', 'bastard', 'asshole', 'arsehole', 'ass', 'dick', 'dickhead', 'cunt', 'slut', 'whore', 'wanker',
    'retard', 'retarded', 'nigger', 'nigga', 'faggot', 'fag', 'tranny', 'stfu',
    'chutiya', 'chutiye', 'chutia', 'madarchod', 'maderchod', 'behenchod', 'bhenchod', 'bhosdike',
    'bhosdi', 'bhosda', 'bhosadi', 'gandu', 'gaand', 'gand', 'randi', 'harami', 'haramkhor', 'lavde', 'lawde',
    'lauda', 'loda', 'chod', 'chodu', 'jhant', 'tatti', 'kamina', 'kamine', 'kutiya', 'suar',
}
# Stems caught inside longer words too ("fuckwit", "chutiyapa").
BLOCKED_STEMS = ('fuck', 'motherfuck', 'chutiy', 'madarchod', 'behenchod', 'bhenchod', 'bhosd')
# Devanagari abuse, matched anywhere in the text.
BLOCKED_DEVANAGARI = ('चूतिया', 'चुतिया', 'मादरचोद', 'बहनचोद', 'बेहनचोद', 'भोसड़ी', 'भोसडी', 'गांडू', 'गान्डू', 'रंडी',
                      'हरामी', 'हरामखोर', 'लौड़ा', 'लोडा', 'कमीना', 'कुतिया')
# Often fine, sometimes not: the post waits for a moderator.
REVIEW_WORDS = {
    'stupid', 'dumb', 'idiot', 'moron', 'pathetic', 'shut up', 'saala', 'sala', 'kutta', 'kutte', 'ullu', 'bakwas', 'pagal',
    'whatsapp', 'telegram', 'call me', 'dm me', 'inbox me', 'contact me', 'buy now', 'discount', 'promo code',
    'coupon', 'cheap price', 'best price', 'free trial', 'earn money', 'work from home', 'crypto', 'bitcoin', 'casino',
    'betting', 'escort', 'aadhaar', 'aadhar', 'patient name', 'date of birth', 'mrn',
}

MAX_LINKS = 3
NEW_ACCOUNT = timedelta(days=2)          # links from accounts younger than this wait for review
CAPS_MIN_LETTERS, CAPS_SHARE = 30, 0.7

_LEET = str.maketrans({'0': 'o', '1': 'i', '3': 'e', '4': 'a', '5': 's', '7': 't', '8': 'b', '@': 'a', '$': 's'})
_EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')
_PHONE = re.compile(r'(?<!\d)(?:\+?\d{1,3}[\s-]?)?(?:[6-9]\d{4}[\s-]?\d{5}|\d{3}[\s-]\d{3}[\s-]\d{4})(?!\d)')
_URL = re.compile(r'https?://|www\.', re.I)


@dataclass
class Verdict:
    action: str            # ok | review | block
    reason: str = ''

    @property
    def ok(self):
        return self.action == 'ok'


def _squash(word):
    """'fuuuuck' -> 'fuck': runs of one letter become one letter. Applied to both sides of every comparison."""
    return re.sub(r'(.)\1+', r'\1', word)


def _words(text):
    """The words of the text with disguises undone, plus letters that were split up ('f u c k', 'f.u.c.k').
    Returns (words, the plain words joined by spaces) for phrase matching."""
    lowered = (text or '').lower().translate(_LEET)
    plain = [_squash(t) for t in re.findall(r'[a-z]+', lowered)]
    split = [_squash(re.sub(r'[^a-z]', '', m.group(0)))
             for m in re.finditer(r'(?<![a-z])(?:[a-z][\s.\-_*]+){2,}[a-z](?![a-z])', lowered)]
    return plain + split, ' '.join(plain)


def _wordlist(builtin, key):
    extra = setting(key) or []
    return {_squash(w.strip().lower()) for w in list(builtin) + list(extra) if w and w.strip()}


def bad_word(text):
    """The first abusive word in the text, or None."""
    words, flat = _words(text)
    blocked = _wordlist(BLOCKED_WORDS, 'community_blocked_words')
    stems = [_squash(s) for s in BLOCKED_STEMS]
    for w in words:
        if w in blocked or any(s in w for s in stems):
            return w
    for phrase in (w for w in blocked if ' ' in w):
        if re.search(r'\b' + re.escape(phrase) + r'\b', flat):
            return phrase
    for w in BLOCKED_DEVANAGARI:
        if w in (text or ''):
            return w
    return None


def review_word(text):
    words, flat = _words(text)
    review = _wordlist(REVIEW_WORDS, 'community_review_words')
    present = set(words)
    for w in sorted(review):
        if (' ' in w and re.search(r'\b' + re.escape(w) + r'\b', flat)) or w in present:
            return w
    return None


def check(text, author=None, now=None):
    """Look at everything a person is about to post (title and body together)."""
    text = text or ''
    if bad_word(text):
        return Verdict('block', 'This post contains words that break the Community guidelines. Please rephrase it.')
    if _EMAIL.search(text):
        return Verdict('block', 'Leave email addresses out. Every Cell Vault user can read Community posts.')
    if _PHONE.search(text):
        return Verdict('block', 'Leave phone numbers out. Every Cell Vault user can read Community posts.')
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= CAPS_MIN_LETTERS and sum(c.isupper() for c in letters) / len(letters) > CAPS_SHARE:
        return Verdict('block', 'Please don\'t write in capitals; it reads as shouting.')
    links = len(_URL.findall(text))
    if links > MAX_LINKS:
        return Verdict('block', f'At most {MAX_LINKS} links per post.')
    word = review_word(text)
    if word:
        return Verdict('review', f'contains "{word}"')
    joined = getattr(author, 'date_joined', None)
    if links and joined and (now or datetime.utcnow()) - joined < NEW_ACCOUNT:
        return Verdict('review', 'link from a new account')
    return Verdict('ok')


def clean_name(name):
    """Public names: no abuse. Returns an error message or None."""
    if bad_word(name) or review_word(name) in {'stupid', 'dumb', 'idiot', 'moron', 'escort'}:
        return 'Choose another name; this one breaks the Community guidelines.'
    return None

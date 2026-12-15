"""Time-based one-time codes (RFC 6238), as used by Google Authenticator, 1Password, Authy...

Standard library only. 30-second steps, 6 digits, SHA-1: the defaults every authenticator app expects.
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP = 30
DIGITS = 6


def new_secret():
    """160 random bits, base32 without padding (what authenticator apps scan)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')


def _code(secret, counter):
    key = base64.b32decode(secret + '=' * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def code_at(secret, when=None):
    return _code(secret, int((when if when is not None else time.time()) // STEP))


def verify(secret, code, when=None, window=1):
    """True if `code` matches now, or one step either side (allows for clock drift)."""
    code = ''.join(ch for ch in str(code or '') if ch.isdigit())
    if not secret or len(code) != DIGITS:
        return False
    counter = int((when if when is not None else time.time()) // STEP)
    return any(hmac.compare_digest(_code(secret, counter + d), code) for d in range(-window, window + 1))


def provisioning_uri(secret, account, issuer='Cell Vault'):
    label = quote(f'{issuer}:{account}')
    return f'otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP}'

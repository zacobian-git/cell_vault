"""Small in-memory rate limiter for login, one-time codes and lookups.

Counts live in each worker process, so with N gunicorn workers an attacker gets at most N times the
limit. That is enough to stop brute force; the one-time codes are also capped in the database
(see core/email_utils.py), which holds across workers.
"""
import threading
import time
from collections import defaultdict, deque

from flask import request

_hits = defaultdict(deque)
_lock = threading.Lock()


def client_ip():
    # ProxyFix (app.py) has already put the client address from X-Forwarded-For here
    return request.remote_addr or 'unknown'


def too_many(bucket, key, limit, window_seconds):
    """Record one attempt for (bucket, key). True if it exceeds `limit` within the window."""
    now = time.monotonic()
    k = (bucket, (key or '').lower())
    with _lock:
        q = _hits[k]
        while q and now - q[0] > window_seconds:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        if len(_hits) > 50000:                     # keep memory bounded
            for stale in [x for x, v in _hits.items() if not v or now - v[-1] > 3600][:10000]:
                _hits.pop(stale, None)
        return False

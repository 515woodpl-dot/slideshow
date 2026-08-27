"""
Minimal in-memory sliding-window rate limiter.

Deliberately dependency-free (no Flask-Limiter, no Redis) since this app
runs as a single Flask process on a Pi. State resets on restart, which is
fine for this use case — the goal is to blunt automated abuse of our own
endpoints, not to be a hardened WAF. Supabase's own Auth API enforces its
own rate limits on the actual sign-in call, independent of this.
"""
import time
import threading
from collections import defaultdict
from flask import request, jsonify

_lock = threading.Lock()
_hits = defaultdict(list)  # key -> list of unix timestamps


def rate_limit(max_requests=10, window_seconds=300):
    """
    Decorator factory. Limits each client IP to `max_requests` calls to the
    decorated view per `window_seconds`. Returns 429 with Retry-After once
    exceeded.
    """
    def decorator(view):
        def wrapped(*args, **kwargs):
            key = f"{view.__name__}:{request.remote_addr}"
            now = time.time()
            with _lock:
                hits = _hits[key]
                # Drop anything outside the window.
                cutoff = now - window_seconds
                while hits and hits[0] < cutoff:
                    hits.pop(0)
                if len(hits) >= max_requests:
                    retry_after = int(window_seconds - (now - hits[0]))
                    resp = jsonify({
                        "status": "error",
                        "message": "Too many attempts. Please wait before trying again.",
                    })
                    resp.status_code = 429
                    resp.headers["Retry-After"] = str(max(retry_after, 1))
                    return resp
                hits.append(now)
            return view(*args, **kwargs)
        wrapped.__name__ = view.__name__
        return wrapped
    return decorator

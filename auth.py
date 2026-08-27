"""
Real authentication for /admin, backed by Supabase Auth.

Flow:
  1. Browser loads /login, which uses supabase-js (client-side, anon key
     only) to sign the user in with email+password.
  2. On success, the browser POSTs the resulting access_token to
     /api/auth/session. This server verifies the token's signature (see
     verify_session_token below) and, if valid AND the email is on the
     ADMIN_EMAILS allowlist, sets an HttpOnly cookie.
  3. @login_required checks that cookie on every protected route.

The anon key can be public. The JWT secret and service role key must
never reach the browser — they only live in this file / supabase_client.py
on the server.
"""
import os
import functools
import jwt as pyjwt
from jwt import PyJWKClient
from flask import Blueprint, render_template, request, jsonify, redirect, url_for, make_response, g

from supabase_client import SUPABASE_URL, SUPABASE_ANON_KEY, SUPABASE_JWT_SECRET
from rate_limit import rate_limit

auth_bp = Blueprint("auth", __name__)

SESSION_COOKIE = "occnjbr_session"
BASE_PATH = os.environ.get("BASE_PATH", "/blueroom").rstrip("/")

# Projects created after Supabase's "JWT Signing Keys" rollout sign access
# tokens asymmetrically (ES256, verified against a public JWKS) instead of
# with the legacy shared HS256 secret — this one does. PyJWKClient caches
# the fetched key set for 5 minutes by default, so this isn't a network
# round-trip on every request.
_jwks_client = None
if SUPABASE_URL and "YOUR-PROJECT-REF" not in SUPABASE_URL:
    _jwks_client = PyJWKClient(f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json")


def _admin_emails():
    raw = os.environ.get("ADMIN_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def _decode_with_jwks(token):
    if not _jwks_client:
        return None
    signing_key = _jwks_client.get_signing_key_from_jwt(token)
    return pyjwt.decode(
        token,
        signing_key.key,
        algorithms=[signing_key.algorithm_name],
        audience="authenticated",
    )


def _decode_with_legacy_secret(token):
    if not SUPABASE_JWT_SECRET or "placeholder" in SUPABASE_JWT_SECRET:
        return None
    return pyjwt.decode(
        token,
        SUPABASE_JWT_SECRET,
        algorithms=["HS256"],
        audience="authenticated",
    )


def verify_session_token(token):
    """
    Returns the decoded claims if `token` is a valid, non-expired Supabase
    access token AND belongs to an allowlisted admin email. Returns None
    otherwise. Never raises.
    """
    if not token:
        return None

    claims = None
    # Try JWKS (current Supabase default) first, then the legacy shared
    # secret — covers older projects and keeps this working across a
    # future key rotation/migration either way.
    for decode in (_decode_with_jwks, _decode_with_legacy_secret):
        try:
            claims = decode(token)
        except Exception:
            # Wrong method for this token, bad/expired signature, or a
            # JWKS fetch hiccup — fall through and try the next method
            # rather than hard-failing the whole login.
            claims = None
        if claims:
            break

    if not claims:
        return None

    email = (claims.get("email") or "").lower()
    allowlist = _admin_emails()
    if not allowlist:
        # Misconfiguration guard: an empty allowlist must never mean
        # "everyone is admin" — fail closed instead.
        return None
    if email not in allowlist:
        return None
    return claims


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        token = request.cookies.get(SESSION_COOKIE)
        claims = verify_session_token(token)
        if not claims:
            if request.path.startswith(f"{BASE_PATH}/api/"):
                return jsonify({"status": "error", "message": "Not authenticated"}), 401
            return redirect(url_for("auth.login", next=request.path))
        g.user = claims
        return view(*args, **kwargs)
    return wrapped


@auth_bp.route("/login")
def login():
    # Already logged in? Skip straight to admin.
    if verify_session_token(request.cookies.get(SESSION_COOKIE)):
        return redirect(f"{BASE_PATH}/admin")
    return render_template(
        "login.html",
        base_path=BASE_PATH,
        supabase_url=SUPABASE_URL,
        supabase_anon_key=SUPABASE_ANON_KEY,
        next_path=request.args.get("next", f"{BASE_PATH}/admin"),
    )


@auth_bp.route("/api/auth/session", methods=["POST"])
@rate_limit(max_requests=10, window_seconds=300)
def create_session():
    """Called by login.html right after a successful supabase-js sign-in."""
    data = request.get_json(silent=True) or {}
    token = data.get("access_token")
    claims = verify_session_token(token)
    if not claims:
        return jsonify({"status": "error", "message": "Invalid session or not an admin account"}), 403

    resp = make_response(jsonify({"status": "ok", "email": claims.get("email")}))
    resp.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="Lax",
        secure=request.is_secure,
        max_age=60 * 60 * 8,  # 8h — matches Supabase's default access token life
        path="/",
    )
    return resp


@auth_bp.route("/api/auth/logout", methods=["POST"])
def logout():
    resp = make_response(jsonify({"status": "ok"}))
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp

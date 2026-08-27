"""
Single place that knows how to talk to Supabase.

Works fine with the placeholder values in .env.example — the client just
won't successfully reach a real project until real credentials are dropped
in. Nothing else in the app needs to change when that happens.
"""
import os
from typing import Optional
from supabase import create_client, Client

SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY", "")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_JWT_SECRET = os.environ.get("SUPABASE_JWT_SECRET", "")

_admin_client: Optional[Client] = None


def get_admin_client() -> Client:
    """
    Server-side client using the service_role key. Full DB privileges —
    only ever called from Flask route handlers, never exposed to the
    browser. Row Level Security should still be enabled on every table;
    this key is how the backend legitimately bypasses it after we've
    already checked the user's session ourselves.
    """
    global _admin_client
    if _admin_client is None:
        _admin_client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
    return _admin_client


def is_configured() -> bool:
    """True once real (non-placeholder) credentials are in .env."""
    return bool(SUPABASE_URL) and "YOUR-PROJECT-REF" not in SUPABASE_URL

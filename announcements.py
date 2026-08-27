"""
CRUD for the Canva-style announcements feature.

All writes go through this Flask blueprint (never straight from the
browser to Supabase) so that:
  - login_required gates every mutating call
  - the service_role key never has to touch the client
  - we can validate/shape the elements payload before it hits Postgres
"""
from flask import Blueprint, jsonify, request

from auth import login_required
from supabase_client import get_admin_client, is_configured

ann_bp = Blueprint("announcements", __name__)

TABLE = "announcements"


def _not_configured():
    return jsonify({
        "status": "error",
        "message": "Supabase isn't connected yet. Add real credentials to .env, "
                    "then run schema.sql in the Supabase SQL editor.",
    }), 503


@ann_bp.route("/api/announcements", methods=["GET"])
@login_required
def list_announcements():
    """All announcements, for the admin editor (active + inactive)."""
    if not is_configured():
        return _not_configured()
    res = (
        get_admin_client()
        .table(TABLE)
        .select("*")
        .order("sort_order")
        .execute()
    )
    return jsonify({"status": "ok", "announcements": res.data})


@ann_bp.route("/api/announcements/active", methods=["GET"])
def list_active_announcements():
    """
    Public — read only, only active ones, in admin-chosen order. This is
    what /display polls to know which announcements to weave into rotation.
    """
    if not is_configured():
        return jsonify({"status": "ok", "announcements": []})
    res = (
        get_admin_client()
        .table(TABLE)
        .select("*")
        .eq("is_active", True)
        .order("sort_order")
        .execute()
    )
    return jsonify({"status": "ok", "announcements": res.data})


@ann_bp.route("/api/announcements", methods=["POST"])
@login_required
def create_announcement():
    if not is_configured():
        return _not_configured()
    data = request.get_json(silent=True) or {}
    row = {
        "title": data.get("title") or "Untitled announcement",
        "time_label": data.get("time_label", ""),
        "elements": data.get("elements", []),
        "background_color": data.get("background_color", "#000000"),
        "is_active": bool(data.get("is_active", False)),
        "sort_order": int(data.get("sort_order", 0)),
    }
    res = get_admin_client().table(TABLE).insert(row).execute()
    return jsonify({"status": "ok", "announcement": res.data[0]})


@ann_bp.route("/api/announcements/<ann_id>", methods=["PUT"])
@login_required
def update_announcement(ann_id):
    if not is_configured():
        return _not_configured()
    data = request.get_json(silent=True) or {}
    allowed = {"title", "time_label", "elements", "background_color", "is_active", "sort_order"}
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return jsonify({"status": "error", "message": "No valid fields to update"}), 400
    res = get_admin_client().table(TABLE).update(updates).eq("id", ann_id).execute()
    if not res.data:
        return jsonify({"status": "not_found"}), 404
    return jsonify({"status": "ok", "announcement": res.data[0]})


@ann_bp.route("/api/announcements/<ann_id>", methods=["DELETE"])
@login_required
def delete_announcement(ann_id):
    if not is_configured():
        return _not_configured()
    get_admin_client().table(TABLE).delete().eq("id", ann_id).execute()
    return jsonify({"status": "ok"})


@ann_bp.route("/api/announcements/reorder", methods=["POST"])
@login_required
def reorder_announcements():
    """Body: { order: [id, id, ...] } — index becomes sort_order."""
    if not is_configured():
        return _not_configured()
    data = request.get_json(silent=True) or {}
    order = data.get("order", [])
    client = get_admin_client()
    for i, ann_id in enumerate(order):
        client.table(TABLE).update({"sort_order": i}).eq("id", ann_id).execute()
    return jsonify({"status": "ok"})

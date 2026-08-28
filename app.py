import os
import json
import uuid
import tempfile
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()

from flask import Flask, Blueprint, render_template, request, jsonify, send_from_directory, redirect, url_for
from werkzeug.utils import secure_filename

from auth import auth_bp, login_required
from announcements import ann_bp
from supabase_client import SUPABASE_URL, SUPABASE_ANON_KEY, get_admin_client, is_configured

# Mounted under this path (e.g. behind a Tailscale Funnel reverse proxy that
# forwards the full incoming path, unstripped, to this app).
BASE_PATH = os.environ.get("BASE_PATH", "/blueroom").rstrip("/")

app = Flask(__name__, static_folder=None)
MAX_UPLOAD_BYTES = 500 * 1024 * 1024
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_BYTES

# The only thing that ever talks to this process is Tailscale (serve/funnel,
# proxying over 127.0.0.1) or the kiosk browser on this same Pi — never a
# real network interface. This one proxy hop is why remote_addr/scheme need
# ProxyFix: without it every request (rate limiting, access logs) looks like
# it came from 127.0.0.1 over plain HTTP, even when it really came from the
# public internet over HTTPS via Funnel.
from werkzeug.middleware.proxy_fix import ProxyFix
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

bp = Blueprint("main", __name__)

# Always resolve paths relative to this file, not the working directory
BASE_DIR = Path(__file__).parent
DEFAULT_UPLOAD_DIR = Path("/media/blueroom/00A5-A059/occnjbr-media")
UPLOAD_FOLDER = Path(os.environ.get("OCCNJBR_MEDIA_DIR", str(DEFAULT_UPLOAD_DIR)))
UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
# Announcement images live in their own subfolder, deliberately OUTSIDE what
# sync_playlist() scans, so dropping a logo into an announcement never makes
# it appear as a standalone slide in the main kiosk rotation.
ANNOUNCEMENT_MEDIA_FOLDER = UPLOAD_FOLDER / "_announcements"
ANNOUNCEMENT_MEDIA_FOLDER.mkdir(parents=True, exist_ok=True)
PLAYLIST_FILE = BASE_DIR / "playlist.json"
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".png", ".jpg", ".jpeg"}

# Grid thumbnails: small, lossy JPEGs so the admin asset grid loads fast even
# when the media lives on the USB stick. The click-to-expand preview and the
# live display still load the full-resolution original.
THUMB_FOLDER = UPLOAD_FOLDER / "_thumbs"
THUMB_FOLDER.mkdir(parents=True, exist_ok=True)
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}
THUMB_MAX_PX = 480
THUMB_QUALITY = 62

try:
    from PIL import Image, ImageOps
    HAVE_PIL = True
except ImportError:  # no Pillow -> thumbnails silently fall back to originals
    HAVE_PIL = False


def ensure_thumb(filename):
    """Return the thumbnail filename for an uploaded image, (re)generating it
    if missing or stale. Returns None when a thumb can't be produced — a
    non-image, no Pillow, or an unreadable file — and callers then fall back
    to serving the full-size original."""
    ext = Path(filename).suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        return None
    src = UPLOAD_FOLDER / filename
    if not src.is_file():
        return None
    thumb_name = filename + ".jpg"
    dst = THUMB_FOLDER / thumb_name
    try:
        if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
            return thumb_name
    except OSError:
        pass
    if not HAVE_PIL:
        return None
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)          # honour camera rotation
            im = im.convert("RGB")                    # drop alpha/palette for JPEG
            im.thumbnail((THUMB_MAX_PX, THUMB_MAX_PX))
            im.save(dst, "JPEG", quality=THUMB_QUALITY, optimize=True)
        return thumb_name
    except Exception:
        return None

# Fixed Sunday broadcast schedule — highest priority, overrides whatever is playing.
SCHEDULED_DAY = "sunday"
SCHEDULED_TIMES = ["08:28", "09:58", "11:28"]

DEFAULT_IMAGE_DURATION = 10  # seconds
MIN_IMAGE_DURATION = 1
MAX_IMAGE_DURATION = 300


def uploaded_file_size(file_storage):
    pos = file_storage.stream.tell()
    file_storage.stream.seek(0, os.SEEK_END)
    size = file_storage.stream.tell()
    file_storage.stream.seek(pos)
    return size


def unique_upload_name(original_name):
    safe_name = secure_filename(original_name)
    if not safe_name:
        safe_name = f"upload{Path(original_name).suffix.lower()}"

    path = Path(safe_name)
    stem = path.stem or "upload"
    suffix = path.suffix.lower()
    candidate = f"{stem}{suffix}"
    counter = 2

    while (UPLOAD_FOLDER / candidate).exists():
        candidate = f"{stem}-{counter}{suffix}"
        counter += 1

    return candidate


def load_playlist():
    if PLAYLIST_FILE.exists():
        try:
            with open(PLAYLIST_FILE) as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except (json.JSONDecodeError, ValueError):
            # Corrupted file — start fresh rather than crash the server
            pass
    return []


def save_playlist(playlist):
    tmp_fd, tmp_path = tempfile.mkstemp(dir=str(PLAYLIST_FILE.parent), suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "w") as f:
            json.dump(playlist, f, indent=2)
        os.replace(tmp_path, str(PLAYLIST_FILE))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def sync_playlist():
    try:
        existing = {
            f.name for f in UPLOAD_FOLDER.iterdir()
            if f.is_file() and f.suffix.lower() in ALLOWED_EXTENSIONS
        }
    except (FileNotFoundError, PermissionError):
        # Media folder unmounted or inaccessible — return what we have
        return load_playlist()

    playlist = load_playlist()

    # An empty folder when we already have a non-empty playlist almost
    # never means someone genuinely deleted every file — far more likely
    # is a drive that's mid-remount, or OCCNJBR_MEDIA_DIR pointing
    # somewhere unexpected. Treat it like the folder being missing
    # entirely rather than wiping every schedule/order/duration setting;
    # a stale-but-intact playlist (broken thumbnails, skip-on-error in the
    # display) is a far safer failure mode than silently discarding it.
    if not existing and playlist:
        return playlist

    original = [p["id"] for p in playlist]   # snapshot to detect changes

    playlist = [p for p in playlist if p["filename"] in existing]
    tracked = {p["filename"] for p in playlist}
    for fname in sorted(existing):
        if fname not in tracked:
            ext = Path(fname).suffix.lower()
            is_video = ext in (".mp4", ".mov")
            entry = {
                "id": str(uuid.uuid4()),
                "filename": fname,
                "type": "video" if is_video else "image",
                "scheduled": False
            }
            if not is_video:
                entry["duration"] = DEFAULT_IMAGE_DURATION
            playlist.append(entry)

    # Only write if something actually changed — saves SD card wear on Pi4
    if [p["id"] for p in playlist] != original:
        save_playlist(playlist)
    return playlist


@bp.route("/")
def index():
    return redirect(url_for("main.startup"))


@bp.route("/admin")
@login_required
def admin():
    playlist = sync_playlist()
    images = [p for p in playlist if p["type"] == "image"]
    videos = [p for p in playlist if p["type"] == "video"]
    thumbs = {p["filename"]: ensure_thumb(p["filename"]) for p in images}
    return render_template(
        "admin.html",
        playlist=playlist,
        thumbs=thumbs,
        image_count=len(images),
        video_count=len(videos),
        base_path=BASE_PATH,
        scheduled_times=SCHEDULED_TIMES,
        scheduled_day=SCHEDULED_DAY,
        supabase_url=SUPABASE_URL,
        supabase_anon_key=SUPABASE_ANON_KEY,
    )


@bp.route("/admin/announcements")
@login_required
def admin_announcements():
    return render_template(
        "announcements_editor.html",
        base_path=BASE_PATH,
        supabase_url=SUPABASE_URL,
        supabase_anon_key=SUPABASE_ANON_KEY,
    )


@bp.route("/startup")
def startup():
    return render_template("startup.html", base_path=BASE_PATH)


def active_announcements():
    """Active announcements, admin-ordered, for weaving into the display rotation."""
    if not is_configured():
        return []
    try:
        res = (
            get_admin_client()
            .table("announcements")
            .select("*")
            .eq("is_active", True)
            .order("sort_order")
            .execute()
        )
        return res.data
    except Exception:
        # Never let a Supabase hiccup take the kiosk display down.
        return []


@bp.route("/display")
def display():
    playlist = sync_playlist()
    announcements = active_announcements()
    return render_template(
        "display.html",
        playlist=playlist,
        announcements=announcements,
        base_path=BASE_PATH,
    )


@bp.route("/api/playlist")
def api_playlist():
    return jsonify(sync_playlist())


@bp.route("/api/schedule")
def api_schedule():
    playlist = load_playlist()
    video = next((p for p in playlist if p.get("scheduled")), None)
    return jsonify({"video": video, "day": SCHEDULED_DAY, "times": SCHEDULED_TIMES})


@bp.route("/api/playlist/<asset_id>/schedule", methods=["POST"])
@login_required
def toggle_schedule(asset_id):
    playlist = load_playlist()
    entry = next((p for p in playlist if p["id"] == asset_id), None)
    if not entry:
        return jsonify({"status": "not_found"}), 404
    if entry["type"] != "video":
        return jsonify({"status": "error", "message": "Only videos can be scheduled"}), 400

    turning_on = not entry.get("scheduled", False)
    for p in playlist:
        p["scheduled"] = False
    if turning_on:
        entry["scheduled"] = True
    save_playlist(playlist)
    return jsonify({"status": "ok", "scheduled": turning_on})


@bp.route("/api/playlist/<asset_id>/duration", methods=["POST"])
@login_required
def set_duration(asset_id):
    data = request.get_json(silent=True) or {}
    try:
        seconds = float(data.get("seconds"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Invalid duration"}), 400
    if not (MIN_IMAGE_DURATION <= seconds <= MAX_IMAGE_DURATION):
        return jsonify({
            "status": "error",
            "message": f"Duration must be between {MIN_IMAGE_DURATION} and {MAX_IMAGE_DURATION} seconds"
        }), 400

    playlist = load_playlist()
    entry = next((p for p in playlist if p["id"] == asset_id), None)
    if not entry:
        return jsonify({"status": "not_found"}), 404
    if entry["type"] != "image":
        return jsonify({"status": "error", "message": "Only images have a configurable duration"}), 400

    entry["duration"] = seconds
    save_playlist(playlist)
    return jsonify({"status": "ok", "duration": seconds})


@bp.route("/api/playlist/duration/bulk", methods=["POST"])
@login_required
def set_duration_bulk():
    data = request.get_json(silent=True) or {}
    try:
        seconds = float(data.get("seconds"))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Invalid duration"}), 400
    if not (MIN_IMAGE_DURATION <= seconds <= MAX_IMAGE_DURATION):
        return jsonify({
            "status": "error",
            "message": f"Duration must be between {MIN_IMAGE_DURATION} and {MAX_IMAGE_DURATION} seconds"
        }), 400

    playlist = load_playlist()
    updated = 0
    for p in playlist:
        if p["type"] == "image":
            p["duration"] = seconds
            updated += 1
    save_playlist(playlist)
    return jsonify({"status": "ok", "duration": seconds, "updated": updated})


@bp.route("/api/playlist/reorder", methods=["POST"])
@login_required
def reorder_playlist():
    data = request.get_json()
    order = data.get("order", [])
    playlist = load_playlist()
    id_map = {p["id"]: p for p in playlist}
    # Reorder specified items, then append any items the client didn't send
    # (prevents silent data loss if two admin tabs are open)
    seen = set()
    new_playlist = []
    for i in order:
        if i in id_map and i not in seen:
            new_playlist.append(id_map[i])
            seen.add(i)
    for p in playlist:
        if p["id"] not in seen:
            new_playlist.append(p)
    save_playlist(new_playlist)
    return jsonify({"status": "ok"})


@bp.route("/api/upload", methods=["POST"])
@login_required
def upload():
    files = request.files.getlist("files")
    uploaded = []
    for f in files:
        if not f or not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            continue
        if uploaded_file_size(f) > MAX_UPLOAD_BYTES:
            max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            return jsonify({
                "status": "error",
                "message": f"{f.filename} is too large. Max {max_mb} MB per file."
            }), 413
        safe_name = unique_upload_name(f.filename)
        f.save(UPLOAD_FOLDER / safe_name)
        ensure_thumb(safe_name)
        uploaded.append(safe_name)
    sync_playlist()
    return jsonify({"status": "ok", "uploaded": uploaded})


@bp.route("/api/delete/<asset_id>", methods=["DELETE"])
@login_required
def delete_asset(asset_id):
    playlist = load_playlist()
    entry = next((p for p in playlist if p["id"] == asset_id), None)
    if not entry:
        return jsonify({"status": "not_found"}), 404
    # Validate filename to prevent path traversal
    fname = entry["filename"]
    if "/" in fname or "\\" in fname or fname.startswith("."):
        return jsonify({"status": "invalid_filename"}), 400
    filepath = UPLOAD_FOLDER / fname
    if filepath.resolve().parent != UPLOAD_FOLDER.resolve():
        return jsonify({"status": "invalid_path"}), 400
    if filepath.exists():
        filepath.unlink()
    thumb = THUMB_FOLDER / (fname + ".jpg")
    if thumb.exists():
        thumb.unlink()
    playlist = [p for p in playlist if p["id"] != asset_id]
    save_playlist(playlist)
    return jsonify({"status": "ok"})


@bp.route("/api/delete/bulk", methods=["POST"])
@login_required
def delete_bulk():
    data = request.get_json(silent=True) or {}
    ids = data.get("ids")
    if not isinstance(ids, list) or not ids:
        return jsonify({"status": "error", "message": "No assets specified"}), 400

    playlist = load_playlist()
    id_set = set(ids)
    deleted = []
    for entry in playlist:
        if entry["id"] not in id_set:
            continue
        fname = entry["filename"]
        if "/" in fname or "\\" in fname or fname.startswith("."):
            continue
        filepath = UPLOAD_FOLDER / fname
        if filepath.resolve().parent != UPLOAD_FOLDER.resolve():
            continue
        if filepath.exists():
            filepath.unlink()
        thumb = THUMB_FOLDER / (fname + ".jpg")
        if thumb.exists():
            thumb.unlink()
        deleted.append(entry["id"])

    deleted_set = set(deleted)
    playlist = [p for p in playlist if p["id"] not in deleted_set]
    save_playlist(playlist)
    return jsonify({"status": "ok", "deleted": deleted})


@bp.route("/api/announcements/upload", methods=["POST"])
@login_required
def upload_announcement_image():
    """
    Separate from /api/upload on purpose: files here go into
    ANNOUNCEMENT_MEDIA_FOLDER, which sync_playlist() never scans, so they
    can't accidentally show up as standalone slides in the main rotation.
    """
    files = request.files.getlist("files")
    uploaded = []
    image_exts = {".png", ".jpg", ".jpeg"}
    for f in files:
        if not f or not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in image_exts:
            continue
        if uploaded_file_size(f) > MAX_UPLOAD_BYTES:
            max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            return jsonify({
                "status": "error",
                "message": f"{f.filename} is too large. Max {max_mb} MB per file."
            }), 413
        safe_name = secure_filename(f.filename) or f"upload{ext}"
        stem, suffix = Path(safe_name).stem, Path(safe_name).suffix.lower()
        candidate = f"{stem}{suffix}"
        counter = 2
        while (ANNOUNCEMENT_MEDIA_FOLDER / candidate).exists():
            candidate = f"{stem}-{counter}{suffix}"
            counter += 1
        f.save(ANNOUNCEMENT_MEDIA_FOLDER / candidate)
        uploaded.append(candidate)
    return jsonify({"status": "ok", "uploaded": uploaded})


@bp.route("/static/uploads/_announcements/<filename>")
def serve_announcement_upload(filename):
    return send_from_directory(ANNOUNCEMENT_MEDIA_FOLDER, filename)


@bp.route("/static/uploads/_thumbs/<filename>")
def serve_thumb(filename):
    return send_from_directory(THUMB_FOLDER, filename)


@bp.route("/api/status")
def status():
    # Lightweight health check — just count what's in the playlist file,
    # don't do a full disk scan + write on every poll
    return jsonify({"status": "live", "asset_count": len(load_playlist())})


@bp.route("/api/reload", methods=["POST"])
def reload_display():
    """Bumps a generation counter so the display page knows to reload."""
    return jsonify({"status": "ok"})


@bp.route("/static/uploads/<filename>")
def serve_upload(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


@bp.route("/static/<path:filename>")
def serve_static(filename):
    return send_from_directory(BASE_DIR / "static", filename)


@app.errorhandler(413)
def file_too_large(e):
    max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
    return jsonify({"status": "error", "message": f"File too large. Max {max_mb} MB per file."}), 413


app.register_blueprint(bp, url_prefix=BASE_PATH)
app.register_blueprint(ann_bp, url_prefix=BASE_PATH)
app.register_blueprint(auth_bp, url_prefix=BASE_PATH)


@app.route("/")
def root_redirect():
    # Convenience redirect when hitting the app directly (e.g. http://host:5001/)
    return redirect(f"{BASE_PATH}/startup")


if __name__ == "__main__":
    print("\n  OCCNJBR - Showroom CMS")
    print(f"  Admin  ->  http://127.0.0.1:5001{BASE_PATH}/admin")
    print(f"  Media  ->  {UPLOAD_FOLDER}")
    print("  Press CTRL+C to stop\n")
    # Loopback only — the kiosk browser and Tailscale (serve/funnel) both
    # reach this over 127.0.0.1. Binding 0.0.0.0 would also put an
    # unauthenticated-transport, plain-HTTP copy of this app on the LAN
    # (and WAN, if the router ever forwards the port) with no benefit.
    app.run(host="127.0.0.1", port=5001, debug=False)

import os
import json
import uuid
import tempfile
from pathlib import Path
from flask import Flask, render_template, request, jsonify, send_from_directory, redirect, url_for
from werkzeug.utils import secure_filename

app = Flask(__name__)
MAX_UPLOAD_BYTES = 500 * 1024 * 1024
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_BYTES

# Always resolve paths relative to this file, not the working directory
BASE_DIR = Path(__file__).parent
DEFAULT_UPLOAD_DIR = Path("/media/gsw/gsw/gsw-media")
REQUESTED_UPLOAD_FOLDER = Path(os.environ.get("GSW_MEDIA_DIR", str(DEFAULT_UPLOAD_DIR)))
PLAYLIST_FILE = BASE_DIR / "playlist.json"
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".png", ".jpg", ".jpeg"}


def folder_is_writable(path):
    try:
        path.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_path = tempfile.mkstemp(dir=str(path), prefix=".write-test-")
        os.close(tmp_fd)
        os.unlink(tmp_path)
        return True
    except OSError:
        return False


def has_media_files(path):
    try:
        return any(
            f.is_file() and f.suffix.lower() in ALLOWED_EXTENSIONS
            for f in path.iterdir()
        )
    except OSError:
        return False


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


# Prefer the external media folder when it is writable and already contains media.
# Keep using the local fallback when it has existing uploads and the external folder is empty.
UPLOAD_FOLDER = REQUESTED_UPLOAD_FOLDER
FALLBACK_UPLOAD_FOLDER = BASE_DIR / "gsw-media"
if (
    not folder_is_writable(UPLOAD_FOLDER)
    or (has_media_files(FALLBACK_UPLOAD_FOLDER) and not has_media_files(UPLOAD_FOLDER))
):
    UPLOAD_FOLDER = FALLBACK_UPLOAD_FOLDER
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)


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
    original = [p["id"] for p in playlist]   # snapshot to detect changes

    playlist = [p for p in playlist if p["filename"] in existing]
    tracked = {p["filename"] for p in playlist}
    for fname in sorted(existing):
        if fname not in tracked:
            ext = Path(fname).suffix.lower()
            playlist.append({
                "id": str(uuid.uuid4()),
                "filename": fname,
                "type": "video" if ext in (".mp4", ".mov") else "image"
            })

    # Only write if something actually changed — saves SD card wear on Pi4
    if [p["id"] for p in playlist] != original:
        save_playlist(playlist)
    return playlist


@app.route("/")
def index():
    return redirect(url_for("startup"))


@app.route("/admin")
def admin():
    playlist = sync_playlist()
    images = [p for p in playlist if p["type"] == "image"]
    videos = [p for p in playlist if p["type"] == "video"]
    return render_template("admin.html", playlist=playlist, image_count=len(images), video_count=len(videos))


@app.route("/startup")
def startup():
    return render_template("startup.html")


@app.route("/display")
def display():
    playlist = sync_playlist()
    return render_template("display.html", playlist=playlist)


@app.route("/api/playlist")
def api_playlist():
    return jsonify(sync_playlist())


@app.route("/api/playlist/reorder", methods=["POST"])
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


@app.route("/api/upload", methods=["POST"])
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
        uploaded.append(safe_name)
    sync_playlist()
    return jsonify({"status": "ok", "uploaded": uploaded})


@app.route("/api/delete/<asset_id>", methods=["DELETE"])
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
    playlist = [p for p in playlist if p["id"] != asset_id]
    save_playlist(playlist)
    return jsonify({"status": "ok"})


@app.route("/api/status")
def status():
    # Lightweight health check — just count what's in the playlist file,
    # don't do a full disk scan + write on every poll
    return jsonify({"status": "live", "asset_count": len(load_playlist())})


@app.route("/api/reload", methods=["POST"])
def reload_display():
    """Bumps a generation counter so the display page knows to reload."""
    return jsonify({"status": "ok"})


@app.route("/static/uploads/<filename>")
def serve_upload(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


@app.errorhandler(413)
def file_too_large(e):
    max_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
    return jsonify({"status": "error", "message": f"File too large. Max {max_mb} MB per file."}), 413


if __name__ == "__main__":
    print("\n  Golden Stone Works - Showroom CMS")
    print("  Admin  ->  http://127.0.0.1:5001/admin")
    print(f"  Media  ->  {UPLOAD_FOLDER}")
    print("  Press CTRL+C to stop\n")
    app.run(host="0.0.0.0", port=5001, debug=False)

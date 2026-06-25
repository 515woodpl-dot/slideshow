import os
import json
import uuid
import tempfile
from pathlib import Path
from flask import Flask, render_template, request, jsonify, send_from_directory, redirect, url_for

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024  # 500 MB upload limit

# Always resolve paths relative to this file, not the working directory
BASE_DIR = Path(__file__).parent
DEFAULT_UPLOAD_DIR = Path("/media/gsw/gsw/gsw-media")
UPLOAD_FOLDER = Path(os.environ.get("GSW_MEDIA_DIR", str(DEFAULT_UPLOAD_DIR)))
PLAYLIST_FILE = BASE_DIR / "playlist.json"
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".png", ".jpg", ".jpeg"}

try:
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
except PermissionError:
    # Fall back locally so the app can still boot when external media isn't mounted.
    UPLOAD_FOLDER = BASE_DIR / "gsw-media"
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)


def load_playlist():
    if PLAYLIST_FILE.exists():
        with open(PLAYLIST_FILE) as f:
            return json.load(f)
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
    existing = {
        f.name for f in UPLOAD_FOLDER.iterdir()
        if f.is_file() and f.suffix.lower() in ALLOWED_EXTENSIONS
    }
    playlist = load_playlist()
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
    new_playlist = [id_map[i] for i in order if i in id_map]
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
        safe_name = str(uuid.uuid4()) + ext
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
    filepath = UPLOAD_FOLDER / entry["filename"]
    if filepath.exists():
        filepath.unlink()
    playlist = [p for p in playlist if p["id"] != asset_id]
    save_playlist(playlist)
    return jsonify({"status": "ok"})


@app.route("/api/status")
def status():
    return jsonify({"status": "live", "asset_count": len(sync_playlist())})


@app.route("/static/uploads/<filename>")
def serve_upload(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


if __name__ == "__main__":
    print("\n  Golden Stone Works - Showroom CMS")
    print("  Admin  ->  http://127.0.0.1:5001/admin")
    print(f"  Media  ->  {UPLOAD_FOLDER}")
    print("  Press CTRL+C to stop\n")
    app.run(host="0.0.0.0", port=5001, debug=False)

from flask import (
    Flask,
    Response,
    render_template,
    request,
    redirect,
    url_for,
    send_file,
    abort,
)

import os

from rcdl.core.config import Config
from rcdl.core.models import Status, Media
from rcdl.core.db import DB
from rcdl.utils import format_seconds

app = Flask(__name__)
app.jinja_env.filters["format_seconds"] = format_seconds

previous_statuses = {}


# Load videos from DB with optional filters
def get_medias(
    status_filter=None, creator_filter=None, sort_by="file_size", ascending=True
):
    with DB() as db:
        medias = db.query_medias_by_status_sorted(
            status_filter or [Status.DOWNLOADED, Status.OPTIMIZED],
            sort_by=sort_by,
            ascending=ascending,
        )
        if creator_filter:
            filtered = []
            for m in medias:
                post = db.query_post_by_id(m.post_id)
                if (
                    post
                    and post.user == creator_filter
                    and db.query_fuses_by_id(m.post_id) is None
                ):
                    filtered.append(m)
            medias = filtered
    return medias


# Update status
def set_status(media: Media, status: Status):
    key = media.post_id + media.url
    previous_statuses[key] = media.status
    media.status = status
    with DB() as db:
        db.update_media(media)


@app.route("/video/<post_id>/<filename>")
def video_file(post_id, filename):
    with DB() as db:
        medias = db.query_media_by_post_id(post_id)
        media = next((m for m in medias if m.file_path == filename), None)
        if media is None:
            abort(404)
        post = db.query_post_by_id(post_id)
        if post is None:
            abort(404)

    full_path = os.path.join(Config.creator_folder(post.user), media.file_path)
    if not os.path.exists(full_path):
        abort(404)

    file_size = os.path.getsize(full_path)
    range_header = request.headers.get("Range", None)
    byte1, byte2 = 0, None

    if range_header:
        # Parse "bytes=start-end"
        match = range_header.strip().lower().split("=")
        if len(match) == 2 and match[0] == "bytes":
            range_values = match[1].split("-")
            if range_values[0]:
                byte1 = int(range_values[0])
            if len(range_values) > 1 and range_values[1]:
                byte2 = int(range_values[1])

    length = file_size - byte1
    if byte2 is not None:
        length = byte2 - byte1 + 1

    def generate():
        with open(full_path, "rb") as f:
            f.seek(byte1)
            remaining = length
            chunk_size = 1024 * 1024  # 1 MB
            while remaining > 0:
                read_size = min(chunk_size, remaining)
                data = f.read(read_size)
                if not data:
                    break
                yield data
                remaining -= len(data)

    rv = Response(
        generate(),
        status=206 if range_header else 200,
        mimetype="video/mp4",
        direct_passthrough=True,
    )
    rv.headers.add("Content-Length", str(length))
    if range_header:
        rv.headers.add(
            "Content-Range", f"bytes {byte1}-{byte1 + length - 1}/{file_size}"
        )
        rv.headers.add("Accept-Ranges", "bytes")
    return rv


# Main UI
@app.route("/", methods=["GET", "POST"])
def index():
    # Filters and sorting
    status_filter = request.form.getlist("status_filter") or [
        Status.DOWNLOADED,
        Status.OPTIMIZED,
    ]
    creator_filter = request.form.get("creator_filter", "")
    sort_by = request.form.get("sort_by", "file_size")
    ascending = request.form.get("ascending", "true") == "true"

    # Load videos
    medias = get_medias(status_filter, creator_filter, sort_by, ascending)
    if not medias:
        return "<h3>No media found</h3>"

    # Determine selected media index
    idx = int(request.args.get("idx", 0))
    if idx < 0:
        idx = 0
    if idx >= len(medias):
        idx = len(medias) - 1
    media = medias[idx]

    with DB() as db:
        post = db.query_post_by_id(media.post_id)
        if not post:
            return "<h3>No matching post found</h3>"

    return render_template(
        "index.html",
        medias=medias,
        media=media,
        post=post,
        idx=idx,
        total=len(medias),
        previous_statuses=previous_statuses,
        status_options=list(Status),
        sort_by=sort_by,
        ascending=ascending,
        creator_filter=creator_filter,
        status_filter=status_filter,
    )


# Status management routes
@app.route("/set_status/<post_id>/<filename>/<status>", methods=["POST"])
def apply_status(post_id, filename, status):
    status_enum = Status[status]
    with DB() as db:
        medias = db.query_media_by_post_id(post_id)
        media = None
        for m in medias:
            if m.file_path == filename:
                media = m
                break
    if media is not None:
        set_status(media, status_enum)
    return redirect(url_for("index", idx=request.form.get("idx", 0)))


@app.route("/revert_status/<post_id>/<filename>", methods=["POST"])
def revert_status(post_id, filename):
    key = post_id + filename
    if key in previous_statuses:
        with DB() as db:
            medias = db.query_media_by_post_id(post_id)
            media = None
            for m in medias:
                if m.file_path == filename:
                    media = m
                    break
        if media is not None:
            set_status(media, previous_statuses[key])
    return redirect(url_for("index", idx=request.form.get("idx", 0)))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)

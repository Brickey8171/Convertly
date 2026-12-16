"""
Convertly download server.

A small HTTP API that the Convertly web page (index.html) calls to turn a link
(YouTube and the other sites yt-dlp supports) into an MP3 or MP4 file.

Run it:     python app.py            (listens on http://localhost:8000)
Settings:   environment variables, see README.md
"""
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from urllib.parse import quote, urlparse

from flask import Flask, jsonify, request, send_file

import yt_dlp

# ---------------------------------------------------------------- settings
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
API_KEY = os.environ.get("API_KEY", "").strip()
ALLOWED_ORIGINS = [o.strip().rstrip("/") for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
MAX_DURATION = int(os.environ.get("MAX_DURATION", str(3 * 60 * 60)))  # seconds
MAX_JOBS = int(os.environ.get("MAX_JOBS", "2"))  # downloads running at the same time
JOB_TTL = int(os.environ.get("JOB_TTL", "3600"))  # finished files are deleted after this many seconds
COOKIES_FILE = os.environ.get("COOKIES_FILE", "").strip()

BLOCKED_HOSTS = ("spotify.com", "spotify.link", "music.apple.com", "tidal.com", "deezer.com")


def find_ffmpeg():
    """Use ffmpeg from PATH if installed, otherwise the copy bundled with imageio-ffmpeg."""
    if shutil.which("ffmpeg"):
        return None  # yt-dlp finds it itself
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_deno():
    """YouTube needs a JavaScript runtime (Deno). The 'deno' pip package ships one."""
    try:
        import deno
        return deno.find_deno_bin()
    except Exception:
        return shutil.which("deno")


FFMPEG = find_ffmpeg()
DENO = find_deno()

# ---------------------------------------------------------------- app
app = Flask(__name__)
jobs = {}
jobs_lock = threading.Lock()
slots = threading.Semaphore(MAX_JOBS)
ANSI = re.compile(r"\x1b\[[0-9;]*m")


@app.after_request
def cors(resp):
    origin = request.headers.get("Origin", "")
    if "*" in ALLOWED_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = "*"
    elif origin.rstrip("/") in ALLOWED_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-API-Key"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Expose-Headers"] = "Content-Disposition, Content-Length, X-Filename"
    # lets an https page (GitHub Pages) talk to this server on localhost in Chrome
    resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


@app.before_request
def guard():
    if request.method == "OPTIONS":
        return "", 204
    if API_KEY and request.path.startswith("/api/") and request.path != "/api/health":
        if request.headers.get("X-API-Key", "") != API_KEY:
            return jsonify(error="Wrong or missing API key."), 401
    cleanup()


def error(msg, code=400):
    return jsonify(error=msg), code


def clean_error(e):
    msg = ANSI.sub("", str(e)).replace("ERROR: ", "").strip()
    if "Sign in to confirm" in msg or "not a bot" in msg:
        msg = ("YouTube is blocking this server as a bot. This happens on cloud hosts; "
               "run the server on your own PC instead, or set COOKIES_FILE (see README).")
    return msg[:400]


def check_url(url):
    if not url or not re.match(r"^https?://", url, re.I):
        return "Please enter a full link starting with http:// or https://"
    host = (urlparse(url).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in BLOCKED_HOSTS):
        return "Music streaming services like Spotify are DRM-protected and not supported."
    return None


def base_opts():
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        "restrictfilenames": False,
        "socket_timeout": 30,
        "retries": 3,
    }
    if FFMPEG:
        opts["ffmpeg_location"] = FFMPEG
    if DENO:
        opts["js_runtimes"] = {"deno": {"path": DENO}}
    if COOKIES_FILE and os.path.exists(COOKIES_FILE):
        opts["cookiefile"] = COOKIES_FILE
    return opts


def safe_name(title, ext):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", title or "download").strip(" .")
    name = re.sub(r"\s+", " ", name)[:150] or "download"
    return f"{name}.{ext}"


def cleanup():
    now = time.time()
    with jobs_lock:
        old = [jid for jid, j in jobs.items() if j["status"] in ("done", "error") and now - j["updated"] > JOB_TTL]
        for jid in old:
            shutil.rmtree(jobs.pop(jid)["tmp"], ignore_errors=True)


# ---------------------------------------------------------------- routes
@app.get("/")
def index():
    return jsonify(service="Convertly download server", ok=True, docs="See README.md")


@app.get("/api/health")
def health():
    return jsonify(ok=True, yt_dlp=yt_dlp.version.__version__, ffmpeg=bool(FFMPEG or shutil.which("ffmpeg")),
                   js_runtime=bool(DENO), key_required=bool(API_KEY))


@app.post("/api/info")
def info():
    url = (request.get_json(silent=True) or {}).get("url", "").strip()
    bad = check_url(url)
    if bad:
        return error(bad)
    try:
        with yt_dlp.YoutubeDL({**base_opts(), "skip_download": True}) as ydl:
            data = ydl.extract_info(url, download=False)
    except Exception as e:
        return error(clean_error(e))
    if data.get("_type") == "playlist":
        return error("That's a playlist. Please paste a link to a single video.")
    return jsonify(
        title=data.get("title"),
        uploader=data.get("uploader") or data.get("channel"),
        duration=data.get("duration"),
        thumbnail=data.get("thumbnail"),
        site=data.get("extractor_key"),
        url=data.get("webpage_url") or url,
        is_live=bool(data.get("is_live")),
    )


@app.post("/api/jobs")
def create_job():
    body = request.get_json(silent=True) or {}
    url = str(body.get("url", "")).strip()
    fmt = str(body.get("format", "mp3")).lower()
    quality = str(body.get("quality", "best")).lower()
    bad = check_url(url)
    if bad:
        return error(bad)
    if fmt not in ("mp3", "mp4"):
        return error("Format must be mp3 or mp4.")
    if quality not in ("best", "2160", "1440", "1080", "720", "480", "360"):
        quality = "best"
    jid = uuid.uuid4().hex
    job = {"id": jid, "status": "queued", "progress": 0.0, "message": "Waiting for a free slot…",
           "title": None, "file": None, "name": None, "tmp": tempfile.mkdtemp(prefix="convertly-"),
           "updated": time.time()}
    with jobs_lock:
        jobs[jid] = job
    threading.Thread(target=run_job, args=(job, url, fmt, quality), daemon=True).start()
    return jsonify(id=jid), 202


@app.get("/api/jobs/<jid>")
def job_status(jid):
    job = jobs.get(jid)
    if not job:
        return error("Unknown or expired job.", 404)
    return jsonify({k: job[k] for k in ("id", "status", "progress", "message", "title", "name")})


@app.get("/api/jobs/<jid>/file")
def job_file(jid):
    job = jobs.get(jid)
    if not job or job["status"] != "done" or not job["file"] or not os.path.exists(job["file"]):
        return error("File not ready.", 404)
    mime = "audio/mpeg" if job["file"].endswith(".mp3") else "video/mp4"
    resp = send_file(job["file"], mimetype=mime, as_attachment=True, download_name=job["name"])
    resp.headers["X-Filename"] = quote(job["name"])
    return resp


# ---------------------------------------------------------------- worker
def run_job(job, url, fmt, quality):
    def update(**kw):
        job.update(kw, updated=time.time())

    def on_progress(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            kind = "audio" if (d.get("info_dict") or {}).get("vcodec") in (None, "none") else "video"
            update(status="downloading", progress=(done / total) if total else 0.0,
                   message=f"Downloading {kind}…")
        elif d.get("status") == "finished":
            update(progress=1.0)

    def on_post(d):
        if d.get("status") == "started":
            update(status="converting", message="Converting with FFmpeg…")

    with slots:
        try:
            update(status="starting", message="Reading link…")
            opts = {**base_opts(), "outtmpl": os.path.join(job["tmp"], "%(id)s.%(ext)s"),
                    "progress_hooks": [on_progress], "postprocessor_hooks": [on_post]}
            if fmt == "mp3":
                opts["format"] = "bestaudio/best"
                opts["postprocessors"] = [
                    {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
                    {"key": "FFmpegMetadata"},
                ]
            else:
                h = "" if quality == "best" else f"[height<={quality}]"
                opts["format"] = (f"bv*{h}[vcodec^=avc1]+ba[ext=m4a]/bv*{h}[ext=mp4]+ba[ext=m4a]/"
                                  f"bv*{h}+ba/b{h}/b")
                opts["merge_output_format"] = "mp4"
                opts["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"},
                                          {"key": "FFmpegMetadata"}]

            with yt_dlp.YoutubeDL({**base_opts(), "skip_download": True}) as ydl:
                meta = ydl.extract_info(url, download=False)
            if meta.get("_type") == "playlist":
                raise ValueError("That's a playlist. Please paste a link to a single video.")
            if meta.get("is_live"):
                raise ValueError("Live streams can't be downloaded.")
            if meta.get("duration") and meta["duration"] > MAX_DURATION:
                raise ValueError(f"This video is longer than the server limit ({MAX_DURATION // 60} minutes).")
            update(title=meta.get("title"))

            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([meta.get("webpage_url") or url])

            files = [os.path.join(job["tmp"], f) for f in os.listdir(job["tmp"])
                     if f.endswith("." + fmt)]
            if not files:
                raise ValueError("The download finished but no file was produced.")
            path = max(files, key=os.path.getsize)
            update(status="done", progress=1.0, message="Ready", file=path, name=safe_name(meta.get("title"), fmt))
        except Exception as e:
            update(status="error", message=clean_error(e))


if __name__ == "__main__":
    print(f"Convertly server on http://{'localhost' if HOST in ('127.0.0.1', '0.0.0.0') else HOST}:{PORT}")
    print(f"  yt-dlp {yt_dlp.version.__version__} | ffmpeg: {'bundled' if FFMPEG else 'system' if shutil.which('ffmpeg') else 'MISSING'}"
          f" | JS runtime: {'deno' if DENO else 'MISSING (YouTube may fail)'}")
    app.run(host=HOST, port=PORT, threaded=True)

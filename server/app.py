"""
Convertly download server.

A small HTTP API that the Convertly web page (index.html) calls to turn a link
(YouTube and the other sites yt-dlp supports) into an MP3 or MP4 file.

Run it:     python app.py            (listens on http://localhost:8000)
Settings:   environment variables, see README.md
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlparse

from flask import Flask, Response, jsonify, request, send_file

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
# Optional: VidKraken (https://vidkraken.com) downloads YouTube videos for us, which avoids
# YouTube's "confirm you're not a bot" block on cloud servers. Other sites still use yt-dlp.
VIDKRAKEN_API_KEY = os.environ.get("VIDKRAKEN_API_KEY", "").strip()
VIDKRAKEN_BASE = os.environ.get("VIDKRAKEN_BASE", "https://vidkraken.com/api/v2").rstrip("/")
# C / Objective-C / C++ → iPhone .dylib (needs clang, lld and an iOS SDK; the Docker image has all three)
IOS_SDK = os.environ.get("IOS_SDK", "/opt/ios-sdk/iPhoneOS16.5.sdk")
COMPILE_USER = os.environ.get("COMPILE_USER", "builder")  # unprivileged user, so code can't read server secrets
COMPILE_TIMEOUT = int(os.environ.get("COMPILE_TIMEOUT", "240"))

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
    resp.headers["Access-Control-Expose-Headers"] = "Content-Disposition, Content-Length, X-Filename, X-Compile-Log"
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


# ---------------------------------------------------------------- YouTube helpers / VidKraken
YT_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})")


def youtube_id(url):
    m = YT_ID.search(url)
    return m.group(1) if m else None


def http_json(url, method="GET", body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json", "User-Agent": "Convertly/1.0",
        **({"Content-Type": "application/json"} if data else {}), **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def vk(method, path, body=None):
    try:
        return http_json(VIDKRAKEN_BASE + path, method, body, {"Authorization": f"Bearer {VIDKRAKEN_API_KEY}"})
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read() or b"{}")
            code, msg = d.get("code", ""), d.get("error", "")
        except Exception:
            code, msg = "", ""
        if e.code == 401:
            raise ValueError("The VidKraken API key on the server is wrong or expired.")
        if e.code == 403 or code == "LIMIT_REACHED":
            raise ValueError("Your VidKraken plan limit is used up. Check the VidKraken dashboard.")
        if e.code == 429:
            raise ValueError("VidKraken is busy with too many downloads. Try again in a minute.")
        if e.code == 404 or code == "VIDEO_NOT_FOUND":
            raise ValueError("YouTube video not found.")
        raise ValueError(f"VidKraken error: {msg or code or 'HTTP ' + str(e.code)}")
    except urllib.error.URLError as e:
        raise ValueError(f"Couldn't reach VidKraken ({e.reason}).")


VK_ERRORS = {
    "AGE_RESTRICTED": "This video is age-restricted and can't be downloaded.",
    "MEMBERS_ONLY": "This video is for channel members only.",
    "PAYMENT_REQUIRED": "This video needs to be bought or rented on YouTube.",
    "PRIVATE_VIDEO": "This video is private.",
    "VIDEO_PREMIERE": "This video is a premiere that hasn't started yet.",
    "GEO_RESTRICTED": "This video isn't available in the download region.",
    "VIDEO_PROCESSING": "YouTube is still processing this video. Try again later.",
    "VIDEO_UNAVAILABLE": "This video is unavailable.",
    "DRM_PROTECTED": "This video is DRM-protected and can't be downloaded.",
    "VIDEO_NOT_FOUND": "YouTube video not found.",
    "FORMAT_UNAVAILABLE": "That quality isn't available for this video. Try a lower one.",
    "LIVE_STREAM_IN_PROGRESS": "Live streams can't be downloaded while they're live.",
    "COPYRIGHTED_MUSIC": "VidKraken doesn't download this video because of copyrighted music.",
    "NO_DOWNLOAD_OPT_OUT": "The owner of this video has opted out of downloads.",
    "FILE_TOO_LARGE": "This video is too large to download.",
    "NETWORK_ERROR": "VidKraken had a network problem. Try again.",
}
VK_STAGES = {"queued": "Waiting in queue…", "starting": "Starting…", "extracting": "Reading video…",
             "processing": "Converting…", "uploading": "Almost done…"}


def run_vidkraken(job, video_id, fmt, quality, update):
    vk_format = "audio-mp3" if fmt == "mp3" else ("1080" if quality == "best" else quality)
    update(status="starting", message="Sending to VidKraken…")
    r = vk("POST", "/download", {"url": f"https://www.youtube.com/watch?v={video_id}", "format": vk_format})
    vk_job = r.get("jobId") or r.get("id")
    if not vk_job:
        raise ValueError("VidKraken didn't accept the download.")
    deadline = time.time() + 45 * 60
    while time.time() < deadline:
        time.sleep(2)
        s = vk("GET", f"/download/{vk_job}")
        if s.get("title") and not job["title"]:
            update(title=s["title"])
        status = s.get("status")
        if status == "COMPLETED":
            dl = s.get("downloadUrl")
            if not dl:
                raise ValueError("VidKraken finished but sent no file.")
            ext = os.path.splitext(urlparse(dl).path)[1].lstrip(".").lower()
            if ext not in ("mp3", "mp4", "m4a", "webm", "mov", "mkv"):
                ext = fmt
            update(status="done", progress=1.0, message="Ready", remote=dl, size=s.get("fileSize"),
                   name=safe_name(s.get("title") or job["title"], ext))
            return
        if status == "FAILED":
            code = s.get("errorCode") or ""
            raise ValueError(VK_ERRORS.get(code, f"VidKraken couldn't download this video ({code or 'unknown error'})."))
        p = s.get("progress") or {}
        stage, pct = p.get("stage", "queued"), p.get("percent") or 0
        if stage == "downloading":
            update(status="downloading", progress=pct / 100, message=f"Downloading… {pct}%")
        else:
            msg = VK_STAGES.get(stage, "Working…")
            if stage == "queued" and p.get("queuePosition"):
                msg = f"Waiting in queue (position {p['queuePosition']})…"
            update(status="converting" if stage in ("processing", "uploading") else "starting", progress=0.0, message=msg)
    raise ValueError("VidKraken took too long. Try again later.")


# ---------------------------------------------------------------- C → dylib
SRC_EXT = {".c": "c", ".m": "objc", ".mm": "objc++", ".cpp": "c++", ".cc": "c++", ".cxx": "c++"}
HDR_EXT = {".h", ".hpp", ".hh", ".hxx", ".inc"}
compile_slot = threading.Semaphore(1)


def compiler_ready():
    return bool(shutil.which("clang") and os.path.isdir(IOS_SDK))


def run_tool(args, cwd):
    """Runs clang as the unprivileged build user with a clean environment."""
    kw = {}
    if os.geteuid() == 0 and COMPILE_USER:
        try:
            import pwd
            pwd.getpwnam(COMPILE_USER)
            kw["user"] = COMPILE_USER
        except KeyError:
            pass

    def limits():
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))
            resource.setrlimit(resource.RLIMIT_FSIZE, (200 << 20, 200 << 20))
        except Exception:
            pass

    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=COMPILE_TIMEOUT,
                          env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": cwd, "LANG": "C.UTF-8"},
                          preexec_fn=limits, **kw)


@app.post("/api/compile")
def compile_dylib():
    if not compiler_ready():
        return error("This server has no iOS compiler installed (redeploy with the Docker image).", 501)
    files = request.files.getlist("files")
    if not files:
        return error("Add at least one .c, .m or .cpp file.")
    if len(files) > 60:
        return error("Too many files (max 60).")
    name = re.sub(r"[^A-Za-z0-9_.-]", "", request.form.get("name", "") or "")[:60].removesuffix(".dylib") or "Tweak"
    min_ios = request.form.get("min_ios", "14.0")
    if not re.fullmatch(r"1[2-8]\.\d", min_ios):
        min_ios = "14.0"
    opt = request.form.get("opt", "O2")
    if opt not in ("O0", "O1", "O2", "O3", "Os", "Oz"):
        opt = "O2"
    arc = request.form.get("arc", "1") != "0"
    dynamic_lookup = request.form.get("dynamic_lookup", "0") == "1"
    frameworks = [f for f in re.split(r"[\s,]+", request.form.get("frameworks", "")) if re.fullmatch(r"[A-Za-z0-9_]{1,60}", f)]
    libs = [l for l in re.split(r"[\s,]+", request.form.get("libs", "")) if re.fullmatch(r"[A-Za-z0-9_+.-]{1,60}", l)]
    defines = [d for d in re.split(r"[\s,]+", request.form.get("defines", "")) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,60}(=[A-Za-z0-9_.\-\"]{0,60})?", d)]

    work = tempfile.mkdtemp(prefix="convertly-cc-")
    try:
        total, sources, langs = 0, [], set()
        for f in files:
            base = os.path.basename((f.filename or "").replace("\\", "/"))
            if not re.fullmatch(r"[A-Za-z0-9_.+ -]{1,100}", base) or base.startswith("."):
                return error(f"Unsupported file name: {base or '(empty)'}")
            ext = os.path.splitext(base)[1].lower()
            if ext not in SRC_EXT and ext not in HDR_EXT:
                return error(f"{base}: only .c .m .mm .cpp .cc .cxx and headers (.h .hpp) are supported.")
            data = f.read(5 * 1024 * 1024 + 1)
            total += len(data)
            if total > 5 * 1024 * 1024:
                return error("Source files are too big (max 5 MB together).")
            with open(os.path.join(work, base), "wb") as out:
                out.write(data)
            if ext in SRC_EXT:
                sources.append(base)
                langs.add(SRC_EXT[ext])
        if not sources:
            return error("Only headers were uploaded. Add at least one .c, .m or .cpp file.")
        os.chmod(work, 0o777)
        for fn in os.listdir(work):
            os.chmod(os.path.join(work, fn), 0o666)

        target = ["-target", f"arm64-apple-ios{min_ios}", "-isysroot", IOS_SDK]
        common = target + [f"-{opt}", "-fvisibility=default", "-fno-color-diagnostics", "-I", "."] + [f"-D{d}" for d in defines]
        log = []
        with compile_slot:
            objects = []
            for i, src in enumerate(sources):
                ext = os.path.splitext(src)[1].lower()
                lang = SRC_EXT[ext]
                cmd = ["clang++" if "++" in lang else "clang", *common, "-c", src, "-o", f"obj{i}.o"]
                if lang in ("objc", "objc++") and arc:
                    cmd.insert(1, "-fobjc-arc")
                if "++" in lang:
                    cmd.insert(1, "-std=gnu++17")
                r = run_tool(cmd, work)
                if r.stderr.strip():
                    log.append(r.stderr.strip())
                if r.returncode != 0:
                    return jsonify(error=f"Compiling {src} failed.", log="\n".join(log)[-20000:]), 400
                objects.append(f"obj{i}.o")

            fw = ["Foundation", "CoreFoundation"]
            if langs & {"objc", "objc++"}:
                fw += ["UIKit", "CoreGraphics", "QuartzCore"]
            fw += [f for f in frameworks if f not in fw]
            link = ["clang++" if langs & {"c++", "objc++"} else "clang", *target, "-dynamiclib", "-fuse-ld=lld",
                    "-Wl,-adhoc_codesign", "-install_name", f"@rpath/{name}.dylib", *objects, "-o", f"{name}.dylib"]
            for f in fw:
                link += ["-framework", f]
            if langs & {"objc", "objc++"}:
                link.append("-lobjc")
            link += [f"-l{l}" for l in libs]
            if dynamic_lookup:
                link += ["-Wl,-undefined,dynamic_lookup"]
            r = run_tool(link, work)
            if r.stderr.strip():
                log.append(r.stderr.strip())
            if r.returncode != 0:
                return jsonify(error="Linking failed.", log="\n".join(log)[-20000:]), 400

        out = os.path.join(work, f"{name}.dylib")
        with open(out, "rb") as fh:
            data = fh.read()
        resp = Response(data, mimetype="application/x-mach-binary", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.dylib",
            "X-Filename": quote(f"{name}.dylib"),
            "X-Compile-Log": quote("\n".join(log)[-3000:]),
        })
        return resp
    except subprocess.TimeoutExpired:
        return error("Compiling took too long and was stopped.", 400)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- routes
@app.get("/")
def index():
    return jsonify(service="Convertly download server", ok=True, docs="See README.md")


@app.get("/api/health")
def health():
    return jsonify(ok=True, yt_dlp=yt_dlp.version.__version__, ffmpeg=bool(FFMPEG or shutil.which("ffmpeg")),
                   js_runtime=bool(DENO), key_required=bool(API_KEY), vidkraken=bool(VIDKRAKEN_API_KEY),
                   compiler=compiler_ready())


@app.post("/api/info")
def info():
    url = (request.get_json(silent=True) or {}).get("url", "").strip()
    bad = check_url(url)
    if bad:
        return error(bad)
    vid = youtube_id(url)
    if vid:
        # YouTube's public oEmbed gives title + thumbnail without tripping the bot check.
        try:
            o = http_json("https://www.youtube.com/oembed?" + urlencode(
                {"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"}), timeout=10)
            return jsonify(title=o.get("title"), uploader=o.get("author_name"), duration=None,
                           thumbnail=o.get("thumbnail_url") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                           site="Youtube", url=f"https://www.youtube.com/watch?v={vid}", is_live=False)
        except Exception:
            if VIDKRAKEN_API_KEY:
                return jsonify(title=None, uploader=None, duration=None,
                               thumbnail=f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", site="Youtube",
                               url=f"https://www.youtube.com/watch?v={vid}", is_live=False)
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
           "title": None, "file": None, "name": None, "remote": None, "size": None,
           "tmp": tempfile.mkdtemp(prefix="convertly-"),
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
    data = {k: job[k] for k in ("id", "status", "progress", "message", "title", "name", "size")}
    data["direct_url"] = job.get("remote")  # the page tries this first (saves server bandwidth)
    return jsonify(data)


@app.get("/api/jobs/<jid>/file")
def job_file(jid):
    job = jobs.get(jid)
    if job and job["status"] == "done" and job.get("remote"):
        return proxy_remote(job)
    if not job or job["status"] != "done" or not job["file"] or not os.path.exists(job["file"]):
        return error("File not ready.", 404)
    mime = "audio/mpeg" if job["file"].endswith(".mp3") else "video/mp4"
    resp = send_file(job["file"], mimetype=mime, as_attachment=True, download_name=job["name"])
    resp.headers["X-Filename"] = quote(job["name"])
    return resp


def proxy_remote(job):
    """Streams a VidKraken file through this server (used if the browser can't fetch it directly)."""
    try:
        up = urllib.request.urlopen(urllib.request.Request(job["remote"], headers={"User-Agent": "Convertly/1.0"}),
                                    timeout=60)
    except Exception as e:
        return error(f"Couldn't fetch the finished file ({e}).", 502)

    def stream():
        with up:
            while True:
                chunk = up.read(256 * 1024)
                if not chunk:
                    break
                yield chunk

    name = job["name"] or "download"
    mime = up.headers.get("Content-Type") or ("audio/mpeg" if name.endswith(".mp3") else "video/mp4")
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "X-Filename": quote(name)}
    if up.headers.get("Content-Length"):
        headers["Content-Length"] = up.headers["Content-Length"]
    return Response(stream(), mimetype=mime, headers=headers, direct_passthrough=True)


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

    vid = youtube_id(url)
    if VIDKRAKEN_API_KEY and vid:
        try:
            run_vidkraken(job, vid, fmt, quality, update)
        except Exception as e:
            update(status="error", message=clean_error(e))
        return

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

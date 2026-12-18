# Convertly

A file converter that runs entirely in your browser, plus an optional small server that turns video links (YouTube and more) into MP3 or MP4.

**Live site:** https://brickey8171.github.io/Convertly/

## What it does

| Type | Formats |
|---|---|
| Images | PNG, JPG, WEBP, GIF, HEIC, SVG, TIFF, ICO, BMP → each other and PDF |
| Video | MP4, WEBM, MOV, MKV, AVI, GIF → each other, or extract the audio |
| Audio | MP3, WAV, FLAC, OGG, M4A, AAC, OPUS, AIFF → each other |
| Documents | PDF, DOCX, Markdown, HTML, TXT → each other; PDF → images (one per page) |
| Data | XLSX, XLS, ODS, CSV, TSV, JSON, YAML, XML → each other |
| Anything | ZIP archive or Base64 text |
| Links | YouTube and [other yt-dlp sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md) → MP3 or MP4 (needs the download server) |

File conversions happen on your device; nothing is uploaded. Converter libraries load from jsDelivr the first time they're needed (FFmpeg for audio/video is about 30 MB).

## Code → iPhone dylib

Upload C (`.c`), Objective-C (`.m`, `.mm`) or C++ (`.cpp`) files plus their headers and get one signed **arm64 iOS `.dylib`** back, e.g. for injecting into an app. Use the **Code → iPhone dylib** panel for projects with several files; a single source file dropped into the normal converter can also be converted to **DYLIB**.

- Compiled on the download server with clang + lld against the iOS 16.5 SDK from [theos/sdks](https://github.com/theos/sdks) (Apple's SDK license applies to it). The linker adds an ad-hoc signature.
- Objective-C files link Foundation, UIKit, CoreGraphics and QuartzCore automatically; more frameworks, libraries and defines can be added under **Build options**.
- **Allow symbols resolved at load time** (`-undefined dynamic_lookup`) is for functions another library provides when the dylib loads, such as `MSHookFunction`.
- Uploaded code is compiled by an unprivileged `builder` user with a clean environment, so it can't read the server's keys. Max 60 files / 5 MB per build.
- API: `POST /api/compile` (multipart: `files`, `name`, `min_ios`, `opt`, `frameworks`, `libs`, `defines`, `arc`, `dynamic_lookup`) → the `.dylib`, or JSON `{error, log}` with the compiler output.

## Android app

Download the latest APK from [Releases](https://github.com/Brickey8171/Convertly/releases) (`Convertly-universal.apk` fits every phone). The app wraps the site and adds:

- **Link downloads on the phone itself**: yt-dlp, FFmpeg and a JavaScript engine run inside the app, so no server is needed. yt-dlp updates itself in the background.
- Files save to **Downloads/Convertly**.
- **Share → Convertly** from the YouTube app or the browser fills in the link.
- If an on-device download fails and a server key is set, it retries through the server.

The APK is built by GitHub Actions (`.github/workflows/android.yml`) on every change in `android/`. It's signed with `android/app/convertly.keystore` (password `convertly`) so updates install over older versions.

## Repository layout

```
index.html              the whole web app (served by GitHub Pages)
server/app.py           download server (Flask + yt-dlp)
server/requirements.txt
server/start-server.bat Windows: double-click to run the server
server/start-server.sh  macOS / Linux starter
server/Dockerfile       for hosting the server anywhere
render.yaml             one-click Render deploy
android/                Android app (Kotlin WebView + yt-dlp)
```

## Publishing the site (GitHub Pages)

1. Repo **Settings → Pages**
2. **Source:** Deploy from a branch → `main` / `/ (root)` → Save
3. After a minute it's live at `https://brickey8171.github.io/Convertly/`

## Download server

A static site can't download from YouTube by itself (browsers block it, and YouTube needs real tooling), so link downloads go through a small server you run. The page uses the hosted server at `https://convertly-server.onrender.com` by default. To use one on your own PC, set **Settings → Download server URL** to `http://localhost:8000`.

### Option A: on your own PC (recommended)

This works best, because YouTube rarely blocks home internet connections.

**Windows**

1. Install [Python 3](https://www.python.org/downloads/) and tick **"Add python.exe to PATH"** during setup.
2. Download this repo (green **Code** button → Download ZIP) and unzip it.
3. Double-click `server\start-server.bat`. The first start takes a minute while it installs yt-dlp, FFmpeg and Deno (all through pip, nothing else to install).
4. Leave the window open and use the site. The badge should show **Server: connected**.

If Chrome asks whether the site may access devices on your local network, click **Allow**.

**macOS / Linux:** run `server/start-server.sh`.

Each start also updates yt-dlp, which matters because YouTube changes often. If downloads suddenly fail, restart the server.

### Option B: host it online (Docker / Render)

Use this to let others use it without running anything. Keep in mind that **YouTube often blocks cloud servers** ("Sign in to confirm you're not a bot"). If that happens, see *Cookies* below or use Option A.

- **Render:** Dashboard → New → Blueprint → choose this repo. It uses `render.yaml`, which restricts access to the GitHub Pages site and generates an `API_KEY`. Copy that key into the site's **Settings → Server API key**, and set the server URL to your Render address. The free plan sleeps when idle, so the first request after a break is slow.
- **Docker anywhere:**
  ```bash
  docker build -t convertly-server server
  docker run -p 8000:8000 -e API_KEY=choose-a-secret -e ALLOWED_ORIGINS=https://brickey8171.github.io convertly-server
  ```

The site uses `https://convertly-server.onrender.com` by default. The access key is **not** in this repo (the page is public). Enter it once per device under **Settings → Server API key**, or open a private setup link that saves it on the device and then removes it from the address bar:

`https://brickey8171.github.io/Convertly/?key=YOUR_KEY` (add `&server=https://other-server.example` to use a different server)

Keep that link private; anyone who has it can use your server.

### Server settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1` | Listen address (`0.0.0.0` to allow other devices) |
| `PORT` | `8000` | Port |
| `API_KEY` | *(empty)* | If set, requests need this key (enter it in the site's Settings) |
| `ALLOWED_ORIGINS` | `*` | Comma-separated sites allowed to use the server |
| `MAX_DURATION` | `10800` | Longest allowed video, in seconds |
| `MAX_JOBS` | `2` | Downloads running at the same time |
| `JOB_TTL` | `3600` | Seconds before finished files are deleted |
| `VIDKRAKEN_API_KEY` | *(empty)* | If set, YouTube links are downloaded through [VidKraken](https://vidkraken.com) instead of yt-dlp, which avoids YouTube's bot check on cloud servers. Other sites still use yt-dlp. Billed by VidKraken per file size (20 MB minimum per download). |
| `COOKIES_FILE` | *(empty)* | Path to a `cookies.txt` (Netscape format) for sites that require sign-in |

**Cookies:** if YouTube shows a bot check, export your browser's YouTube cookies as `cookies.txt` (for example with a "Get cookies.txt LOCALLY" extension) and set `COOKIES_FILE` to its path. This only works for a server you run yourself, and the file is personal, so never commit it (it's in `.gitignore`).

### API

| Endpoint | Description |
|---|---|
| `GET /api/health` | Status, yt-dlp version, whether FFmpeg and Deno were found |
| `POST /api/info` `{url}` | Title, uploader, duration, thumbnail |
| `POST /api/jobs` `{url, format: "mp3"\|"mp4", quality: "best"\|"1080"\|"720"\|…}` | Starts a download, returns `{id}` |
| `GET /api/jobs/<id>` | Progress |
| `GET /api/jobs/<id>/file` | The finished file |

## Notes

- **Spotify isn't supported.** Its audio is DRM-protected, so there is nothing to download, and the server rejects Spotify links.
- Only download videos you're allowed to save (your own uploads, Creative Commons, public-domain content, and so on). Downloading may break some sites' terms of service.
- Generated PDFs use standard fonts, so they cover Latin text (including ä ö ü ß) but not scripts like Chinese or Arabic.

#!/usr/bin/env python3
"""video-watcher: fetch a video's metadata, transcript and key frames (YouTube, plus Facebook, Reddit,
Instagram, TikTok, X and other sites yt-dlp supports).

Usage:
    watch.py URL [--frames N] [--no-frames] [--lang en] [--transcribe]
                 [--no-whisper] [--whisper-model base] [--out DIR] [--refresh] [--upgrade]
                 [--playlist] [--items 1-5,8] [--max-videos 10]
                 [--cookies-from-browser chrome]

A /playlist?list=... URL is processed video by video (capped, transcript only by default).

Prints one JSON manifest to stdout. Progress and warnings go to stderr.
On first run it creates a private virtualenv at ~/.video-watcher/venv and
installs yt-dlp and imageio-ffmpeg (which bundles ffmpeg). Videos with no
captions are transcribed locally with faster-whisper, installed on first use.
Nothing is installed system-wide.
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HOME = Path.home() / ".video-watcher"
VENV = HOME / "venv"
CACHE = HOME / "cache"
PACKAGES = ["yt-dlp", "imageio-ffmpeg"]


COOKIES_FROM = None  # set by --cookies-from-browser; off unless the user asks for it


def cookie_opts():
    """yt-dlp options that borrow a logged-in browser session. Empty unless the user opted in."""
    return {"cookiesfrombrowser": (COOKIES_FROM,)} if COOKIES_FROM else {}


def log(msg):
    print(msg, file=sys.stderr)


def fail(msg, code=1):
    print(json.dumps({"ok": False, "error": msg}, indent=2))
    sys.exit(code)


def find_modern_python():
    """yt-dlp needs Python 3.10+ to stay current; macOS ships 3.9, which gets stale builds."""
    for minor in (14, 13, 12, 11, 10):
        name = "python3.%d" % minor
        for found in (shutil.which(name), str(Path.home() / ".local" / "bin" / name)):
            if found and Path(found).exists():
                return found
    if sys.version_info >= (3, 10):
        return sys.executable
    fail("Python 3.10 or newer is required (found %d.%d). Install one, for example: uv python install 3.12"
         % sys.version_info[:2])


def pip_install(py, upgrade):
    log("%s: %s" % ("Upgrading" if upgrade else "Installing", ", ".join(PACKAGES)))
    cmd = [str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check"]
    subprocess.run(cmd + (["--upgrade"] if upgrade else []) + PACKAGES, check=True)


def ensure_env(upgrade=False):
    """Re-run this script inside a private venv that has the dependencies.

    The venv is created and filled once. After that the script jumps straight
    into it with no network calls, unless --upgrade was passed.
    """
    py = VENV / "bin" / "python"
    if os.environ.get("VIDEO_WATCHER_BOOTSTRAPPED"):
        try:
            import yt_dlp  # noqa: F401
            import imageio_ffmpeg  # noqa: F401
            return
        except ImportError:
            fail("Dependencies are missing from " + str(VENV) + ". Delete that folder and rerun.")
    if not py.exists():
        base = find_modern_python()
        log("First run: creating private environment at %s (using %s)" % (VENV, base))
        HOME.mkdir(parents=True, exist_ok=True)
        subprocess.run([base, "-m", "venv", str(VENV)], check=True)
        upgrade = True
    if upgrade:
        pip_install(py, upgrade=True)
    os.execve(str(py), [str(py)] + sys.argv, dict(os.environ, VIDEO_WATCHER_BOOTSTRAPPED="1"))


def fmt_time(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def add_note_info(manifest):
    """Tell the skill where this video's vault note belongs.

    The vault is a folder whose raw/ subfolder is the inbox (Research Vault
    convention). Override the location with VIDEO_WATCHER_VAULT. If raw/ does
    not exist, note_path is None and the skill skips saving.
    """
    vault = Path(os.environ.get("VIDEO_WATCHER_VAULT", "~/Documents/Research Vault")).expanduser()
    raw = vault / "raw"
    if not raw.is_dir():
        manifest.update(note_path=None, note_exists=False)
        return
    slug = re.sub(r"[^a-z0-9]+", "-", (manifest.get("title") or "video").lower()).strip("-")[:60].strip("-")
    existing = sorted(raw.glob("*-%s.md" % manifest["id"]))
    path = existing[0] if existing else raw / ("%s-%s-%s.md" % (date.today().isoformat(), slug, manifest["id"]))
    manifest.update(note_path=str(path), note_exists=bool(existing))


def add_playlist_note_info(result):
    """Where the playlist's overview note belongs (same vault rules as add_note_info)."""
    vault = Path(os.environ.get("VIDEO_WATCHER_VAULT", "~/Documents/Research Vault")).expanduser()
    raw = vault / "raw"
    if not raw.is_dir() or not result.get("id"):
        result.update(note_path=None, note_exists=False)
        return
    slug = re.sub(r"[^a-z0-9]+", "-", (result.get("title") or "playlist").lower()).strip("-")[:60].strip("-")
    existing = sorted(raw.glob("*-playlist-%s.md" % result["id"]))
    path = existing[0] if existing else raw / ("%s-%s-playlist-%s.md" % (date.today().isoformat(), slug, result["id"]))
    result.update(note_path=str(path), note_exists=bool(existing))


TS_RE = re.compile(r"^(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s+-->")


def parse_vtt(text):
    """Return a list of (start_seconds, line), dropping rolling duplicates."""
    out = []
    recent = []
    start = None
    for raw in text.splitlines():
        line = raw.strip()
        m = TS_RE.match(line)
        if m:
            h = int(m.group(1) or 0)
            start = h * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            continue
        if start is None or not line or line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            continue
        if line.isdigit():
            continue
        line = html.unescape(re.sub(r"<[^>]+>", "", line)).strip()
        if not line or line in recent:
            continue
        recent = (recent + [line])[-4:]
        out.append((start, line))
    return out


def build_transcript(cues, block_seconds=30):
    """Group cues into paragraphs, each prefixed with a [m:ss] timestamp."""
    paras = []
    cur_start = None
    cur = []
    for start, line in cues:
        if cur_start is None:
            cur_start = start
        if start - cur_start >= block_seconds and cur:
            paras.append("[%s] %s" % (fmt_time(cur_start), " ".join(cur)))
            cur_start, cur = start, []
        cur.append(line)
    if cur:
        paras.append("[%s] %s" % (fmt_time(cur_start or 0), " ".join(cur)))
    return "\n\n".join(paras)


def fetch_captions(url, outdir, lang):
    """Download manual captions if present, else auto captions. Returns (path, kind)."""
    import yt_dlp

    for kind, opts in (
        ("manual", {"writesubtitles": True, "writeautomaticsub": False}),
        ("auto", {"writesubtitles": False, "writeautomaticsub": True}),
    ):
        base = {
            "skip_download": True,
            "subtitleslangs": [lang, lang + "-*"],
            "subtitlesformat": "vtt",
            "outtmpl": str(outdir / "captions.%(ext)s"),
            "quiet": True,
            **cookie_opts(),
            "noprogress": True,
            "no_warnings": True,
        }
        base.update(opts)
        try:
            with yt_dlp.YoutubeDL(base) as ydl:
                ydl.download([url])
        except Exception as exc:  # network blip or no captions: try next kind
            log("captions (%s) failed: %s" % (kind, exc))
        found = sorted(outdir.glob("captions.*.vtt"))
        if found:
            return found[0], kind
    return None, None


def download_with_retry(url, opts):
    import yt_dlp

    for attempt in (1, 2, 3):  # YouTube sometimes answers 403 once, then lets the retry through
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
            return
        except Exception as exc:
            if attempt == 3:
                raise
            log("download attempt %d failed (%s); retrying" % (attempt, exc))
            time.sleep(2 * attempt)


def ensure_whisper():
    """Install faster-whisper into the private venv the first time it is needed."""
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        log("Installing faster-whisper (one time, for videos without captions)...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check",
                        "faster-whisper"], check=True)


def transcribe(url, outdir, model_name, lang):
    """Local speech-to-text. Returns (cues, detected_language). Runs on CPU, no account or key needed."""
    ensure_whisper()
    from faster_whisper import WhisperModel

    audio_opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/worst",
        "outtmpl": str(outdir / "audio.%(ext)s"),
        "quiet": True,
        **cookie_opts(),
        "noprogress": True,
        "no_warnings": True,
    }
    download_with_retry(url, audio_opts)
    audios = [p for p in outdir.glob("audio.*") if p.suffix not in (".part", ".ytdl")]
    if not audios:
        raise RuntimeError("audio download produced no file")
    audio = audios[0]
    if "Audio:" not in media_banner(audio):  # some clips have no sound track at all
        secs = probe_duration(audio)
        audio.unlink()
        return [], None, secs

    log("Transcribing with Whisper '%s' (the first run also downloads the model)..." % model_name)
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, info = model.transcribe(str(audio), language=lang, vad_filter=True, beam_size=1)
    cues = []
    next_report = 300
    for seg in segments:
        text = seg.text.strip()
        if text:
            cues.append((seg.start, text))
        if seg.end >= next_report:
            log("  transcribed up to %s" % fmt_time(seg.end))
            next_report += 300
    audio.unlink()
    return cues, info.language, getattr(info, "duration", 0) or 0


def media_banner(path):
    """ffmpeg's description of a media file (streams, length), as text."""
    import imageio_ffmpeg

    return subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-i", str(path)], capture_output=True, text=True).stderr


def probe_duration(path):
    """Length in seconds of a media file, read from ffmpeg's banner. 0 if it cannot be read."""
    out = media_banner(path)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0


def pick_frame_times(duration, chapters, n):
    """Chapter starts if the video has chapters, otherwise even spacing."""
    if chapters:
        times = [c["start_time"] + min(3, max(0.0, (c.get("end_time", duration) - c["start_time"]) / 3.0))
                 for c in chapters]
        if len(times) > n:
            step = len(times) / float(n)
            times = [times[int(i * step)] for i in range(n)]
    else:
        times = [duration * (i + 0.5) / n for i in range(n)]
    return [t for t in times if t < duration]


def extract_frames(url, outdir, duration, chapters, n):
    import imageio_ffmpeg
    import yt_dlp

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    video_tmpl = str(outdir / "video.%(ext)s")
    opts = {
        "format": "bv*[height<=480]/b[height<=480]/worst",
        "outtmpl": video_tmpl,
        "quiet": True,
        **cookie_opts(),
        "noprogress": True,
        "no_warnings": True,
    }
    download_with_retry(url, opts)
    videos = [p for p in outdir.glob("video.*") if p.suffix not in (".part", ".ytdl")]
    if not videos:
        raise RuntimeError("video download produced no file")
    video = videos[0]
    if not duration:  # some sites (Instagram) do not report a length
        duration = probe_duration(video)

    frames = []
    for i, t in enumerate(pick_frame_times(duration, chapters, n), start=1):
        dest = outdir / ("frame_%02d_%s.jpg" % (i, fmt_time(t).replace(":", "m") + "s"))
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-ss", "%.2f" % t, "-i", str(video),
               "-frames:v", "1", "-vf", "scale=768:-2", "-q:v", "4", str(dest)]
        if subprocess.run(cmd).returncode == 0 and dest.exists():
            frames.append({"time": fmt_time(t), "seconds": round(t, 1), "path": str(dest)})
    video.unlink()  # keep the cache small; frames are what matter
    return frames, duration


def process_video(url, args, n_frames, out=None, desc_chars=2000):
    """Fetch metadata, transcript and (optionally) frames for one video. Returns a manifest dict.

    Never exits the process: failures come back as {"ok": False, "error": ...} so a playlist can carry on.
    """
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, **cookie_opts(),
                               "noplaylist": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        msg = str(exc)
        if re.search(r"log ?in|logged|sign in|cookies|authenticat|rate.?limit|blocked|checkpoint", msg, re.I):
            return {"ok": False, "url": url, "error_kind": "login_or_blocked",
                    "error": "The site wants a login or blocked this request (common on Instagram, TikTok, X and "
                             "Vimeo). No login was used. If the user wants to try their own logged-in browser "
                             "session, rerun with --cookies-from-browser chrome, but only when they ask for it: "
                             "%s" % msg}
        return {"ok": False, "url": url,
                "error": "Could not read the video (private, age-restricted, region-locked, a bad link, or "
                         "the site changed something and yt-dlp is out of date; retry once with --upgrade): %s" % msg}

    if info.get("_type") == "playlist":
        return {"ok": False, "url": url, "error": "That link is a playlist. Use --playlist to process it."}
    if info.get("live_status") in ("is_live", "is_upcoming") or info.get("is_live"):
        return {"ok": False, "url": url, "id": info.get("id"), "title": info.get("title"),
                "error": "That video is a live stream or not yet aired; wait until it is a finished video."}

    vid = info["id"]
    outdir = Path(out).expanduser() if out else CACHE / vid
    outdir.mkdir(parents=True, exist_ok=True)
    duration = info.get("duration") or 0
    chapters = info.get("chapters") or []

    manifest_path = outdir / "manifest.json"
    if manifest_path.exists() and not args.refresh:
        cached = json.loads(manifest_path.read_text())
        if not n_frames or cached.get("frames"):
            cached["from_cache"] = True
            if not cached.get("platform"):  # cached before this field existed
                cached["platform"] = (info.get("extractor_key") or "unknown").lower()
            # Stored paths are absolute; re-point them at where the cache lives now (it may have moved).
            cached["dir"] = str(outdir)
            if cached.get("transcript_path"):
                cached["transcript_path"] = str(outdir / Path(cached["transcript_path"]).name)
            for frame in cached.get("frames") or []:
                frame["path"] = str(outdir / Path(frame["path"]).name)
            cached["description"] = (cached.get("description") or "")[:desc_chars]
            add_note_info(cached)
            return cached

    manifest = {
        "ok": True,
        "id": vid,
        "platform": (info.get("extractor_key") or "unknown").lower(),
        "url": info.get("webpage_url") or url,
        "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"),
        "upload_date": info.get("upload_date"),
        "duration_seconds": duration,
        "duration": fmt_time(duration),
        "view_count": info.get("view_count"),
        "description": (info.get("description") or "")[:2000],
        "chapters": [{"time": fmt_time(c["start_time"]), "title": c.get("title")} for c in chapters],
        "dir": str(outdir),
        "warnings": [],
    }

    has_video = bool(duration or info.get("formats"))
    if not has_video:
        manifest["warnings"].append(
            "No playable video was found (likely a photo, carousel or text post). Only the caption in "
            "`description` and the metadata are available; say so plainly.")
    cues, source = None, None
    if not args.transcribe:
        log("Fetching captions...")
        vtt, kind = fetch_captions(url, outdir, args.lang or "en")
        if vtt:
            cues, source = parse_vtt(vtt.read_text(encoding="utf-8", errors="replace")), kind + " captions"
            vtt.unlink()
    if not cues and not args.no_whisper and has_video:
        log("No captions available; falling back to local speech-to-text." if not args.transcribe
            else "Transcribing locally as requested.")
        try:
            cues, detected, audio_seconds = transcribe(url, outdir, args.whisper_model, args.lang)
            if not duration and audio_seconds:
                duration = audio_seconds
                manifest.update(duration_seconds=round(duration, 1), duration=fmt_time(duration))
            source = "speech-to-text (whisper %s, language %s)" % (args.whisper_model, detected)
            if cues:
                manifest["warnings"].append(
                    "Transcript was machine-generated from the audio (no captions existed). Names and jargon may be "
                    "misheard; flag doubtful terms.")
            else:
                manifest["warnings"].append("No speech was found: the clip is silent, music-only or has no audio track.")
        except Exception as exc:
            manifest["warnings"].append("Speech-to-text failed: %s" % exc)
    if cues:
        transcript = build_transcript(cues)
        tpath = outdir / "transcript.txt"
        tpath.write_text(transcript, encoding="utf-8")
        manifest.update(transcript_path=str(tpath), transcript_source=source,
                        transcript_words=len(transcript.split()))
    else:
        manifest.update(transcript_path=None, transcript_source=None)
        manifest["warnings"].append(
            "No transcript available. Rely on the frames, title and description, "
            "and tell the user the transcript was unavailable.")

    manifest["frames"] = []
    if n_frames and has_video:
        log("Downloading a low-res copy and grabbing key frames...")
        try:
            manifest["frames"], found = extract_frames(url, outdir, duration, chapters, n_frames)
            if not duration and found:
                manifest.update(duration_seconds=round(found, 1), duration=fmt_time(found))
        except Exception as exc:
            manifest["warnings"].append("Frame extraction failed: %s. Transcript is still available." % exc)

    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    manifest["description"] = manifest["description"][:desc_chars]
    add_note_info(manifest)  # after the cache write: the note location is looked up fresh on every run
    return manifest


def parse_items(spec, total):
    """Turn '1-5,8,10-' into a sorted list of 1-based positions inside 1..total."""
    picked = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(\d*)-(\d*)$", part)
        if m and (m.group(1) or m.group(2)):
            lo = int(m.group(1) or 1)
            hi = min(int(m.group(2) or total), total)
            picked.update(range(lo, hi + 1))
        elif part.isdigit():
            picked.add(int(part))
        else:
            raise ValueError("Bad --items value %r (use something like 1-5,8,10-)" % part)
    return sorted(i for i in picked if 1 <= i <= total)


def process_playlist(url, args):
    """List a playlist cheaply, then process a capped selection of its videos."""
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, **cookie_opts(),
                               "extract_flat": "in_playlist"}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        fail("Could not read the playlist (private, deleted, or YouTube changed something; "
             "retry once with --upgrade): %s" % exc)

    entries = info.get("entries") or []
    total = len(entries)
    if not total:
        fail("That playlist has no videos YouTube will show.")
    try:
        positions = parse_items(args.items, total) if args.items else list(range(1, total + 1))
    except ValueError as exc:
        fail(str(exc))
    if not positions:
        fail("No playlist positions matched --items %r; the playlist has %d videos." % (args.items, total))
    selected, left_over = positions[:args.max_videos], positions[args.max_videos:]
    n_frames = 0 if args.no_frames or args.frames is None else args.frames  # playlists default to no frames

    videos = []
    for n, pos in enumerate(selected, start=1):
        entry = entries[pos - 1] or {}
        title = entry.get("title")
        if not entry.get("id") or title in ("[Private video]", "[Deleted video]"):
            videos.append({"ok": False, "position": pos, "title": title,
                           "error": "Unavailable (private or deleted)."})
            continue
        log("[%d/%d] #%d %s" % (n, len(selected), pos, title))
        manifest = process_video("https://www.youtube.com/watch?v=" + entry["id"], args, n_frames, desc_chars=500)
        manifest["position"] = pos
        videos.append(manifest)
        time.sleep(1)  # be gentle with YouTube

    done = [v for v in videos if v.get("ok")]
    result = {
        "ok": True,
        "playlist": True,
        "id": info.get("id"),
        "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"),
        "url": info.get("webpage_url") or url,
        "video_count": total,
        "processed": len(done),
        "failed": [{"position": v["position"], "title": v.get("title"), "error": v.get("error")}
                   for v in videos if not v.get("ok")],
        "not_processed_count": len(left_over),
        "not_processed_positions": left_over[:200],
        "processed_duration": fmt_time(sum(v.get("duration_seconds") or 0 for v in done)),
        "outline": [{"position": i, "title": (e or {}).get("title"),
                     "duration": fmt_time((e or {}).get("duration") or 0)}
                    for i, e in enumerate(entries[:100], start=1)],
        "videos": videos,
    }
    add_playlist_note_info(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url")
    parser.add_argument("--frames", type=int, default=None,
                        help="max key frames per video (default 12; playlists default to none)")
    parser.add_argument("--no-frames", action="store_true", help="transcript and metadata only (fast)")
    parser.add_argument("--lang", help="caption language (default en; speech-to-text auto-detects if unset)")
    parser.add_argument("--transcribe", action="store_true",
                        help="skip captions and always transcribe the audio locally")
    parser.add_argument("--no-whisper", action="store_true",
                        help="never fall back to speech-to-text when captions are missing")
    parser.add_argument("--whisper-model", default="base",
                        help="Whisper size: tiny, base, small, medium (default base; bigger is slower but more accurate)")
    parser.add_argument("--playlist", action="store_true",
                        help="treat a watch?v=...&list=... link as the whole playlist (plain /playlist links are automatic)")
    parser.add_argument("--items", help="playlist positions to process, e.g. 1-5,8,10- (default: from the start)")
    parser.add_argument("--max-videos", type=int, default=10,
                        help="most videos to process per playlist call (default 10)")
    parser.add_argument("--out", help="output dir for a single video (default ~/.video-watcher/cache/<video id>)")
    parser.add_argument("--refresh", action="store_true", help="ignore the cache and fetch again")
    parser.add_argument("--cookies-from-browser", metavar="BROWSER",
                        help="use the login session of a browser (chrome, firefox, safari, edge, brave) for sites "
                             "that require login. Opt-in only; the platform may restrict the account.")
    parser.add_argument("--upgrade", action="store_true",
                        help="update yt-dlp first (try this when YouTube starts rejecting requests)")
    args = parser.parse_args()

    if not re.match(r"^https?://", args.url):
        fail("Expected a full http(s) video URL, got: " + args.url)
    if args.max_videos < 1:
        fail("--max-videos must be at least 1.")

    global COOKIES_FROM
    COOKIES_FROM = args.cookies_from_browser
    ensure_env(upgrade=args.upgrade)

    parsed = urlparse(args.url)
    list_id = (parse_qs(parsed.query).get("list") or [None])[0]
    if args.playlist or parsed.path.startswith("/playlist"):
        if not list_id:
            fail("No playlist id found in that link (expected ...?list=ID).")
        if args.out:
            log("Ignoring --out for playlists; files go to ~/.video-watcher/cache/<video id>.")
        result = process_playlist("https://www.youtube.com/playlist?list=" + list_id, args)
        print(json.dumps(result, indent=2))
        return

    n_frames = 0 if args.no_frames else (12 if args.frames is None else max(1, args.frames))
    manifest = process_video(args.url, args, n_frames, out=args.out)
    print(json.dumps(manifest, indent=2))
    if not manifest.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()

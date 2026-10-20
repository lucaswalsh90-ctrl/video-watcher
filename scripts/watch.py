#!/usr/bin/env python3
"""video-watcher: fetch a video's metadata, transcript and key frames (YouTube, plus Facebook, Reddit,
Instagram, TikTok, X and other sites yt-dlp supports), or read a video file from this computer.

Usage:
    watch.py URL_OR_FILE | --record SECONDS [--camera NAME] [--mic NAME] [--no-audio]
                 [--frames N] [--no-frames] [--lang en] [--transcribe]
                 [--no-whisper] [--whisper-model base] [--out DIR] [--refresh] [--upgrade]
                 [--playlist] [--items 1-5,8] [--max-videos 10]
                 [--cookies-from-browser chrome]

A /playlist?list=... URL is processed video by video (capped, transcript only by default).
A file path (a phone or camera recording, a screen capture, a voice memo) is read in place: nothing is
downloaded, the audio is transcribed locally, and frames are taken where the picture changes.

Prints one JSON manifest to stdout. Progress and warnings go to stderr.
On first run it creates a private virtualenv at ~/.video-watcher/venv and
installs yt-dlp and imageio-ffmpeg (which bundles ffmpeg). Videos with no
captions are transcribed locally with faster-whisper, installed on first use.
Nothing is installed system-wide.
"""
import argparse
import hashlib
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
from urllib.parse import parse_qs, unquote, urlparse

HOME = Path.home() / ".video-watcher"
VENV = HOME / "venv"
CACHE = HOME / "cache"
RECORDINGS = HOME / "recordings"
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


def run_whisper(audio, model_name, lang):
    """Local speech-to-text on an audio or video file. Returns (cues, detected_language, seconds).

    Runs on CPU, no account or key needed.
    """
    ensure_whisper()
    from faster_whisper import WhisperModel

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
    return cues, info.language, getattr(info, "duration", 0) or 0


def transcribe(url, outdir, model_name, lang):
    """Download a link's audio, then transcribe it. Returns (cues, detected_language, seconds)."""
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

    result = run_whisper(audio, model_name, lang)
    audio.unlink()
    return result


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


def scene_times(ffmpeg, video, threshold=0.25):
    """Seconds at which the picture changes a lot (a cut, a new slide, a turn of the camera).

    Looks at a small 4-frames-a-second copy so even a long 4K phone recording is quick to scan.
    """
    vf = "fps=4,scale=320:-2,select='gt(scene,%s)',showinfo" % threshold
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-i", str(video), "-an", "-vf", vf, "-f", "null", "-"]
    out = subprocess.run(cmd, capture_output=True, text=True).stderr
    return [float(t) for t in re.findall(r"pts_time:([\d.]+)", out)]


def pick_scene_aware_times(duration, scenes, n):
    """Frames just after each scene change (thinned evenly if there are too many), then even spacing fills the gaps."""
    cuts = [min(t + 0.15, max(duration - 0.1, 0)) for t in scenes if t < duration]
    if len(cuts) > n:
        step = len(cuts) / float(n)
        cuts = [cuts[int(i * step)] for i in range(n)]
    chosen = list(cuts)
    min_gap = duration / (2.0 * n)
    for i in range(n):
        if len(chosen) >= n:
            break
        t = duration * (i + 0.5) / n
        if all(abs(t - c) >= min_gap for c in chosen):
            chosen.append(t)
    return sorted(chosen)


# Longest side capped at 768 px, never scaled up. Works for landscape video and for portrait phone video.
FRAME_SCALE = "scale='if(gt(iw,ih),min(768,iw),-2)':'if(gt(iw,ih),-2,min(768,ih))'"


def grab_frames(ffmpeg, video, times, outdir):
    """Save one JPEG per timestamp. Returns [{"time", "seconds", "path"}]. ffmpeg turns phone video upright itself."""
    frames = []
    for i, t in enumerate(times, start=1):
        dest = outdir / ("frame_%02d_%s.jpg" % (i, fmt_time(t).replace(":", "m") + "s"))
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-ss", "%.2f" % t, "-i", str(video),
               "-frames:v", "1", "-vf", FRAME_SCALE, "-q:v", "4", str(dest)]
        if subprocess.run(cmd).returncode == 0 and dest.exists():
            frames.append({"time": fmt_time(t), "seconds": round(t, 1), "path": str(dest)})
    return frames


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

    frames = grab_frames(ffmpeg, video, pick_frame_times(duration, chapters, n), outdir)
    video.unlink()  # keep the cache small; frames are what matter
    return frames, duration


def read_cache(outdir, refresh, n_frames, desc_chars, platform):
    """A video's finished manifest from an earlier run, with paths re-pointed at the cache. None on a miss."""
    manifest_path = outdir / "manifest.json"
    if not manifest_path.exists() or refresh:
        return None
    cached = json.loads(manifest_path.read_text())
    if n_frames and not cached.get("frames"):
        return None
    cached["from_cache"] = True
    if not cached.get("platform"):  # cached before this field existed
        cached["platform"] = platform
    # Stored paths are absolute; re-point them at where the cache lives now (it may have moved).
    cached["dir"] = str(outdir)
    if cached.get("transcript_path"):
        cached["transcript_path"] = str(outdir / Path(cached["transcript_path"]).name)
    for frame in cached.get("frames") or []:
        frame["path"] = str(outdir / Path(frame["path"]).name)
    cached["description"] = (cached.get("description") or "")[:desc_chars]
    add_note_info(cached)
    return cached


def attach_transcript(manifest, outdir, cues, source):
    """Write the timestamped transcript next to the manifest and record where it is, or record that there is none."""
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

    cached = read_cache(outdir, args.refresh, n_frames, desc_chars, (info.get("extractor_key") or "unknown").lower())
    if cached:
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
    attach_transcript(manifest, outdir, cues, source)

    manifest["frames"] = []
    if n_frames and has_video:
        log("Downloading a low-res copy and grabbing key frames...")
        try:
            manifest["frames"], found = extract_frames(url, outdir, duration, chapters, n_frames)
            if not duration and found:
                manifest.update(duration_seconds=round(found, 1), duration=fmt_time(found))
        except Exception as exc:
            manifest["warnings"].append("Frame extraction failed: %s. Transcript is still available." % exc)

    (outdir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    manifest["description"] = manifest["description"][:desc_chars]
    add_note_info(manifest)  # after the cache write: the note location is looked up fresh on every run
    return manifest


def resolve_local(source):
    """The Path of a video file on this computer if `source` names one (plain path, ~/..., file:// or a
    drag-and-dropped path with backslash-escaped spaces), else None."""
    text = source.strip().strip("'\"")
    if text.startswith("file://"):
        text = unquote(urlparse(text).path)
    for candidate in (text, text.replace("\\ ", " ")):
        path = Path(candidate).expanduser()
        if path.is_file():
            return path.resolve()
    return None


def list_av_devices(ffmpeg):
    """The cameras and microphones ffmpeg can see on this Mac, as ({index: name}, {index: name}).

    Only lists names. It does not switch the camera on.
    """
    err = subprocess.run([ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                         capture_output=True, text=True).stderr
    video, audio, current = {}, {}, None
    for line in err.splitlines():
        if "AVFoundation video devices" in line:
            current = video
        elif "AVFoundation audio devices" in line:
            current = audio
        elif current is not None:
            m = re.search(r"\[(\d+)\]\s+(.+)$", line)
            if m:
                current[int(m.group(1))] = m.group(2).strip()
    return video, audio


def pick_device(devices, wanted, prefer, avoid):
    """An index from `devices`: the one the user named (by number or part of its name), else the first
    that looks right, skipping virtual devices such as screen capture or Zoom's audio."""
    if wanted is not None:
        if wanted.isdigit() and int(wanted) in devices:
            return int(wanted)
        for index, name in sorted(devices.items()):
            if wanted.lower() in name.lower():
                return index
        return None
    usable = [(i, n.lower()) for i, n in sorted(devices.items()) if not any(a in n.lower() for a in avoid)]
    for index, low in usable:
        if any(p in low for p in prefer):
            return index
    return usable[0][0] if usable else None


def play_sound(name):
    """A short macOS system sound, played without waiting for it. Quietly does nothing elsewhere."""
    path = "/System/Library/Sounds/%s.aiff" % name
    if os.path.exists(path):
        try:
            return subprocess.Popen(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    return None


def record_webcam(seconds, camera=None, mic=None, no_audio=False):
    """Record `seconds` from the Mac's camera and microphone. Returns (path, None) or (None, problem).

    The camera's first second is dark while it adjusts exposure, so it is recorded and thrown away. The
    start sound plays just after that second, so nothing the user says after the sound is lost. The clip
    is kept in ~/.video-watcher/recordings/ and never leaves this computer.
    """
    import imageio_ffmpeg

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    videos, audios = list_av_devices(ffmpeg)
    cam = pick_device(videos, camera, ("camera",), ("capture screen",))
    if cam is None:
        return None, ("No camera found%s. Cameras ffmpeg can see: %s." % (
            " matching %r" % camera if camera else "", ", ".join(videos.values()) or "none"))
    mic_index = None
    if not no_audio:
        mic_index = pick_device(audios, mic, ("microphone",), ("zoom", "teams", "blackhole", "aggregate", "multi-output"))
        if mic_index is None and mic:
            return None, "No microphone matching %r. Microphones ffmpeg can see: %s." % (mic, ", ".join(audios.values()) or "none")
    device = "%d:%s" % (cam, mic_index if mic_index is not None else "none")

    RECORDINGS.mkdir(parents=True, exist_ok=True)
    dest = RECORDINGS / ("recording-%s.mp4" % time.strftime("%Y%m%d-%H%M%S"))
    log("Recording %ds from '%s'%s. The camera light is on." % (
        seconds, videos[cam], " and '%s'" % audios[mic_index] if mic_index is not None else " (no sound)"))
    last_error = ""
    # Ask for 720p at 30 fps first; some cameras refuse those exact numbers, so retry with the camera's own defaults.
    for settings in (["-framerate", "30", "-video_size", "1280x720"], []):
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "avfoundation"] + settings + [
            "-i", device, "-ss", "1", "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-c:a", "aac", str(dest)]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        time.sleep(1.0)
        if proc.poll() is None:
            play_sound("Pop")  # start cue: speak or show the thing now
        try:
            # Normal runs end on their own. A camera stuck behind an unanswered macOS permission prompt never
            # delivers a frame, so give up after a generous wait instead of hanging forever.
            _, err = proc.communicate(timeout=seconds + 30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return None, ("The camera sent no video. macOS is probably waiting on a camera permission prompt, or the app "
                          "running this command cannot ask for one. Claude's built-in Code session cannot. Run it from the "
                          "Terminal panel or a Terminal window instead, and click Allow when macOS asks. Answer the prompt "
                          "within %d seconds." % (seconds + 30))
        if proc.returncode == 0 and dest.exists() and dest.stat().st_size > 1000:
            play_sound("Glass")  # done
            return dest, None
        last_error = (err or "").strip().splitlines()[-1] if (err or "").strip() else "ffmpeg stopped without a message"
        if dest.exists():
            dest.unlink()
    return None, ("Could not record from the camera (%s). The first time, macOS asks to allow camera and microphone "
                  "access: click Allow. If you chose Don't Allow earlier, open System Settings > Privacy & Security "
                  "> Camera (and Microphone), turn on the app that runs Claude Code (Claude, Terminal or iTerm), "
                  "then try again. Also check that no other app is holding the camera." % last_error)


def process_local(path, args, n_frames, out=None):
    """Metadata, transcript and key frames for a video (or audio) file on this computer. Returns a manifest dict.

    Reads the file in place: nothing is downloaded and the original is never changed. Like process_video,
    it never exits the process; problems come back as {"ok": False, "error": ...}.
    """
    import imageio_ffmpeg

    banner = media_banner(path)
    has_video, has_audio = "Video:" in banner, "Audio:" in banner
    duration = probe_duration(path)
    if not (has_video or has_audio):
        return {"ok": False, "url": str(path),
                "error": "That file is not a video or audio file this tool can read (%s)." % path.name}
    n_frames = n_frames if has_video else 0

    stat = path.stat()
    key = hashlib.sha1(("%s|%d|%d" % (path, stat.st_size, stat.st_mtime_ns)).encode()).hexdigest()[:12]
    vid = "local-" + key  # changes if the file is edited or replaced, so the cache never goes stale
    outdir = Path(out).expanduser() if out else CACHE / vid
    outdir.mkdir(parents=True, exist_ok=True)
    cached = read_cache(outdir, args.refresh, n_frames, 2000, "local")
    if cached:
        return cached

    made = re.search(r"creation_time\s*:\s*(\d{4})-(\d\d)-(\d\d)", banner)
    size = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", banner)
    sideways = re.search(r"rotation of -?(?:90|270)", banner)  # phones store portrait video turned on its side
    manifest = {
        "ok": True,
        "id": vid,
        "platform": "local",
        "url": str(path),
        "title": path.stem,
        "channel": None,
        "upload_date": "".join(made.groups()) if made else None,
        "duration_seconds": round(duration, 1),
        "duration": fmt_time(duration),
        "view_count": None,
        "description": "",
        "chapters": [],
        "resolution": "%sx%s" % (size.groups()[::-1] if sideways else size.groups()) if size else None,
        "kind": "video" if has_video else "audio",
        "dir": str(outdir),
        "warnings": [],
    }
    if not has_video:
        manifest["warnings"].append("This file is audio only, so there are no frames. Only the transcript is available.")

    cues, source = None, None
    if has_audio and not args.no_whisper:
        try:
            cues, detected, _ = run_whisper(path, args.whisper_model, args.lang)
            source = "speech-to-text (whisper %s, language %s)" % (args.whisper_model, detected)
            if cues:
                manifest["warnings"].append(
                    "Transcript was machine-generated from the audio. Names and jargon may be misheard; "
                    "flag doubtful terms.")
            else:
                manifest["warnings"].append("No speech was found: the clip is silent or music-only.")
        except Exception as exc:
            manifest["warnings"].append("Speech-to-text failed: %s" % exc)
    elif has_video and not has_audio:
        manifest["warnings"].append("The video has no audio track, so there is nothing spoken to transcribe.")
    attach_transcript(manifest, outdir, cues, source)

    manifest["frames"] = []
    if n_frames and has_video:
        log("Scanning for scene changes and grabbing key frames...")
        try:
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
            times = pick_scene_aware_times(duration, scene_times(ffmpeg, path), n_frames) if duration else []
            manifest["frames"] = grab_frames(ffmpeg, path, times, outdir)
            if not manifest["frames"]:
                manifest["warnings"].append("No frames could be extracted from this file.")
        except Exception as exc:
            manifest["warnings"].append("Frame extraction failed: %s. Transcript is still available." % exc)

    (outdir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    add_note_info(manifest)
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
    parser.add_argument("source", nargs="?", metavar="URL_OR_FILE",
                        help="a video link, or the path of a video file on this computer (leave out with --record)")
    parser.add_argument("--record", type=int, metavar="SECONDS",
                        help="record this many seconds from the Mac's camera and microphone, then watch the clip "
                             "(1 to 600; macOS asks for camera and microphone permission the first time)")
    parser.add_argument("--camera", help="with --record: which camera, by number or part of its name (default: the built-in one)")
    parser.add_argument("--mic", help="with --record: which microphone, by number or part of its name (default: the built-in one)")
    parser.add_argument("--no-audio", action="store_true", help="with --record: do not use the microphone")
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

    local = resolve_local(args.source) if args.source else None
    if args.record is not None:
        if args.source:
            fail("Give either a video or --record, not both.")
        if not 1 <= args.record <= 600:
            fail("--record takes a length in seconds from 1 to 600.")
    elif not local and not (args.source and re.match(r"^https?://", args.source)):
        fail("Expected a full http(s) video URL, the path of a video file on this computer, or --record SECONDS. "
             "Got: %s" % (args.source or "nothing"))
    if args.max_videos < 1:
        fail("--max-videos must be at least 1.")

    global COOKIES_FROM
    COOKIES_FROM = args.cookies_from_browser
    ensure_env(upgrade=args.upgrade)

    if args.record is not None:
        local, problem = record_webcam(args.record, args.camera, args.mic, args.no_audio)
        if problem:
            fail(problem)

    if local:
        n_frames = 0 if args.no_frames else (12 if args.frames is None else max(1, args.frames))
        manifest = process_local(local, args, n_frames, out=args.out)
        if args.record is not None:
            manifest["recorded_from_webcam"] = True
        print(json.dumps(manifest, indent=2))
        if not manifest.get("ok"):
            sys.exit(1)
        return

    parsed = urlparse(args.source)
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
    manifest = process_video(args.source, args, n_frames, out=args.out)
    print(json.dumps(manifest, indent=2))
    if not manifest.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()

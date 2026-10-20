# video-watcher

A Claude Code plugin that watches videos for you. Paste a link from YouTube or another supported site, or point it at a video you filmed yourself, ask a question or ask for a summary, and Claude reads the video's transcript and looks at key frames before it answers.

## What "watching" means here

Claude can't stream video, so the plugin collects three things:

1. **Metadata**: title, channel, length, description and chapters.
2. **Transcript**: the video's captions, grouped into timestamped paragraphs. Creator-written captions are used when they exist, otherwise YouTube's auto-generated ones.
3. **Key frames**: screenshots taken at chapter starts, or evenly spaced when the video has no chapters. Claude looks at them to catch slides, code, charts and demos that the audio doesn't describe.

Answers cite `[m:ss]` timestamps so you can jump to the moment.

## Install

Permanent install from this folder:

```bash
claude plugin marketplace add ~/Projects/Personal/Tools/video-watcher
claude plugin install video-watcher@video-watcher-local
```

The installed copy is a snapshot. After editing files here, run `claude plugin update video-watcher@video-watcher-local` to refresh it.

To test without installing, load it for one session:

```bash
claude --plugin-dir ~/Projects/Personal/Tools/video-watcher
```

## Use

```
/video-watcher:watch https://www.youtube.com/watch?v=VIDEO_ID
/video-watcher:watch https://youtu.be/VIDEO_ID what tools does the speaker recommend?
```

You can also paste a video link into a normal message and ask about it. The skill triggers on its own.

## Your own recordings

Film something on your phone or camera, get the file onto your Mac (AirDrop, Photos export, Drive, or a cable), then give Claude the path:

```
/video-watcher:watch ~/Downloads/IMG_4021.mov what is the person doing wrong in this clip?
/video-watcher:watch "~/Desktop/Screen Recording 2026-10-20.mov" summarize what I did
```

You can also drag the file into the chat and ask about it in plain words. The file is read in place. Nothing is uploaded and the original is never changed.

How it works for a file:

- **Sound:** the audio is transcribed on your Mac with Whisper, so spoken words are searchable and quotable with timestamps.
- **Picture:** the plugin scans for the moments the picture changes (a cut, a new scene, the camera turning) and takes a frame just after each one. Even spacing fills in the gaps. The default is 12 frames. For a short clip, ask for more, such as `--frames 30`.
- **Phone video:** portrait clips are turned upright, and iPhone `.mov` files (HEVC) work.
- **Audio only:** a voice memo gets a transcript and no frames.
- **Silent clips:** a recording with no sound track has no transcript, so the frames carry the answer.

### Record from your webcam

Ask Claude to record you, or run the script yourself:

```
python3 scripts/watch.py --record 15
```

The Mac's camera and microphone turn on for 15 seconds, then Claude watches the clip the same way as any other file.

- **Sounds:** a "Pop" marks the start and a "Glass" marks the end. The first second is recorded and thrown away while the camera adjusts its exposure, so wait for the Pop before you speak.
- **Length:** 1 to 600 seconds.
- **Other devices:** `--camera NAME` and `--mic NAME` choose a device by number or part of its name, for example an external camera or an iPhone Continuity Camera. `--no-audio` skips the microphone.
- **Permission:** the first time, macOS asks to allow the camera and microphone. Click Allow. If you said no before, switch it on in System Settings > Privacy & Security > Camera and Microphone for the app you run it from.
- **Where it works:** it works from Terminal and from the Terminal panel in the Claude desktop app. It does not work from Claude's built-in Code session in the desktop app, because that program has no way to ask macOS for camera permission. There the command waits about 30 seconds and then reports that the camera sent no video. In the desktop app, Claude runs it through the Terminal panel instead.
- **Where clips go:** `~/.video-watcher/recordings/`, on your Mac only. Delete them whenever you like.

This is still sampled, not every frame. A 30-frames-per-second clip has 30 images each second, and no model reads all of those. Dense sampling plus scene-change detection is the practical way to cover a clip.

## Other platforms

The same engine handles any site the downloader (`yt-dlp`) supports. What to expect, from testing:

| Site | Result |
|------|--------|
| YouTube | Full support, including playlists. |
| Facebook | Works without a login. Tested end to end. |
| Reddit | Works without a login. A silent clip has no transcript. |
| Instagram | A public reel worked with no login in testing. Some posts will still ask for one. |
| TikTok, X, Vimeo | Often need a login or block automated requests. Public posts sometimes work, so try the link. |
| Photo, carousel and text posts | No video to watch. Claude reports the caption and metadata only. |

When a site refuses, Claude says which one and that it asked for a login. No login is used by default.

**Using your own browser login (opt-in).** You can ask Claude to retry a specific link with `--cookies-from-browser chrome`. The script then reads your logged-in browser session to fetch that one post. Claude only does this when you ask for it. Be aware that Instagram, TikTok and similar sites can flag or restrict an account for automated access, and on macOS the system may ask you to approve keychain access. Cookie values are never printed or saved.

## Playlists

Paste a playlist link (`youtube.com/playlist?list=...`) and ask for a summary:

```
/video-watcher:watch https://www.youtube.com/playlist?list=PLAYLIST_ID
/video-watcher:watch https://www.youtube.com/playlist?list=PLAYLIST_ID just videos 3 to 5
```

- The first 10 videos are processed, transcript only. Claude tells you how many are left, and you can ask for the next batch.
- A single video link that carries `&list=` in the URL is still treated as one video. Say "the whole playlist" if you want all of it.
- A private, deleted or age-restricted video is skipped and reported. It doesn't stop the rest.
- Each video gets its own vault note, plus one playlist note that links them and pulls out themes across the videos.
- For very large playlists (about 20 videos or 5 hours or more), Claude checks with you before starting.

## Vault notes

Every video Claude watches leaves a markdown note in `~/Documents/Research Vault/raw/`, named like `2026-10-06-video-title-VIDEOID.md`. The note has the summary, key takeaways with timestamps that link to that moment in the video, anything notable on screen, and any questions you asked. Watching the same video again appends a follow-up section to its note instead of making a duplicate.

The plugin only writes to `raw/`, which is the inbox. Filing notes into the wiki is the vault's separate "compile" step.

To use a different vault, set `VIDEO_WATCHER_VAULT` to a folder that contains a `raw/` subfolder. If no such folder exists, the plugin skips saving. Tell Claude "don't save this one" to skip a single video.

## Requirements

- macOS or Linux with Python 3.10 or newer on the path (3.9 gets an outdated `yt-dlp` that YouTube rejects).
- Internet access for links and for first-time setup. A video file already on your Mac needs no internet once setup is done.

No other install is needed. On first run the plugin creates a private environment in `~/.video-watcher/venv` and installs `yt-dlp` and `imageio-ffmpeg` (which bundles ffmpeg) there. The first video with no captions also installs `faster-whisper` and downloads a Whisper model (about 150 MB for `base`) into `~/.cache/huggingface`. Nothing is installed system-wide. Transcripts and frames are cached in `~/.video-watcher/cache/<video id>/`. A downloaded video file is deleted after the frames are cut. Your own recordings are never copied into the cache, only their frames and transcript.

## Script options

The skill calls `scripts/watch.py`. You can also run it by hand with a link or a file path as the first argument:

| Flag | What it does |
|------|--------------|
| `--no-frames` | Transcript and metadata only. Faster, good for talks and podcasts. |
| `--frames N` | Number of key frames (default 12). |
| `--lang xx` | Caption language (default `en`). |
| `--transcribe` | Skip captions and transcribe the audio locally. |
| `--no-whisper` | Never fall back to speech-to-text. |
| `--whisper-model X` | `tiny`, `base` (default), `small` or `medium`. Bigger is slower and more accurate. |
| `--refresh` | Ignore the cache and fetch again. |
| `--upgrade` | Update `yt-dlp`. Try this when YouTube starts returning errors. |
| `--items 1-5,8,10-` | Playlists only: which positions to process. |
| `--max-videos N` | Playlists only: most videos per call (default 10). |
| `--playlist` | Treat a `watch?v=...&list=...` link as the whole playlist. |
| `--cookies-from-browser X` | Use that browser's login session (`chrome`, `firefox`, `safari`, `edge`, `brave`). Off unless you pass it. |

## Limits

- Frames are samples, so a brief on-screen detail between two frames can be missed.
- Audio beyond speech (music, tone) isn't analyzed.
- A video with no captions is transcribed on your computer with Whisper. It's free and private, but it mishears names and jargon more often than real captions do.
- Private, members-only, age-restricted and live videos can't be fetched.
- Playlists are processed in batches (10 videos by default, transcript only), so a very long playlist takes several calls.
- Very long videos work but produce long transcripts. Ask about a specific section for better answers.

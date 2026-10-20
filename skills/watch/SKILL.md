---
name: watch
description: Watches a video by pulling its transcript and key frames, then summarizes it or answers questions about it. Works on YouTube (including playlists), Facebook, Reddit, and Instagram, TikTok, X and other sites when they allow it, and on video files on this computer (phone or camera recordings, screen captures, voice memos). Can also record a short clip from the Mac's webcam and microphone when the user asks for it. Use when the user shares a video link or a video file path (.mp4, .mov, .m4v, .webm, .mkv), drags a video into the chat, asks to be recorded or filmed ("record me", "watch me do this", "look through my camera", "film this for 10 seconds"), or says "watch this video", "watch this recording", "I just filmed this", "what happens in this clip", "summarize this YouTube video", "summarize this reel", "what does this TikTok say", "summarize this playlist", "what does this video say about X", "give me the key takeaways from this video", or "what's on screen at 5:30".
argument-hint: <video-url-or-file-path-or-playlist-url> [question or focus]
allowed-tools: Bash, Read, Write, Edit
---

# Watch a video

Claude cannot stream video, so "watching" means three inputs: metadata, a timestamped transcript, and a handful of key frames. Read all three, then answer.

## Steps

1. **Get the source and the ask.** The first argument is the video URL or the path of a video file on this computer. Anything after it is the question or focus. With no question, produce a summary. If the user filmed something and has not said where the file is, ask for the path (they can drag the file into the chat) or look in `~/Movies`, `~/Downloads` and `~/Desktop` for the newest video before asking.

2. **Fetch the video data.** Run:

   ```bash
   python3 ${CLAUDE_PLUGIN_ROOT}/scripts/watch.py "<url-or-file-path>"
   ```

   Always quote the path; recordings often have spaces in the name. The first run sets up a private environment in `~/.video-watcher/` and takes a minute. Later runs are fast, and repeat sources come from cache. The script prints a JSON manifest. For a file, `platform` is `local`, and `kind` says whether it is video or audio only.

   Useful flags:
   - `--no-frames`: transcript and metadata only. Use for talk-style videos (podcasts, interviews, lectures with no slides) or when speed matters.
   - `--frames N`: change the number of key frames (default 12). For a short file recording (under about a minute), where every moment matters, use 24 to 30. More frames cost more reading, so do not go higher without a reason.
   - `--lang xx`: caption language (default `en`).
   - `--transcribe`: skip captions and transcribe the audio locally. Use when the user says the captions look wrong or garbled.
   - `--no-whisper`: never fall back to speech-to-text. Use when speed matters more than having a transcript.
   - `--whisper-model small`: slower, more accurate speech-to-text (default `base`). Use for heavy accents, jargon or names.
   - `--refresh`: skip the cache.
   - `--upgrade`: update the downloader.
   - `--cookies-from-browser chrome`: use the user's logged-in browser session. See "Other platforms" below. Never add this on your own.

3. **Handle failures.** If the link is a playlist, follow the Playlists section below instead of steps 4 to 7 as written. If `ok` is false, tell the user the `error` in plain words (private video, age restriction, live stream, playlist link) and stop. Do not guess at the content. If the error mentions an outdated downloader or the video should be public, rerun once with `--upgrade` before giving up. YouTube changes often and old versions break.

4. **Read the transcript.** Open the file at `transcript_path` with Read. Check `transcript_source`: creator captions are the most reliable, auto captions are decent, and "speech-to-text" means the video had no captions and the script transcribed the audio on this computer (the first such run downloads a model and takes longer). Machine transcripts mishear names and jargon, so flag doubtful terms. If `transcript_path` is null, say so up front and lean on the frames, title, chapters and description. Never present a summary as complete when there was no transcript.

5. **Look at the frames when they matter.** Frames are JPEGs listed under `frames`, each with a timestamp. Read the ones that help with the question: slides, code on screen, charts, demos, product shots. For a pure talking-head video, skip them. For a file recording, frames sit just after each detected change in the picture (a cut, a new scene, the camera turning), with even spacing filling the gaps, so they are the right ones to read for "what happened in this clip". A recording with no audio has no transcript: the frames are all there is, so read them all. For a visual question ("what's on the slide at 12:00"), read the frame nearest that time. If none is close enough, rerun with a higher `--frames` or tell the user which moment is not covered.

6. **Answer.**
   - Summary request: a one-paragraph gist, then the key points in order, each with a `[m:ss]` timestamp so the user can jump there.
   - Specific question: answer directly and cite timestamps.
   - Separate what was said (transcript) from what was shown (frames) when it matters.
   - Auto-generated captions contain errors, especially names and jargon. Flag a doubtful term instead of silently correcting it.
   - Do not add facts that are not in the video. If the video does not cover the question, say so.

7. **Save a vault note.** After answering, leave a note behind so the video is not lost. Skip this only when the user says not to save, or when `note_path` is null (no vault folder found; mention that in one line).

   - **New note** (`note_exists` is false): write the file at `note_path` with the Write tool, using the template below.
   - **Existing note** (`note_exists` is true): do not overwrite it. Read it, then append a `## Follow-up` section with the new question and answer, using Edit.
   - The vault is a Research Vault: `raw/` is the inbox and `wiki/` belongs to the librarian step. Never write into `wiki/`. The user says "compile" later to file notes into the wiki.
   - Tell the user the note's path in the last line of the reply.

   Template for a new note:

   ```markdown
   ---
   type: video-note
   platform: <platform>
   title: "<title>"
   channel: <channel>
   url: <url>
   video_id: <id>
   published: <YYYY-MM-DD from upload_date, or leave out if missing>
   duration: <duration>
   watched: <today, YYYY-MM-DD>
   transcript_source: <transcript_source>
   tags: [video, <platform>]
   ---

   # <title>

   <channel> · <duration> · [Watch on <Platform>](<url>)

   ## Summary

   <one-paragraph gist>

   ## Key Takeaways

   - [m:ss](<url>&t=<seconds>s) <point>   (plain `[m:ss] <point>` off YouTube)

   ## On screen

   <only if frames added something the transcript lacks: slides, code, charts, demos>

   ## Caveats

   <only if the transcript was machine-made or the video had gaps>

   ## Questions asked

   **<question>**: <answer>
   ```

   Include `## Questions asked` only when the user asked something specific beyond a summary. A plain "summarize it" is not a question to record.

   On YouTube, make each timestamp a link that jumps to that moment (`&t=<seconds>s` for a `watch?v=` URL, `?t=<seconds>` for a `youtu.be` URL). Other sites have no jump-to-time links, so write a plain `[m:ss]` there. Drop sections that would be empty. Write plainly: short sentences, no em dashes, no filler. Only include facts that are in the video.

## Files on this computer

Use this for anything the user filmed or saved: an iPhone or camera recording they AirDropped or copied over, a screen recording, a downloaded clip, or a voice memo. The file is read where it sits. Nothing is uploaded or downloaded, and the original is never changed.

- **Accepted paths:** a normal path, `~/...`, a `file://` link, or a path pasted from a drag-and-drop with backslash-escaped spaces. Formats are anything ffmpeg reads: `.mov` (iPhone, including HEVC), `.mp4`, `.m4v`, `.webm`, `.mkv`, and audio like `.m4a` or `.mp3`.
- **Portrait phone video** is turned upright automatically, and `resolution` reports the size as the user sees it.
- **Audio-only files** get a transcript and no frames (`kind` is `audio`).
- **Metadata is thin.** There is no channel, view count or description. `title` is the file name. `upload_date` is the recording date when the file carries one, otherwise null.
- **Transcript** always comes from local speech-to-text, so the usual machine-transcript caveat applies. A clip with no audio track says so in `warnings`.
- **Camera recordings are for the user's eyes.** Do not copy a file, its frames or its transcript anywhere outside this computer, and do not paste recordings of people into a web tool, unless the user asks.
- **Vault note:** write it as usual, with these changes. Put the file path in `url`, leave out `channel`, skip the "Watch on" link, and write plain `[m:ss]` timestamps because a local file has no jump-to-time link. Tag it `[video, local]`.
- **Saved copy:** the cache keeps the frames and transcript but never the video. If the user wants a recording kept with the note, they should store the file themselves.

## Recording from the webcam

Use this only when the user asks in this conversation to be recorded or for Claude to look through their camera. Never start a recording on your own, and never record again for a follow-up question: reuse the clip you already have.

1. **Say what is about to happen, in one line:** the camera and microphone turn on for N seconds, a "Pop" sound marks the start, and a "Glass" sound marks the end. The first second is thrown away while the camera adjusts, so the user should wait for the Pop before they speak or show the thing. If they gave no length, use 15 seconds. The most it takes is 600.
2. **Run it.** `--record N` replaces the file or link argument:

   ```bash
   python3 ${CLAUDE_PLUGIN_ROOT}/scripts/watch.py --record 15 --frames 24
   ```

   Other flags: `--camera NAME` and `--mic NAME` pick a device by number or part of its name (the default is the built-in camera and microphone), and `--no-audio` skips the microphone.
3. **In the Claude desktop app, run it in the Terminal panel.** Claude's built-in Code session cannot ask macOS for camera permission, so the same command hangs and then fails there with "The camera sent no video". Use the terminal tool instead (`run_in_terminal`) and send the output to a file so you can read it: `python3 .../watch.py --record 15 --frames 24 > /tmp/video-watcher-record.json 2>/tmp/video-watcher-record.log; echo finished`. Then read the JSON. In a plain Terminal session (`claude` run in Terminal), the normal Bash route works.
4. **The first time, macOS asks to allow the camera and microphone.** Tell the user before you run it that a prompt may appear and they need to click Allow within about 30 seconds. If they clicked Don't Allow earlier, they have to switch it on under System Settings > Privacy & Security > Camera and Microphone. You cannot do that for them.
5. **Then follow the file steps above.** The manifest has `recorded_from_webcam: true`, and `url` is the saved clip. Read the frames and answer the question the user asked before the recording. Say plainly that you saw sampled frames, not every frame.
6. **Privacy.** Clips are kept in `~/.video-watcher/recordings/` and never leave the computer. Tell the user the path in your reply and offer to delete the clip. Delete it right away if they say they do not want it kept. A frame in the cache can show a face, so do not paste frames or transcripts into any web tool or note outside the vault unless the user asks.

## Other platforms

The same steps work for any link the downloader supports. The manifest's `platform` field says which site it came from. Expect these results:

- **Facebook and Reddit videos** work without a login. A silent clip has no transcript.
- **Instagram reels, TikTok, X and Vimeo** are hit or miss. A public Instagram reel worked with no login in testing, and the script reads its length from the file because Instagram does not report one. Other posts need a login or block automated requests. By default no login is used, so the script may return `error_kind: login_or_blocked`. Tell the user which site refused and that it asked for a login. Do not retry with their browser session on your own.
- **Photo, carousel and text posts** have no video. The script warns about this. Report only the caption (in `description`) and the metadata, say there was nothing to watch, and do not invent what the images show.
- **Playlists** are YouTube only.

**Using the user's browser login (`--cookies-from-browser`).** Add this flag only when the user explicitly asks for it in this conversation, for a specific link. Before running it, tell them in one line what it does: the script reads their logged-in browser session to fetch that one post, and Instagram, TikTok and similar sites can flag or restrict an account for automated access. If they agree, run it with their browser name (usually `chrome`). On macOS the system may ask them to approve keychain access; they approve that themselves. Never save, print or copy cookie values anywhere.

## Playlists

Use this section when the link is a playlist (`youtube.com/playlist?list=...`) or the user says "the whole playlist". A single video link stays a single video even if it carries `&list=` in the URL. Add `--playlist` only when the user clearly wants the whole list from such a link.

1. **Run the script as usual.** It lists the playlist cheaply, then processes the first 10 videos, transcript only. Options:
   - `--items 1-5,8,10-`: pick positions.
   - `--max-videos N`: raise or lower the cap of 10.
   - `--frames N`: also grab frames for each video. Add it only when visuals matter, since it multiplies download time.
2. **Read the result.** `videos` holds one normal manifest per video, each with a `position`. `failed` lists videos that could not be read (private, deleted, age-restricted). `not_processed_count` and `not_processed_positions` say what was left out. `outline` lists the first 100 titles. `note_path` is the playlist note.
3. **Size check.** If the user asked for everything and the playlist has more than about 20 videos or 5 hours, say how big it is and confirm before running it. The cost is mostly transcript reading and local transcription time. Otherwise run the default first 10 and state how many remain and how to get them.
4. **Work through the videos one at a time.** For each video: read its transcript, write its vault note (step 7), then move on. Do not hold every transcript in mind at once. Follow steps 4 to 7 for each video, except skip frames unless they were requested.
5. **Write the playlist note** at the playlist's `note_path`. If `note_exists` is true, append a `## Update <today>` section listing the newly covered videos instead of rewriting.

   ```markdown
   ---
   type: youtube-playlist
   title: "<title>"
   channel: <channel>
   url: <url>
   playlist_id: <id>
   watched: <today, YYYY-MM-DD>
   videos_covered: <processed> of <video_count>
   tags: [youtube, playlist-note]
   ---

   # <title>

   <channel> · <video_count> videos, <processed> covered · [Open on YouTube](<url>)

   ## Overview

   <what the playlist is about, in a short paragraph>

   ## Videos

   1. [[<video note filename without .md>]] (<duration>): <one-line takeaway>

   ## Themes across the videos

   <points that repeat, build on each other or disagree; skip if the videos are unrelated>

   ## Not covered

   <failed videos with the reason, and the positions left out>
   ```

6. **Reply** with a short overview, one line per video, the cross-video themes, and what was left out. End with the playlist note's path.

## Follow-up questions

The manifest `dir` holds the transcript and frames. For follow-ups about the same video, reread those files instead of fetching again, then append to the existing note as described in step 7.

## Vault location

Notes go to `~/Documents/Research Vault/raw/` by default. The user can point the plugin elsewhere by setting the `VIDEO_WATCHER_VAULT` environment variable to a vault folder that contains a `raw/` subfolder.

## Limits to mention when relevant

- Frames are sampled, not continuous, so brief on-screen details can be missed. Say which moments are covered when the question is about one specific second.
- No audio analysis: music, tone and anything not spoken or shown on screen are invisible.
- Videos without captions are transcribed locally, which is slower and less accurate than real captions.

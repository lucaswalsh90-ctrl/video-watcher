---
name: watch
description: Watches a YouTube video by pulling its transcript and key frames, then summarizes it or answers questions about it. Use when the user shares a YouTube or youtu.be link, or says "watch this video", "summarize this YouTube video", "what does this video say about X", "give me the key takeaways from this video", or "what's on screen at 5:30".
argument-hint: <youtube-url> [question or focus]
allowed-tools: Bash, Read
---

# Watch a YouTube video

Claude cannot stream video, so "watching" means three inputs: metadata, a timestamped transcript, and a handful of key frames. Read all three, then answer.

## Steps

1. **Get the URL and the ask.** The first argument is the video URL. Anything after it is the question or focus. With no question, produce a summary.

2. **Fetch the video data.** Run:

   ```bash
   python3 ${CLAUDE_PLUGIN_ROOT}/scripts/watch.py "<url>"
   ```

   The first run sets up a private environment in `~/.claude-video/` and takes a minute. Later runs are fast, and repeat URLs come from cache. The script prints a JSON manifest.

   Useful flags:
   - `--no-frames`: transcript and metadata only. Use for talk-style videos (podcasts, interviews, lectures with no slides) or when speed matters.
   - `--frames N`: change the number of key frames (default 12).
   - `--lang xx`: caption language (default `en`).
   - `--transcribe`: skip captions and transcribe the audio locally. Use when the user says the captions look wrong or garbled.
   - `--no-whisper`: never fall back to speech-to-text. Use when speed matters more than having a transcript.
   - `--whisper-model small`: slower, more accurate speech-to-text (default `base`). Use for heavy accents, jargon or names.
   - `--refresh`: skip the cache.
   - `--upgrade`: update the downloader.

3. **Handle failures.** If `ok` is false, tell the user the `error` in plain words (private video, age restriction, live stream, playlist link) and stop. Do not guess at the content. If the error mentions an outdated downloader or the video should be public, rerun once with `--upgrade` before giving up. YouTube changes often and old versions break.

4. **Read the transcript.** Open the file at `transcript_path` with Read. Check `transcript_source`: creator captions are the most reliable, auto captions are decent, and "speech-to-text" means the video had no captions and the script transcribed the audio on this computer (the first such run downloads a model and takes longer). Machine transcripts mishear names and jargon, so flag doubtful terms. If `transcript_path` is null, say so up front and lean on the frames, title, chapters and description. Never present a summary as complete when there was no transcript.

5. **Look at the frames when they matter.** Frames are JPEGs listed under `frames`, each with a timestamp. Read the ones that help with the question: slides, code on screen, charts, demos, product shots. For a pure talking-head video, skip them. For a visual question ("what's on the slide at 12:00"), read the frame nearest that time. If none is close enough, rerun with a higher `--frames` or tell the user which moment is not covered.

6. **Answer.**
   - Summary request: a one-paragraph gist, then the key points in order, each with a `[m:ss]` timestamp so the user can jump there.
   - Specific question: answer directly and cite timestamps.
   - Separate what was said (transcript) from what was shown (frames) when it matters.
   - Auto-generated captions contain errors, especially names and jargon. Flag a doubtful term instead of silently correcting it.
   - Do not add facts that are not in the video. If the video does not cover the question, say so.

## Follow-up questions

The manifest `dir` holds the transcript and frames. For follow-ups about the same video, reread those files instead of fetching again.

## Limits to mention when relevant

- Frames are sampled, not continuous, so brief on-screen details can be missed.
- No audio analysis: music, tone and anything not spoken or shown on screen are invisible.
- Videos without captions are transcribed locally, which is slower and less accurate than real captions.

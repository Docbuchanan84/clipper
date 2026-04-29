# Clipper

Clipper is a local Windows web app for turning a YouTube video URL into local archive files:

- `video.mp4`
- optional `clips/clip-*.mp4`
- `transcript.md`
- `summary.txt`
- `metadata.json`

It downloads the video, captures captions or transcribes with Whisper, writes summaries through a configurable AI provider, and opens mpv for visual clip marking.

## Quick Start

Double-click `Start Clipper.bat`, then use the browser window it opens.

On first launch, Clipper installs local media tools under `tools/`:

- `yt-dlp`
- `ffmpeg`
- `mpv`

To stop it, close the server window, click **Close App**, or double-click `Stop Clipper.bat`.

Manual run:

```powershell
.\scripts\install-dependencies.ps1
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`.

## AI Summary Settings

Summary behavior is configured in `clipper-settings.json`.

Default provider:

```json
{
  "summary": {
    "provider": "codex_cli",
    "fallback_to_local": true
  }
}
```

Supported provider types:

- `codex_cli`: uses Codex CLI and writes the last message to a summary file.
- `claude_cli`: uses Claude Code CLI through stdout.
- `custom_cli`: runs any command that accepts the prompt on stdin.
- `openai_compatible`: calls an OpenAI-compatible chat completions endpoint.
- `local`: skips external AI and writes an extractive local summary.

Useful examples:

```json
{
  "summary": {
    "provider": "claude_cli",
    "providers": {
      "claude_cli": {
        "type": "cli",
        "command": "claude",
        "args": ["-p", "{model_args}"],
        "model_env": "CLAUDE_SUMMARY_MODEL",
        "model_args": ["--model", "{model}"],
        "input": "stdin",
        "output": "stdout",
        "timeout_seconds": 300
      }
    }
  }
}
```

```json
{
  "summary": {
    "provider": "openai_compatible",
    "providers": {
      "openai_compatible": {
        "type": "openai_compatible",
        "endpoint": "https://api.openai.com/v1/chat/completions",
        "api_key_env": "OPENAI_API_KEY",
        "model": "gpt-4.1-mini"
      }
    }
  }
}
```

If the configured AI fails and `fallback_to_local` is `true`, Clipper still writes a local extractive summary so the job completes.

## Clipping Workflow

Run a job with **Keep video** enabled, then click **Create Clips** on the Video output row.

In mpv:

- `I` sets an in point.
- `O` sets an out point and saves the clip pair.
- `P` processes all saved clip pairs.

The mpv overlay shows the clip timeline and a **Process Clips** target. Clips are created in the same run folder under `clips/`.

## Runtime Files

- `clipper-preferences.json` stores local UI preferences and output folder choices.
- `clipper-settings.json` stores deployable AI provider settings.
- `tools/` stores downloaded media binaries and is intentionally not committed.
- `outputs/` stores generated run artifacts and is intentionally not committed.

## Notes

- Uses YouTube manual subtitles first, then auto-captions.
- Falls back to local `faster-whisper` transcription when captions are unavailable.
- Processes one job at a time to avoid accidental large downloads.
- On machines without Codex or Claude CLI, use `openai_compatible`, `custom_cli`, or `local` in `clipper-settings.json`.

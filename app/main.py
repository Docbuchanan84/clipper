from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "static"
OUTPUTS_DIR = ROOT / "outputs"
PREFERENCES_PATH = ROOT / "clipper-preferences.json"
SETTINGS_PATH = Path(os.getenv("CLIPPER_SETTINGS", str(ROOT / "clipper-settings.json"))).expanduser()
TOOLS_DIR = ROOT / "tools"
LOCAL_YTDLP = TOOLS_DIR / "yt-dlp" / "yt-dlp.exe"
LOCAL_FFMPEG = TOOLS_DIR / "ffmpeg" / "bin" / "ffmpeg.exe"
LOCAL_MPV = TOOLS_DIR / "mpv" / "mpv.exe"
CODEX_YTDLP = Path.home() / ".codex" / "skills" / "yt-dlp" / "scripts" / "ytdlp.ps1"
CODEX_FFMPEG = Path.home() / ".codex" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe"
CODEX_MPV = Path.home() / ".codex" / "tools" / "mpv" / "mpv.exe"
YTDLP = LOCAL_YTDLP
FFMPEG = LOCAL_FFMPEG
MPV = LOCAL_MPV
MPV_SCRIPT = ROOT / "scripts" / "clipper-picker.lua"
STOP_SCRIPT = ROOT / "scripts" / "stop-app.ps1"
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
DEFAULT_SUMMARY_TIMEOUT_SECONDS = int(os.getenv("CLIPPER_SUMMARY_TIMEOUT_SECONDS", os.getenv("CODEX_SUMMARY_TIMEOUT_SECONDS", "300")))


class ClipRangeRequest(BaseModel):
    start: str
    end: str


class StartJobRequest(BaseModel):
    url: str
    clip_ranges: list[ClipRangeRequest] = Field(default_factory=list)
    clips_only: bool = False
    save_metadata: bool = True
    capture_transcript: bool = True
    create_summary: bool = True
    output_parent: str | None = None
    video_quality: str | None = None
    audio_quality: str | None = None
    transcript_mode: str | None = None


class OpenPathRequest(BaseModel):
    path: str
    kind: str


class PickerOpenRequest(BaseModel):
    output_dir: str
    video_path: str


class PickerProcessRequest(BaseModel):
    output_dir: str
    ranges: list[ClipRangeRequest] = Field(default_factory=list)


class Preferences(BaseModel):
    output_parent: str = str(OUTPUTS_DIR)
    video_quality: str = "best"
    audio_quality: str = "best"
    save_metadata: bool = True
    capture_transcript: bool = True
    create_summary: bool = True
    transcript_mode: str = "auto"


@dataclass
class Job:
    id: str
    url: str
    clip_ranges: list[ClipRangeRequest] = field(default_factory=list)
    clips_only: bool = False
    save_metadata: bool = True
    capture_transcript: bool = True
    create_summary: bool = True
    output_parent: str | None = None
    video_quality: str = "best"
    audio_quality: str = "best"
    transcript_mode: str = "auto"
    transcript_source: str | None = None
    transcript_word_count: int | None = None
    status: str = "queued"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    logs: list[str] = field(default_factory=list)
    output_dir: str | None = None
    files: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def log(self, message: str) -> None:
        self.updated_at = datetime.now(timezone.utc).isoformat()
        self.logs.append(f"{datetime.now().strftime('%H:%M:%S')} {message}")

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "clip_ranges": [clip.model_dump() for clip in self.clip_ranges],
            "clips_only": self.clips_only,
            "save_metadata": self.save_metadata,
            "capture_transcript": self.capture_transcript,
            "create_summary": self.create_summary,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "logs": self.logs,
            "output_dir": self.output_dir,
            "files": self.files,
            "error": self.error,
            "transcript_source": self.transcript_source,
            "transcript_word_count": self.transcript_word_count,
            "transcript_mode": self.transcript_mode,
        }


jobs: dict[str, Job] = {}
jobs_lock = threading.Lock()
runner_lock = threading.Lock()
picker_lock = threading.Lock()
picker_session: dict[str, Any] = {
    "output_dir": None,
    "video_path": None,
    "process": None,
    "opened_at": None,
}

app = FastAPI(title="Clipper")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/preferences")
def get_preferences() -> dict[str, Any]:
    return load_preferences().model_dump()


@app.post("/api/preferences")
def update_preferences(preferences: Preferences) -> dict[str, Any]:
    preferences = normalize_preferences(preferences)
    output_parent = Path(preferences.output_parent).expanduser()
    try:
        output_parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Cannot create output folder: {exc}") from exc
    save_preferences(preferences)
    return preferences.model_dump()


@app.post("/api/jobs")
def start_job(request: StartJobRequest) -> dict[str, Any]:
    url = clean_youtube_url(request.url)
    if not is_supported_youtube_url(url):
        raise HTTPException(status_code=400, detail="Enter a valid YouTube video URL.")
    validate_clip_ranges(request.clip_ranges)
    if not any([not request.clips_only, request.save_metadata, request.capture_transcript]):
        raise HTTPException(status_code=400, detail="Choose at least one output before starting.")
    preferences = load_preferences()
    capture_transcript = request.capture_transcript
    create_summary = request.create_summary if capture_transcript else False
    transcript_mode = validate_transcript_mode(request.transcript_mode or preferences.transcript_mode)

    with jobs_lock:
        if any(job.status in {"queued", "running"} for job in jobs.values()):
            raise HTTPException(status_code=409, detail="A job is already running. Wait for it to finish before starting another.")

        job = Job(
            id=uuid.uuid4().hex[:12],
            url=url,
            clip_ranges=request.clip_ranges,
            clips_only=request.clips_only,
            save_metadata=request.save_metadata,
            capture_transcript=capture_transcript,
            create_summary=create_summary,
            output_parent=request.output_parent,
            video_quality=request.video_quality or preferences.video_quality,
            audio_quality=request.audio_quality or preferences.audio_quality,
            transcript_mode=transcript_mode,
        )
        jobs[job.id] = job

    thread = threading.Thread(target=run_job, args=(job,), daemon=True)
    thread.start()
    return job.public()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job.public()


@app.get("/api/latest-run")
def latest_run() -> dict[str, Any]:
    output_parent = resolve_output_parent(None)
    run_files = sorted(output_parent.rglob("run.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not run_files:
        raise HTTPException(status_code=404, detail="No runs found.")

    return latest_run_for_path(run_files[0])


def latest_run_for_path(run_path: Path) -> dict[str, Any]:
    try:
        run_data = json.loads(run_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail="Latest run manifest is not valid JSON.") from exc

    files = dict(run_data.get("files") or {})
    files["run"] = str(run_path)
    return {
        "id": run_path.parent.name,
        "url": run_data.get("url", ""),
        "clip_ranges": run_data.get("clip_ranges", []),
        "clips_only": run_data.get("clips_only", False),
        "save_metadata": run_data.get("save_metadata", False),
        "capture_transcript": run_data.get("capture_transcript", False),
        "create_summary": run_data.get("create_summary", False),
        "status": "completed",
        "created_at": run_data.get("processed_at"),
        "updated_at": run_data.get("processed_at"),
        "logs": run_data.get("logs") or ["Loaded latest run from disk."],
        "output_dir": str(run_path.parent),
        "files": files,
        "error": None,
        "transcript_source": run_data.get("transcript_source"),
        "transcript_word_count": run_data.get("transcript_word_count"),
        "transcript_mode": run_data.get("transcript_mode", "auto"),
    }


@app.post("/api/open")
def open_path(request: OpenPathRequest) -> dict[str, str]:
    target = resolve_output_path(request.path)
    if request.kind == "folder":
        if target.is_file():
            target = target.parent
        if not target.is_dir():
            raise HTTPException(status_code=404, detail="Folder not found.")
    elif request.kind == "file":
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found.")
    else:
        raise HTTPException(status_code=400, detail="Open kind must be file or folder.")

    open_local_path(target)
    return {"status": "opened", "path": str(target)}


@app.post("/api/picker/open")
def open_picker(request: PickerOpenRequest) -> dict[str, Any]:
    output_dir = resolve_output_path(request.output_dir)
    video_path = resolve_output_path(request.video_path)
    if not output_dir.is_dir():
        raise HTTPException(status_code=404, detail="Output folder not found.")
    if not video_path.is_file():
        raise HTTPException(status_code=404, detail="Video file not found.")
    if video_path.parent != output_dir:
        raise HTTPException(status_code=400, detail="Video must belong to the selected output folder.")
    mpv = mpv_binary()
    if not mpv:
        raise HTTPException(status_code=503, detail="mpv is not installed. Run scripts/install-dependencies.ps1.")
    if not MPV_SCRIPT.exists():
        raise HTTPException(status_code=500, detail=f"Clipper mpv script is missing at {MPV_SCRIPT}.")

    with picker_lock:
        stop_picker_locked()
        env = os.environ.copy()
        env.update(
            {
                "CLIPPER_API_URL": "http://127.0.0.1:8000",
                "CLIPPER_OUTPUT_DIR": str(output_dir),
                "CLIPPER_VIDEO_PATH": str(video_path),
                "CLIPPER_LOG_PATH": str(output_dir / "clipper-mpv.log"),
            }
        )
        process = subprocess.Popen(
            [
                mpv,
                str(video_path),
                "--force-window=yes",
                "--pause",
                f"--script={MPV_SCRIPT}",
                "--title=Clipper Picker",
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        picker_session.update(
            {
                "output_dir": str(output_dir),
                "video_path": str(video_path),
                "process": process,
                "opened_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    return {"status": "opened", "output_dir": str(output_dir), "video_path": str(video_path)}


@app.post("/api/picker/process")
def process_picker(request: PickerProcessRequest) -> dict[str, Any]:
    output_dir = resolve_output_path(request.output_dir)
    validate_clip_ranges(request.ranges)
    if not request.ranges:
        raise HTTPException(status_code=400, detail="Add at least one clip before approving.")

    run_path = output_dir / "run.json"
    if not run_path.is_file():
        raise HTTPException(status_code=404, detail="Run manifest not found.")
    try:
        run_data = json.loads(run_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail="Run manifest is not valid JSON.") from exc

    files = dict(run_data.get("files") or {})
    video_path = Path(files.get("video") or output_dir / "video.mp4")
    if not video_path.is_absolute():
        video_path = output_dir / video_path
    if not video_path.is_file():
        raise HTTPException(status_code=404, detail="Video file not found for clipping.")

    clip_paths = generate_clips(video_path, output_dir, request.ranges)
    files["clips"] = [str(path) for path in clip_paths]
    if run_data.get("save_metadata", True):
        files["clip_metadata"] = write_clip_metadata(output_dir, request.ranges, clip_paths)

    run_data["clip_ranges"] = [clip.model_dump() for clip in request.ranges]
    run_data["files"] = files
    run_data["clips_processed_at"] = datetime.now(timezone.utc).isoformat()

    run_path.write_text(json.dumps(run_data, indent=2, ensure_ascii=False), encoding="utf-8")

    return latest_run_for_path(run_path)


@app.post("/api/shutdown")
def shutdown() -> dict[str, str]:
    if not STOP_SCRIPT.exists():
        raise HTTPException(status_code=404, detail="Stop script not found.")

    def stop_later() -> None:
        time.sleep(0.5)
        subprocess.Popen(
            ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(STOP_SCRIPT)],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    threading.Thread(target=stop_later, daemon=True).start()
    return {"status": "stopping"}


def run_job(job: Job) -> None:
    with runner_lock:
        try:
            job.status = "running"
            job.log("Inspecting URL.")
            metadata = inspect_url(job.url)
            if metadata.get("_type") in {"playlist", "multi_video"} or metadata.get("entries"):
                raise RuntimeError("Playlists are intentionally not supported in the MVP. Use a single video URL.")

            video_id = str(metadata.get("id") or "video")
            title = str(metadata.get("title") or video_id)
            output_parent = resolve_output_parent(job.output_parent)
            output_dir = unique_output_dir(title, video_id, output_parent)
            output_dir.mkdir(parents=True, exist_ok=True)
            job.output_dir = str(output_dir)

            if job.save_metadata:
                metadata_path = output_dir / "metadata.json"
                metadata_path.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
                job.files["metadata"] = str(metadata_path)

            job.log("Downloading video.")
            video_path = download_video(job.url, output_dir, job.video_quality, job.audio_quality)
            job.files["video"] = str(video_path)

            transcript: str | None = None
            transcript_source: str | None = None
            if job.capture_transcript:
                transcript, transcript_source = capture_transcript(job, output_dir, video_path, metadata)
                job.transcript_source = transcript_source
                job.transcript_word_count = len(transcript.split())

                transcript_path = output_dir / "transcript.md"
                transcript_path.write_text(format_transcript_markdown(transcript, title, job.url, transcript_source), encoding="utf-8")
                job.files["transcript"] = str(transcript_path)

            if job.capture_transcript and job.create_summary and transcript:
                job.log("Summarizing.")
                summary = summarize_transcript(transcript, title, job.url)
                summary_path = output_dir / "summary.txt"
                summary_path.write_text(to_plain_text(summary).strip() + "\n", encoding="utf-8")
                job.files["summary"] = str(summary_path)

            job.log("Done.")
            run_metadata = {
                "processed_at": datetime.now(timezone.utc).isoformat(),
                "url": job.url,
                "title": title,
                "id": video_id,
                "clip_ranges": [clip.model_dump() for clip in job.clip_ranges],
                "clips_only": job.clips_only,
                "save_metadata": job.save_metadata,
                "capture_transcript": job.capture_transcript,
                "create_summary": job.create_summary,
                "video_quality": job.video_quality,
                "audio_quality": job.audio_quality,
                "transcript_mode": job.transcript_mode,
                "transcript_source": transcript_source,
                "transcript_word_count": job.transcript_word_count,
                "logs": job.logs,
                "files": job.files,
            }

            if job.clips_only:
                video_path.unlink(missing_ok=True)
                job.files.pop("video", None)
                run_metadata["files"] = job.files

            run_path = output_dir / "run.json"
            job.files["run"] = str(run_path)
            run_metadata["files"] = job.files
            run_path.write_text(json.dumps(run_metadata, indent=2, ensure_ascii=False), encoding="utf-8")
            job.status = "completed"
        except Exception as exc:
            job.error = str(exc)
            job.status = "failed"
            job.log(f"Failed: {exc}")
        finally:
            job.updated_at = datetime.now(timezone.utc).isoformat()


def clean_youtube_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url

    host = parsed.netloc.lower().removeprefix("www.")
    query = parse_qs(parsed.query)

    if host in {"youtube.com", "m.youtube.com"} and parsed.path == "/watch":
        video_id = first_query_value(query, "v")
        return f"https://www.youtube.com/watch?v={video_id}" if video_id else url

    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/")[0]
        return f"https://www.youtube.com/watch?v={video_id}" if video_id else url

    if (host == "youtube.com" or host.endswith(".youtube.com")) and parsed.path.startswith("/shorts/"):
        video_id = parsed.path.removeprefix("/shorts/").split("/")[0]
        return f"https://www.youtube.com/shorts/{video_id}" if video_id else url

    return url


def first_query_value(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    if not values:
        return None
    value = values[0].strip()
    return value or None


def is_supported_youtube_url(url: str) -> bool:
    try:
        parsed = urlparse(clean_youtube_url(url))
    except ValueError:
        return False
    host = parsed.netloc.lower().removeprefix("www.")
    if host in {"youtube.com", "m.youtube.com"} and parsed.path == "/watch":
        return bool(parse_qs(parsed.query).get("v"))
    if host == "youtu.be" and parsed.path.strip("/"):
        return True
    if (host == "youtube.com" or host.endswith(".youtube.com")) and parsed.path.startswith("/shorts/"):
        return True
    return False


def resolve_output_path(raw_path: str) -> Path:
    try:
        target = Path(raw_path).expanduser().resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail="Invalid output path.") from exc

    if not target.exists():
        raise HTTPException(status_code=404, detail="Output path not found.")
    return target


def load_preferences() -> Preferences:
    if not PREFERENCES_PATH.exists():
        return Preferences()
    try:
        return normalize_preferences(Preferences.model_validate_json(PREFERENCES_PATH.read_text(encoding="utf-8")))
    except Exception:
        return Preferences()


def save_preferences(preferences: Preferences) -> None:
    PREFERENCES_PATH.write_text(preferences.model_dump_json(indent=2), encoding="utf-8")


def normalize_preferences(preferences: Preferences) -> Preferences:
    preferences.transcript_mode = validate_transcript_mode(preferences.transcript_mode)
    if not preferences.capture_transcript:
        preferences.create_summary = False
    return preferences


def validate_transcript_mode(value: str | None) -> str:
    mode = (value or "auto").strip().lower()
    if mode not in {"auto", "whisper", "captions"}:
        raise HTTPException(status_code=400, detail="Transcript source must be auto, whisper, or captions.")
    return mode


def resolve_output_parent(path: str | None) -> Path:
    selected = path or load_preferences().output_parent
    resolved = Path(selected).expanduser().resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def open_local_path(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, str(path)])


def stop_picker_locked() -> None:
    process = picker_session.get("process")
    if process and process.poll() is None:
        process.terminate()
    picker_session.update(
        {
            "output_dir": None,
            "video_path": None,
            "process": None,
            "opened_at": None,
        }
    )


def load_run_ranges(output_dir: Path) -> list[dict[str, str]]:
    run_path = output_dir / "run.json"
    if not run_path.is_file():
        return []
    try:
        run_data = json.loads(run_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    ranges = run_data.get("clip_ranges") or []
    return [{"start": str(item.get("start", "")), "end": str(item.get("end", ""))} for item in ranges if isinstance(item, dict)]


def validate_clip_ranges(ranges: list[ClipRangeRequest]) -> None:
    for index, clip_range in enumerate(ranges, start=1):
        start = parse_timecode(clip_range.start)
        end = parse_timecode(clip_range.end)
        if start is None or end is None:
            raise HTTPException(status_code=400, detail=f"Clip {index} needs valid start and end times.")
        if end <= start:
            raise HTTPException(status_code=400, detail=f"Clip {index} end time must be after start time.")


def parse_timecode(value: str) -> float | None:
    text = value.strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    if not re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?", text):
        return None
    parts = text.split(":")
    try:
        if len(parts) == 2:
            minutes = int(parts[0])
            seconds = float(parts[1])
            return minutes * 60 + seconds
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = float(parts[2])
        return hours * 3600 + minutes * 60 + seconds
    except ValueError:
        return None


def format_seconds(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def clip_slug(value: float) -> str:
    total_seconds = int(value)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}{minutes:02d}{seconds:02d}"


def generate_clips(video_path: Path, output_dir: Path, ranges: list[ClipRangeRequest]) -> list[Path]:
    ffmpeg = ffmpeg_binary()
    clips_dir = output_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    clip_paths: list[Path] = []

    for index, clip_range in enumerate(ranges, start=1):
        start = parse_timecode(clip_range.start)
        end = parse_timecode(clip_range.end)
        if start is None or end is None or end <= start:
            raise RuntimeError(f"Clip {index} has an invalid range.")

        clip_path = clips_dir / f"clip-{index:02d}-{clip_slug(start)}-{clip_slug(end)}.mp4"
        command = [
            ffmpeg,
            "-y",
            "-ss",
            format_seconds(start),
            "-i",
            str(video_path),
            "-t",
            format_seconds(end - start),
            "-c",
            "copy",
            "-avoid_negative_ts",
            "make_zero",
            str(clip_path),
        ]
        result = subprocess.run(command, text=True, capture_output=True, encoding="utf-8", errors="replace")
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout).strip() or f"Clip {index} failed.")
        clip_paths.append(clip_path)

    return clip_paths


def write_clip_metadata(output_dir: Path, ranges: list[ClipRangeRequest], clip_paths: list[Path]) -> list[str]:
    metadata_paths: list[str] = []
    for index, (clip_range, clip_path) in enumerate(zip(ranges, clip_paths), start=1):
        metadata_path = clip_path.with_suffix(".json")
        metadata_path.write_text(
            json.dumps(
                {
                    "clip": index,
                    "start": clip_range.start,
                    "end": clip_range.end,
                    "file": str(clip_path),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        metadata_paths.append(str(metadata_path))
    return metadata_paths


def ffmpeg_binary() -> str:
    if FFMPEG.exists():
        return str(FFMPEG)
    if CODEX_FFMPEG.exists():
        return str(CODEX_FFMPEG)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    raise RuntimeError("ffmpeg is required but was not found. Run scripts/install-dependencies.ps1.")


def mpv_binary() -> str | None:
    if MPV.exists():
        return str(MPV)
    if CODEX_MPV.exists():
        return str(CODEX_MPV)
    return shutil.which("mpv.exe") or shutil.which("mpv")


def safe_filename(value: str, fallback: str = "video", max_length: int = 120) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = fallback
    reserved = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "LPT1", "LPT2", "LPT3"}
    if cleaned.upper() in reserved:
        cleaned = f"{cleaned}-file"
    return cleaned[:max_length].rstrip(" .")


def unique_output_dir(title: str, video_id: str, output_parent: Path | None = None) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = (output_parent or OUTPUTS_DIR) / f"{safe_filename(title, max_length=92)} [{safe_filename(video_id, 'id', 32)}] - {stamp}"
    candidate = base
    suffix = 2
    while candidate.exists():
        candidate = Path(f"{base} ({suffix})")
        suffix += 1
    return candidate


def run_ytdlp(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    if YTDLP.exists():
        command = [str(YTDLP), *args]
    elif CODEX_YTDLP.exists():
        command = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(CODEX_YTDLP), *args]
    else:
        ytdlp = shutil.which("yt-dlp.exe") or shutil.which("yt-dlp")
        if not ytdlp:
            raise RuntimeError("yt-dlp was not found. Run scripts/install-dependencies.ps1.")
        command = [ytdlp, *args]
    result = subprocess.run(command, cwd=cwd or ROOT, text=True, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(detail or f"yt-dlp failed with exit code {result.returncode}")
    return result


def inspect_url(url: str) -> dict[str, Any]:
    result = run_ytdlp(["--dump-single-json", "--skip-download", "--no-playlist", url])
    return json.loads(result.stdout)


def ytdlp_format(video_quality: str, audio_quality: str) -> str:
    video_limits = {
        "best": "",
        "1080p": "[height<=1080]",
        "720p": "[height<=720]",
        "480p": "[height<=480]",
    }
    audio_limits = {
        "best": "",
        "high": "[abr<=192]",
        "medium": "[abr<=128]",
        "low": "[abr<=64]",
    }
    video_limit = video_limits.get(video_quality, "")
    audio_limit = audio_limits.get(audio_quality, "")
    return f"bv*[ext=mp4]{video_limit}+ba[ext=m4a]{audio_limit}/b[ext=mp4]{video_limit}/b"


def download_video(url: str, output_dir: Path, video_quality: str = "best", audio_quality: str = "best") -> Path:
    before = set(output_dir.iterdir())
    run_ytdlp([
        "--no-playlist",
        "-P",
        str(output_dir),
        "-o",
        "video.%(ext)s",
        "-f",
        ytdlp_format(video_quality, audio_quality),
        "--merge-output-format",
        "mp4",
        url,
    ])
    candidates = sorted(output_dir.glob("video*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    if candidates:
        final = output_dir / "video.mp4"
        if candidates[0] != final:
            candidates[0].replace(final)
        return final

    new_files = set(output_dir.iterdir()) - before
    media = [p for p in new_files if p.is_file() and p.suffix.lower() in {".mp4", ".mkv", ".webm"}]
    if media:
        final = output_dir / "video.mp4"
        media[0].replace(final)
        return final
    raise RuntimeError("Video download finished but no media file was found.")


def capture_transcript(job: Job, output_dir: Path, video_path: Path, metadata: dict[str, Any]) -> tuple[str, str]:
    duration = metadata_duration_seconds(metadata)
    if job.transcript_mode == "whisper":
        job.log("Transcribing audio with Whisper.")
        return transcribe_with_whisper(video_path, output_dir)

    if job.transcript_mode in {"auto", "captions"}:
        job.log("Checking manual captions.")
        transcript, source = fetch_subtitles(job.url, output_dir, automatic=False, expected_duration=duration, logger=job.log)
        if transcript:
            return transcript, source

        job.log("Checking auto-captions.")
        transcript, source = fetch_subtitles(job.url, output_dir, automatic=True, expected_duration=duration, logger=job.log)
        if transcript:
            return transcript, source

    if job.transcript_mode == "captions":
        raise RuntimeError("No complete YouTube captions were available. Use Auto reliable or Whisper.")

    job.log("Transcribing audio with Whisper.")
    return transcribe_with_whisper(video_path, output_dir)


def fetch_subtitles(
    url: str,
    output_dir: Path,
    automatic: bool,
    expected_duration: float | None = None,
    logger: Callable[[str], None] | None = None,
) -> tuple[str | None, str | None]:
    sub_dir = output_dir / ("auto-captions" if automatic else "subtitles")
    source_label = "auto-captions" if automatic else "manual captions"
    sub_dir.mkdir(parents=True, exist_ok=True)
    args = [
        "--no-playlist",
        "-P",
        str(sub_dir),
        "-o",
        "captions.%(ext)s",
        "--sub-langs",
        "en.*",
        "--sub-format",
        "vtt/srt/best",
        "--skip-download",
        "--force-overwrites",
    ]
    args.append("--write-auto-subs" if automatic else "--write-subs")
    try:
        run_ytdlp(args + [url])
    except RuntimeError:
        if logger:
            logger(f"{source_label.capitalize()} unavailable.")
        return None, None

    caption_files = sorted(list(sub_dir.glob("captions*.vtt")) + list(sub_dir.glob("captions*.srt")), key=lambda p: p.stat().st_size, reverse=True)
    for caption_file in caption_files:
        quality_issue = subtitle_quality_issue(caption_file, expected_duration)
        if quality_issue:
            if logger:
                logger(f"{source_label.capitalize()} rejected: {quality_issue}.")
            continue
        text = caption_to_text(caption_file)
        word_count = len(text.split())
        if word_count < 20:
            if logger:
                logger(f"{source_label.capitalize()} rejected: only {word_count} words.")
            continue
        if not caption_text_appears_complete(text):
            if logger:
                logger(f"{source_label.capitalize()} rejected: text appears cut off.")
            continue
        if logger:
            logger(f"Using {source_label} ({word_count} words).")
            return text, "youtube_auto_captions" if automatic else "youtube_manual_subtitles"
    return None, None


def metadata_duration_seconds(metadata: dict[str, Any]) -> float | None:
    duration = metadata.get("duration")
    try:
        value = float(duration)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def subtitle_appears_complete(path: Path, expected_duration: float) -> bool:
    return subtitle_quality_issue(path, expected_duration) is None


def subtitle_quality_issue(path: Path, expected_duration: float | None) -> str | None:
    if not expected_duration:
        return None
    last_caption_time = subtitle_end_seconds(path)
    if last_caption_time is None:
        return None
    if expected_duration <= 90:
        if last_caption_time < expected_duration - 5:
            return f"caption ends at {format_seconds(last_caption_time)}s of {format_seconds(expected_duration)}s"
        return None
    if last_caption_time < expected_duration * 0.9 and last_caption_time < expected_duration - 30:
        return f"caption ends at {format_seconds(last_caption_time)}s of {format_seconds(expected_duration)}s"
    return None


def subtitle_end_seconds(path: Path) -> float | None:
    last_end: float | None = None
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        match = re.search(r"-->\s*(\d{1,2}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?", line)
        if match:
            last_end = parse_subtitle_timestamp(match.group(0).split("-->", 1)[1].strip())
    return last_end


def parse_subtitle_timestamp(value: str) -> float | None:
    timestamp = value.split()[0].replace(",", ".")
    parts = timestamp.split(":")
    try:
        if len(parts) == 2:
            minutes = int(parts[0])
            seconds = float(parts[1])
            return minutes * 60 + seconds
        if len(parts) == 3:
            hours = int(parts[0])
            minutes = int(parts[1])
            seconds = float(parts[2])
            return hours * 3600 + minutes * 60 + seconds
    except ValueError:
        return None
    return None


def caption_text_appears_complete(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized:
        return False
    if re.search(r'[.!?]"?$', normalized):
        return True

    words = re.findall(r"[A-Za-z']+", normalized)
    if not words:
        return False
    unfinished_tail_words = {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "because",
        "but",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "these",
        "this",
        "to",
        "with",
        "would",
        "your",
    }
    return words[-1].lower().strip("'") not in unfinished_tail_words


def caption_to_text(path: Path) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line == "WEBVTT" or line.isdigit() or "-->" in line:
            continue
        if line.startswith(("NOTE", "Kind:", "Language:", "STYLE", "REGION")):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        line = re.sub(r"\{\\.*?\}", "", line)
        line = line.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        line = re.sub(r"\s+", " ", line).strip()
        if line and line not in seen:
            seen.add(line)
            lines.append(line)
    return "\n".join(lines)


def format_transcript_markdown(transcript: str, title: str, url: str, source: str | None) -> str:
    clean_title = title.strip() or "Transcript"
    lines = [line.strip() for line in transcript.splitlines() if line.strip()]
    paragraphs = transcript_paragraphs(lines)
    body = "\n\n".join(paragraphs) if paragraphs else "_No transcript text was captured._"
    source_label = (source or "unknown").replace("_", " ")
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return (
        f"# {clean_title}\n\n"
        f"- Source: {url}\n"
        f"- Transcript source: {source_label}\n"
        f"- Generated: {generated}\n\n"
        "## Transcript\n\n"
        f"{body}\n"
    )


def transcript_paragraphs(lines: list[str], max_words: int = 95) -> list[str]:
    paragraphs: list[str] = []
    current: list[str] = []
    word_count = 0
    for line in lines:
        words = line.split()
        if current and word_count + len(words) > max_words:
            paragraphs.append(" ".join(current))
            current = []
            word_count = 0
        current.append(line)
        word_count += len(words)
        if re.search(r'[.!?]"?$', line) and word_count >= 45:
            paragraphs.append(" ".join(current))
            current = []
            word_count = 0
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def transcribe_with_whisper(video_path: Path, output_dir: Path, audio_name: str = "audio.wav") -> tuple[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    audio_path = output_dir / audio_name
    ffmpeg = ffmpeg_binary()
    result = subprocess.run(
        [ffmpeg, "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", str(audio_path)],
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "ffmpeg audio extraction failed.")

    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError("faster-whisper is not installed. Run `uv sync` and try again.") from exc

    model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    segments, _info = model.transcribe(str(audio_path), vad_filter=True)
    transcript = "\n".join(segment.text.strip() for segment in segments if segment.text.strip())
    if not transcript.strip():
        raise RuntimeError("Whisper transcription produced no text.")
    return transcript, f"faster_whisper_{WHISPER_MODEL}"


def summarize_transcript(transcript: str, title: str, url: str) -> str:
    settings = load_settings()
    try:
        summary = summarize_with_ai_provider(transcript, title, url, settings)
        if summary:
            return summary
    except Exception as exc:
        if summary_fallback_enabled(settings):
            return local_summary(transcript, title, url, note=f"AI summarization failed: {exc}")
        raise

    if summary_fallback_enabled(settings):
        return local_summary(transcript, title, url, note="AI summarization produced no summary; generated a local extractive summary.")
    raise RuntimeError("AI summarization produced no summary.")


def load_settings() -> dict[str, Any]:
    if not SETTINGS_PATH.exists():
        return default_settings()
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Settings file is not valid JSON: {SETTINGS_PATH}") from exc
    return deep_merge(default_settings(), data)


def default_settings() -> dict[str, Any]:
    return {
        "summary": {
            "provider": "codex_cli",
            "fallback_to_local": True,
            "transcript_limit_chars": 60000,
            "prompt_template": default_summary_prompt_template(),
            "providers": {
                "codex_cli": {
                    "type": "cli",
                    "command": "codex",
                    "args": [
                        "exec",
                        "{model_args}",
                        "--sandbox",
                        "read-only",
                        "--ephemeral",
                        "--color",
                        "never",
                        "--output-last-message",
                        "{output_file}",
                        "-",
                    ],
                    "model_env": "CODEX_SUMMARY_MODEL",
                    "model_args": ["--model", "{model}"],
                    "input": "stdin",
                    "output": "file",
                    "timeout_seconds": DEFAULT_SUMMARY_TIMEOUT_SECONDS,
                },
                "claude_cli": {
                    "type": "cli",
                    "command": "claude",
                    "args": ["-p", "{model_args}"],
                    "model_env": "CLAUDE_SUMMARY_MODEL",
                    "model_args": ["--model", "{model}"],
                    "input": "stdin",
                    "output": "stdout",
                    "timeout_seconds": DEFAULT_SUMMARY_TIMEOUT_SECONDS,
                },
                "custom_cli": {
                    "type": "cli",
                    "command": "",
                    "args": [],
                    "input": "stdin",
                    "output": "stdout",
                    "timeout_seconds": DEFAULT_SUMMARY_TIMEOUT_SECONDS,
                },
                "openai_compatible": {
                    "type": "openai_compatible",
                    "endpoint": "https://api.openai.com/v1/chat/completions",
                    "api_key_env": "OPENAI_API_KEY",
                    "model": "gpt-4.1-mini",
                    "timeout_seconds": DEFAULT_SUMMARY_TIMEOUT_SECONDS,
                },
            },
        }
    }


def deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def default_summary_prompt_template() -> str:
    return (
        "You are summarizing a video transcript for a local archive. "
        "Return only the summary text in Markdown using plain ASCII punctuation. "
        "Do not edit files, run tools, or include process notes.\n\n"
        "Title: {title}\n"
        "URL: {url}\n\n"
        "Write:\n"
        "1. A short overview paragraph.\n"
        "2. Key points as bullets.\n"
        "3. Notable action items, claims, or references if present. If none, write 'None noted.'\n\n"
        "Transcript:\n{transcript}\n"
    )


def summary_fallback_enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get("summary", {}).get("fallback_to_local", True))


def summarize_with_ai_provider(transcript: str, title: str, url: str, settings: dict[str, Any]) -> str:
    summary_settings = settings.get("summary", {})
    provider_name = str(summary_settings.get("provider") or "local")
    if provider_name == "local":
        return local_summary(transcript, title, url, note="Local extractive summary provider selected.")

    providers = summary_settings.get("providers") or {}
    provider = providers.get(provider_name)
    if not isinstance(provider, dict):
        raise RuntimeError(f"Summary provider '{provider_name}' is not configured.")

    limit = int(provider.get("transcript_limit_chars") or summary_settings.get("transcript_limit_chars") or 60000)
    prompt = build_summary_prompt(transcript[:limit], title, url, summary_settings)
    provider_type = str(provider.get("type") or "cli").lower()
    if provider_type == "cli":
        return summarize_with_cli_provider(prompt, provider)
    if provider_type == "openai_compatible":
        return summarize_with_openai_compatible_provider(prompt, provider)
    raise RuntimeError(f"Unsupported summary provider type: {provider_type}")


def build_summary_prompt(transcript: str, title: str, url: str, summary_settings: dict[str, Any]) -> str:
    template = str(summary_settings.get("prompt_template") or default_summary_prompt_template())
    return template.format(title=title, url=url, transcript=transcript)


def summarize_with_cli_provider(prompt: str, provider: dict[str, Any]) -> str:
    command_name = str(provider.get("command") or "").strip()
    if not command_name:
        raise RuntimeError("CLI summary provider is missing a command.")
    command_path = resolve_command(command_name)
    if not command_path:
        raise RuntimeError(f"CLI summary command was not found on PATH: {command_name}")

    with tempfile.TemporaryDirectory(prefix="yt-summary-") as tmp:
        output_path = Path(tmp) / "summary.md"
        args = expand_cli_args(list(provider.get("args") or []), provider, output_path)
        command = [command_path, *args]

        result = subprocess.run(
            command,
            input=prompt if provider.get("input", "stdin") == "stdin" else None,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(provider.get("timeout_seconds") or DEFAULT_SUMMARY_TIMEOUT_SECONDS),
            cwd=ROOT,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(detail or f"Summary CLI exited with {result.returncode}.")
        if provider.get("output") == "file":
            if not output_path.exists():
                raise RuntimeError("Summary CLI did not write the expected output file.")
            return to_plain_text(output_path.read_text(encoding="utf-8", errors="ignore")).strip()
        return to_plain_text(result.stdout).strip()


def resolve_command(command_name: str) -> str | None:
    if Path(command_name).exists():
        return command_name
    candidates = [command_name]
    if os.name == "nt" and not command_name.lower().endswith((".exe", ".cmd", ".bat", ".ps1")):
        candidates = [f"{command_name}.cmd", f"{command_name}.exe", command_name]
    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found
    return None


def expand_cli_args(args: list[Any], provider: dict[str, Any], output_path: Path) -> list[str]:
    model = str(provider.get("model") or os.getenv(str(provider.get("model_env") or "")) or "").strip()
    model_args_template = list(provider.get("model_args") or [])
    model_args = [str(item).replace("{model}", model) for item in model_args_template] if model else []
    expanded: list[str] = []
    for item in args:
        value = str(item)
        if value == "{model_args}":
            expanded.extend(model_args)
            continue
        expanded.append(value.replace("{output_file}", str(output_path)).replace("{model}", model))
    return [item for item in expanded if item]


def summarize_with_openai_compatible_provider(prompt: str, provider: dict[str, Any]) -> str:
    endpoint = str(provider.get("endpoint") or "").strip()
    if not endpoint:
        raise RuntimeError("OpenAI-compatible summary provider is missing an endpoint.")
    api_key_env = str(provider.get("api_key_env") or "OPENAI_API_KEY")
    api_key = os.getenv(api_key_env)
    if not api_key:
        raise RuntimeError(f"Missing API key environment variable: {api_key_env}")

    body = {
        "model": provider.get("model") or "gpt-4.1-mini",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": provider.get("temperature", 0.2),
    }
    request = Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=int(provider.get("timeout_seconds") or DEFAULT_SUMMARY_TIMEOUT_SECONDS)) as response:
        payload = json.loads(response.read().decode("utf-8"))
    choices = payload.get("choices") or []
    if not choices:
        raise RuntimeError("OpenAI-compatible provider returned no choices.")
    return to_plain_text(choices[0].get("message", {}).get("content", "")).strip()


def local_summary(transcript: str, title: str, url: str, note: str) -> str:
    sentences = split_sentences(transcript)
    selected = sentences[:8]
    word_count = len(transcript.split())
    body = "\n".join(f"- {sentence}" for sentence in selected) if selected else "- No transcript text was available to summarize."
    return (
        f"# {title}\n\n"
        f"Source: {url}\n\n"
        f"Note: {note}\n\n"
        f"Transcript length: about {word_count} words.\n\n"
        "Key excerpt summary:\n"
        f"{body}\n"
    )


def to_plain_text(text: str) -> str:
    replacements = {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u00a0": " ",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def split_sentences(text: str) -> list[str]:
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized:
        return []
    parts = re.split(r"(?<=[.!?])\s+", normalized)
    return [part.strip() for part in parts if len(part.strip()) > 20]

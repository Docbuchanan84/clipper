from pathlib import Path

from app import main
from app.main import ClipRangeRequest, Job, run_job


def stub_job_dependencies(monkeypatch, output_dir: Path) -> None:
    def fake_download_video(_url: str, target_dir: Path, _video_quality: str = "best", _audio_quality: str = "best") -> Path:
        video_path = target_dir / "video.mp4"
        video_path.write_bytes(b"video")
        return video_path

    def fake_generate_clips(_video_path: Path, target_dir: Path, _ranges: list[ClipRangeRequest]) -> list[Path]:
        clips_dir = target_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        clip_path = clips_dir / "clip-01-000000-000001.mp4"
        clip_path.write_bytes(b"clip")
        return [clip_path]

    monkeypatch.setattr(main, "inspect_url", lambda _url: {"id": "abc123", "title": "Test Video"})
    monkeypatch.setattr(main, "unique_output_dir", lambda _title, _video_id, _output_parent=None: output_dir)
    monkeypatch.setattr(main, "download_video", fake_download_video)
    monkeypatch.setattr(main, "generate_clips", fake_generate_clips)
    monkeypatch.setattr(main, "fetch_subtitles", lambda *_args, **_kwargs: ("This is a transcript.", "test"))
    monkeypatch.setattr(main, "summarize_transcript", lambda *_args, **_kwargs: "Summary")
    monkeypatch.setattr(main, "resolve_output_parent", lambda _path: output_dir.parent)


def test_run_job_keeps_full_video_when_clips_only_is_false(monkeypatch, tmp_path: Path):
    output_dir = tmp_path / "output"
    stub_job_dependencies(monkeypatch, output_dir)
    job = Job(
        id="job1",
        url="https://www.youtube.com/watch?v=abc123",
        clips_only=False,
    )

    run_job(job)

    assert job.status == "completed"
    assert (output_dir / "video.mp4").exists()
    assert "video" in job.files
    assert "clips" not in job.files


def test_run_job_removes_full_video_when_keep_video_is_false(monkeypatch, tmp_path: Path):
    output_dir = tmp_path / "output"
    stub_job_dependencies(monkeypatch, output_dir)
    job = Job(
        id="job1",
        url="https://www.youtube.com/watch?v=abc123",
        clips_only=True,
    )

    run_job(job)

    assert job.status == "completed"
    assert not (output_dir / "video.mp4").exists()
    assert "video" not in job.files


def test_run_job_skips_transcript_and_summary_when_unchecked(monkeypatch, tmp_path: Path):
    output_dir = tmp_path / "output"
    stub_job_dependencies(monkeypatch, output_dir)
    job = Job(
        id="job1",
        url="https://www.youtube.com/watch?v=abc123",
        capture_transcript=False,
        create_summary=False,
    )

    run_job(job)

    assert job.status == "completed"
    assert "transcript" not in job.files
    assert "summary" not in job.files
    assert not (output_dir / "transcript.md").exists()
    assert not (output_dir / "summary.txt").exists()


def test_run_job_skips_saved_metadata_when_unchecked(monkeypatch, tmp_path: Path):
    output_dir = tmp_path / "output"
    stub_job_dependencies(monkeypatch, output_dir)
    job = Job(
        id="job1",
        url="https://www.youtube.com/watch?v=abc123",
        save_metadata=False,
        capture_transcript=False,
        create_summary=False,
    )

    run_job(job)

    assert job.status == "completed"
    assert "metadata" not in job.files
    assert not (output_dir / "metadata.json").exists()

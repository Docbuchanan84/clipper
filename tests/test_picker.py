import json
from pathlib import Path

from fastapi.testclient import TestClient

from app import main


class FakeProcess:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return None if not self.terminated else 0

    def terminate(self):
        self.terminated = True


def make_run(tmp_path: Path) -> tuple[Path, Path]:
    output_dir = tmp_path / "run"
    output_dir.mkdir()
    video_path = output_dir / "video.mp4"
    video_path.write_bytes(b"video")
    (output_dir / "run.json").write_text(
        json.dumps(
            {
                "processed_at": "2026-04-29T00:00:00+00:00",
                "url": "https://www.youtube.com/watch?v=abc123",
                "title": "Test Video",
                "id": "abc123",
                "clip_ranges": [],
                "clips_only": False,
                "save_metadata": True,
                "capture_transcript": False,
                "create_summary": False,
                "files": {"video": str(video_path), "run": str(output_dir / "run.json")},
                "logs": ["Done."],
            }
        ),
        encoding="utf-8",
    )
    return output_dir, video_path


def test_picker_open_launches_mpv_with_clipper_lua_script(monkeypatch, tmp_path: Path):
    output_dir, video_path = make_run(tmp_path)
    mpv_path = tmp_path / "mpv.exe"
    script_path = tmp_path / "clipper-picker.lua"
    mpv_path.write_text("", encoding="utf-8")
    script_path.write_text("-- test", encoding="utf-8")
    launched = {}

    monkeypatch.setattr(main, "MPV", mpv_path)
    monkeypatch.setattr(main, "MPV_SCRIPT", script_path)
    monkeypatch.setattr(main, "resolve_output_path", lambda raw: Path(raw).resolve())

    def fake_popen(command, **kwargs):
        launched["command"] = command
        launched["env"] = kwargs["env"]
        return FakeProcess()

    monkeypatch.setattr(main.subprocess, "Popen", fake_popen)

    response = TestClient(main.app).post(
        "/api/picker/open",
        json={"output_dir": str(output_dir), "video_path": str(video_path)},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "opened"
    assert launched["command"][0] == str(mpv_path)
    assert str(video_path) in launched["command"]
    assert f"--script={script_path}" in launched["command"]
    assert launched["env"]["CLIPPER_OUTPUT_DIR"] == str(output_dir.resolve())
    assert launched["env"]["CLIPPER_VIDEO_PATH"] == str(video_path.resolve())
    assert launched["env"]["CLIPPER_LOG_PATH"] == str(output_dir.resolve() / "clipper-mpv.log")


def test_picker_process_generates_clips_and_updates_manifest(monkeypatch, tmp_path: Path):
    output_dir, video_path = make_run(tmp_path)

    def fake_generate_clips(_video_path: Path, target_dir: Path, ranges):
        clips_dir = target_dir / "clips"
        clips_dir.mkdir()
        clip_path = clips_dir / "clip-01-000000-000010.mp4"
        clip_path.write_bytes(b"clip")
        assert _video_path == video_path
        assert ranges[0].start == "0"
        assert ranges[0].end == "10"
        return [clip_path]

    monkeypatch.setattr(main, "resolve_output_path", lambda raw: Path(raw).resolve())
    monkeypatch.setattr(main, "generate_clips", fake_generate_clips)

    response = TestClient(main.app).post(
        "/api/picker/process",
        json={"output_dir": str(output_dir), "ranges": [{"start": "0", "end": "10"}]},
    )

    assert response.status_code == 200
    run_data = json.loads((output_dir / "run.json").read_text(encoding="utf-8"))
    assert run_data["clip_ranges"] == [{"start": "0", "end": "10"}]
    assert len(run_data["files"]["clips"]) == 1
    assert Path(run_data["files"]["clips"][0]).exists()
    assert len(run_data["files"]["clip_metadata"]) == 1
    assert "clips_processed_at" in run_data


def test_picker_process_rejects_bad_ranges(monkeypatch, tmp_path: Path):
    output_dir, _video_path = make_run(tmp_path)
    monkeypatch.setattr(main, "resolve_output_path", lambda raw: Path(raw).resolve())

    response = TestClient(main.app).post(
        "/api/picker/process",
        json={"output_dir": str(output_dir), "ranges": [{"start": "10", "end": "1"}]},
    )

    assert response.status_code == 400
    assert "end time must be after start time" in response.json()["detail"]


def test_start_job_requires_at_least_one_output():
    response = TestClient(main.app).post(
        "/api/jobs",
        json={
            "url": "https://www.youtube.com/watch?v=abc123",
            "clips_only": True,
            "save_metadata": False,
            "capture_transcript": False,
            "create_summary": False,
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Choose at least one output before starting."


def test_picker_lua_posts_utf8_payload_without_powershell_decoding():
    script = main.MPV_SCRIPT.read_text(encoding="utf-8")

    assert "--data-binary" in script
    assert "--fail-with-body" in script
    assert "curl.exe" in script
    assert "Get-Content -Raw" not in script
    assert "Invoke-RestMethod" not in script

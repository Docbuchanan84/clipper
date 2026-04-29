import json
import sys

from app.main import summarize_transcript, to_plain_text


def test_summarizer_falls_back_when_ai_is_unavailable(monkeypatch):
    monkeypatch.setenv("PATH", "")
    summary = summarize_transcript(
        "This is a useful sentence about local processing. This is another useful sentence about transcripts.",
        "Test Video",
        "https://www.youtube.com/watch?v=test",
    )

    assert "AI summarization failed" in summary
    assert "Test Video" in summary


def test_summarizer_can_use_custom_cli_provider(monkeypatch, tmp_path):
    settings = {
        "summary": {
            "provider": "custom_cli",
            "fallback_to_local": False,
            "providers": {
                "custom_cli": {
                    "type": "cli",
                    "command": sys.executable,
                    "args": ["-c", "import sys; print('CUSTOM AI SUMMARY:' + sys.stdin.read()[:20])"],
                    "input": "stdin",
                    "output": "stdout",
                    "timeout_seconds": 30,
                }
            },
        }
    }
    settings_path = tmp_path / "clipper-settings.json"
    settings_path.write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setenv("CLIPPER_SETTINGS", str(settings_path))
    monkeypatch.setattr("app.main.SETTINGS_PATH", settings_path)

    summary = summarize_transcript(
        "This transcript should be sent to a custom CLI.",
        "Test Video",
        "https://www.youtube.com/watch?v=test",
    )

    assert summary.startswith("CUSTOM AI SUMMARY:")


def test_to_plain_text_normalizes_smart_punctuation():
    text = "The \u201clong trunks\u201d claim \u2014 noted\u2026"
    assert to_plain_text(text) == 'The "long trunks" claim - noted...'

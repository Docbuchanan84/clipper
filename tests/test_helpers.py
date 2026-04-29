from pathlib import Path

from app.main import (
    caption_to_text,
    caption_text_appears_complete,
    clean_youtube_url,
    format_transcript_markdown,
    is_supported_youtube_url,
    parse_timecode,
    safe_filename,
    split_sentences,
    subtitle_appears_complete,
    subtitle_end_seconds,
    transcript_paragraphs,
)


def test_youtube_url_validation_accepts_single_videos():
    assert is_supported_youtube_url("https://www.youtube.com/watch?v=jNQXAC9IVRw")
    assert is_supported_youtube_url("https://youtu.be/jNQXAC9IVRw")
    assert is_supported_youtube_url("https://www.youtube.com/shorts/abc123")


def test_youtube_url_validation_rejects_non_youtube():
    assert not is_supported_youtube_url("https://example.com/watch?v=jNQXAC9IVRw")
    assert not is_supported_youtube_url("not a url")


def test_clean_youtube_url_removes_extra_share_parameters():
    assert clean_youtube_url("https://www.youtube.com/watch?v=jNQXAC9IVRw&list=bad&t=30s") == "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    assert clean_youtube_url("https://youtu.be/jNQXAC9IVRw?si=abc123") == "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    assert clean_youtube_url("https://www.youtube.com/shorts/abc123?feature=share") == "https://www.youtube.com/shorts/abc123"


def test_parse_timecode_accepts_common_clip_formats():
    assert parse_timecode("75") == 75
    assert parse_timecode("1:15") == 75
    assert parse_timecode("00:01:15.5") == 75.5
    assert parse_timecode("bad") is None


def test_safe_filename_removes_windows_unsafe_characters():
    assert safe_filename('A <bad> "title" / file?*') == "A bad title file"
    assert safe_filename("CON") == "CON-file"


def test_caption_to_text_removes_vtt_timing_and_duplicate_lines(tmp_path: Path):
    caption = tmp_path / "captions.vtt"
    caption.write_text(
        "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello <c>world</c>\n\n"
        "00:00:03.000 --> 00:00:05.000\nHello <c>world</c>\nNext line\n",
        encoding="utf-8",
    )

    assert caption_to_text(caption) == "Hello world\nNext line"


def test_subtitle_end_seconds_reads_last_vtt_cue(tmp_path: Path):
    caption = tmp_path / "captions.vtt"
    caption.write_text(
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.500\nHello\n\n"
        "00:01:09.302 --> 00:01:12.071 align:start position:0% line:83%\nEnding\n",
        encoding="utf-8",
    )

    assert subtitle_end_seconds(caption) == 72.071


def test_subtitle_appears_complete_rejects_early_cutoff(tmp_path: Path):
    caption = tmp_path / "captions.vtt"
    caption.write_text(
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.500\nOpening\n\n"
        "00:01:09.302 --> 00:01:12.071\nStill mid sentence\n",
        encoding="utf-8",
    )

    assert not subtitle_appears_complete(caption, expected_duration=120)
    assert subtitle_appears_complete(caption, expected_duration=74)


def test_caption_text_appears_complete_rejects_dangling_tail():
    assert not caption_text_appears_complete("I AM WORKING WITH MY REPUBLICAN COLLEAGUES TO ENSURE A")
    assert caption_text_appears_complete("I am working with my colleagues to ensure a secure event.")
    assert caption_text_appears_complete("The story continues tomorrow")


def test_split_sentences_returns_readable_sentences():
    text = "Short. This is a useful sentence. This is another useful sentence?"
    assert split_sentences(text) == ["This is a useful sentence.", "This is another useful sentence?"]


def test_transcript_markdown_has_metadata_and_paragraphs():
    markdown = format_transcript_markdown(
        "First line of transcript.\nSecond line of transcript.",
        "Test Video",
        "https://www.youtube.com/watch?v=test",
        "youtube_manual_subtitles",
    )

    assert markdown.startswith("# Test Video")
    assert "- Source: https://www.youtube.com/watch?v=test" in markdown
    assert "- Transcript source: youtube manual subtitles" in markdown
    assert "## Transcript" in markdown
    assert "First line of transcript. Second line of transcript." in markdown


def test_transcript_paragraphs_groups_short_lines():
    paragraphs = transcript_paragraphs(["One short line.", "Two short line."])
    assert paragraphs == ["One short line. Two short line."]

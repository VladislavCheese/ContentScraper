import math
import struct
import wave
from pathlib import Path

import httpx
import pytest

from content_scraper.contract import Transcriber
from content_scraper.models import FetchedPost, Transcript, TranscriptSegment
from content_scraper.stages.transcribe import (
    WHISPER_SAMPLE_RATE,
    DownloadFailed,
    PostNotAccessible,
    Recognition,
    UnexpectedMediaBlock,
    WhisperTranscriber,
    decode_speech,
    recognition_from_whisper,
)

POST_ID = "11111111-1111-4111-8111-111111111111"
MODEL = "whisper-test-model"
SIGNED_QUERY = "?user_id=7&time=1&sign=abc"
SEGMENTS = (TranscriptSegment(0.0, 2.5, "What is a goroutine?"), TranscriptSegment(2.5, 6.0, "A lightweight thread."))


class FakeRecognizer:
    def __init__(self):
        self.calls: list[tuple[Path, str, bytes]] = []

    def recognize(self, recording: Path, model: str) -> Recognition:
        self.calls.append((recording, model, recording.read_bytes()))
        return Recognition(language="ru", segments=SEGMENTS)


def _post(*media: dict, has_access: bool = True, signed_query: str = SIGNED_QUERY) -> FetchedPost:
    return FetchedPost(
        external_id=POST_ID,
        title="Screening",
        has_access=has_access,
        text="",
        media=media,
        signed_query=signed_query,
        skipped_block_types=(),
    )


def _video(media_id: str, **urls: str) -> dict:
    offered = {"hls": "https://cdn.example/video.m3u8", "dash": "https://cdn.example/dash", **urls}
    absent = [name for name in ("tiny", "lowest", "low", "medium", "high", "full_hd") if name not in offered]
    return {
        "type": "ok_video",
        "id": media_id,
        "title": "call",
        "duration": 3130,
        "playerUrls": [{"type": name, "url": url} for name, url in offered.items()]
        + [{"type": name, "url": ""} for name in absent],
    }


def _stage(tmp_path: Path, bodies: dict[str, bytes], seen: list[str]) -> tuple[WhisperTranscriber, FakeRecognizer]:
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=bodies[str(request.url)])

    recognizer = FakeRecognizer()
    return WhisperTranscriber(httpx.Client(transport=httpx.MockTransport(respond)), tmp_path, recognizer, MODEL), recognizer


def test_video_is_downloaded_in_its_smallest_rendition_and_recognized(tmp_path):
    seen: list[str] = []
    stage, recognizer = _stage(tmp_path, {"https://cdn.example/tiny": b"tiny-bytes"}, seen)
    video = _video("v1", high="https://cdn.example/high", tiny="https://cdn.example/tiny", low="https://cdn.example/low")

    transcripts = stage.transcribe(_post(video))

    assert transcripts == (Transcript(media_id="v1", language="ru", segments=SEGMENTS),)
    assert seen == ["https://cdn.example/tiny"]
    assert recognizer.calls == [(tmp_path / POST_ID / "v1.mp4", MODEL, b"tiny-bytes")]


def test_empty_renditions_are_passed_over(tmp_path):
    seen: list[str] = []
    stage, _ = _stage(tmp_path, {"https://cdn.example/low": b"low-bytes"}, seen)

    stage.transcribe(_post(_video("v1", tiny="", lowest="", low="https://cdn.example/low", medium="https://cdn.example/medium")))

    assert seen == ["https://cdn.example/low"]


def test_video_offered_only_as_a_stream_is_an_error(tmp_path):
    seen: list[str] = []
    stage, recognizer = _stage(tmp_path, {}, seen)

    with pytest.raises(UnexpectedMediaBlock, match=r"v1 has no downloadable rendition.*\['dash', 'hls'\]"):
        stage.transcribe(_post(_video("v1")))

    assert seen == []
    assert recognizer.calls == []


def test_downloaded_recording_is_not_requested_again(tmp_path):
    seen: list[str] = []
    stage, recognizer = _stage(tmp_path, {"https://cdn.example/tiny": b"fresh-bytes"}, seen)
    kept = tmp_path / POST_ID / "v1.mp4"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"kept-bytes")

    stage.transcribe(_post(_video("v1", tiny="https://cdn.example/tiny")))

    assert seen == []
    assert recognizer.calls == [(kept, MODEL, b"kept-bytes")]


def test_audio_and_recorded_files_are_fetched_with_the_signed_query(tmp_path):
    seen: list[str] = []
    audio_url = "https://cdn.example/audio/a1"
    file_url = "https://cdn.example/file/f1"
    stage, recognizer = _stage(tmp_path, {audio_url + SIGNED_QUERY: b"audio", file_url + SIGNED_QUERY: b"file"}, seen)
    audio = {"type": "audio_file", "id": "a1", "title": "Call part 1.MP3", "url": audio_url}
    slides = {"type": "file", "id": "f0", "title": "slides.pdf", "url": "https://cdn.example/file/f0"}
    recorded = {"type": "file", "id": "f1", "title": "call.m4a", "url": file_url}

    transcripts = stage.transcribe(_post(audio, slides, recorded))

    assert [transcript.media_id for transcript in transcripts] == ["a1", "f1"]
    assert seen == [audio_url + SIGNED_QUERY, file_url + SIGNED_QUERY]
    assert [call[0].name for call in recognizer.calls] == ["a1.mp3", "f1.m4a"]


def test_an_attachment_of_any_type_is_left_to_the_attachments_step(tmp_path):
    seen: list[str] = []
    stage, recognizer = _stage(tmp_path, {"https://cdn.example/tiny": b"tiny-bytes"}, seen)
    page = {"type": "file", "id": "f1", "title": "task.html", "url": "https://cdn.example/f1"}
    untitled = {"type": "file", "id": "f2", "title": "README", "url": "https://cdn.example/f2"}

    transcripts = stage.transcribe(_post(_video("v1", tiny="https://cdn.example/tiny"), page, untitled))

    assert [transcript.media_id for transcript in transcripts] == ["v1"]
    assert seen == ["https://cdn.example/tiny"]


def test_post_without_recordings_has_no_transcripts(tmp_path):
    stage, recognizer = _stage(tmp_path, {}, [])

    assert stage.transcribe(_post({"type": "file", "id": "f0", "title": "slides.pdf", "url": "https://cdn.example/f0"})) == ()
    assert recognizer.calls == []


@pytest.mark.parametrize(
    "block",
    [
        {"type": "file", "id": "f1", "title": "call.ogg", "url": "https://cdn.example/f1"},
        {"type": "audio_file", "id": "a1", "title": "Call part 1", "url": "https://cdn.example/a1"},
        {"type": "audio_file", "id": "a1", "title": "notes.pdf", "url": "https://cdn.example/a1"},
        {"type": "video", "url": "https://video.example/watch"},
    ],
)
def test_block_that_cannot_be_classified_stops_the_post_before_any_download(tmp_path, block):
    seen: list[str] = []
    stage, recognizer = _stage(tmp_path, {"https://cdn.example/tiny": b"tiny-bytes"}, seen)

    with pytest.raises(UnexpectedMediaBlock):
        stage.transcribe(_post(_video("v1", tiny="https://cdn.example/tiny"), block))

    assert seen == []
    assert recognizer.calls == []


@pytest.mark.parametrize(
    "block",
    [
        {"type": "ok_video", "id": "v1", "title": "call"},
        {"type": "ok_video", "title": "call", "playerUrls": [{"type": "tiny", "url": "https://cdn.example/tiny"}]},
        {"type": "audio_file", "id": "a1", "title": "call.mp3"},
        {"type": "file", "id": "f1", "url": "https://cdn.example/f1"},
    ],
)
def test_block_of_another_shape_is_an_error(tmp_path, block):
    stage, _ = _stage(tmp_path, {}, [])

    with pytest.raises(KeyError):
        stage.transcribe(_post(block))


def test_refused_download_names_the_media_without_its_url_and_leaves_no_file(tmp_path):
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "forbidden"})

    recognizer = FakeRecognizer()
    stage = WhisperTranscriber(httpx.Client(transport=httpx.MockTransport(refuse)), tmp_path, recognizer, MODEL)
    audio = {"type": "audio_file", "id": "a1", "title": "call.mp3", "url": "https://cdn.example/audio/a1"}

    with pytest.raises(DownloadFailed) as failure:
        stage.transcribe(_post(audio))

    assert str(failure.value) == "media a1: HTTP 403"
    assert failure.value.status == 403
    assert list(tmp_path.rglob("*.*")) == []
    assert recognizer.calls == []


def test_post_without_access_is_refused(tmp_path):
    seen: list[str] = []
    stage, _ = _stage(tmp_path, {}, seen)

    with pytest.raises(PostNotAccessible):
        stage.transcribe(_post(_video("v1", tiny="https://cdn.example/tiny"), has_access=False))

    assert seen == []


def test_stage_fits_the_contract(tmp_path):
    stage: Transcriber = _stage(tmp_path, {}, [])[0]

    assert stage.transcribe(_post()) == ()


def test_whisper_result_becomes_segments_without_blank_ones():
    result = {
        "text": "ignored",
        "language": "ru",
        "segments": [
            {"id": 0, "start": 0.0, "end": 3.2, "text": " Расскажи про select."},
            {"id": 1, "start": 3.2, "end": 4.0, "text": "  "},
            {"id": 2, "start": 4.0, "end": 9.5, "text": " Он ждёт несколько каналов. "},
        ],
    }

    assert recognition_from_whisper(result) == Recognition(
        language="ru",
        segments=(
            TranscriptSegment(0.0, 3.2, "Расскажи про select."),
            TranscriptSegment(4.0, 9.5, "Он ждёт несколько каналов."),
        ),
    )


def test_recording_is_decoded_to_mono_samples_at_the_whisper_rate(tmp_path):
    seconds = 2
    source_rate = 44100
    stereo_tone = b"".join(
        struct.pack("<hh", sample, sample)
        for sample in (int(12000 * math.sin(2 * math.pi * 440 * index / source_rate)) for index in range(seconds * source_rate))
    )
    recording = tmp_path / "tone.wav"
    with wave.open(str(recording), "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(source_rate)
        writer.writeframes(stereo_tone)

    samples = decode_speech(recording)

    assert samples.dtype.name == "float32"
    assert samples.ndim == 1
    assert abs(len(samples) - seconds * WHISPER_SAMPLE_RATE) <= 1
    assert 0.3 < float(abs(samples).max()) < 0.4

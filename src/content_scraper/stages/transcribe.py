import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
import numpy

from content_scraper.media import SPEECH_SUFFIXES, is_attachment, title_suffix
from content_scraper.models import FetchedPost, Maker, Transcript, TranscriptSegment

RENDITIONS_SMALLEST_FIRST = ("tiny", "lowest", "low", "medium", "high", "full_hd", "quad_hd", "ultra_hd")
RENDITION_RANK = {name: rank for rank, name in enumerate(RENDITIONS_SMALLEST_FIRST)}
VIDEO_SUFFIX = ".mp4"
AFCONVERT = "/usr/bin/afconvert"
WHISPER_SAMPLE_RATE = 16000
PCM16_FULL_SCALE = 32768.0


class TranscribeError(Exception):
    pass


class PostNotAccessible(TranscribeError):
    pass


class UnexpectedMediaBlock(TranscribeError):
    pass


class DownloadFailed(TranscribeError):
    def __init__(self, media_id: str, status: int):
        super().__init__(f"media {media_id}: HTTP {status}")
        self.status = status


@dataclass(frozen=True)
class Recognition:
    language: str
    segments: tuple[TranscriptSegment, ...]


class Recognizer(Protocol):
    def recognize(self, recording: Path, model: str) -> Recognition: ...


@dataclass(frozen=True)
class _Recording:
    media_id: str
    url: str
    suffix: str


def _smallest_rendition_url(block: dict) -> str:
    ranked = [
        (RENDITION_RANK[rendition["type"]], rendition["url"])
        for rendition in block["playerUrls"]
        if rendition["type"] in RENDITION_RANK and rendition["url"] != ""
    ]
    if not ranked:
        offered = sorted(rendition["type"] for rendition in block["playerUrls"] if rendition["url"] != "")
        raise UnexpectedMediaBlock(f"ok_video {block['id']} has no downloadable rendition, the API offers {offered}")
    return min(ranked)[1]


def _recording(block: dict, signed_query: str) -> _Recording | None:
    kind = block["type"]
    if kind == "ok_video":
        return _Recording(block["id"], _smallest_rendition_url(block), VIDEO_SUFFIX)
    if kind not in ("audio_file", "file"):
        raise UnexpectedMediaBlock(f"media block of type {kind!r} is not known to the transcriber")
    suffix = title_suffix(block)
    if is_attachment(block):
        return None
    if suffix not in SPEECH_SUFFIXES:
        raise UnexpectedMediaBlock(f"{kind} {block['id']} is titled {block['title']!r}: cannot tell whether it carries speech")
    return _Recording(block["id"], block["url"] + signed_query, suffix)


class WhisperTranscriber:
    def __init__(self, http: httpx.Client, workdir: Path, recognizer: Recognizer, model: str):
        self._http = http
        self._workdir = workdir
        self._recognizer = recognizer
        self._model = model
        self.maker = Maker(model=model, prompt=None)

    def transcribe(self, post: FetchedPost) -> tuple[Transcript, ...]:
        if not post.has_access:
            raise PostNotAccessible(f"post {post.external_id} is not open to the subscription")
        recordings = [
            recording
            for block in post.media
            if (recording := _recording(block, post.signed_query)) is not None
        ]
        directory = self._workdir / post.external_id
        transcripts = []
        for recording in recordings:
            recognition = self._recognizer.recognize(self._downloaded(recording, directory), self._model)
            transcripts.append(Transcript(recording.media_id, recognition.language, recognition.segments))
        return tuple(transcripts)

    def _downloaded(self, recording: _Recording, directory: Path) -> Path:
        target = directory / f"{recording.media_id}{recording.suffix}"
        if target.exists():
            return target
        directory.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.part")
        with self._http.stream("GET", recording.url) as response:
            if response.status_code != httpx.codes.OK:
                raise DownloadFailed(recording.media_id, response.status_code)
            with partial.open("wb") as sink:
                for chunk in response.iter_bytes():
                    sink.write(chunk)
        partial.replace(target)
        return target


def decode_speech(recording: Path) -> numpy.ndarray:
    with tempfile.TemporaryDirectory() as scratch:
        pcm = Path(scratch) / "speech.wav"
        subprocess.run(
            [AFCONVERT, "-f", "WAVE", "-d", f"LEI16@{WHISPER_SAMPLE_RATE}", "-c", "1", str(recording), str(pcm)],
            check=True,
            capture_output=True,
        )
        with wave.open(str(pcm), "rb") as reader:
            frames = reader.readframes(reader.getnframes())
    return numpy.frombuffer(frames, dtype="<i2").astype(numpy.float32) / PCM16_FULL_SCALE


def recognition_from_whisper(result: dict) -> Recognition:
    return Recognition(
        language=result["language"],
        segments=tuple(
            TranscriptSegment(float(segment["start"]), float(segment["end"]), segment["text"].strip())
            for segment in result["segments"]
            if segment["text"].strip() != ""
        ),
    )


class MlxWhisper:
    def __init__(self, language: str | None, initial_prompt: str | None):
        self._language = language
        self._initial_prompt = initial_prompt

    def recognize(self, recording: Path, model: str) -> Recognition:
        import mlx_whisper

        result = mlx_whisper.transcribe(
            decode_speech(recording),
            path_or_hf_repo=model,
            language=self._language,
            initial_prompt=self._initial_prompt,
            condition_on_previous_text=False,
            verbose=False,
        )
        return recognition_from_whisper(result)

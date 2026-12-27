import subprocess
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path

from content_scraper.stages.transcribe import WHISPER_SAMPLE_RATE, Recognizer

WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
VOICES = {"ru": "Milena", "en": "Samantha"}
SAY = "/usr/bin/say"
FFMPEG = "ffmpeg"
VOICE_BITRATE = "32k"
FAILURE_EXCERPT_CHARS = 300
# say stops at a generic type such as List<T>, so the angle brackets are spoken as spaces.
NOT_FOR_SAY = str.maketrans({"`": None, "<": " ", ">": " "})


class SpeechError(Exception):
    pass


def _run(command: list[str], what: str) -> None:
    try:
        finished = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace")
    except FileNotFoundError as error:
        raise SpeechError(f"{what}: there is no {command[0]} on this machine") from error
    if finished.returncode != 0:
        raise SpeechError(f"{what}: {command[0]} exited with {finished.returncode}: {finished.stderr.strip()[-FAILURE_EXCERPT_CHARS:]}")


def to_whisper_wav(recording: Path, target: Path, ffmpeg: str) -> None:
    _run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(recording), "-ac", "1", "-ar", str(WHISPER_SAMPLE_RATE), "-c:a", "pcm_s16le", str(target)],
        f"decoding {recording.name}",
    )


class Ear:
    def __init__(self, recognizer_for: Callable[[str, str | None], Recognizer], model: str = WHISPER_MODEL, ffmpeg: str = FFMPEG):
        self._recognizer_for = recognizer_for
        self._model = model
        self._ffmpeg = ffmpeg

    def hear(self, recording: Path, language: str, hint: str | None) -> str:
        with tempfile.TemporaryDirectory() as scratch:
            speech = Path(scratch) / "speech.wav"
            to_whisper_wav(recording, speech, self._ffmpeg)
            recognition = self._recognizer_for(language, hint).recognize(speech, self._model)
        return " ".join(segment.text for segment in recognition.segments)

    def warm_up(self, language: str) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            silence = Path(scratch) / "silence.wav"
            with wave.open(str(silence), "wb") as writer:
                writer.setnchannels(1)
                writer.setsampwidth(2)
                writer.setframerate(WHISPER_SAMPLE_RATE)
                writer.writeframes(b"\x00\x00" * WHISPER_SAMPLE_RATE)
            self._recognizer_for(language, None).recognize(silence, self._model)


class Voice:
    def __init__(self, say: str = SAY, ffmpeg: str = FFMPEG):
        self._say = say
        self._ffmpeg = ffmpeg

    def speak(self, text: str, language: str, target: Path) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            script = Path(scratch) / "script.txt"
            spoken = Path(scratch) / "spoken.aiff"
            script.write_text(text.translate(NOT_FOR_SAY), encoding="utf-8")
            _run([self._say, "-v", VOICES[language], "-o", str(spoken), "-f", str(script)], "speaking a reply")
            _run(
                [self._ffmpeg, "-y", "-loglevel", "error", "-i", str(spoken), "-ac", "1", "-c:a", "libopus", "-b:a", VOICE_BITRATE, str(target)],
                "encoding a voice reply",
            )

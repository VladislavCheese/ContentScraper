import select
import subprocess
import sys
import tempfile
import termios
import time
import wave
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import TextIO

import numpy

from content_scraper.stages.transcribe import WHISPER_SAMPLE_RATE, Recognizer

WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
VOICES = {"ru": "Milena", "en": "Samantha"}
SAY = "/usr/bin/say"
AFPLAY = "/usr/bin/afplay"
KEY_POLL_SECONDS = 0.05
FFMPEG = "ffmpeg"
VOICE_BITRATE = "32k"
FAILURE_EXCERPT_CHARS = 300
LEVEL_WINDOW_SECONDS = 0.03
SPEECH_FROM_DBFS = -45.0
MIN_SPEECH_SECONDS = 0.25
FULL_SCALE = 32768.0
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


def seconds_of_speech(speech: Path) -> float:
    with wave.open(str(speech), "rb") as reader:
        rate = reader.getframerate()
        samples = numpy.frombuffer(reader.readframes(reader.getnframes()), dtype=numpy.int16).astype(numpy.float64)
    window = int(rate * LEVEL_WINDOW_SECONDS)
    whole = samples[: len(samples) // window * window].reshape(-1, window)
    level = numpy.sqrt(numpy.mean(numpy.square(whole / FULL_SCALE), axis=1))
    loud = level >= 10 ** (SPEECH_FROM_DBFS / 20)
    return float(numpy.count_nonzero(loud)) * LEVEL_WINDOW_SECONDS


class Ear:
    def __init__(self, recognizer_for: Callable[[str, str | None], Recognizer], model: str = WHISPER_MODEL, ffmpeg: str = FFMPEG):
        self._recognizer_for = recognizer_for
        self._model = model
        self._ffmpeg = ffmpeg

    def hear(self, recording: Path, language: str, hint: str | None) -> str:
        with tempfile.TemporaryDirectory() as scratch:
            speech = Path(scratch) / "speech.wav"
            to_whisper_wav(recording, speech, self._ffmpeg)
            if seconds_of_speech(speech) < MIN_SPEECH_SECONDS:
                return ""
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
            spoken = Path(scratch) / "spoken.aiff"
            said_into(spoken, text, language, self._say)
            _run(
                [self._ffmpeg, "-y", "-loglevel", "error", "-i", str(spoken), "-ac", "1", "-c:a", "libopus", "-b:a", VOICE_BITRATE, str(target)],
                "encoding a voice reply",
            )


def said_into(spoken: Path, text: str, language: str, say: str) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        script = Path(scratch) / "script.txt"
        script.write_text(text.translate(NOT_FOR_SAY), encoding="utf-8")
        _run([say, "-v", VOICES[language], "-o", str(spoken), "-f", str(script)], "speaking a reply")


@contextmanager
def first_key_of(typed: TextIO) -> Iterator[Callable[[float], bool]]:
    if not typed.isatty():
        yield _no_key_within
        return
    terminal = typed.fileno()
    line_by_line = termios.tcgetattr(terminal)
    key_by_key = termios.tcgetattr(terminal)
    key_by_key[3] &= ~termios.ICANON
    key_by_key[6][termios.VMIN] = 1
    key_by_key[6][termios.VTIME] = 0
    termios.tcsetattr(terminal, termios.TCSANOW, key_by_key)
    try:
        yield lambda seconds: bool(select.select([terminal], [], [], seconds)[0])
    finally:
        termios.tcsetattr(terminal, termios.TCSANOW, line_by_line)


def _no_key_within(seconds: float) -> bool:
    time.sleep(seconds)
    return False


def _first_key_of_the_terminal() -> AbstractContextManager[Callable[[float], bool]]:
    return first_key_of(sys.stdin)


class Loudspeaker:
    def __init__(
        self,
        say: str = SAY,
        player: str = AFPLAY,
        first_key: Callable[[], AbstractContextManager[Callable[[float], bool]]] = _first_key_of_the_terminal,
    ):
        self._say = say
        self._player = player
        self._first_key = first_key

    def speak(self, text: str, language: str, target: Path) -> None:
        spoken = target.with_suffix(".aiff")
        said_into(spoken, text, language, self._say)
        try:
            playing = subprocess.Popen([self._player, str(spoken)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError as error:
            raise SpeechError(f"playing a reply: there is no {self._player} on this machine") from error
        try:
            with self._first_key() as pressed_within:
                while playing.poll() is None:
                    if pressed_within(KEY_POLL_SECONDS):
                        playing.terminate()
        finally:
            playing.wait()

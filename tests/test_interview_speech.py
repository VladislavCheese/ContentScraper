import io
import math
import struct
import subprocess
import time
import wave
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from content_scraper.interview.speech import FFMPEG, Ear, Loudspeaker, SpeechError, Voice, first_key_of, to_whisper_wav
from content_scraper.models import TranscriptSegment
from content_scraper.stages.transcribe import WHISPER_SAMPLE_RATE, Recognition

TONE_SECONDS = 2
TELEGRAM_SAMPLE_RATE = 48000


class FakeRecognizer:
    def __init__(self, heard: list, language: str, hint: str | None):
        self._heard = heard
        self._language = language
        self._hint = hint

    def recognize(self, recording: Path, model: str) -> Recognition:
        with wave.open(str(recording), "rb") as reader:
            shape = (reader.getnchannels(), reader.getframerate(), reader.getsampwidth(), reader.getnframes())
        self._heard.append((self._language, self._hint, model, shape))
        return Recognition(
            language=self._language,
            segments=(TranscriptSegment(0.0, 1.0, "It is a hash table"), TranscriptSegment(1.0, 2.0, "of buckets.")),
        )


def synthetic_voice_message(directory: Path) -> Path:
    tone = directory / "tone.wav"
    with wave.open(str(tone), "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(TELEGRAM_SAMPLE_RATE)
        for number in range(TELEGRAM_SAMPLE_RATE * TONE_SECONDS):
            sample = int(12000 * math.sin(2 * math.pi * 440 * number / TELEGRAM_SAMPLE_RATE))
            writer.writeframes(struct.pack("<hh", sample, sample))
    message = directory / "voice.ogg"
    subprocess.run(
        [FFMPEG, "-y", "-loglevel", "error", "-i", str(tone), "-c:a", "libopus", "-b:a", "24k", str(message)], check=True
    )
    return message


def test_a_telegram_voice_message_reaches_the_recognizer_as_whisper_audio_with_the_language_and_the_question(tmp_path):
    heard: list = []
    ear = Ear(lambda language, hint: FakeRecognizer(heard, language, hint), model="made-up/whisper")
    message = synthetic_voice_message(tmp_path)
    assert message.read_bytes()[:4] == b"OggS"

    said = ear.hear(message, "en", "How is a map implemented in Go?")

    assert said == "It is a hash table of buckets."
    language, hint, model, (channels, rate, sample_width, frames) = heard[0]
    assert (language, hint, model) == ("en", "How is a map implemented in Go?", "made-up/whisper")
    assert (channels, rate, sample_width) == (1, WHISPER_SAMPLE_RATE, 2)
    assert abs(frames - WHISPER_SAMPLE_RATE * TONE_SECONDS) < WHISPER_SAMPLE_RATE // 10


def test_warming_up_runs_the_recognizer_once_on_silence():
    heard: list = []
    ear = Ear(lambda language, hint: FakeRecognizer(heard, language, hint), model="made-up/whisper")

    ear.warm_up("ru")

    assert heard == [("ru", None, "made-up/whisper", (1, WHISPER_SAMPLE_RATE, 2, WHISPER_SAMPLE_RATE))]


def test_a_file_that_is_not_audio_is_an_error_that_names_it(tmp_path):
    broken = tmp_path / "broken.ogg"
    broken.write_bytes(b"this is not an ogg file")

    with pytest.raises(SpeechError, match="decoding broken.ogg"):
        to_whisper_wav(broken, tmp_path / "out.wav", FFMPEG)


def test_a_missing_tool_is_an_error_that_names_it(tmp_path):
    with pytest.raises(SpeechError, match="there is no /nonexistent/say"):
        Voice(say="/nonexistent/say").speak("Hello.", "en", tmp_path / "reply.ogg")


@pytest.mark.parametrize(("language", "text"), [("en", "What is a `goroutine`?"), ("ru", "Как устроена map в Go?")])
def test_a_reply_is_spoken_into_an_opus_voice_message(tmp_path, language, text):
    reply = tmp_path / "reply.ogg"

    Voice().speak(text, language, reply)

    encoded = reply.read_bytes()
    assert encoded[:4] == b"OggS"
    assert b"OpusHead" in encoded[:200]
    decoded = tmp_path / "decoded.wav"
    to_whisper_wav(reply, decoded, FFMPEG)
    with wave.open(str(decoded), "rb") as reader:
        assert reader.getnframes() > WHISPER_SAMPLE_RATE // 2


def spoken_seconds(tmp_path, text: str, name: str) -> float:
    reply = tmp_path / f"{name}.ogg"
    decoded = tmp_path / f"{name}.wav"
    Voice().speak(text, "ru", reply)
    to_whisper_wav(reply, decoded, FFMPEG)
    with wave.open(str(decoded), "rb") as reader:
        return reader.getnframes() / WHISPER_SAMPLE_RATE


def test_a_reply_with_a_generic_type_is_spoken_to_its_end(tmp_path):
    with_brackets = spoken_seconds(tmp_path, "Чем List<T> отличается от массива и когда что выбирать?", "generic")
    without_them = spoken_seconds(tmp_path, "Чем List T отличается от массива и когда что выбирать?", "plain")

    assert with_brackets > 0.8 * without_them


def recording_of(directory: Path, name: str, samples: list[int]) -> Path:
    recording = directory / name
    with wave.open(str(recording), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(WHISPER_SAMPLE_RATE)
        writer.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return recording


def tone(seconds: float, amplitude: int) -> list[int]:
    return [int(amplitude * math.sin(2 * math.pi * 440 * number / WHISPER_SAMPLE_RATE)) for number in range(int(WHISPER_SAMPLE_RATE * seconds))]


@pytest.mark.parametrize(
    ("name", "samples"),
    [
        ("silence.wav", [0] * WHISPER_SAMPLE_RATE * 3),
        ("hiss.wav", tone(3, 40)),
        ("click.wav", [0] * WHISPER_SAMPLE_RATE + tone(0.1, 12000) + [0] * WHISPER_SAMPLE_RATE),
    ],
)
def test_a_recording_without_speech_is_not_sent_to_the_recognizer(tmp_path, name, samples):
    heard: list = []
    ear = Ear(lambda language, hint: FakeRecognizer(heard, language, hint), model="made-up/whisper")

    assert ear.hear(recording_of(tmp_path, name, samples), "ru", None) == ""
    assert heard == []


def test_a_short_word_said_at_a_normal_level_is_recognised(tmp_path):
    heard: list = []
    ear = Ear(lambda language, hint: FakeRecognizer(heard, language, hint), model="made-up/whisper")
    said = [0] * WHISPER_SAMPLE_RATE + tone(0.4, 3000) + [0] * WHISPER_SAMPLE_RATE

    assert ear.hear(recording_of(tmp_path, "word.wav", said), "ru", None) == "It is a hash table of buckets."
    assert len(heard) == 1


def player_script(directory: Path, body: str) -> str:
    script = directory / "player.sh"
    script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    script.chmod(0o755)
    return str(script)


@contextmanager
def no_key() -> Iterator[Callable[[float], bool]]:
    def waited(seconds: float) -> bool:
        time.sleep(seconds)
        return False

    yield waited


@contextmanager
def a_key_at_once() -> Iterator[Callable[[float], bool]]:
    yield lambda seconds: True


def test_in_the_terminal_a_reply_is_played_and_the_next_step_waits_for_its_end(tmp_path):
    played = tmp_path / "played.txt"
    player = player_script(tmp_path, f'sleep 0.3; file "$1" > {played}')

    Loudspeaker(player=player, first_key=no_key).speak("What is a `goroutine`?", "en", tmp_path / "reply.ogg")

    assert "AIFF" in played.read_text(encoding="utf-8")


def test_the_first_key_of_the_owner_stops_the_playback(tmp_path):
    finished = tmp_path / "finished.txt"
    player = player_script(tmp_path, f"sleep 20; touch {finished}")
    started = time.monotonic()

    Loudspeaker(player=player, first_key=a_key_at_once).speak("What is a goroutine?", "en", tmp_path / "reply.ogg")

    assert time.monotonic() - started < 10 and not finished.exists()


def test_a_missing_player_is_an_error_that_names_it(tmp_path):
    with pytest.raises(SpeechError, match="there is no /nonexistent/afplay"):
        Loudspeaker(player="/nonexistent/afplay", first_key=no_key).speak("Hello.", "en", tmp_path / "reply.ogg")


def test_without_a_terminal_there_is_no_key_to_wait_for():
    with first_key_of(io.StringIO("typed ahead")) as pressed:
        assert pressed(0.01) is False

import fcntl
import hashlib
import json
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, ConfigDict, Field

from content_scraper.cards import Card, fingerprint

LESSONS_DIRECTORY = "lessons"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Source(_Frozen):
    title: str = Field(min_length=1)
    url: str = Field(pattern=r"^https?://\S+$")


class CoveredCard(_Frozen):
    card_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)


class LessonForm(StrEnum):
    LESSON = "lesson"
    REFRESHER = "refresher"


class Lesson(_Frozen):
    key: str = Field(min_length=1)
    form: LessonForm = LessonForm.LESSON
    topic: str = Field(min_length=1)
    subtopic: str | None
    covers: tuple[CoveredCard, ...] = Field(min_length=1)
    text: str = Field(min_length=1)
    sources: tuple[Source, ...] = Field(min_length=1)
    disagreements: tuple[str, ...]
    written_at: datetime
    seconds: float

    def covers_card(self, card: Card) -> bool:
        return CoveredCard(card_id=card.id, fingerprint=fingerprint(card)) in self.covers


def lesson_key(cards: Sequence[Card], form: LessonForm) -> str:
    topics = {(card.topic, card.subtopic) for card in cards}
    if len(topics) != 1:
        raise ValueError("a lesson covers cards of one subtopic")
    topic, subtopic = next(iter(topics))
    wording = json.dumps([form, topic, subtopic, sorted([card.id, fingerprint(card)] for card in cards)], ensure_ascii=False)
    return hashlib.sha256(wording.encode()).hexdigest()[:24]


class LessonStore:
    def __init__(self, study_directory: Path):
        self._directory = study_directory / LESSONS_DIRECTORY
        self._directory.mkdir(parents=True, exist_ok=True)
        self._read: dict[Path, tuple[int, Lesson]] = {}

    def save(self, lesson: Lesson) -> None:
        path = self._directory / f"{lesson.key}.json"
        path.write_text(lesson.model_dump_json(indent=2), encoding="utf-8")

    @contextmanager
    def writing(self, key: str) -> Iterator[None]:
        path = self._directory / f"{key}.lock"
        while True:
            held = path.open("a")
            fcntl.flock(held, fcntl.LOCK_EX)
            if _names_the_locked_file(path, held):
                break
            held.close()
        try:
            yield
        finally:
            path.unlink()
            held.close()

    def all(self) -> tuple[Lesson, ...]:
        lessons = [self._lesson(path) for path in sorted(self._directory.glob("*.json"))]
        return tuple(sorted(lessons, key=lambda lesson: (lesson.written_at, lesson.key)))

    def _lesson(self, path: Path) -> Lesson:
        changed_at = path.stat().st_mtime_ns
        read = self._read.get(path)
        if read is None or read[0] != changed_at:
            read = (changed_at, Lesson.model_validate_json(path.read_text(encoding="utf-8")))
            self._read[path] = read
        return read[1]

    def by_key(self, key: str) -> Lesson | None:
        path = self._directory / f"{key}.json"
        return self._lesson(path) if path.exists() else None

    def covering(self, card: Card, form: LessonForm) -> Lesson | None:
        written = [lesson for lesson in self.all() if lesson.form is form and lesson.covers_card(card)]
        return written[-1] if written else None


def _names_the_locked_file(path: Path, held: TextIO) -> bool:
    try:
        return path.stat().st_ino == os.fstat(held.fileno()).st_ino
    except FileNotFoundError:
        return False

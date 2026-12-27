from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from content_scraper.cards import Card
from content_scraper.study.lessons import Source


class TutorError(Exception):
    pass


@dataclass(frozen=True)
class LessonDraft:
    text: str
    sources: tuple[Source, ...]
    disagreements: tuple[str, ...]


@dataclass(frozen=True)
class Judgement:
    covered: tuple[bool, ...]
    mistakes: tuple[str, ...]
    comment: str
    bonus: tuple[bool, ...] = ()


class Tutor(Protocol):
    def for_speech(self) -> "Tutor": ...

    def write_lesson(self, topic: str, subtopic: str, cards: Sequence[Card]) -> LessonDraft: ...

    def write_refresher(self, topic: str, subtopic: str, cards: Sequence[Card]) -> LessonDraft: ...

    def hear_retelling(self, lesson: str, cards: Sequence[Card], retelling: str) -> str: ...

    def judge_answer(self, card: Card, answer: str) -> Judgement: ...

    def review_story(self, card: Card, story: str) -> Judgement: ...

    def judge_retold_story(self, card: Card, story: str, retelling: str) -> Judgement: ...

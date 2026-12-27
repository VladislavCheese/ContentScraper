from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from content_scraper.cards import (
    CHECKED_AGAINST_SOURCES,
    NEEDS_A_NOTE,
    Card,
    CardKind,
    Occurrence,
    Origin,
    Outcome,
    Term,
    TopicOutline,
    Verification,
)
from content_scraper.study.engine import StudyEngine
from content_scraper.study.lessons import LessonStore, Source
from content_scraper.study.state import LearnerState, TopicChoice
from content_scraper.study.tutor import Judgement, LessonDraft

MORNING = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


def card(
    card_id: str,
    *,
    topic: str = "Go",
    subtopic: str = "map",
    kind: CardKind = CardKind.THEORY,
    question: str | None = None,
    answer: str | None = None,
    key_points: tuple[str, ...] = ("first point", "second point"),
    bonus_points: tuple[str, ...] = (),
    terms: tuple[str, ...] = (),
    asked: int = 1,
    verification: Verification = Verification.CONFIRMED,
    common_mistake: str | None = None,
    note: str | None = None,
    same_as: str | None = None,
    verification_note: str = "The documentation says otherwise.",
) -> Card:
    return Card(
        id=card_id,
        origin=Origin.INTERVIEW if note is None else Origin.OWNER_NOTE,
        kind=kind,
        topic=topic,
        subtopic=subtopic,
        language="en",
        question=question or f"Question of {card_id}?",
        answer=answer or f"Reference answer of {card_id}.",
        answer_post_id=None,
        answer_by_author=None,
        key_points=key_points,
        bonus_points=bonus_points,
        follow_ups=(),
        common_mistake=common_mistake,
        terms=tuple(Term(name=name, explanation=f"What {name} means.") for name in terms),
        verification=verification,
        verification_note=verification_note if verification in NEEDS_A_NOTE else None,
        verified_on=date(2026, 3, 1) if verification in CHECKED_AGAINST_SOURCES else None,
        sources=("https://docs.example.test/page",),
        occurrences=tuple(
            Occurrence(
                post_id=f"post-{number}",
                asked_on=date(2026, 1, 1 + number),
                title=f"Made-up interview {number}",
                url=f"https://example.test/posts/{number}",
                company=None,
                stage=None,
                outcome=Outcome.UNKNOWN,
            )
            for number in range(asked if note is None else 0)
        ),
        note_url=None if note is None else f"https://notes.example.test/{note}#{card_id}",
        same_as=same_as,
    )


def outline_of(cards: Sequence[Card]) -> tuple[TopicOutline, ...]:
    subtopics: dict[str, list[str]] = {}
    for card in cards:
        listed = subtopics.setdefault(card.topic, [])
        if card.subtopic not in listed:
            listed.append(card.subtopic)
    return tuple(TopicOutline(topic=topic, subtopics=tuple(listed)) for topic, listed in subtopics.items())


class Clock:
    def __init__(self, start: datetime = MORNING):
        self.moment = start

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, **delta: float) -> None:
        self.moment += timedelta(**delta)


class ScriptedTutor:
    def __init__(self):
        self.lessons_written: list[tuple[str, ...]] = []
        self.refreshers_written: list[tuple[str, ...]] = []
        self.retellings: list[str] = []
        self.answers: list[tuple[str, str]] = []
        self.stories: list[tuple[str, str]] = []
        self.retold: list[tuple[str, str, str]] = []
        self.fail_next: Exception | None = None
        self.heard_aloud: list[str] = []

    def for_speech(self) -> "HearingTutor":
        return HearingTutor(self)

    def write_refresher(self, topic: str, subtopic: str, cards: Sequence[Card]) -> LessonDraft:
        self._maybe_fail()
        ids = tuple(card.id for card in cards)
        self.refreshers_written.append(ids)
        return LessonDraft(
            text=f"Refresher {len(self.refreshers_written)} on the notes about {subtopic} for {', '.join(ids)}.",
            sources=(Source(title="Made-up documentation", url="https://docs.example.test/page"),),
            disagreements=("Card 1 says eight, the documentation says sixteen.",) if "outdated" in ids[0] else (),
        )

    def write_lesson(self, topic: str, subtopic: str, cards: Sequence[Card]) -> LessonDraft:
        self._maybe_fail()
        ids = tuple(card.id for card in cards)
        self.lessons_written.append(ids)
        return LessonDraft(
            text=f"Lesson {len(self.lessons_written)} about {subtopic} for {', '.join(ids)}.",
            sources=(Source(title="Made-up documentation", url="https://docs.example.test/page"),),
            disagreements=(),
        )

    def hear_retelling(self, lesson: str, cards: Sequence[Card], retelling: str) -> str:
        self._maybe_fail()
        self.retellings.append(retelling)
        return f"Feedback on: {retelling}"

    def judge_answer(self, card: Card, answer: str) -> Judgement:
        self._maybe_fail()
        self.answers.append((card.id, answer))
        return marks(answer)

    def review_story(self, card: Card, story: str) -> Judgement:
        self._maybe_fail()
        self.stories.append((card.id, story))
        return marks(story.split()[-1])

    def judge_retold_story(self, card: Card, story: str, retelling: str) -> Judgement:
        self._maybe_fail()
        self.retold.append((card.id, story, retelling))
        return marks(retelling.split()[-1])

    def _maybe_fail(self) -> None:
        if self.fail_next is not None:
            error, self.fail_next = self.fail_next, None
            raise error


class HearingTutor:
    def __init__(self, tutor: ScriptedTutor):
        self._tutor = tutor

    def hear_retelling(self, lesson: str, cards: Sequence[Card], retelling: str) -> str:
        self._tutor.heard_aloud.append(retelling)
        return self._tutor.hear_retelling(lesson, cards, retelling)

    def judge_answer(self, card: Card, answer: str) -> Judgement:
        self._tutor.heard_aloud.append(answer)
        return self._tutor.judge_answer(card, answer)

    def review_story(self, card: Card, story: str) -> Judgement:
        self._tutor.heard_aloud.append(story)
        return self._tutor.review_story(card, story)

    def judge_retold_story(self, card: Card, story: str, retelling: str) -> Judgement:
        self._tutor.heard_aloud.append(retelling)
        return self._tutor.judge_retold_story(card, story, retelling)


def marks(text: str) -> Judgement:
    must_haves, _, bonus = text.partition("|")
    return Judgement(
        covered=tuple(sign == "+" for sign in must_haves if sign in "+-"),
        mistakes=("A wrong statement.",) if "!" in text else (),
        comment=f"Comment on {text}",
        bonus=tuple(sign == "+" for sign in bonus if sign in "+-"),
    )


class Study:
    def __init__(
        self,
        directory: Path,
        cards: Sequence[Card],
        clock: Clock | None = None,
        tutor: ScriptedTutor | None = None,
        outline: Sequence[TopicOutline] | None = None,
    ):
        self.outline = outline
        self.directory = directory
        self.clock = clock or Clock()
        self.tutor = tutor or ScriptedTutor()
        self.notices: list[str] = []
        self.state = LearnerState(directory)
        self.lessons = LessonStore(directory)
        self.engine = self.engine_for(cards)

    def engine_for(self, cards: Sequence[Card]) -> StudyEngine:
        self.engine = StudyEngine(
            cards,
            self.state,
            self.lessons,
            self.tutor,
            outline=self.outline or outline_of(cards),
            now=self.clock,
            timer=lambda: 0.0,
            zone=UTC,
            notify=self.notices.append,
        )
        return self.engine

    def restarted(self, cards: Sequence[Card]) -> "Study":
        self.state.close()
        return Study(self.directory, cards, self.clock, self.tutor, self.outline)

    def choose(self, *topics: str) -> None:
        self.state.choose_topics([TopicChoice(topic=topic, subtopics=None) for topic in topics])

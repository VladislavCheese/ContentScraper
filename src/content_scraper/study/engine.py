from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from enum import StrEnum
from pathlib import Path

from fsrs import Rating

from content_scraper.cards import CARDS_FILE, Card, CardKind, fingerprint, load_cards
from content_scraper.study import texts
from content_scraper.study.external import STUDY_DIRECTORY
from content_scraper.study.lessons import CoveredCard, Lesson, LessonStore, lesson_key
from content_scraper.study.plan import Group, Plan, build_plan
from content_scraper.study.schedule import rating_for, recalled_in_full
from content_scraper.study.state import CardState, LearnerState, ReviewEntry, Step, SyncReport, point_results
from content_scraper.study.tutor import Judgement, Tutor, TutorError

LESSON_CARDS = 5
LESSONS_PER_CARD_IN_SESSION = 2
STUDY_SOURCE = "study"
STOP_COMMAND = "/stop"
SKIP_COMMAND = "/skip"
REWRITE_STORY_COMMAND = "/story"
KEEP_STORY_WORDS = ("дальше", "далее", "next", "/next")


class NoTopicsChosen(Exception):
    pass


class Waiting(StrEnum):
    RETELLING = "retelling"
    ANSWER = "answer"
    STORY = "story"
    STORY_REVISION = "story_revision"
    RETOLD_STORY = "retold_story"


@dataclass(frozen=True)
class Turn:
    messages: tuple[str, ...]
    waiting: Waiting | None
    card_id: str | None


@dataclass
class _Block:
    lesson: Lesson | None
    cards: tuple[Card, ...]
    to_ask: list[Card]


class StudyEngine:
    def __init__(
        self,
        cards: Sequence[Card],
        state: LearnerState,
        lessons: LessonStore,
        tutor: Tutor,
        *,
        now: Callable[[], datetime],
        timer: Callable[[], float],
        zone: tzinfo,
        notify: Callable[[str], None],
    ):
        self._cards = tuple(cards)
        self._state = state
        self._lessons = lessons
        self._tutor = tutor
        self._now = now
        self._timer = timer
        self._zone = zone
        self._notify = notify
        self._waiting: Waiting | None = None
        self._block: _Block | None = None
        self._current: Card | None = None
        self._set_aside: set[str] = set()
        self._lessons_seen: Counter[str] = Counter()
        self._grades: Counter[Rating] = Counter()
        self.synced: SyncReport = state.sync(self._cards)

    @property
    def waiting(self) -> Waiting | None:
        return self._waiting

    @property
    def cards(self) -> tuple[Card, ...]:
        return self._cards

    @property
    def state(self) -> LearnerState:
        return self._state

    @property
    def lessons(self) -> LessonStore:
        return self._lessons

    def close(self) -> None:
        self._state.close()

    def plan(self) -> Plan:
        choices = self._state.chosen_topics()
        if not choices:
            raise NoTopicsChosen("no topics are chosen for study")
        return build_plan(self._cards, self._state.all(), choices, self._now(), self._set_aside)

    def new_left_today(self) -> int:
        return max(0, self._state.new_per_day() - self._state.introduced_on(self._today()))

    def start(self) -> Turn:
        self._waiting = None
        self._block = None
        self._current = None
        self._set_aside = set()
        self._lessons_seen = Counter()
        self._grades = Counter()
        return self._advance([])

    def reply(self, text: str) -> Turn:
        if self._waiting is None:
            raise RuntimeError("the session is not waiting for a reply: call start first")
        said = text.strip()
        if said.casefold() == STOP_COMMAND:
            return self._finish([])
        if said.casefold() == SKIP_COMMAND:
            return self._skip()
        if said.casefold() == REWRITE_STORY_COMMAND:
            if self._waiting is not Waiting.RETOLD_STORY:
                return Turn(messages=(texts.STORY_ONLY_ON_BEHAVIOURAL,), waiting=self._waiting, card_id=self._card_id())
            return self._begin_story(self._asked(), [])
        if not said:
            return Turn(messages=(texts.EMPTY_REPLY,), waiting=self._waiting, card_id=self._card_id())
        if self._waiting is Waiting.RETELLING:
            return self._heard_retelling(said)
        if self._waiting is Waiting.ANSWER:
            return self._heard_answer(said)
        if self._waiting is Waiting.STORY:
            return self._heard_story(said)
        if self._waiting is Waiting.STORY_REVISION:
            if said.casefold().rstrip(".!") in KEEP_STORY_WORDS:
                return self._ask_to_retell_story()
            return self._heard_story(said)
        return self._heard_retold_story(said)

    def prepare_lessons(self, limit: int) -> Iterator[Lesson]:
        plan = self.plan()
        written = 0
        for group in (*plan.relearn, *plan.new):
            uncovered = [card for card in _technical(group.cards) if self._lessons.covering(card) is None]
            for start in range(0, len(uncovered), LESSON_CARDS):
                if written == limit:
                    return
                yield self._write_lesson(uncovered[start : start + LESSON_CARDS])
                written += 1

    def _advance(self, said: list[str]) -> Turn:
        if self._block is not None and self._block.to_ask:
            return self._ask(self._block.to_ask.pop(0), said)
        self._block = None
        plan = self.plan()
        if plan.reviews:
            card = plan.reviews[0]
            if card.kind is CardKind.BEHAVIOURAL and self._state.get(card.id).story is None:
                return self._begin_story(card, said)
            return self._ask(card, said)
        if plan.relearn:
            return self._begin(plan.relearn[0], said)
        if plan.new and self.new_left_today() > 0:
            return self._begin(plan.new[0], said)
        return self._finish(said)

    def _begin(self, group: Group, said: list[str]) -> Turn:
        first = group.cards[0]
        if first.kind is CardKind.BEHAVIOURAL:
            return self._begin_story(first, said)
        lesson, cards = self._lesson_block(_technical(group.cards))
        for card in cards:
            self._lessons_seen[card.id] += 1
        self._block = _Block(lesson=lesson, cards=cards, to_ask=[])
        self._current = None
        self._waiting = Waiting.RETELLING
        return Turn(
            messages=(*said, texts.lesson(lesson, len(cards)), texts.ASK_TO_RETELL),
            waiting=self._waiting,
            card_id=None,
        )

    def _lesson_block(self, cards: tuple[Card, ...]) -> tuple[Lesson, tuple[Card, ...]]:
        written = self._lessons.covering(cards[0])
        if written is not None:
            return written, tuple(card for card in cards if written.covers_card(card))
        uncovered = tuple(card for card in cards if self._lessons.covering(card) is None)[:LESSON_CARDS]
        self._notify(texts.WRITING_LESSON)
        return self._write_lesson(uncovered), uncovered

    def _write_lesson(self, cards: Sequence[Card]) -> Lesson:
        started = self._timer()
        draft = self._tutor.write_lesson(cards[0].topic, cards[0].subtopic, cards)
        lesson = Lesson(
            key=lesson_key(cards),
            topic=cards[0].topic,
            subtopic=cards[0].subtopic,
            covers=tuple(CoveredCard(card_id=card.id, fingerprint=fingerprint(card)) for card in cards),
            text=draft.text,
            sources=draft.sources,
            disagreements=draft.disagreements,
            written_at=self._now(),
            seconds=self._timer() - started,
        )
        self._lessons.save(lesson)
        return lesson

    def _heard_retelling(self, retelling: str) -> Turn:
        block = self._block
        if block is None or block.lesson is None:
            raise RuntimeError("a retelling arrived without a lesson")
        self._notify(texts.HEARING_RETELLING)
        started = self._timer()
        feedback = self._tutor.hear_retelling(block.lesson.text, block.cards, retelling)
        seconds = self._timer() - started
        for card in block.cards:
            self._log(card, Step.EXPLAIN, retelling, None, (), None, feedback, seconds)
        self._state.mark_explained(block.cards, self._today())
        block.to_ask = list(block.cards)
        return self._advance([texts.retelling_feedback(feedback, len(block.cards))])

    def _ask(self, card: Card, said: list[str]) -> Turn:
        self._current = card
        if card.kind is CardKind.BEHAVIOURAL:
            self._waiting = Waiting.RETOLD_STORY
            return Turn(messages=(*said, texts.behavioural_question(card)), waiting=self._waiting, card_id=card.id)
        self._waiting = Waiting.ANSWER
        return Turn(messages=(*said, texts.question(card)), waiting=self._waiting, card_id=card.id)

    def _heard_answer(self, answer: str) -> Turn:
        card = self._asked()
        self._notify(texts.CHECKING_ANSWER)
        started = self._timer()
        judgement = self._tutor.judge_answer(card, answer)
        seconds = self._timer() - started
        return self._graded(card, answer, judgement, seconds, card.answer)

    def _begin_story(self, card: Card, said: list[str]) -> Turn:
        self._lessons_seen[card.id] += 1
        self._block = _Block(lesson=None, cards=(card,), to_ask=[])
        self._current = card
        story = self._state.get(card.id).story
        self._waiting = Waiting.STORY if story is None else Waiting.STORY_REVISION
        return Turn(messages=(*said, texts.story_brief(card, story)), waiting=self._waiting, card_id=card.id)

    def _heard_story(self, story: str) -> Turn:
        card = self._asked()
        self._notify(texts.CHECKING_ANSWER)
        started = self._timer()
        judgement = self._checked(card, self._tutor.review_story(card, story))
        seconds = self._timer() - started
        self._state.save_story(card.id, story)
        self._state.mark_explained((card,), self._today())
        self._log(card, Step.STORY, story, judgement.covered, judgement.mistakes, None, judgement.comment, seconds)
        self._waiting = Waiting.STORY_REVISION
        return Turn(messages=(texts.story_review(card, judgement),), waiting=self._waiting, card_id=card.id)

    def _ask_to_retell_story(self) -> Turn:
        card = self._asked()
        self._waiting = Waiting.RETOLD_STORY
        return Turn(messages=(texts.retell_story_now(card),), waiting=self._waiting, card_id=card.id)

    def _heard_retold_story(self, retelling: str) -> Turn:
        card = self._asked()
        story = self._state.get(card.id).story
        if story is None:
            raise RuntimeError(f"card {card.id} has no stored story to compare the retelling with")
        self._notify(texts.CHECKING_ANSWER)
        started = self._timer()
        judgement = self._tutor.judge_retold_story(card, story, retelling)
        seconds = self._timer() - started
        return self._graded(card, retelling, judgement, seconds, story)

    def _graded(self, card: Card, answer: str, judgement: Judgement, seconds: float, reference: str) -> Turn:
        judgement = self._checked(card, judgement)
        before = self._state.get(card.id)
        rating = rating_for(judgement.covered, len(judgement.mistakes), recalled_in_full(before.memory, before.last_grade))
        after = self._state.grade(card, rating, self._now())
        self._log(card, Step.QUESTION, answer, judgement.covered, judgement.mistakes, rating, judgement.comment, seconds)
        self._grades[rating] += 1
        said = [texts.graded(card, judgement, rating, reference, _due(after), self._now(), self._zone)]
        if rating is Rating.Again and self._lessons_seen[card.id] >= LESSONS_PER_CARD_IN_SESSION:
            self._set_aside.add(card.id)
            said.append(texts.SET_ASIDE)
        return self._advance(said)

    def _skip(self) -> Turn:
        if self._waiting is Waiting.RETELLING and self._block is not None:
            self._set_aside.update(card.id for card in self._block.cards)
            self._block = None
        else:
            self._set_aside.add(self._asked().id)
        return self._advance([texts.SKIPPED])

    def _finish(self, said: list[str]) -> Turn:
        self._waiting = None
        self._block = None
        self._current = None
        plan = self.plan()
        summary = texts.session_end(
            grades=self._grades,
            due_now=len(plan.reviews) + sum(len(group.cards) for group in plan.relearn),
            new_waiting=sum(len(group.cards) for group in plan.new),
            new_left=self.new_left_today(),
            next_due=plan.next_due,
            now=self._now(),
            zone=self._zone,
        )
        return Turn(messages=(*said, summary), waiting=None, card_id=None)

    def _checked(self, card: Card, judgement: Judgement) -> Judgement:
        if len(judgement.covered) != len(card.key_points):
            raise TutorError(
                f"card {card.id} has {len(card.key_points)} key points, the judgement covers {len(judgement.covered)}"
            )
        return judgement

    def _log(
        self,
        card: Card,
        step: Step,
        answer: str,
        covered: Sequence[bool] | None,
        mistakes: Sequence[str],
        grade: Rating | None,
        feedback: str,
        seconds: float,
    ) -> None:
        self._state.log(
            ReviewEntry(
                card_id=card.id,
                at=self._now(),
                step=step,
                source=STUDY_SOURCE,
                fingerprint=fingerprint(card),
                answer=answer,
                key_points=() if covered is None else point_results(card, covered),
                mistakes=tuple(mistakes),
                grade=grade,
                feedback=feedback,
                model_seconds=seconds,
            )
        )

    def _asked(self) -> Card:
        if self._current is None:
            raise RuntimeError("no card is being asked")
        return self._current

    def _card_id(self) -> str | None:
        return None if self._current is None else self._current.id

    def _today(self) -> date:
        return self._now().astimezone(self._zone).date()


def open_study(
    data_directory: Path,
    tutor: Tutor,
    *,
    now: Callable[[], datetime],
    timer: Callable[[], float],
    zone: tzinfo,
    notify: Callable[[str], None],
) -> StudyEngine:
    cards = load_cards(data_directory / CARDS_FILE).cards
    study_directory = data_directory / STUDY_DIRECTORY
    return StudyEngine(
        cards,
        LearnerState(study_directory),
        LessonStore(study_directory),
        tutor,
        now=now,
        timer=timer,
        zone=zone,
        notify=notify,
    )


def _technical(cards: Sequence[Card]) -> tuple[Card, ...]:
    return tuple(card for card in cards if card.kind is not CardKind.BEHAVIOURAL)


def _due(state: CardState) -> datetime:
    if state.memory is None:
        raise RuntimeError(f"card {state.card_id} was graded but has no schedule")
    return state.memory.due

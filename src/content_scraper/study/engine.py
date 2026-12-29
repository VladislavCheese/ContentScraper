import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from enum import StrEnum
from itertools import islice
from pathlib import Path
from urllib.parse import urldefrag

from fsrs import Rating
from pydantic import BaseModel, ConfigDict

from content_scraper.cards import CARDS_FILE, Card, CardKind, Origin, TopicOutline, Verification, fingerprint, load_cards
from content_scraper.study import texts
from content_scraper.study.external import STUDY_DIRECTORY
from content_scraper.study.lessons import CoveredCard, Lesson, LessonForm, LessonStore, lesson_key
from content_scraper.study.plan import Group, Plan, build_plan
from content_scraper.study.schedule import rating_for
from content_scraper.study.state import (
    NOTHING_RETIRED,
    CardState,
    LearnerState,
    ReviewEntry,
    Stage,
    Step,
    SyncReport,
    bonus_results,
    point_results,
)
from content_scraper.study.tutor import Judgement, Tutor, TutorError

LESSON_CARDS = 5
LESSONS_PER_CARD_IN_SESSION = 2
LESSON_LANGUAGE = "ru"
SPEECH_HINTS = 40
STUDY_SOURCE = "study"
STOP_COMMAND = "/stop"
SKIP_COMMAND = "/skip"
REWRITE_STORY_COMMAND = "/story"
KEEP_STORY_WORDS = ("дальше", "далее", "next", "/next")
SESSION_VERSION = 1
NAME_IN_BACKTICKS = re.compile(r"`([A-Za-z][\w.]{2,}(?: [A-Za-z][\w.]*)?)`")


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
    said: tuple[str, ...]
    asks: tuple[str, ...]
    waiting: Waiting | None
    card_id: str | None
    language: str | None
    speech_hints: tuple[str, ...]
    lesson_key: str | None

    @property
    def messages(self) -> tuple[str, ...]:
        return (*self.said, *self.asks)


@dataclass(frozen=True)
class PreparedStep:
    lesson: Lesson
    written: bool


@dataclass
class _Block:
    lesson: Lesson | None
    cards: tuple[Card, ...]
    to_ask: list[Card]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Asked(_Frozen):
    waiting: Waiting
    card_id: str | None
    asks: tuple[str, ...]
    language: str
    speech_hints: tuple[str, ...]
    lesson_key: str | None


class _SavedBlock(_Frozen):
    lesson_key: str | None
    cards: tuple[str, ...]
    to_ask: tuple[str, ...]


class _SavedSession(_Frozen):
    version: int
    asked: _Asked
    block: _SavedBlock | None
    set_aside: tuple[str, ...]
    lessons_seen: dict[str, int]
    grades: dict[int, int]
    wording: dict[str, str]
    reviewed_at: datetime | None


class StudyEngine:
    def __init__(
        self,
        cards: Sequence[Card],
        state: LearnerState,
        lessons: LessonStore,
        tutor: Tutor,
        *,
        outline: Sequence[TopicOutline],
        now: Callable[[], datetime],
        timer: Callable[[], float],
        zone: tzinfo,
        notify: Callable[[str], None],
        retired: Mapping[str, str] = NOTHING_RETIRED,
    ):
        own_notes = [card for card in cards if card.same_as is not None]
        self._cards = tuple(card for card in cards if card.same_as is None)
        self._outline = tuple(outline)
        self._by_id = {card.id: card for card in self._cards}
        self._notes: dict[str, tuple[Card, ...]] = {}
        for note in own_notes:
            if note.same_as not in self._by_id:
                raise ValueError(f"card {note.id}: same_as {note.same_as} is not a card studied on its own")
            if note.verification is not Verification.DISPUTED:
                self._notes[note.same_as] = (*self._notes.get(note.same_as, ()), note)
        self._state = state
        self._lessons = lessons
        self._tutor = tutor
        self._now = now
        self._timer = timer
        self._zone = zone
        self._notify = notify
        self._asked: _Asked | None = None
        self._block: _Block | None = None
        self._set_aside: set[str] = set()
        self._lessons_seen: Counter[str] = Counter()
        self._grades: Counter[Rating] = Counter()
        self.synced: SyncReport = state.sync(self._cards, retired, {note.id: note.same_as for note in own_notes})

    @property
    def waiting(self) -> Waiting | None:
        return None if self._asked is None else self._asked.waiting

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
        return build_plan(self._cards, self._state.all(), choices, self._now(), self._set_aside, outline=self._outline)

    def new_left_today(self) -> int:
        return max(0, self._state.new_per_day() - self._state.introduced_on(self._today()))

    @property
    def unfinished(self) -> bool:
        return self._state.saved_session() is not None

    def start(self) -> Turn:
        self._state.forget_session()
        self._asked = None
        self._block = None
        self._set_aside = set()
        self._lessons_seen = Counter()
        self._grades = Counter()
        return self._advance([])

    def resume(self) -> Turn | None:
        stored = self._state.saved_session()
        if stored is None:
            return None
        saved = _SavedSession.model_validate_json(stored)
        if saved.version != SESSION_VERSION:
            raise ValueError(f"saved study session of version {saved.version}, expected {SESSION_VERSION}")
        self._set_aside = set(saved.set_aside)
        self._lessons_seen = Counter(saved.lessons_seen)
        self._grades = Counter({Rating(value): count for value, count in saved.grades.items()})
        if not self._still_stands(saved):
            self._asked = None
            self._block = None
            return self._advance([texts.STEP_GONE])
        self._asked = saved.asked
        self._block = None
        if saved.block is not None:
            self._block = _Block(
                lesson=None if saved.block.lesson_key is None else self._lessons.by_key(saved.block.lesson_key),
                cards=tuple(self._by_id[card_id] for card_id in saved.block.cards),
                to_ask=[self._by_id[card_id] for card_id in saved.block.to_ask],
            )
        return self._turn((), saved.asked.asks)

    def reply(self, text: str, *, spoken: bool = False) -> Turn:
        if self._asked is None:
            raise RuntimeError("the session is not waiting for a reply: call start or resume first")
        waiting = self._asked.waiting
        said = text.strip()
        command = said.casefold()
        if command == STOP_COMMAND:
            return self._finish([])
        if command == SKIP_COMMAND:
            return self._skip()
        if command == REWRITE_STORY_COMMAND:
            if waiting is not Waiting.RETOLD_STORY:
                return self._turn((texts.STORY_ONLY_ON_BEHAVIOURAL,), ())
            return self._begin_story(self._card(), [])
        if not said:
            return self._turn((texts.EMPTY_REPLY,), ())
        if waiting is Waiting.RETELLING:
            return self._heard_retelling(said, spoken)
        if waiting is Waiting.ANSWER:
            return self._heard_answer(said, spoken)
        if waiting is Waiting.STORY:
            return self._heard_story(said, spoken)
        if waiting is Waiting.STORY_REVISION:
            if said.casefold().rstrip(".!") in KEEP_STORY_WORDS:
                return self._ask_to_retell_story()
            return self._heard_story(said, spoken)
        return self._heard_retold_story(said, spoken)

    def prepare_ahead(self, steps: int) -> Iterator[PreparedStep]:
        for cards, form in islice(self._teaching_steps(), steps):
            ready = self._lessons.covering(cards[0], form)
            yield PreparedStep(lesson=ready or self._write(cards, form), written=ready is None)

    def _teaching_steps(self) -> Iterator[tuple[tuple[Card, ...], LessonForm]]:
        plan = self.plan()
        for group in (*plan.relearn, *plan.new):
            left = [card for card in group.cards if card.kind is not CardKind.BEHAVIOURAL]
            while left:
                form = self._form(left[0])
                cards = lesson_groups([card for card in left if self._form(card) is form], self._lessons, form)[0]
                yield cards, form
                left = [card for card in left if card not in cards]

    def _advance(self, said: list[str], told_before_a_wait: bool = False) -> Turn:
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
            return self._begin(plan.relearn[0], said, told_before_a_wait)
        if plan.new and self.new_left_today() > 0:
            return self._begin(plan.new[0], said, told_before_a_wait)
        return self._finish(said)

    def _begin(self, group: Group, said: list[str], told_before_a_wait: bool = False) -> Turn:
        first = group.cards[0]
        if first.kind is CardKind.BEHAVIOURAL:
            return self._begin_story(first, said)
        form = self._form(first)
        alike = [card for card in group.cards if card.kind is not CardKind.BEHAVIOURAL and self._form(card) is form]
        cards = lesson_groups(alike, self._lessons, form)[0]
        taught = self._lessons.covering(first, form)
        if taught is None:
            if told_before_a_wait:
                for known_already in said:
                    self._notify(known_already)
                said = []
            self._notify(texts.WRITING_REFRESHER if form is LessonForm.REFRESHER else texts.WRITING_LESSON)
            taught = self._write(cards, form)
        cards = self._within_the_daily_limit(cards)
        for card in cards:
            self._lessons_seen[card.id] += 1
        if form is LessonForm.REFRESHER:
            self._state.mark_explained(cards, self._today())
            self._block = _Block(lesson=taught, cards=cards, to_ask=list(cards[1:]))
            asks = (texts.refresher(taught, cards), texts.question(first))
            return self._asks(said, asks, Waiting.ANSWER, first, first.language, _speech_hints((first,), taught.text))
        self._block = _Block(lesson=taught, cards=cards, to_ask=[])
        return self._asks(
            said,
            (texts.lesson(taught, cards, self._notes), texts.ASK_TO_RETELL),
            Waiting.RETELLING,
            None,
            LESSON_LANGUAGE,
            _speech_hints(cards, taught.text),
        )

    def _within_the_daily_limit(self, cards: Sequence[Card]) -> tuple[Card, ...]:
        room = self.new_left_today()
        taken: list[Card] = []
        for card in cards:
            if self._state.get(card.id).stage is Stage.NEW:
                if room == 0:
                    continue
                room -= 1
            taken.append(card)
        return tuple(taken)

    def _form(self, card: Card) -> LessonForm:
        if card.origin is Origin.OWNER_NOTE and not self._state.get(card.id).back_to_lesson:
            return LessonForm.REFRESHER
        return LessonForm.LESSON

    def _write(self, cards: Sequence[Card], form: LessonForm) -> Lesson:
        key = lesson_key(cards, form)
        with self._lessons.writing(key):
            return self._lessons.by_key(key) or self._written(key, cards, form)

    def _written(self, key: str, cards: Sequence[Card], form: LessonForm) -> Lesson:
        started = self._timer()
        write = self._tutor.write_refresher if form is LessonForm.REFRESHER else self._tutor.write_lesson
        draft = write(cards[0].topic, cards[0].subtopic, cards)
        lesson = Lesson(
            key=key,
            form=form,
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

    def _heard_retelling(self, retelling: str, spoken: bool) -> Turn:
        block = self._block
        if block is None or block.lesson is None:
            raise RuntimeError("a retelling arrived without a lesson")
        self._notify(texts.HEARING_RETELLING)
        started = self._timer()
        feedback = self._listener(spoken).hear_retelling(block.lesson.text, block.cards, retelling)
        seconds = self._timer() - started
        for card in block.cards:
            self._state.log(self._entry(card, Step.EXPLAIN, retelling, None, None, feedback, seconds, spoken))
        self._state.mark_explained(block.cards, self._today())
        block.to_ask = list(block.cards)
        return self._advance([texts.retelling_feedback(feedback, len(block.cards))])

    def _ask(self, card: Card, said: list[str]) -> Turn:
        if card.kind is CardKind.BEHAVIOURAL:
            return self._asks(said, (texts.behavioural_question(card),), Waiting.RETOLD_STORY, card, card.language, _speech_hints((card,)))
        return self._asks(said, (texts.question(card),), Waiting.ANSWER, card, card.language, _speech_hints((card,)))

    def _heard_answer(self, answer: str, spoken: bool) -> Turn:
        card = self._card()
        self._notify(texts.CHECKING_ANSWER)
        started = self._timer()
        judgement = self._listener(spoken).judge_answer(card, answer)
        seconds = self._timer() - started
        return self._graded(card, answer, judgement, seconds, card.answer, spoken)

    def _begin_story(self, card: Card, said: list[str]) -> Turn:
        self._lessons_seen[card.id] += 1
        self._block = _Block(lesson=None, cards=(card,), to_ask=[])
        notes = self._notes.get(card.id, ())
        story = self._state.get(card.id).story
        if story is None:
            story = texts.text_of_notes(card, notes)
            if story is not None:
                self._state.save_story(card.id, story)
                self._state.mark_explained((card,), self._today())
        waiting = Waiting.STORY if story is None else Waiting.STORY_REVISION
        return self._asks(said, (texts.story_brief(card, story, notes),), waiting, card, card.language, _speech_hints((card,)))

    def _heard_story(self, story: str, spoken: bool) -> Turn:
        card = self._card()
        self._notify(texts.CHECKING_ANSWER)
        started = self._timer()
        judgement = self._checked(card, self._listener(spoken).review_story(card, story))
        seconds = self._timer() - started
        self._state.save_story(card.id, story)
        self._state.mark_explained((card,), self._today())
        self._state.log(self._entry(card, Step.STORY, story, judgement, None, judgement.comment, seconds, spoken))
        return self._asks([], (texts.story_review(card, judgement),), Waiting.STORY_REVISION, card, card.language, _speech_hints((card,)))

    def _ask_to_retell_story(self) -> Turn:
        card = self._card()
        return self._asks([], (texts.retell_story_now(card),), Waiting.RETOLD_STORY, card, card.language, _speech_hints((card,)))

    def _heard_retold_story(self, retelling: str, spoken: bool) -> Turn:
        card = self._card()
        story = self._state.get(card.id).story
        if story is None:
            raise RuntimeError(f"card {card.id} has no stored story to compare the retelling with")
        self._notify(texts.CHECKING_ANSWER)
        started = self._timer()
        judgement = self._listener(spoken).judge_retold_story(card, story, retelling)
        seconds = self._timer() - started
        return self._graded(card, retelling, judgement, seconds, story, spoken)

    def _graded(self, card: Card, answer: str, judgement: Judgement, seconds: float, reference: str, spoken: bool) -> Turn:
        judgement = self._checked(card, judgement)
        just_taught = self._block is not None and card in self._block.cards
        rating = rating_for(judgement.covered, len(judgement.mistakes), judgement.bonus, straight_after_teaching=just_taught)
        entry = self._entry(card, Step.QUESTION, answer, judgement, rating, judgement.comment, seconds, spoken)
        after = self._state.grade_and_log(card, rating, self._now(), entry)
        self._grades[rating] += 1
        said = [texts.graded(card, judgement, rating, reference, _due(after), self._now(), self._zone)]
        if rating is Rating.Again and self._lessons_seen[card.id] >= LESSONS_PER_CARD_IN_SESSION:
            self._set_aside.add(card.id)
            said.append(texts.SET_ASIDE)
        return self._advance(said, told_before_a_wait=True)

    def _skip(self) -> Turn:
        if self.waiting is Waiting.RETELLING and self._block is not None:
            self._set_aside.update(card.id for card in self._block.cards)
            self._block = None
        else:
            self._set_aside.add(self._card().id)
        return self._advance([texts.SKIPPED])

    def _finish(self, said: list[str]) -> Turn:
        self._asked = None
        self._block = None
        self._state.forget_session()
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
        return self._turn((*said, summary), ())

    def _asks(
        self,
        said: Sequence[str],
        asks: tuple[str, ...],
        waiting: Waiting,
        card: Card | None,
        language: str,
        speech_hints: tuple[str, ...],
    ) -> Turn:
        lesson = None if self._block is None else self._block.lesson
        self._asked = _Asked(
            waiting=waiting,
            card_id=None if card is None else card.id,
            asks=asks,
            language=language,
            speech_hints=speech_hints,
            lesson_key=None if lesson is None else lesson.key,
        )
        self._save_session()
        return self._turn(tuple(said), asks)

    def _turn(self, said: tuple[str, ...], asks: tuple[str, ...]) -> Turn:
        asked = self._asked
        if asked is None:
            return Turn(said=said, asks=asks, waiting=None, card_id=None, language=None, speech_hints=(), lesson_key=None)
        return Turn(
            said=said,
            asks=asks,
            waiting=asked.waiting,
            card_id=asked.card_id,
            language=asked.language,
            speech_hints=asked.speech_hints,
            lesson_key=asked.lesson_key,
        )

    def _save_session(self) -> None:
        asked = self._asked
        if asked is None:
            raise RuntimeError("there is no step to save")
        block = self._block
        involved = [] if block is None else list(block.cards)
        reviewed_at = None
        if asked.card_id is not None:
            involved.append(self._by_id[asked.card_id])
            memory = self._state.get(asked.card_id).memory
            reviewed_at = None if memory is None else memory.last_review
        saved = _SavedSession(
            version=SESSION_VERSION,
            asked=asked,
            block=None
            if block is None
            else _SavedBlock(
                lesson_key=None if block.lesson is None else block.lesson.key,
                cards=tuple(card.id for card in block.cards),
                to_ask=tuple(card.id for card in block.to_ask),
            ),
            set_aside=tuple(sorted(self._set_aside)),
            lessons_seen=dict(self._lessons_seen),
            grades={rating.value: count for rating, count in self._grades.items()},
            wording={card.id: fingerprint(card) for card in involved},
            reviewed_at=reviewed_at,
        )
        self._state.save_session(saved.model_dump_json())

    def _still_stands(self, saved: _SavedSession) -> bool:
        for card_id, wording in saved.wording.items():
            card = self._by_id.get(card_id)
            if card is None or card.verification is Verification.DISPUTED or fingerprint(card) != wording:
                return False
        if saved.block is not None and saved.block.lesson_key is not None and self._lessons.by_key(saved.block.lesson_key) is None:
            return False
        if saved.asked.card_id is None:
            return True
        state = self._state.get(saved.asked.card_id)
        reviewed_at = None if state.memory is None else state.memory.last_review
        if reviewed_at != saved.reviewed_at:
            return False
        return state.story is not None or saved.asked.waiting not in (Waiting.STORY_REVISION, Waiting.RETOLD_STORY)

    def _listener(self, spoken: bool) -> Tutor:
        return self._tutor.for_speech() if spoken else self._tutor

    def _checked(self, card: Card, judgement: Judgement) -> Judgement:
        if len(judgement.covered) != len(card.key_points):
            raise TutorError(
                f"card {card.id} has {len(card.key_points)} key points, the judgement covers {len(judgement.covered)}"
            )
        if len(judgement.bonus) != len(card.bonus_points):
            raise TutorError(
                f"card {card.id} has {len(card.bonus_points)} bonus points, the judgement covers {len(judgement.bonus)}"
            )
        return judgement

    def _entry(
        self,
        card: Card,
        step: Step,
        answer: str,
        judgement: Judgement | None,
        grade: Rating | None,
        feedback: str,
        seconds: float,
        spoken: bool,
    ) -> ReviewEntry:
        return ReviewEntry(
            card_id=card.id,
            at=self._now(),
            step=step,
            source=STUDY_SOURCE,
            fingerprint=fingerprint(card),
            answer=answer,
            key_points=() if judgement is None else point_results(card, judgement.covered),
            mistakes=() if judgement is None else judgement.mistakes,
            grade=grade,
            feedback=feedback,
            model_seconds=seconds,
            spoken=spoken,
            bonus_points=() if judgement is None else bonus_results(card, judgement.bonus),
        )

    def _card(self) -> Card:
        if self._asked is None or self._asked.card_id is None:
            raise RuntimeError("no card is being asked")
        return self._by_id[self._asked.card_id]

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
    loaded = load_cards(data_directory / CARDS_FILE)
    study_directory = data_directory / STUDY_DIRECTORY
    return StudyEngine(
        loaded.cards,
        LearnerState(study_directory),
        LessonStore(study_directory),
        tutor,
        outline=loaded.outline,
        now=now,
        timer=timer,
        zone=zone,
        notify=notify,
        retired={retired.id: retired.successor for retired in loaded.retired},
    )


def lesson_groups(cards: Sequence[Card], lessons: LessonStore, form: LessonForm) -> tuple[tuple[Card, ...], ...]:
    groups: list[tuple[Card, ...]] = []
    placed: set[str] = set()
    uncovered: list[Card] = []
    for card in cards:
        if card.id in placed:
            continue
        written = lessons.covering(card, form)
        if written is None:
            uncovered.append(card)
            continue
        together = tuple(other for other in cards if other.id not in placed and written.covers_card(other))
        placed.update(other.id for other in together)
        groups.append(together)
    first_uncovered = {chunk[0].id: chunk for chunk in _chunks(uncovered, form)}
    ordered: list[tuple[Card, ...]] = []
    for card in cards:
        if card.id in first_uncovered:
            ordered.append(first_uncovered[card.id])
        ordered.extend(group for group in groups if group[0].id == card.id)
    return tuple(ordered)


def _chunks(cards: Sequence[Card], form: LessonForm) -> list[tuple[Card, ...]]:
    taught_together: dict[str, list[Card]] = {}
    for card in cards:
        taught_together.setdefault(_note_page(card) if form is LessonForm.REFRESHER else "", []).append(card)
    chunks: list[tuple[Card, ...]] = []
    for left in taught_together.values():
        while left:
            lessons = -(-len(left) // LESSON_CARDS)
            size = -(-len(left) // lessons)
            chunks.append(tuple(left[:size]))
            left = left[size:]
    return chunks


def _note_page(card: Card) -> str:
    if card.note_url is None:
        raise ValueError(f"card {card.id} has no note to refresh")
    return urldefrag(card.note_url).url


def _speech_hints(cards: Sequence[Card], lesson_text: str = "") -> tuple[str, ...]:
    names = [term.name for card in cards for term in card.terms]
    names.extend(card.subtopic for card in cards)
    names.extend(NAME_IN_BACKTICKS.findall(lesson_text))
    first_spelling: dict[str, str] = {}
    for name in names:
        first_spelling.setdefault(name.strip().casefold(), name.strip())
    return tuple(spelling for spelling in first_spelling.values() if spelling)[:SPEECH_HINTS]


def _due(state: CardState) -> datetime:
    if state.memory is None:
        raise RuntimeError(f"card {state.card_id} was graded but has no schedule")
    return state.memory.due

import random
from collections.abc import Callable, Sequence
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
    Retired,
    TopicOutline,
    Verification,
    save_cards,
)
from content_scraper.interview.desk import Desk
from content_scraper.interview.plan import InterviewKind, Plan
from content_scraper.interview.records import (
    AssessReply,
    AssessRequest,
    Decision,
    Intent,
    ItemVerdict,
    NothingToJudge,
    StanceTold,
    StoryTold,
    TurnReply,
    TurnRequest,
)
from content_scraper.interview.storage import SessionStore
from content_scraper.interview.taskstore import TaskStore
from content_scraper.study.lessons import Source
from content_scraper.study.tutor import Judgement, LessonDraft

STARTED_AT = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)

MAP_ANSWER = "A map is a hash table whose buckets hold eight entries. When the load factor is exceeded it doubles and evacuates buckets incrementally."
MAP_POINTS = ("hash table with buckets of eight entries", "doubles and evacuates incrementally", "unsafe under concurrent writes")
MAP_MISTAKE = "Claiming that reads and writes from several goroutines need no synchronisation."


def occurrence(post_id: str, stage: str | None = "technical") -> Occurrence:
    return Occurrence(
        post_id=post_id,
        asked_on=date(2026, 5, 14),
        title="Synthetic interview",
        url=f"https://example.test/posts/{post_id}",
        company="Example",
        stage=stage,
        outcome=Outcome.PASSED,
    )


def card(card_id: str, *, asked_times: int = 1, stage: str | None = "technical", **fields) -> Card:
    values = {
        "id": card_id,
        "origin": Origin.INTERVIEW,
        "kind": CardKind.THEORY,
        "topic": "Go",
        "subtopic": "Runtime",
        "language": "en",
        "question": f"How does {card_id} work?",
        "answer": f"The mechanism of {card_id} relies on a ring buffer guarded by a mutex.",
        "answer_post_id": None,
        "answer_by_author": None,
        "key_points": (f"ring buffer inside {card_id}", "guarded by a mutex"),
        "bonus_points": (),
        "follow_ups": (),
        "common_mistake": None,
        "terms": (),
        "verification": Verification.CONFIRMED,
        "sources": (),
        "occurrences": tuple(occurrence(f"{card_id}-post-{number}", stage) for number in range(asked_times)),
        "note_url": None,
        "same_as": None,
    } | fields
    verdict = {
        "verification_note": "The documentation says otherwise." if values["verification"] in NEEDS_A_NOTE else None,
        "verified_on": date(2026, 12, 26) if values["verification"] in CHECKED_AGAINST_SOURCES else None,
    }
    return Card(**(verdict | values))


def map_card(**fields) -> Card:
    values = {
        "question": "How is a map implemented in Go?",
        "answer": MAP_ANSWER,
        "key_points": MAP_POINTS,
        "follow_ups": ("Why is the iteration order random?", "What happens to a map during growth?"),
        "common_mistake": MAP_MISTAKE,
    }
    return card("q-map", **(values | fields))


def plan(kind: InterviewKind = InterviewKind.TECHNICAL, **fields) -> Plan:
    values = {"kind": kind, "language": "en", "topics": (), "subtopic": None, "questions": 3, "minutes": None}
    return Plan(**(values | fields))


def moving_on(next_question: str | None = "Here is the next question?", covered: Sequence[int] = (), intent: Intent = Intent.ANSWER) -> TurnReply:
    return TurnReply(
        intent=intent,
        covered=tuple(covered),
        decision=Decision.MOVE_ON,
        follow_up=None,
        prepared_follow_up=None,
        next_question=next_question,
    )


def following_up(
    text: str, prepared: int | None = None, covered: Sequence[int] = (), next_question: str | None = "Here is the next question?"
) -> TurnReply:
    return TurnReply(
        intent=Intent.ANSWER,
        covered=tuple(covered),
        decision=Decision.FOLLOW_UP,
        follow_up=text,
        prepared_follow_up=prepared,
        next_question=next_question,
    )


def told_well() -> StoryTold:
    return StoryTold(form="story", situation=True, task=True, action=True, result=True, concrete_result=True, remark="")


def put_well() -> StanceTold:
    return StanceTold(form="stance", direct=True, reasons=True, concrete=True, remark="")


def nothing_to_judge() -> NothingToJudge:
    return NothingToJudge(form="plain")


def verdict_on(
    number: int,
    marks: Sequence[bool],
    *,
    mistake: bool = False,
    remark: str = "",
    delivery: StoryTold | StanceTold | NothingToJudge | None = None,
    bonus: Sequence[bool] = (),
    story_difference: str | None = None,
) -> ItemVerdict:
    return ItemVerdict(
        number=number,
        key_points=tuple(marks),
        bonus_points=tuple(bonus),
        fell_into_common_mistake=mistake,
        remark=remark,
        delivery=delivery,
        story_difference=story_difference,
    )


class ScriptedInterviewer:
    def __init__(
        self,
        turns: Sequence[TurnReply] = (),
        assessment: AssessReply | Callable[[AssessRequest], AssessReply] | Exception | None = None,
        phrase: Callable[[str], str] = lambda question: f"Tell me, {question}",
        clarification: str = "Assume the current stable release.",
    ):
        self._turns = list(turns)
        self._assessment = assessment
        self._phrase = phrase
        self._clarification = clarification
        self.turn_requests: list[TurnRequest] = []
        self.phrased: list[str] = []
        self.clarified: list[tuple[str, str]] = []
        self.assess_requests: list[AssessRequest] = []

    def will_turn(self, *turns: TurnReply) -> None:
        self._turns.extend(turns)

    def will_assess(self, assessment: AssessReply | Callable[[AssessRequest], AssessReply] | Exception) -> None:
        self._assessment = assessment

    def phrase(self, question: str, language: str) -> str:
        self.phrased.append(question)
        return self._phrase(question)

    def clarify(self, question: str, asked_by_candidate: str, language: str) -> str:
        self.clarified.append((question, asked_by_candidate))
        return self._clarification

    def turn(self, request: TurnRequest) -> TurnReply:
        self.turn_requests.append(request)
        return self._turns.pop(0)

    def assess(self, request: AssessRequest) -> AssessReply:
        self.assess_requests.append(request)
        if isinstance(self._assessment, Exception):
            raise self._assessment
        if callable(self._assessment):
            return self._assessment(request)
        return self._assessment


def everything_covered(request: AssessRequest) -> AssessReply:
    return AssessReply(
        items=tuple(
            verdict_on(
                item.number,
                [True] * len(item.key_points),
                delivery=told_well() if item.kind in (CardKind.BEHAVIOURAL, CardKind.EXPERIENCE) else None,
            )
            for item in request.items
        ), summary="Solid answers across the board.",
    )


class Clock:
    def __init__(self, now: datetime = STARTED_AT):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


def outline_of(cards: Sequence[Card]) -> tuple[TopicOutline, ...]:
    subtopics: dict[str, list[str]] = {}
    for card in cards:
        listed = subtopics.setdefault(card.topic, [])
        if card.subtopic not in listed:
            listed.append(card.subtopic)
    return tuple(TopicOutline(topic=topic, subtopics=tuple(listed)) for topic, listed in subtopics.items())


def session_ids() -> Callable[[], str]:
    numbers = iter(range(1, 1000))
    return lambda: f"session-{next(numbers)}"


class _TutorForSpeech:
    def __init__(self, tutor: "ScriptedTutor"):
        self._tutor = tutor

    def __getattr__(self, name: str):
        listen = getattr(self._tutor, name)

        def listen_aloud(*arguments):
            self._tutor.heard_aloud.append(arguments[-1])
            return listen(*arguments)

        return listen_aloud


class ScriptedTutor:
    def __init__(self):
        self.lessons_written: list[tuple[str, ...]] = []
        self.refreshers_written: list[tuple[str, ...]] = []
        self.heard: list[str] = []
        self.heard_aloud: list[str] = []
        self.fail_next: Exception | None = None

    def for_speech(self) -> _TutorForSpeech:
        return _TutorForSpeech(self)

    def write_lesson(self, topic: str, subtopic: str, cards: Sequence[Card]) -> LessonDraft:
        self._maybe_fail()
        ids = tuple(card.id for card in cards)
        self.lessons_written.append(ids)
        return LessonDraft(
            text=f"Lesson about {topic} for {', '.join(ids)}.\n\n```go\nfmt.Println(len(m))\n```",
            sources=(Source(title="Made-up documentation", url="https://docs.example.test/page"),),
            disagreements=(),
        )

    def write_refresher(self, topic: str, subtopic: str, cards: Sequence[Card]) -> LessonDraft:
        self._maybe_fail()
        ids = tuple(card.id for card in cards)
        self.refreshers_written.append(ids)
        return LessonDraft(
            text=f"Refresher of the notes on {topic} for {', '.join(ids)}.",
            sources=(Source(title="Made-up documentation", url="https://docs.example.test/page"),),
            disagreements=(),
        )

    def hear_retelling(self, lesson: str, cards: Sequence[Card], retelling: str) -> str:
        self._maybe_fail()
        self.heard.append(retelling)
        return f"Feedback on: {retelling}"

    def judge_answer(self, card: Card, answer: str) -> Judgement:
        self._maybe_fail()
        self.heard.append(answer)
        return marked(card, answer)

    def review_story(self, card: Card, story: str) -> Judgement:
        self._maybe_fail()
        self.heard.append(story)
        return marked(card, story)

    def judge_retold_story(self, card: Card, story: str, retelling: str) -> Judgement:
        self._maybe_fail()
        self.heard.append(retelling)
        return marked(card, retelling)

    def _maybe_fail(self) -> None:
        if self.fail_next is not None:
            error, self.fail_next = self.fail_next, None
            raise error


def marked(card: Card, said: str) -> Judgement:
    return Judgement(
        covered=tuple("weak" not in said for _ in card.key_points),
        mistakes=(),
        comment=f"Comment on: {said}",
        bonus=tuple("in depth" in said for _ in card.bonus_points),
    )


def never_rendered(drawing: Path, page: int, picture: Path) -> None:
    raise AssertionError("nothing is rendered in this test")


def desk_over(
    tmp_path: Path,
    cards: Sequence[Card],
    model: ScriptedInterviewer,
    clock: Clock | None = None,
    tutor: ScriptedTutor | None = None,
    notices: list[str] | None = None,
    retired: Sequence[Retired] = (),
    rng: random.Random | None = None,
    render: Callable[[Path, int, Path], None] | None = None,
) -> Desk:
    save_cards(tmp_path / "cards.json", tuple(cards), tuple(retired), outline_of(cards), STARTED_AT)
    desk = Desk(
        data_directory=tmp_path,
        store=SessionStore(tmp_path / "interview" / "sessions.sqlite"),
        model=model,
        tutor=tutor if tutor is not None else ScriptedTutor(),
        clock=clock if clock is not None else Clock(),
        rng=rng if rng is not None else random.Random(7),
        new_session_id=session_ids(),
        zone=UTC,
        task_store=TaskStore(tmp_path / "interview" / "sessions.sqlite"),
        render=render if render is not None else never_rendered,
    )
    desk.notices_to((notices if notices is not None else []).append)
    return desk


def texts(outs) -> list[str]:
    return [out.text for out in outs]

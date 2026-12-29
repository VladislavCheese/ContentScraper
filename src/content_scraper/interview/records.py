from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from content_scraper.cards import CardKind
from content_scraper.interview.plan import InterviewKind, Plan


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class Out:
    text: str
    spoken_in: str | None = None
    choices: tuple[str, ...] = ()
    files: tuple[Path, ...] = ()
    in_the_chat: str | None = None
    refused: bool = False


@dataclass(frozen=True)
class Listening:
    language: str
    hint: str | None


class Role(StrEnum):
    INTERVIEWER = "interviewer"
    OWNER = "owner"


class Move(StrEnum):
    QUESTION = "question"
    FOLLOW_UP = "follow_up"
    ANSWER = "answer"
    ASIDE = "aside"


class Exchange(_Frozen):
    role: Role
    move: Move
    text: str
    spoken: bool


class Asked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_id: str
    fingerprint: str
    exchanges: list[Exchange]
    follow_ups: int
    prepared_follow_ups_used: list[int]
    clarifications: int
    skipped: bool


class SessionState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    plan: Plan
    started_at: datetime
    deadline: datetime | None
    asked: list[Asked]
    pending_card_id: str | None
    finished_at: datetime | None
    withheld: list[str]


class Intent(StrEnum):
    ANSWER = "answer"
    NO_ANSWER = "no_answer"
    ASKS_REPEAT = "asks_repeat"
    ASKS_CLARIFICATION = "asks_clarification"
    ASKS_REVEAL = "asks_reveal"


class Decision(StrEnum):
    FOLLOW_UP = "follow_up"
    MOVE_ON = "move_on"


class PreparedFollowUp(_Frozen):
    number: int
    text: str


class TurnRequest(_Frozen):
    kind: InterviewKind
    language: str
    key_points: tuple[str, ...]
    prepared_follow_ups: tuple[PreparedFollowUp, ...]
    exchanges: tuple[Exchange, ...]
    may_follow_up: bool
    next_question: str | None
    rejected_because: str | None


class TurnReply(_Frozen):
    intent: Intent
    covered: tuple[int, ...]
    decision: Decision
    follow_up: str | None
    prepared_follow_up: int | None
    next_question: str | None


class AssessItem(_Frozen):
    number: int
    kind: CardKind
    question: str
    reference_answer: str
    key_points: tuple[str, ...]
    bonus_points: tuple[str, ...]
    common_mistake: str | None
    owner_story: str | None
    exchanges: tuple[Exchange, ...]


class AssessRequest(_Frozen):
    kind: InterviewKind
    language: str
    items: tuple[AssessItem, ...]
    unanswered: int
    rejected_because: str | None


class SpokenLength(StrEnum):
    SHORT = "short"
    FINE = "fine"
    LONG = "long"


class StoryTold(_Frozen):
    form: Literal["story"]
    situation: bool
    task: bool
    action: bool
    result: bool
    concrete_result: bool
    remark: str


class StanceTold(_Frozen):
    form: Literal["stance"]
    direct: bool
    reasons: bool
    concrete: bool
    remark: str


class NothingToJudge(_Frozen):
    form: Literal["plain"]


Told = Annotated[StoryTold | StanceTold | NothingToJudge, Field(discriminator="form")]


class StoryDelivery(StoryTold):
    length: SpokenLength


class StanceDelivery(StanceTold):
    length: SpokenLength


Delivery = Annotated[StoryDelivery | StanceDelivery, Field(discriminator="form")]


class ItemVerdict(_Frozen):
    number: int
    key_points: tuple[bool, ...]
    bonus_points: tuple[bool, ...]
    fell_into_common_mistake: bool
    remark: str
    delivery: Told | None
    story_difference: str | None


class Verdict(StrEnum):
    HIRE = "hire"
    LEAN_HIRE = "lean hire"
    LEAN_NO = "lean no"
    NO = "no"


class AssessReply(_Frozen):
    items: tuple[ItemVerdict, ...]
    summary: str


class Grade(StrEnum):
    PASSED = "passed"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


class KeyPointResult(_Frozen):
    text: str
    covered: bool


class QuestionResult(_Frozen):
    position: int
    card_id: str
    fingerprint: str
    question: str
    answer_text: str
    spoken: bool
    key_points: tuple[KeyPointResult, ...]
    bonus_points: tuple[KeyPointResult, ...]
    fell_into_common_mistake: bool
    grade: Grade
    remark: str
    delivery: Delivery | None
    story_difference: str | None


class Assessment(_Frozen):
    session_id: str
    language: str
    verdict: Verdict | None
    summary: str
    results: tuple[QuestionResult, ...]
    study: tuple[str, ...]


class PendingStudyRecord(_Frozen):
    session_id: str
    position: int
    card_id: str
    fingerprint: str
    answered_at: datetime
    key_points: tuple[KeyPointResult, ...]
    bonus_points: tuple[KeyPointResult, ...]
    fell_into_common_mistake: bool
    answer_text: str
    spoken: bool


class CardResult(_Frozen):
    card_id: str
    fingerprint: str
    session_id: str
    asked_at: datetime
    grade: Grade
    key_points: tuple[KeyPointResult, ...]
    fell_into_common_mistake: bool
    answer_text: str


class Interviewer(Protocol):
    def phrase(self, question: str, language: str) -> str: ...

    def clarify(self, question: str, asked_by_candidate: str, language: str) -> str: ...

    def turn(self, request: TurnRequest) -> TurnReply: ...

    def assess(self, request: AssessRequest) -> AssessReply: ...

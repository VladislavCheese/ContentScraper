from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from content_scraper.interview.records import Role
from content_scraper.tasks.contract import BuildCheck


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TaskKind(StrEnum):
    CODING = "coding"
    SYSDESIGN = "sysdesign"


class Move(StrEnum):
    STATEMENT = "statement"
    FROM_RECORD = "from_record"
    OWN_CHOICE = "own_choice"
    FOLLOW_UP = "follow_up"
    STEERING = "steering"
    NOTICE = "notice"
    TALK = "talk"
    HAND_IN = "hand_in"


class Said(_Frozen):
    role: Role
    move: Move
    text: str
    spoken: bool
    at: datetime


class HandedFile(_Frozen):
    path: str
    content: str


class HandIn(_Frozen):
    at: datetime
    files: tuple[HandedFile, ...]
    build: BuildCheck | None
    follow_ups_asked: int


class TaskSessionState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    kind: TaskKind
    task_id: str
    fingerprint: str
    language: str
    started_at: datetime
    deadline: datetime
    workspace: str
    said: list[Said]
    told: list[int]
    assumptions: list[str]
    follow_ups_asked: int
    steering_prompted: list[int]
    steering_alone: list[int]
    steering_declined: list[int] = Field(default_factory=list)
    hand_ins: list[HandIn]
    pace_warned: bool
    timed_out: bool
    finished_at: datetime | None


class Numbered(_Frozen):
    number: int
    text: str


class Intent(StrEnum):
    WORKING = "working"
    ASKS = "asks"
    ASKS_GIVEN = "asks_given"
    ANSWERED = "answered"
    STUCK = "stuck"
    ASKS_REPEAT = "asks_repeat"
    ASKS_REVEAL = "asks_reveal"


class TaskTurnRequest(_Frozen):
    kind: TaskKind
    form: str | None
    language: str
    statement: str
    given: tuple[str, ...]
    record: tuple[Numbered, ...]
    current_ask: str
    steering: tuple[Numbered, ...]
    said: tuple[Said, ...]
    rejected_because: str | None


class TaskTurnReply(_Frozen):
    intent: Intent
    record: tuple[int, ...]
    assumption: str | None
    covered: tuple[int, ...]
    declined: tuple[int, ...]


class Section(_Frozen):
    name: str
    title: str
    items: tuple[Numbered, ...]
    marks: tuple[str, ...]


class Rubric(_Frozen):
    sections: tuple[Section, ...]
    remarks: tuple[str, ...]


class Outcome(StrEnum):
    SOLVED = "solved"
    PARTLY = "partly"
    NOT_SOLVED = "not solved"


class TaskAssessRequest(_Frozen):
    kind: TaskKind
    form: str | None
    language: str
    statement: str
    given: tuple[str, ...]
    reference: tuple[str, ...]
    facts: tuple[str, ...]
    rubric: Rubric
    said: tuple[Said, ...]
    rejected_because: str | None


class Mark(_Frozen):
    number: int
    mark: str
    remark: str


class TaskAssessReply(_Frozen):
    marks: dict[str, tuple[Mark, ...]]
    remarks: dict[str, str]
    outcome: Outcome
    summary: str


class TaskAssessment(_Frozen):
    session_id: str
    rubric: Rubric
    reply: TaskAssessReply


class TaskInterviewer(Protocol):
    def task_turn(self, request: TaskTurnRequest) -> TaskTurnReply: ...

    def task_assess(self, request: TaskAssessRequest) -> TaskAssessReply: ...

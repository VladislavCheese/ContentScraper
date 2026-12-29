from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from content_scraper.cards import Outcome, Stage

TASKS_FILE = "tasks.json"
TASKS_VERSION = 1
CODING_PREFIX = "lc-"
DESIGN_PREFIX = "sd-"


class CodingForm(StrEnum):
    IMPLEMENT = "implement"
    READ = "read"
    FIX = "fix"
    REVIEW = "review"


class Place(StrEnum):
    STATEMENT = "statement"
    CONSTRAINT = "constraint"
    FUNCTIONAL = "functional requirement"
    NON_FUNCTIONAL = "non-functional requirement"
    CLARIFICATION = "clarification"
    FOLLOW_UP = "follow-up"


class Note(StrEnum):
    TITLE = "title"
    EXAMPLE = "example"
    NUMBER = "number"
    SUPPLIED_TEXT = "supplied text"
    DIAGRAM = "supplied diagram"
    MISSING = "missing part"
    UNRECOVERED = "not recovered"
    INFERRED = "restored from context"
    ASSUMPTION = "solver's assumption"


class RaisedBy(StrEnum):
    CANDIDATE = "candidate"
    INTERVIEWER = "interviewer"


class Build(StrEnum):
    BUILDS = "builds"
    FAILS = "fails"
    FRAGMENT = "fragment"
    NO_TOOL = "no tool"
    NO_CODE = "no code"


class Agreement(StrEnum):
    AGREES = "agrees"
    CORRECTED = "corrected"
    DISPUTED = "disputed"


class Verdict(StrEnum):
    SUFFICIENT = "sufficient"
    ASSUMPTIONS = "sufficient with assumptions"
    INSUFFICIENT = "insufficient"


class State(StrEnum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


class NodeKind(StrEnum):
    CLIENT = "client"
    SERVICE = "service"
    DATABASE = "database"
    QUEUE = "queue"
    CACHE = "cache"
    STORAGE = "storage"
    EXTERNAL = "external"
    BALANCER = "balancer"
    WORKER = "worker"
    NOTE = "note"
    OTHER = "other"


class Arrow(StrEnum):
    FORWARD = "forward"
    BOTH = "both"
    NONE = "none"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Source(_Frozen):
    post_id: str = Field(min_length=1)
    media_id: str = Field(min_length=1)
    published_on: date
    title: str = Field(min_length=1)
    url: str = Field(min_length=1)
    company: str | None
    stage: Stage | None
    outcome: Outcome
    start_seconds: int = Field(ge=0)
    end_seconds: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end_seconds <= self.start_seconds:
            raise ValueError("a task ends after it starts")
        return self


class Clarification(_Frozen):
    raised_by: RaisedBy
    question: str | None
    answer: str = Field(min_length=1)
    at_seconds: int = Field(ge=0)

    @model_validator(mode="after")
    def _candidate_asks(self) -> Self:
        if self.raised_by is RaisedBy.CANDIDATE and not self.question:
            raise ValueError("a clarification raised by the candidate carries the question")
        return self


class CodeFile(_Frozen):
    path: str = Field(min_length=1)
    language: str = Field(min_length=1)
    content: str = Field(min_length=1)
    frame: str | None


class Example(_Frozen):
    given: str = Field(min_length=1)
    expected: str = Field(min_length=1)


class FollowUp(_Frozen):
    request: str = Field(min_length=1)
    at_seconds: int = Field(ge=0)


class Withheld(_Frozen):
    place: Place | Note
    said: str = Field(min_length=1)
    gives_away: str = Field(min_length=1)


class Evidence(_Frozen):
    frame: str = Field(min_length=1)
    at_seconds: int = Field(ge=0)
    shows: str = Field(min_length=1)


class Difference(_Frozen):
    about: str = Field(min_length=1)
    on_screen: str = Field(min_length=1)
    in_speech: str = Field(min_length=1)


class BuildCheck(_Frozen):
    state: Build
    tool: str | None
    output: str


class Audit(_Frozen):
    state: Agreement
    corrections: tuple[str, ...]
    disputed: tuple[str, ...]


class Sufficiency(_Frozen):
    verdict: Verdict
    assumptions: tuple[str, ...]
    missing: tuple[str, ...]
    looks: int = Field(ge=1)


class Node(_Frozen):
    id: str = Field(min_length=1)
    label: str
    kind: NodeKind
    group: str | None
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class Edge(_Frozen):
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    label: str
    arrow: Arrow


class Group(_Frozen):
    id: str = Field(min_length=1)
    label: str


class Diagram(_Frozen):
    title: str = Field(min_length=1)
    frame: str = Field(min_length=1)
    at_seconds: int = Field(ge=0)
    groups: tuple[Group, ...]
    nodes: tuple[Node, ...] = Field(min_length=1)
    edges: tuple[Edge, ...]
    texts: tuple[str, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        nodes = [node.id for node in self.nodes]
        groups = [group.id for group in self.groups]
        if len(set(nodes)) != len(nodes) or len(set(groups)) != len(groups):
            raise ValueError(f"diagram {self.title!r} repeats an id")
        for node in self.nodes:
            if node.group is not None and node.group not in groups:
                raise ValueError(f"node {node.id!r} sits in a group that is not in the diagram")
        for edge in self.edges:
            if edge.source not in nodes or edge.target not in nodes:
                raise ValueError(f"an edge from {edge.source!r} to {edge.target!r} leaves the diagram")
        return self


class SuppliedText(_Frozen):
    what: str = Field(min_length=1)
    language: str | None
    content: str = Field(min_length=1)
    frame: str | None


class CodingSolution(_Frozen):
    outline: str = Field(min_length=1)
    complexity: str | None
    final_code: tuple[CodeFile, ...]
    candidate_progress: str = Field(min_length=1)
    feedback: tuple[str, ...]


class CodingValidation(_Frozen):
    screen_against_speech: tuple[Difference, ...]
    build: BuildCheck
    audit: Audit
    sufficiency: Sufficiency


class CodingTask(_Frozen):
    id: str = Field(pattern=r"^lc-\d{4}$")
    form: CodingForm
    title: str = Field(min_length=1)
    language: str = Field(min_length=1)
    programming_language: str = Field(min_length=1)
    source: Source
    statement: str = Field(min_length=1)
    constraints: tuple[str, ...]
    clarifications: tuple[Clarification, ...]
    starter: tuple[CodeFile, ...]
    examples: tuple[Example, ...]
    follow_ups: tuple[FollowUp, ...]
    evaluated: tuple[str, ...]
    solution: CodingSolution
    card_ids: tuple[str, ...]
    evidence: tuple[Evidence, ...]
    validation: CodingValidation
    inferred: tuple[str, ...]
    unrecovered: tuple[str, ...]
    withheld: tuple[Withheld, ...]
    state: State
    missing: tuple[str, ...]

    @model_validator(mode="after")
    def _incomplete_names_what_is_missing(self) -> Self:
        _state_matches_missing(self.id, self.state, self.missing)
        return self


class Number(_Frozen):
    what: str = Field(min_length=1)
    value: str = Field(min_length=1)


class Steering(_Frozen):
    at_seconds: int = Field(ge=0)
    question: str = Field(min_length=1)
    probes: str = Field(min_length=1)


class Phase(_Frozen):
    name: str = Field(min_length=1)
    start_seconds: int = Field(ge=0)
    end_seconds: int = Field(gt=0)
    summary: str = Field(min_length=1)


class DesignSolution(_Frozen):
    summary: str = Field(min_length=1)
    decisions: tuple[str, ...]
    diagrams: tuple[Diagram, ...]
    texts: tuple[SuppliedText, ...]
    criticism: tuple[str, ...]
    candidate_progress: str = Field(min_length=1)


class DesignValidation(_Frozen):
    screen_against_speech: tuple[Difference, ...]
    audit: Audit
    sufficiency: Sufficiency


class DesignTask(_Frozen):
    id: str = Field(pattern=r"^sd-\d{4}$")
    title: str = Field(min_length=1)
    language: str = Field(min_length=1)
    source: Source
    statement: str = Field(min_length=1)
    functional: tuple[str, ...]
    non_functional: tuple[str, ...]
    numbers: tuple[Number, ...]
    clarifications: tuple[Clarification, ...]
    supplied_diagrams: tuple[Diagram, ...]
    supplied_texts: tuple[SuppliedText, ...]
    steering: tuple[Steering, ...]
    phases: tuple[Phase, ...]
    evaluated: tuple[str, ...]
    solution: DesignSolution
    card_ids: tuple[str, ...]
    evidence: tuple[Evidence, ...]
    validation: DesignValidation
    inferred: tuple[str, ...]
    unrecovered: tuple[str, ...]
    withheld: tuple[Withheld, ...]
    state: State
    missing: tuple[str, ...]

    @model_validator(mode="after")
    def _incomplete_names_what_is_missing(self) -> Self:
        _state_matches_missing(self.id, self.state, self.missing)
        return self


class TaskFile(_Frozen):
    version: int
    generated_at: datetime
    coding: tuple[CodingTask, ...]
    design: tuple[DesignTask, ...]

    @model_validator(mode="after")
    def _known_version_and_unique_ids(self) -> Self:
        if self.version != TASKS_VERSION:
            raise ValueError(f"the task file is of version {self.version}, this code reads version {TASKS_VERSION}")
        ids = [task.id for task in self.coding] + [task.id for task in self.design]
        if len(set(ids)) != len(ids):
            raise ValueError("the task file repeats a task id")
        return self


def _state_matches_missing(task_id: str, state: State, missing: tuple[str, ...]) -> None:
    if state is State.INCOMPLETE and not missing:
        raise ValueError(f"task {task_id} is incomplete without saying what is missing")
    if state is State.COMPLETE and missing:
        raise ValueError(f"task {task_id} is complete yet lists missing information")


def load_tasks(path: Path) -> TaskFile:
    return TaskFile.model_validate_json(path.read_text(encoding="utf-8"))


def save_tasks(path: Path, coding: tuple[CodingTask, ...], design: tuple[DesignTask, ...], generated_at: datetime) -> None:
    content = TaskFile(version=TASKS_VERSION, generated_at=generated_at, coding=coding, design=design)
    path.write_text(content.model_dump_json(indent=2), encoding="utf-8")

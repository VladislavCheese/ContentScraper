from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum


class Status(StrEnum):
    DISCOVERED = "discovered"
    NO_ACCESS = "no_access"
    FETCHED = "fetched"
    TRANSCRIBED = "transcribed"
    EXTRACTED = "extracted"
    PUBLISHED = "published"


class Kind(StrEnum):
    INTERVIEW = "interview"
    MOCK = "mock"
    RETROSPECTIVE = "retrospective"
    TASKS = "tasks"
    LECTURE = "lecture"
    CLUB_CALL = "club_call"
    ENGLISH_CLUB = "english_club"
    TEXT = "text"
    ANNOUNCEMENT = "announcement"
    OTHER = "other"


class Stage(StrEnum):
    TECHNICAL = "technical"
    SYSTEM_DESIGN = "system_design"
    LIVE_CODING = "live_coding"
    RECRUITER = "recruiter"
    BEHAVIOURAL = "behavioural"
    HIRING_MANAGER = "hiring_manager"
    FINAL = "final"


class Step(StrEnum):
    FETCH = "fetch"
    ASSETS = "assets"
    TRANSCRIBE = "transcribe"
    NOTES = "notes"
    PUBLISH = "publish"
    SOFT = "soft"
    EXPERIENCE = "experience"


class StepState(StrEnum):
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    WAITING = "waiting"


class ClassifiedBy(StrEnum):
    RULE = "rule"
    MODEL = "model"
    OWNER = "owner"


class ExperienceCategory(StrEnum):
    EXPERIENCE = "experience"
    SCREENING = "screening"
    TO_COMPANY = "to_company"


@dataclass(frozen=True)
class CatalogEntry:
    source: str
    external_id: str
    title: str
    published_on: date
    tags: tuple[str, ...]
    url: str
    access_level: str


@dataclass(frozen=True)
class FetchedPost:
    external_id: str
    title: str
    has_access: bool
    text: str
    media: tuple[dict, ...]
    signed_query: str
    skipped_block_types: tuple[str, ...]
    images: tuple[dict, ...] = ()
    external_videos: tuple[str, ...] = ()


@dataclass(frozen=True)
class TranscriptSegment:
    start_seconds: float
    end_seconds: float
    text: str


@dataclass(frozen=True)
class Transcript:
    media_id: str
    language: str
    segments: tuple[TranscriptSegment, ...]


@dataclass(frozen=True)
class Note:
    topic: str
    question: str
    answer: str
    correction: str | None


@dataclass(frozen=True)
class SoftAnswer:
    question: str
    answer: str
    advice: str | None


@dataclass(frozen=True)
class SoftQuestion:
    theme: str
    question: str
    answer: str
    advice: str | None
    asked_at: tuple[str, ...]


@dataclass(frozen=True)
class ExperienceNote:
    category: ExperienceCategory
    theme: str
    language: str
    question: str
    checks: str
    strong_answer: tuple[str, ...]
    outline: tuple[str, ...]


@dataclass(frozen=True)
class Maker:
    model: str
    prompt: str | None


@dataclass(frozen=True)
class Classification:
    kind: Kind
    stage: Stage | None
    reason: str
    by: ClassifiedBy


@dataclass(frozen=True)
class StepRecord:
    step: Step
    state: StepState
    reason: str | None
    at: datetime


@dataclass(frozen=True)
class RegistryRow:
    entry: CatalogEntry
    status: Status
    media_count: int
    text_chars: int
    classification: Classification | None = None
    steps: tuple[StepRecord, ...] = ()

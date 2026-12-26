from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class Status(StrEnum):
    DISCOVERED = "discovered"
    NO_ACCESS = "no_access"
    FETCHED = "fetched"
    TRANSCRIBED = "transcribed"
    EXTRACTED = "extracted"
    PUBLISHED = "published"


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
class RegistryRow:
    entry: CatalogEntry
    status: Status
    media_count: int
    text_chars: int

from datetime import datetime
from typing import Protocol

from content_scraper.models import (
    CatalogEntry,
    Classification,
    ExperienceNote,
    FetchedPost,
    Maker,
    Note,
    SoftAnswer,
    Stage,
    Transcript,
)


class Source(Protocol):
    name: str

    def catalog(self) -> list[CatalogEntry]: ...

    def entry_for_url(self, url: str) -> CatalogEntry: ...

    def fetch(self, entry: CatalogEntry) -> FetchedPost: ...

    def current(self, post: FetchedPost, now: datetime) -> bool: ...


class Classifier(Protocol):
    def classify(self, posts: list[tuple[CatalogEntry, FetchedPost]]) -> dict[str, Classification]: ...


class Collector(Protocol):
    def collect(self, post: FetchedPost) -> dict: ...


class Transcriber(Protocol):
    maker: Maker

    def transcribe(self, post: FetchedPost) -> tuple[Transcript, ...]: ...


class Extractor(Protocol):
    maker: Maker

    def extract(
        self,
        entry: CatalogEntry,
        post: FetchedPost,
        transcripts: tuple[Transcript, ...],
        topics: tuple[str, ...],
    ) -> tuple[Note, ...]: ...


class Publisher(Protocol):
    def topics(self) -> tuple[str, ...]: ...

    def publish(self, entry: CatalogEntry, notes: tuple[Note, ...]) -> None: ...


class SoftExtractor(Protocol):
    maker: Maker

    def answers(self, entry: CatalogEntry, transcripts: tuple[Transcript, ...]) -> tuple[SoftAnswer, ...]: ...


class ExperienceExtractor(Protocol):
    maker: Maker

    def extract(
        self,
        entry: CatalogEntry,
        stage: Stage | None,
        transcripts: tuple[Transcript, ...],
        recorded_questions: tuple[str, ...],
    ) -> tuple[ExperienceNote, ...]: ...

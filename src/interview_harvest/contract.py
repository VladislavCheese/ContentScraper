from typing import Protocol

from interview_harvest.models import CatalogEntry, FetchedPost, Note, Transcript


class Source(Protocol):
    name: str

    def catalog(self) -> list[CatalogEntry]: ...

    def entry_for_url(self, url: str) -> CatalogEntry: ...

    def fetch(self, entry: CatalogEntry) -> FetchedPost: ...


class Transcriber(Protocol):
    def transcribe(self, post: FetchedPost) -> tuple[Transcript, ...]: ...


class Extractor(Protocol):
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

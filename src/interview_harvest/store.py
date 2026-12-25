import json
from dataclasses import asdict
from pathlib import Path

from interview_harvest.models import FetchedPost, Note, Transcript, TranscriptSegment


class Store:
    def __init__(self, root: Path):
        self._root = root

    @property
    def registry_path(self) -> Path:
        return self._root / "registry.sqlite"

    def media_dir(self, source: str, external_id: str) -> Path:
        return self._root / "media" / source / external_id

    def save_post(self, source: str, post: FetchedPost) -> None:
        self._write("posts", source, post.external_id, asdict(post))

    def load_post(self, source: str, external_id: str) -> FetchedPost:
        raw = self._read("posts", source, external_id)
        return FetchedPost(
            external_id=raw["external_id"],
            title=raw["title"],
            has_access=raw["has_access"],
            text=raw["text"],
            media=tuple(raw["media"]),
            signed_query=raw["signed_query"],
            skipped_block_types=tuple(raw["skipped_block_types"]),
        )

    def save_transcripts(self, source: str, external_id: str, transcripts: tuple[Transcript, ...]) -> None:
        self._write("transcripts", source, external_id, [asdict(item) for item in transcripts])

    def load_transcripts(self, source: str, external_id: str) -> tuple[Transcript, ...]:
        return tuple(
            Transcript(
                media_id=item["media_id"],
                language=item["language"],
                segments=tuple(TranscriptSegment(**segment) for segment in item["segments"]),
            )
            for item in self._read("transcripts", source, external_id)
        )

    def save_notes(self, source: str, external_id: str, notes: tuple[Note, ...]) -> None:
        self._write("notes", source, external_id, [asdict(note) for note in notes])

    def load_notes(self, source: str, external_id: str) -> tuple[Note, ...]:
        return tuple(Note(**note) for note in self._read("notes", source, external_id))

    def _path(self, kind: str, source: str, external_id: str) -> Path:
        return self._root / kind / source / f"{external_id}.json"

    def _write(self, kind: str, source: str, external_id: str, content) -> None:
        path = self._path(kind, source, external_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")

    def _read(self, kind: str, source: str, external_id: str):
        return json.loads(self._path(kind, source, external_id).read_text(encoding="utf-8"))

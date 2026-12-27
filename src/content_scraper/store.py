import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from content_scraper.cards import (
    CARDS_FILE,
    CARDS_VERSION,
    Card,
    CardFile,
    Retired,
    TopicOutline,
    load_cards,
    save_cards,
)
from content_scraper.models import FetchedPost, Note, SoftAnswer, SoftQuestion, Transcript, TranscriptSegment
from content_scraper.stages.card_ids import EMPTY_LEDGER, Ledger

SOFT_QUESTIONS_FILE = "soft_questions.json"
CARD_LEDGER_FILE = "cards_ledger.json"
CARD_REPLIES_DIR = "cards_cache"
OWNER_PAGES_DIR = "owner_notes"
LESSONS_DIR = "study/lessons"
CARD_LEDGER_VERSION = 1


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

    def has_transcripts(self, source: str, external_id: str) -> bool:
        return self._path("transcripts", source, external_id).exists()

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

    def has_notes(self, source: str, external_id: str) -> bool:
        return self._path("notes", source, external_id).exists()

    def save_notes(self, source: str, external_id: str, notes: tuple[Note, ...]) -> None:
        self._write("notes", source, external_id, [asdict(note) for note in notes])

    def load_notes(self, source: str, external_id: str) -> tuple[Note, ...]:
        return tuple(Note(**note) for note in self._read("notes", source, external_id))

    def has_soft_answers(self, source: str, external_id: str) -> bool:
        return self._path("soft_answers", source, external_id).exists()

    def save_soft_answers(self, source: str, external_id: str, answers: tuple[SoftAnswer, ...]) -> None:
        self._write("soft_answers", source, external_id, [asdict(answer) for answer in answers])

    def load_soft_answers(self, source: str, external_id: str) -> tuple[SoftAnswer, ...]:
        return tuple(SoftAnswer(**answer) for answer in self._read("soft_answers", source, external_id))

    def save_soft_questions(self, questions: tuple[SoftQuestion, ...]) -> None:
        path = self._root / SOFT_QUESTIONS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([asdict(question) for question in questions], ensure_ascii=False, indent=1), encoding="utf-8")

    @property
    def cards_path(self) -> Path:
        return self._root / CARDS_FILE

    def stored_card_file(self) -> CardFile | None:
        if not self.cards_path.exists():
            return None
        if json.loads(self.cards_path.read_text(encoding="utf-8"))["version"] != CARDS_VERSION:
            return None
        return load_cards(self.cards_path)

    def save_cards(
        self,
        cards: tuple[Card, ...],
        retired: tuple[Retired, ...],
        outline: tuple[TopicOutline, ...],
        generated_at: datetime,
    ) -> None:
        unfinished = self.cards_path.with_suffix(".unfinished")
        save_cards(unfinished, cards, retired, outline, generated_at)
        os.replace(unfinished, self.cards_path)

    def load_owner_page(self, page_id: str) -> dict | None:
        path = self._root / OWNER_PAGES_DIR / f"{page_id}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save_owner_page(self, page_id: str, snapshot: dict) -> None:
        path = self._root / OWNER_PAGES_DIR / f"{page_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_suffix(".unfinished")
        unfinished.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(unfinished, path)

    def load_card_ledger(self) -> Ledger:
        path = self._root / CARD_LEDGER_FILE
        if not path.exists():
            return EMPTY_LEDGER
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["version"] != CARD_LEDGER_VERSION:
            raise ValueError(f"card ledger version {raw['version']}, expected {CARD_LEDGER_VERSION}")
        return Ledger(
            next_number=raw["next_number"],
            members={identifier: tuple(keys) for identifier, keys in raw["cards"].items()},
            retired=raw["retired"],
        )

    def save_card_ledger(self, ledger: Ledger) -> None:
        path = self._root / CARD_LEDGER_FILE
        unfinished = path.with_suffix(".unfinished")
        content = {
            "version": CARD_LEDGER_VERSION,
            "next_number": ledger.next_number,
            "cards": ledger.members,
            "retired": ledger.retired,
        }
        unfinished.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(unfinished, path)

    def cached_reply(self, key: str) -> object | None:
        path = self._root / CARD_REPLIES_DIR / f"{key}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save_reply(self, key: str, reply: object) -> None:
        path = self._root / CARD_REPLIES_DIR / f"{key}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_suffix(".unfinished")
        unfinished.write_text(json.dumps(reply, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(unfinished, path)

    def load_records(self, kind: str) -> dict[str, object]:
        return {
            path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted((self._root / kind).glob("*.json"))
        }

    def save_record(self, kind: str, name: str, record: object) -> None:
        path = self._root / kind / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_suffix(".unfinished")
        unfinished.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(unfinished, path)

    def cards_lessons_disagree_with(self) -> frozenset[str]:
        return frozenset(
            covered["card_id"]
            for path in sorted((self._root / LESSONS_DIR).glob("*.json"))
            for lesson in [json.loads(path.read_text(encoding="utf-8"))]
            if lesson["disagreements"]
            for covered in lesson["covers"]
        )

    def _path(self, kind: str, source: str, external_id: str) -> Path:
        return self._root / kind / source / f"{external_id}.json"

    def _write(self, kind: str, source: str, external_id: str, content) -> None:
        path = self._path(kind, source, external_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")

    def _read(self, kind: str, source: str, external_id: str):
        return json.loads(self._path(kind, source, external_id).read_text(encoding="utf-8"))

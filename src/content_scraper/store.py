import json
import os
import shutil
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
from content_scraper.models import (
    ExperienceCategory,
    ExperienceNote,
    FetchedPost,
    Maker,
    Note,
    SoftAnswer,
    SoftQuestion,
    Step,
    Transcript,
    TranscriptSegment,
)
from content_scraper.stages.card_ids import EMPTY_LEDGER, Ledger

SOFT_QUESTIONS_FILE = "soft_questions.json"
POSTS_DIR = "posts"
POSTS_FORMAT_FILE = "FORMAT"
POSTS_FORMAT = "2"
FIRST_FORMAT_POSTS_BACKUP = "backup/posts.v1"
KEYS_OF_SECOND_POSTS_FORMAT = ("images", "external_videos")
EXPERIENCE_NOTES_DIR = "experience_notes"
EXPERIENCE_NOTES_VERSION = 1
MAKERS_DIR = "provenance"
ATTACHMENTS_DIR = "attachments"
ASSETS_INDEX_FILE = "index.json"
CLASSIFICATION_REPLIES_DIR = "classify_cache"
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

    def attachments_dir(self, source: str, external_id: str) -> Path:
        return self._root / ATTACHMENTS_DIR / source / external_id

    def save_post(self, source: str, post: FetchedPost) -> None:
        self._write(POSTS_DIR, source, post.external_id, asdict(post))

    def has_post(self, source: str, external_id: str) -> bool:
        return self._path(POSTS_DIR, source, external_id).exists()

    def load_post(self, source: str, external_id: str) -> FetchedPost:
        raw = self._read(POSTS_DIR, source, external_id)
        return FetchedPost(
            external_id=raw["external_id"],
            title=raw["title"],
            has_access=raw["has_access"],
            text=raw["text"],
            media=tuple(raw["media"]),
            signed_query=raw["signed_query"],
            skipped_block_types=tuple(raw["skipped_block_types"]),
            images=tuple(raw["images"]),
            external_videos=tuple(raw["external_videos"]),
        )

    def bring_posts_to_second_format(self) -> int:
        posts = self._root / POSTS_DIR
        marker = posts / POSTS_FORMAT_FILE
        if marker.exists():
            if marker.read_text(encoding="utf-8").strip() != POSTS_FORMAT:
                raise ValueError(f"{marker} names a posts format this version does not read")
            return 0
        converted = 0
        for path in sorted(posts.glob("*/*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            if all(key in raw for key in KEYS_OF_SECOND_POSTS_FORMAT):
                continue
            backup = self._root / FIRST_FORMAT_POSTS_BACKUP / path.parent.name / path.name
            if backup.exists():
                raise FileExistsError(f"{backup} is already there: move it away before the stored posts are converted")
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup)
            unfinished = path.with_suffix(".unfinished")
            unfinished.write_text(
                json.dumps({**raw, "images": [], "external_videos": []}, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            os.replace(unfinished, path)
            converted += 1
        posts.mkdir(parents=True, exist_ok=True)
        marker.write_text(POSTS_FORMAT, encoding="utf-8")
        return converted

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

    def has_experience_notes(self, source: str, external_id: str) -> bool:
        return self._path(EXPERIENCE_NOTES_DIR, source, external_id).exists()

    def save_experience_notes(self, source: str, external_id: str, notes: tuple[ExperienceNote, ...]) -> None:
        content = {
            "version": EXPERIENCE_NOTES_VERSION,
            "source": source,
            "post_id": external_id,
            "notes": [asdict(note) for note in notes],
        }
        self._write(EXPERIENCE_NOTES_DIR, source, external_id, content)

    def load_experience_notes(self, source: str, external_id: str) -> tuple[ExperienceNote, ...]:
        raw = self._read(EXPERIENCE_NOTES_DIR, source, external_id)
        if raw["version"] != EXPERIENCE_NOTES_VERSION:
            raise ValueError(f"experience notes of {external_id} have version {raw['version']}")
        return tuple(
            ExperienceNote(
                category=ExperienceCategory(note["category"]),
                theme=note["theme"],
                language=note["language"],
                question=note["question"],
                checks=note["checks"],
                strong_answer=tuple(note["strong_answer"]),
                outline=tuple(note["outline"]),
            )
            for note in raw["notes"]
        )

    def save_maker(self, source: str, external_id: str, step: Step, maker: Maker, made_at: datetime) -> None:
        path = self._path(MAKERS_DIR, source, external_id)
        makers = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        makers[step] = {"model": maker.model, "prompt": maker.prompt, "at": made_at.isoformat(timespec="seconds")}
        self._write(MAKERS_DIR, source, external_id, makers)

    def load_makers(self, source: str, external_id: str) -> dict[Step, Maker]:
        path = self._path(MAKERS_DIR, source, external_id)
        if not path.exists():
            return {}
        return {
            Step(step): Maker(model=made["model"], prompt=made["prompt"])
            for step, made in json.loads(path.read_text(encoding="utf-8")).items()
        }

    def save_assets_index(self, source: str, external_id: str, index: dict) -> None:
        path = self.attachments_dir(source, external_id) / ASSETS_INDEX_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_suffix(".unfinished")
        unfinished.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(unfinished, path)

    def load_assets_index(self, source: str, external_id: str) -> dict | None:
        path = self.attachments_dir(source, external_id) / ASSETS_INDEX_FILE
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def classification_reply(self, key: str) -> object | None:
        path = self._root / CLASSIFICATION_REPLIES_DIR / f"{key}.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save_classification_reply(self, key: str, reply: object) -> None:
        path = self._root / CLASSIFICATION_REPLIES_DIR / f"{key}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_suffix(".unfinished")
        unfinished.write_text(json.dumps(reply, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(unfinished, path)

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

    def owner_page_titles(self) -> dict[str, str]:
        return {
            page_id.replace("-", ""): title
            for path in sorted((self._root / OWNER_PAGES_DIR).glob("*.json"))
            for page_id, title in json.loads(path.read_text(encoding="utf-8"))["pages"]
        }

    def owner_page_lines(self) -> dict[str, tuple[tuple[str, str], ...]]:
        def lines(blocks: list[dict]) -> list[tuple[str, str]]:
            return [line for block in blocks for line in ((block["id"], block["text"]), *lines(block["children"]))]

        return {
            path.stem.replace("-", ""): tuple(lines(json.loads(path.read_text(encoding="utf-8"))["blocks"]))
            for path in sorted((self._root / OWNER_PAGES_DIR).glob("*.json"))
        }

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

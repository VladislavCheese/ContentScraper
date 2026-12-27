import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

from content_scraper.models import (
    CatalogEntry,
    Classification,
    ClassifiedBy,
    Kind,
    RegistryRow,
    Stage,
    Status,
    Step,
    StepRecord,
    StepState,
)

SCHEMA_VERSION = 2
BACKUP_DIR = "backup"
FIRST_SCHEMA_BACKUP = "registry.v1.sqlite"
BUSY_TIMEOUT_SECONDS = 60
STEP_ORDER = {step: position for position, step in enumerate(Step)}
STATUS_OF_STEP = (
    (Step.PUBLISH, Status.PUBLISHED),
    (Step.NOTES, Status.EXTRACTED),
    (Step.TRANSCRIBE, Status.TRANSCRIBED),
    (Step.FETCH, Status.FETCHED),
)
STEPS_OF_FIRST_SCHEMA_STATUS = {
    Status.FETCHED: (Step.FETCH,),
    Status.TRANSCRIBED: (Step.FETCH, Step.TRANSCRIBE),
    Status.EXTRACTED: (Step.FETCH, Step.TRANSCRIBE, Step.NOTES),
    Status.PUBLISHED: (Step.FETCH, Step.TRANSCRIBE, Step.NOTES, Step.PUBLISH),
}

_ENTRIES = """
CREATE TABLE entries (
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    published_on TEXT NOT NULL,
    tags TEXT NOT NULL,
    url TEXT NOT NULL,
    access_level TEXT NOT NULL,
    status TEXT NOT NULL,
    media_count INTEGER NOT NULL DEFAULT 0,
    text_chars INTEGER NOT NULL DEFAULT 0,
    discovered_at TEXT NOT NULL,
    status_changed_at TEXT NOT NULL,
    kind TEXT,
    stage TEXT,
    kind_reason TEXT,
    kind_by TEXT,
    PRIMARY KEY (source, external_id)
)
"""
_KIND_COLUMNS = ("kind", "stage", "kind_reason", "kind_by")
_STEPS = """
CREATE TABLE steps (
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    step TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT,
    at TEXT NOT NULL,
    PRIMARY KEY (source, external_id, step)
)
"""


class BackupExists(Exception):
    pass


class UnknownSchema(Exception):
    pass


class Registry:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)
        self._db.row_factory = sqlite3.Row
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        has_entries = self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'entries'").fetchone() is not None
        if version == 0 and has_entries:
            self._migrate_first_schema(path.parent / BACKUP_DIR / FIRST_SCHEMA_BACKUP)
        elif version == 0:
            self._db.execute(_ENTRIES)
            self._db.execute(_STEPS)
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._db.commit()
        elif version != SCHEMA_VERSION:
            self._db.close()
            raise UnknownSchema(f"{path} has schema {version}, this version reads {SCHEMA_VERSION}")

    def _migrate_first_schema(self, backup: Path) -> None:
        if backup.exists():
            self._db.close()
            raise BackupExists(f"{backup} is already there: move it away before the registry is migrated")
        backup.parent.mkdir(parents=True, exist_ok=True)
        copy = sqlite3.connect(backup)
        self._db.backup(copy)
        copy.close()
        self._db.execute("BEGIN IMMEDIATE")
        for column in _KIND_COLUMNS:
            self._db.execute(f"ALTER TABLE entries ADD COLUMN {column} TEXT")
        self._db.execute(_STEPS)
        for status, steps in STEPS_OF_FIRST_SCHEMA_STATUS.items():
            for step in steps:
                self._db.execute(
                    "INSERT INTO steps (source, external_id, step, state, reason, at)"
                    " SELECT source, external_id, ?, ?, NULL, status_changed_at FROM entries WHERE status = ?",
                    (step, StepState.DONE, status),
                )
        self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def add_catalog(self, entries: list[CatalogEntry], now: datetime) -> int:
        added = 0
        stamp = now.isoformat(timespec="seconds")
        for entry in entries:
            tags = json.dumps(entry.tags, ensure_ascii=False)
            known = self._db.execute(
                "SELECT 1 FROM entries WHERE source = ? AND external_id = ?",
                (entry.source, entry.external_id),
            ).fetchone()
            if known is None:
                self._db.execute(
                    "INSERT INTO entries (source, external_id, title, published_on, tags, url,"
                    " access_level, status, discovered_at, status_changed_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        entry.source,
                        entry.external_id,
                        entry.title,
                        entry.published_on.isoformat(),
                        tags,
                        entry.url,
                        entry.access_level,
                        Status.DISCOVERED,
                        stamp,
                        stamp,
                    ),
                )
                added += 1
            else:
                self._db.execute(
                    "UPDATE entries SET title = ?, published_on = ?, tags = ?, url = ?, access_level = ?"
                    " WHERE source = ? AND external_id = ?",
                    (
                        entry.title,
                        entry.published_on.isoformat(),
                        tags,
                        entry.url,
                        entry.access_level,
                        entry.source,
                        entry.external_id,
                    ),
                )
        self._db.commit()
        return added

    def select(
        self,
        since: date | None = None,
        tag: str | None = None,
        statuses: tuple[Status, ...] = (),
        kinds: tuple[Kind, ...] = (),
    ) -> list[RegistryRow]:
        rows = self._db.execute("SELECT * FROM entries ORDER BY published_on DESC, external_id").fetchall()
        steps = self._steps()
        selected = []
        for row in rows:
            found = _row(row, steps.get((row["source"], row["external_id"]), ()))
            if since is not None and found.entry.published_on < since:
                continue
            if tag is not None and tag not in found.entry.tags:
                continue
            if statuses and found.status not in statuses:
                continue
            if kinds and (found.classification is None or found.classification.kind not in kinds):
                continue
            selected.append(found)
        return selected

    def find(self, source: str, external_id: str) -> RegistryRow | None:
        row = self._db.execute(
            "SELECT * FROM entries WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        if row is None:
            return None
        return _row(row, self._steps(source, external_id).get((source, external_id), ()))

    def record_fetched(self, entry: CatalogEntry, media_count: int, text_chars: int, now: datetime) -> None:
        self._db.execute(
            "UPDATE entries SET media_count = ?, text_chars = ? WHERE source = ? AND external_id = ?",
            (media_count, text_chars, entry.source, entry.external_id),
        )
        self.record_step(entry, Step.FETCH, StepState.DONE, None, now)

    def record_no_access(self, entry: CatalogEntry, now: datetime) -> None:
        self._db.execute(
            "UPDATE entries SET status = ?, media_count = 0, text_chars = 0, status_changed_at = ?"
            " WHERE source = ? AND external_id = ?",
            (Status.NO_ACCESS, now.isoformat(timespec="seconds"), entry.source, entry.external_id),
        )
        self._db.commit()

    def record_step(self, entry: CatalogEntry, step: Step, state: StepState, reason: str | None, now: datetime) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO steps (source, external_id, step, state, reason, at) VALUES (?, ?, ?, ?, ?, ?)",
            (entry.source, entry.external_id, step, state, reason, now.isoformat(timespec="seconds")),
        )
        self._follow_steps(entry, now)
        self._db.commit()

    def forget_steps(self, entry: CatalogEntry, steps: tuple[Step, ...]) -> None:
        for step in steps:
            self._db.execute(
                "DELETE FROM steps WHERE source = ? AND external_id = ? AND step = ?",
                (entry.source, entry.external_id, step),
            )
        self._follow_steps(entry, datetime.now())
        self._db.commit()

    def set_classification(self, entry: CatalogEntry, classification: Classification) -> None:
        self._db.execute(
            "UPDATE entries SET kind = ?, stage = ?, kind_reason = ?, kind_by = ? WHERE source = ? AND external_id = ?",
            (
                classification.kind,
                classification.stage,
                classification.reason,
                classification.by,
                entry.source,
                entry.external_id,
            ),
        )
        self._db.commit()

    def counts_by_status(self) -> dict[Status, int]:
        rows = self._db.execute("SELECT status, COUNT(*) AS total FROM entries GROUP BY status").fetchall()
        return {Status(row["status"]): row["total"] for row in rows}

    def _follow_steps(self, entry: CatalogEntry, now: datetime) -> None:
        done = {
            Step(row["step"])
            for row in self._db.execute(
                "SELECT step FROM steps WHERE source = ? AND external_id = ? AND state = ?",
                (entry.source, entry.external_id, StepState.DONE),
            )
        }
        reached = next((status for step, status in STATUS_OF_STEP if step in done), Status.DISCOVERED)
        self._db.execute(
            "UPDATE entries SET status = ?, status_changed_at = ? WHERE source = ? AND external_id = ? AND status != ?",
            (reached, now.isoformat(timespec="seconds"), entry.source, entry.external_id, reached),
        )

    def _steps(
        self, source: str | None = None, external_id: str | None = None
    ) -> dict[tuple[str, str], tuple[StepRecord, ...]]:
        if source is None:
            rows = self._db.execute("SELECT * FROM steps").fetchall()
        else:
            rows = self._db.execute(
                "SELECT * FROM steps WHERE source = ? AND external_id = ?", (source, external_id)
            ).fetchall()
        found: dict[tuple[str, str], list[StepRecord]] = {}
        for row in rows:
            found.setdefault((row["source"], row["external_id"]), []).append(
                StepRecord(
                    step=Step(row["step"]),
                    state=StepState(row["state"]),
                    reason=row["reason"],
                    at=datetime.fromisoformat(row["at"]),
                )
            )
        return {
            key: tuple(sorted(records, key=lambda record: STEP_ORDER[record.step])) for key, records in found.items()
        }


def _row(row: sqlite3.Row, steps: tuple[StepRecord, ...]) -> RegistryRow:
    classification = None
    if row["kind"] is not None:
        classification = Classification(
            kind=Kind(row["kind"]),
            stage=None if row["stage"] is None else Stage(row["stage"]),
            reason=row["kind_reason"],
            by=ClassifiedBy(row["kind_by"]),
        )
    return RegistryRow(
        entry=CatalogEntry(
            source=row["source"],
            external_id=row["external_id"],
            title=row["title"],
            published_on=date.fromisoformat(row["published_on"]),
            tags=tuple(json.loads(row["tags"])),
            url=row["url"],
            access_level=row["access_level"],
        ),
        status=Status(row["status"]),
        media_count=row["media_count"],
        text_chars=row["text_chars"],
        classification=classification,
        steps=steps,
    )

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

from interview_harvest.models import CatalogEntry, RegistryRow, Status

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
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
    PRIMARY KEY (source, external_id)
)
"""


class Registry:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute(_SCHEMA)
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
    ) -> list[RegistryRow]:
        rows = self._db.execute("SELECT * FROM entries ORDER BY published_on DESC, external_id").fetchall()
        selected = []
        for row in rows:
            found = _row(row)
            if since is not None and found.entry.published_on < since:
                continue
            if tag is not None and tag not in found.entry.tags:
                continue
            if statuses and found.status not in statuses:
                continue
            selected.append(found)
        return selected

    def record_outcome(
        self,
        entry: CatalogEntry,
        status: Status,
        media_count: int,
        text_chars: int,
        now: datetime,
    ) -> None:
        self._db.execute(
            "UPDATE entries SET status = ?, media_count = ?, text_chars = ?, status_changed_at = ?"
            " WHERE source = ? AND external_id = ?",
            (
                status,
                media_count,
                text_chars,
                now.isoformat(timespec="seconds"),
                entry.source,
                entry.external_id,
            ),
        )
        self._db.commit()

    def find(self, source: str, external_id: str) -> RegistryRow | None:
        row = self._db.execute(
            "SELECT * FROM entries WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        return None if row is None else _row(row)

    def set_status(self, entry: CatalogEntry, status: Status, now: datetime) -> None:
        self._db.execute(
            "UPDATE entries SET status = ?, status_changed_at = ? WHERE source = ? AND external_id = ?",
            (status, now.isoformat(timespec="seconds"), entry.source, entry.external_id),
        )
        self._db.commit()

    def counts_by_status(self) -> dict[Status, int]:
        rows = self._db.execute("SELECT status, COUNT(*) AS total FROM entries GROUP BY status").fetchall()
        return {Status(row["status"]): row["total"] for row in rows}


def _row(row: sqlite3.Row) -> RegistryRow:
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
    )

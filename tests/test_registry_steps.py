import sqlite3
from datetime import date, datetime

import pytest

from content_scraper.models import (
    CatalogEntry,
    Classification,
    ClassifiedBy,
    Kind,
    Stage,
    Status,
    Step,
    StepRecord,
    StepState,
)
from content_scraper.registry import BACKUP_DIR, FIRST_SCHEMA_BACKUP, BackupExists, Registry

NOW = datetime(2026, 12, 27, 12, 0, 0)
LATER = datetime(2026, 12, 27, 13, 0, 0)
FIRST_SCHEMA = """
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
    PRIMARY KEY (source, external_id)
)
"""


def _entry(external_id: str) -> CatalogEntry:
    return CatalogEntry(
        source="fake",
        external_id=external_id,
        title=f"title of {external_id}",
        published_on=date(2026, 7, 10),
        tags=("интервью",),
        url=f"https://example/{external_id}",
        access_level="member",
    )


def _first_schema_file(path, statuses: dict[str, str]) -> None:
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute(FIRST_SCHEMA)
    for external_id, status in statuses.items():
        db.execute(
            "INSERT INTO entries VALUES ('fake', ?, ?, '2026-07-10', '[\"интервью\"]', ?, 'member', ?, 2, 40,"
            " '2026-12-25T18:00:00', '2026-12-26T10:00:00')",
            (external_id, f"title of {external_id}", f"https://example/{external_id}", status),
        )
    db.commit()
    db.close()


@pytest.fixture
def registry(tmp_path) -> Registry:
    opened = Registry(tmp_path / "data" / "registry.sqlite")
    yield opened
    opened.close()


def test_a_registry_of_the_first_schema_keeps_every_row_and_gets_its_steps_from_the_status(tmp_path):
    path = tmp_path / "data" / "registry.sqlite"
    statuses = {
        "a": "discovered",
        "b": "no_access",
        "c": "fetched",
        "d": "transcribed",
        "e": "extracted",
        "f": "published",
    }
    _first_schema_file(path, statuses)

    registry = Registry(path)

    rows = {row.entry.external_id: row for row in registry.select()}
    assert {external_id: row.status.value for external_id, row in rows.items()} == statuses
    assert all((row.media_count, row.text_chars) == (2, 40) for row in rows.values())
    done = {external_id: [record.step for record in row.steps] for external_id, row in rows.items()}
    assert done == {
        "a": [],
        "b": [],
        "c": [Step.FETCH],
        "d": [Step.FETCH, Step.TRANSCRIBE],
        "e": [Step.FETCH, Step.TRANSCRIBE, Step.NOTES],
        "f": [Step.FETCH, Step.TRANSCRIBE, Step.NOTES, Step.PUBLISH],
    }
    assert rows["f"].steps[0] == StepRecord(Step.FETCH, StepState.DONE, None, datetime(2026, 12, 26, 10, 0, 0))
    assert rows["f"].classification is None
    registry.close()


def test_the_file_is_copied_aside_before_its_first_migration_and_only_then(tmp_path):
    path = tmp_path / "data" / "registry.sqlite"
    _first_schema_file(path, {"c": "fetched"})

    Registry(path).close()
    Registry(path).close()

    backup = path.parent / BACKUP_DIR / FIRST_SCHEMA_BACKUP
    kept = sqlite3.connect(backup)
    assert kept.execute("SELECT external_id, status FROM entries").fetchall() == [("c", "fetched")]
    assert kept.execute("SELECT name FROM sqlite_master WHERE name = 'steps'").fetchall() == []
    kept.close()


def test_a_backup_that_is_already_there_stops_the_migration(tmp_path):
    path = tmp_path / "data" / "registry.sqlite"
    _first_schema_file(path, {"c": "fetched"})
    backup = path.parent / BACKUP_DIR / FIRST_SCHEMA_BACKUP
    backup.parent.mkdir()
    backup.write_bytes(b"an older copy")

    with pytest.raises(BackupExists):
        Registry(path)

    assert backup.read_bytes() == b"an older copy"
    untouched = sqlite3.connect(path)
    assert untouched.execute("SELECT name FROM sqlite_master WHERE name = 'steps'").fetchall() == []
    untouched.close()


def test_a_new_registry_needs_no_backup(tmp_path):
    path = tmp_path / "data" / "registry.sqlite"

    Registry(path).close()

    assert not (path.parent / BACKUP_DIR).exists()


def test_the_status_an_older_reader_sees_follows_the_finished_steps(registry):
    entry = _entry("a")
    registry.add_catalog([entry], NOW)

    registry.record_fetched(entry, 1, 20, NOW)
    assert registry.find("fake", "a").status == Status.FETCHED
    registry.record_step(entry, Step.ASSETS, StepState.DONE, "1 image", NOW)
    assert registry.find("fake", "a").status == Status.FETCHED
    registry.record_step(entry, Step.TRANSCRIBE, StepState.DONE, None, NOW)
    registry.record_step(entry, Step.SOFT, StepState.DONE, None, NOW)
    assert registry.find("fake", "a").status == Status.TRANSCRIBED
    registry.record_step(entry, Step.NOTES, StepState.DONE, None, NOW)
    assert registry.find("fake", "a").status == Status.EXTRACTED
    registry.record_step(entry, Step.PUBLISH, StepState.DONE, None, NOW)
    assert registry.find("fake", "a").status == Status.PUBLISHED


def test_a_failed_step_is_kept_with_its_reason_and_time_and_replaced_when_it_passes(registry):
    entry = _entry("a")
    registry.add_catalog([entry], NOW)
    registry.record_fetched(entry, 1, 20, NOW)

    registry.record_step(entry, Step.TRANSCRIBE, StepState.FAILED, "media v1: HTTP 403", NOW)

    row = registry.find("fake", "a")
    assert row.steps[-1] == StepRecord(Step.TRANSCRIBE, StepState.FAILED, "media v1: HTTP 403", NOW)
    assert row.status == Status.FETCHED

    registry.record_step(entry, Step.TRANSCRIBE, StepState.DONE, None, LATER)

    assert registry.find("fake", "a").steps[-1] == StepRecord(Step.TRANSCRIBE, StepState.DONE, None, LATER)


def test_forgetting_steps_takes_the_status_back(registry):
    entry = _entry("a")
    registry.add_catalog([entry], NOW)
    registry.record_fetched(entry, 1, 20, NOW)
    for step in (Step.TRANSCRIBE, Step.NOTES, Step.PUBLISH):
        registry.record_step(entry, step, StepState.DONE, None, NOW)

    registry.forget_steps(entry, (Step.NOTES, Step.PUBLISH))

    row = registry.find("fake", "a")
    assert [record.step for record in row.steps] == [Step.FETCH, Step.TRANSCRIBE]
    assert row.status == Status.TRANSCRIBED


def test_a_post_the_subscription_does_not_open_has_no_steps(registry):
    entry = _entry("a")
    registry.add_catalog([entry], NOW)

    registry.record_no_access(entry, NOW)

    row = registry.find("fake", "a")
    assert (row.status, row.steps) == (Status.NO_ACCESS, ())


def test_the_kind_is_stored_and_selected_by(registry):
    screening, lecture = _entry("a"), _entry("b")
    registry.add_catalog([screening, lecture], NOW)
    asked_by_a_recruiter = Classification(Kind.INTERVIEW, Stage.RECRUITER, "a recruiter asks", ClassifiedBy.MODEL)

    registry.set_classification(screening, asked_by_a_recruiter)
    registry.set_classification(lecture, Classification(Kind.LECTURE, None, "tag", ClassifiedBy.RULE))

    assert registry.find("fake", "a").classification == asked_by_a_recruiter
    assert [row.entry.external_id for row in registry.select(kinds=(Kind.LECTURE,))] == ["b"]
    assert [row.entry.external_id for row in registry.select(kinds=(Kind.INTERVIEW, Kind.MOCK))] == ["a"]


def test_a_catalog_refresh_keeps_the_kind_and_the_steps(registry):
    entry = _entry("a")
    registry.add_catalog([entry], NOW)
    registry.record_fetched(entry, 1, 20, NOW)
    registry.set_classification(entry, Classification(Kind.LECTURE, None, "tag", ClassifiedBy.RULE))

    assert registry.add_catalog([entry], LATER) == 0

    row = registry.find("fake", "a")
    assert row.classification.kind == Kind.LECTURE
    assert [record.step for record in row.steps] == [Step.FETCH]

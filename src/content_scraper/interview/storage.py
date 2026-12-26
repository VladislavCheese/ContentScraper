import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from content_scraper.interview.records import (
    Assessment,
    CardResult,
    Grade,
    KeyPointResult,
    PendingStudyRecord,
    SessionState,
    StudyRecordOutcome,
)

DATABASE_FILE = "sessions.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    state TEXT NOT NULL,
    assessment TEXT
);
CREATE TABLE IF NOT EXISTS results (
    session_id TEXT NOT NULL REFERENCES sessions (id),
    position INTEGER NOT NULL,
    card_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    asked_at TEXT NOT NULL,
    question TEXT NOT NULL,
    answer_text TEXT NOT NULL,
    grade TEXT NOT NULL,
    fell_into_common_mistake INTEGER NOT NULL,
    key_points TEXT NOT NULL,
    remark TEXT NOT NULL,
    PRIMARY KEY (session_id, position)
);
CREATE INDEX IF NOT EXISTS results_by_card ON results (card_id, asked_at);
CREATE TABLE IF NOT EXISTS study_records (
    session_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    PRIMARY KEY (session_id, position)
);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

RESULT_COLUMNS = "card_id, fingerprint, session_id, asked_at, grade, key_points, fell_into_common_mistake, answer_text"


def _card_result(row: tuple) -> CardResult:
    card_id, card_fingerprint, session_id, asked_at, grade, key_points, mistake, answer_text = row
    return CardResult(
        card_id=card_id,
        fingerprint=card_fingerprint,
        session_id=session_id,
        asked_at=datetime.fromisoformat(asked_at),
        grade=Grade(grade),
        key_points=tuple(KeyPointResult.model_validate(point) for point in json.loads(key_points)),
        fell_into_common_mistake=bool(mistake),
        answer_text=answer_text,
    )


def _results_by_card(connection: sqlite3.Connection) -> dict[str, tuple[CardResult, ...]]:
    by_card: dict[str, list[CardResult]] = {}
    for row in connection.execute(f"SELECT {RESULT_COLUMNS} FROM results ORDER BY asked_at, session_id, position"):
        result = _card_result(row)
        by_card.setdefault(result.card_id, []).append(result)
    return {card_id: tuple(results) for card_id, results in by_card.items()}


def card_results(database: Path) -> dict[str, tuple[CardResult, ...]]:
    if not database.exists():
        return {}
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        return _results_by_card(connection)


class SessionStore:
    def __init__(self, database: Path):
        database.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(database)
        self._connection.executescript(SCHEMA)

    def close(self) -> None:
        self._connection.close()

    def save_state(self, state: SessionState) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO sessions (id, started_at, finished_at, state) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET finished_at = excluded.finished_at, state = excluded.state",
                (
                    state.session_id,
                    state.started_at.isoformat(),
                    None if state.finished_at is None else state.finished_at.isoformat(),
                    state.model_dump_json(),
                ),
            )

    def save_assessment(self, state: SessionState, assessment: Assessment) -> None:
        with self._connection:
            self._connection.execute(
                "UPDATE sessions SET assessment = ? WHERE id = ?", (assessment.model_dump_json(), assessment.session_id)
            )
            self._connection.execute("DELETE FROM results WHERE session_id = ?", (assessment.session_id,))
            self._connection.executemany(
                "INSERT INTO results (session_id, position, card_id, fingerprint, asked_at, question, answer_text, grade, "
                "fell_into_common_mistake, key_points, remark) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        assessment.session_id,
                        result.position,
                        result.card_id,
                        result.fingerprint,
                        state.started_at.isoformat(),
                        result.question,
                        result.answer_text,
                        result.grade,
                        int(result.fell_into_common_mistake),
                        json.dumps([point.model_dump() for point in result.key_points], ensure_ascii=False),
                        result.remark,
                    )
                    for result in assessment.results
                ],
            )

    def unfinished(self) -> SessionState | None:
        row = self._connection.execute(
            "SELECT state FROM sessions WHERE finished_at IS NULL ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        return None if row is None else SessionState.model_validate_json(row[0])

    def last_finished(self) -> tuple[SessionState, Assessment | None] | None:
        row = self._connection.execute(
            "SELECT state, assessment FROM sessions WHERE finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        state, assessment = row
        return SessionState.model_validate_json(state), None if assessment is None else Assessment.model_validate_json(assessment)

    def not_in_study_yet(self) -> tuple[PendingStudyRecord, ...]:
        rows = self._connection.execute(
            "SELECT results.session_id, results.position, results.card_id, results.fingerprint, sessions.finished_at, "
            "results.key_points, results.fell_into_common_mistake, results.answer_text "
            "FROM results JOIN sessions ON sessions.id = results.session_id "
            "LEFT JOIN study_records ON study_records.session_id = results.session_id AND study_records.position = results.position "
            "WHERE results.grade != ? AND study_records.session_id IS NULL "
            "ORDER BY sessions.finished_at, results.position",
            (Grade.SKIPPED,),
        ).fetchall()
        return tuple(
            PendingStudyRecord(
                session_id=session_id,
                position=position,
                card_id=card_id,
                fingerprint=card_fingerprint,
                answered_at=datetime.fromisoformat(finished_at),
                key_points=tuple(KeyPointResult.model_validate(point) for point in json.loads(key_points)),
                fell_into_common_mistake=bool(mistake),
                answer_text=answer_text,
            )
            for session_id, position, card_id, card_fingerprint, finished_at, key_points, mistake, answer_text in rows
        )

    def mark_in_study(self, record: PendingStudyRecord, outcome: StudyRecordOutcome) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO study_records (session_id, position, outcome) VALUES (?, ?, ?)",
                (record.session_id, record.position, outcome),
            )

    def results(self) -> dict[str, tuple[CardResult, ...]]:
        return _results_by_card(self._connection)

    def cards_to_bring_back(self) -> frozenset[str]:
        return frozenset(
            card_id for card_id, results in self.results().items() if results[-1].grade is not Grade.PASSED
        )

    def setting(self, name: str) -> str | None:
        row = self._connection.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return None if row is None else row[0]

    def set_setting(self, name: str, value: str) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO settings (name, value) VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET value = excluded.value",
                (name, value),
            )

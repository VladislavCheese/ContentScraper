import sqlite3
from pathlib import Path

from content_scraper.interview.taskrecords import Outcome, TaskAssessment, TaskSessionState

SCHEMA = """
CREATE TABLE IF NOT EXISTS task_sessions (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    state TEXT NOT NULL,
    assessment TEXT,
    outcome TEXT
);
"""


class TaskStore:
    def __init__(self, database: Path):
        database.parent.mkdir(parents=True, exist_ok=True)
        self.directory = database.parent
        self._connection = sqlite3.connect(database)
        self._connection.executescript(SCHEMA)

    def close(self) -> None:
        self._connection.close()

    def save_state(self, state: TaskSessionState) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO task_sessions (id, task_id, started_at, finished_at, state) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET finished_at = excluded.finished_at, state = excluded.state",
                (
                    state.session_id,
                    state.task_id,
                    state.started_at.isoformat(),
                    None if state.finished_at is None else state.finished_at.isoformat(),
                    state.model_dump_json(),
                ),
            )

    def save_assessment(self, assessment: TaskAssessment) -> None:
        with self._connection:
            self._connection.execute(
                "UPDATE task_sessions SET assessment = ?, outcome = ? WHERE id = ?",
                (assessment.model_dump_json(), assessment.reply.outcome, assessment.session_id),
            )

    def unfinished(self) -> TaskSessionState | None:
        row = self._connection.execute(
            "SELECT state FROM task_sessions WHERE finished_at IS NULL ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        return None if row is None else TaskSessionState.model_validate_json(row[0])

    def last_finished(self) -> tuple[TaskSessionState, TaskAssessment | None] | None:
        row = self._connection.execute(
            "SELECT state, assessment FROM task_sessions WHERE finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        state, assessment = row
        return TaskSessionState.model_validate_json(state), None if assessment is None else TaskAssessment.model_validate_json(assessment)

    def last_outcomes(self) -> dict[str, Outcome | None]:
        rows = self._connection.execute(
            "SELECT task_id, outcome FROM task_sessions WHERE finished_at IS NOT NULL ORDER BY finished_at"
        )
        return {task_id: None if outcome is None else Outcome(outcome) for task_id, outcome in rows}

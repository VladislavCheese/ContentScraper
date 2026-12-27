import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from fsrs import Rating, State

from content_scraper.cards import Card, Verification, fingerprint
from content_scraper.study.schedule import Memory, schedule

STATE_FILE = "state.sqlite"
DEFAULT_NEW_PER_DAY = 10
NOTHING_RETIRED: Mapping[str, str] = MappingProxyType({})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS card_state (
    card_id TEXT PRIMARY KEY,
    active INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    changed INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL,
    back_to_lesson INTEGER NOT NULL DEFAULT 0,
    fsrs_state INTEGER,
    fsrs_step INTEGER,
    stability REAL,
    difficulty REAL,
    due TEXT,
    last_review TEXT,
    last_grade INTEGER,
    lapses INTEGER NOT NULL DEFAULT 0,
    story TEXT,
    introduced_on TEXT
);
CREATE TABLE IF NOT EXISTS review_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id TEXT NOT NULL,
    at TEXT NOT NULL,
    step TEXT NOT NULL,
    source TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    answer TEXT NOT NULL,
    key_points TEXT NOT NULL,
    mistakes TEXT NOT NULL,
    grade INTEGER,
    feedback TEXT,
    model_seconds REAL
);
CREATE INDEX IF NOT EXISTS review_log_by_card ON review_log (card_id, at);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_ADDED_COLUMNS = (
    ("card_state", "retired_to", "TEXT"),
    ("review_log", "spoken", "INTEGER NOT NULL DEFAULT 0"),
    ("review_log", "external_key", "TEXT"),
    ("review_log", "recorded_for", "TEXT"),
    ("review_log", "bonus_points", "TEXT NOT NULL DEFAULT '[]'"),
)
_ADDED_INDEXES = "CREATE UNIQUE INDEX IF NOT EXISTS review_log_by_external_key ON review_log (external_key)"

_TOPICS_SETTING = "topics"
_NEW_PER_DAY_SETTING = "new_per_day"
_SESSION_SETTING = "session"


class Stage(StrEnum):
    NEW = "new"
    EXPLAINED = "explained"
    LEARNING = "learning"
    REVIEW = "review"


class Step(StrEnum):
    EXPLAIN = "explain"
    QUESTION = "question"
    STORY = "story"
    EXTERNAL = "external"


@dataclass(frozen=True)
class TopicChoice:
    topic: str
    subtopics: tuple[str, ...] | None

    def includes(self, card: Card) -> bool:
        if card.topic != self.topic:
            return False
        return self.subtopics is None or card.subtopic in self.subtopics


@dataclass(frozen=True)
class CardState:
    card_id: str
    active: bool
    fingerprint: str
    changed: bool
    stage: Stage
    back_to_lesson: bool
    memory: Memory | None
    last_grade: Rating | None
    lapses: int
    story: str | None
    introduced_on: date | None
    retired_to: str | None

    @property
    def needs_lesson(self) -> bool:
        return self.stage is Stage.NEW or self.back_to_lesson or self.changed


@dataclass(frozen=True)
class SyncReport:
    added: tuple[str, ...]
    changed: tuple[str, ...]
    deactivated: tuple[str, ...]
    reactivated: tuple[str, ...]
    held: tuple[str, ...]
    handed_over: tuple[tuple[str, str], ...] = ()
    merged: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class PointResult:
    point: str
    covered: bool


@dataclass(frozen=True)
class ReviewEntry:
    card_id: str
    at: datetime
    step: Step
    source: str
    fingerprint: str
    answer: str
    key_points: tuple[PointResult, ...]
    mistakes: tuple[str, ...]
    grade: Rating | None
    feedback: str | None
    model_seconds: float | None
    spoken: bool = False
    external_key: str | None = None
    recorded_for: str | None = None
    bonus_points: tuple[PointResult, ...] = ()


class LearnerState:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(directory / STATE_FILE)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        for table, column, definition in _ADDED_COLUMNS:
            present = {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}
            if column not in present:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        self._db.execute(_ADDED_INDEXES)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def sync(
        self,
        cards: Sequence[Card],
        retired: Mapping[str, str] = NOTHING_RETIRED,
        twins: Mapping[str, str] = NOTHING_RETIRED,
    ) -> SyncReport:
        present = {card.id: card for card in cards}
        before = self.all()
        added = [card.id for card in cards if card.id not in before]
        for card_id in added:
            self._insert_new(card_id, fingerprint(present[card_id]))
        passed_on = self._hand_over({**retired, **twins}, twins, present)
        known = self.all()
        changed, reactivated = [], []
        for card in cards:
            current = fingerprint(card)
            state = known[card.id]
            if not state.active:
                self._db.execute("UPDATE card_state SET active = 1, retired_to = NULL WHERE card_id = ?", (card.id,))
                reactivated.append(card.id)
            if state.stage is Stage.NEW:
                self._db.execute("UPDATE card_state SET fingerprint = ? WHERE card_id = ?", (current, card.id))
                continue
            differs = state.fingerprint != current
            self._db.execute("UPDATE card_state SET changed = ? WHERE card_id = ?", (int(differs), card.id))
            if differs and not state.changed:
                changed.append(card.id)
        deactivated = [card_id for card_id, state in known.items() if state.active and card_id not in present]
        for card_id in deactivated:
            self._db.execute("UPDATE card_state SET active = 0 WHERE card_id = ?", (card_id,))
        self._db.commit()
        return SyncReport(
            added=tuple(added),
            changed=tuple(changed),
            deactivated=tuple(deactivated),
            reactivated=tuple(reactivated),
            held=tuple(card.id for card in cards if card.verification is Verification.DISPUTED),
            handed_over=tuple(pair for pair in passed_on if pair[0] not in twins),
            merged=tuple(pair for pair in passed_on if pair[0] in twins),
        )

    def _hand_over(self, successors: Mapping[str, str], twins: Mapping[str, str], present: Mapping[str, Card]) -> list[tuple[str, str]]:
        handed_over = []
        for old_id in sorted(successors):
            if old_id in present or not self.knows(old_id):
                continue
            old = self.get(old_id)
            if old.retired_to is not None:
                continue
            successor_id = _last_successor(old_id, successors)
            if successor_id not in present:
                raise ValueError(f"card {old_id} is replaced by {successor_id}, which is not among the cards")
            successor = self.get(successor_id)
            if old.stage is not Stage.NEW and (successor.stage is Stage.NEW or _reviewed_at(old) > _reviewed_at(successor)):
                self._db.execute(
                    "UPDATE card_state SET (stage, back_to_lesson, fsrs_state, fsrs_step, stability, difficulty,"
                    " due, last_review, last_grade) = (SELECT stage, back_to_lesson, fsrs_state, fsrs_step,"
                    " stability, difficulty, due, last_review, last_grade FROM card_state WHERE card_id = ?) WHERE card_id = ?",
                    (old_id, successor_id),
                )
                wording = fingerprint(present[successor_id]) if old_id in twins else old.fingerprint
                self._db.execute("UPDATE card_state SET fingerprint = ? WHERE card_id = ?", (wording, successor_id))
            introduced = min((day for day in (old.introduced_on, successor.introduced_on) if day is not None), default=None)
            self._db.execute(
                "UPDATE card_state SET lapses = ?, story = ?, introduced_on = ? WHERE card_id = ?",
                (
                    old.lapses + successor.lapses,
                    successor.story if successor.story is not None else old.story,
                    None if introduced is None else introduced.isoformat(),
                    successor_id,
                ),
            )
            self._db.execute(
                "UPDATE review_log SET recorded_for = COALESCE(recorded_for, card_id), card_id = ? WHERE card_id = ?",
                (successor_id, old_id),
            )
            self._db.execute("UPDATE card_state SET active = 0, retired_to = ? WHERE card_id = ?", (successor_id, old_id))
            handed_over.append((old_id, successor_id))
        return handed_over

    def all(self) -> dict[str, CardState]:
        rows = self._db.execute("SELECT * FROM card_state ORDER BY card_id").fetchall()
        return {row["card_id"]: _card_state(row) for row in rows}

    def get(self, card_id: str) -> CardState:
        row = self._db.execute("SELECT * FROM card_state WHERE card_id = ?", (card_id,)).fetchone()
        if row is None:
            raise KeyError(f"card {card_id} is not in the learner state")
        return _card_state(row)

    def knows(self, card_id: str) -> bool:
        return self._db.execute("SELECT 1 FROM card_state WHERE card_id = ?", (card_id,)).fetchone() is not None

    def enter_as_new(self, card: Card) -> None:
        self._insert_new(card.id, fingerprint(card))
        self._db.commit()

    def mark_explained(self, cards: Sequence[Card], day: date) -> None:
        for card in cards:
            if self.get(card.id).stage is Stage.NEW:
                self._db.execute(
                    "UPDATE card_state SET stage = ?, introduced_on = ?, fingerprint = ? WHERE card_id = ?",
                    (Stage.EXPLAINED, day.isoformat(), fingerprint(card), card.id),
                )
        self._db.commit()

    def save_story(self, card_id: str, story: str) -> None:
        if not story.strip():
            raise ValueError("a story must not be blank")
        if not self.knows(card_id):
            raise KeyError(f"card {card_id} is not in the learner state")
        self._db.execute("UPDATE card_state SET story = ? WHERE card_id = ?", (story.strip(), card_id))
        self._db.commit()

    def grade(self, card: Card, rating: Rating, at: datetime) -> CardState:
        self._grade(card.id, rating, at, fingerprint(card))
        self._db.commit()
        return self.get(card.id)

    def grade_and_log(self, card: Card, rating: Rating, at: datetime, entry: ReviewEntry) -> CardState:
        self._grade(card.id, rating, at, fingerprint(card))
        self._log(entry)
        self._db.commit()
        return self.get(card.id)

    def grade_through_a_note_and_log(self, twin_id: str, rating: Rating, at: datetime, entry: ReviewEntry) -> CardState:
        self._grade(twin_id, rating, at, None)
        self._log(entry)
        self._db.commit()
        return self.get(twin_id)

    def log(self, entry: ReviewEntry) -> None:
        self._log(entry)
        self._db.commit()

    def _grade(self, card_id: str, rating: Rating, at: datetime, answered_wording: str | None) -> None:
        state = self.get(card_id)
        scheduled = schedule(state.memory, rating, at)
        memory = scheduled.memory
        if answered_wording is not None:
            self._db.execute("UPDATE card_state SET fingerprint = ?, changed = 0 WHERE card_id = ?", (answered_wording, card_id))
        self._db.execute(
            "UPDATE card_state SET stage = ?, back_to_lesson = ?, fsrs_state = ?,"
            " fsrs_step = ?, stability = ?, difficulty = ?, due = ?, last_review = ?, last_grade = ?, lapses = ?"
            " WHERE card_id = ?",
            (
                Stage.REVIEW if memory.state is State.Review else Stage.LEARNING,
                int(rating is Rating.Again),
                memory.state.value,
                memory.step,
                memory.stability,
                memory.difficulty,
                _stamp(memory.due),
                None if memory.last_review is None else _stamp(memory.last_review),
                rating.value,
                state.lapses + int(scheduled.lapsed),
                card_id,
            ),
        )

    def _log(self, entry: ReviewEntry) -> None:
        self._db.execute(
            "INSERT INTO review_log (card_id, at, step, source, fingerprint, answer, key_points, mistakes, grade,"
            " feedback, model_seconds, spoken, external_key, recorded_for, bonus_points)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.card_id,
                _stamp(entry.at),
                entry.step,
                entry.source,
                entry.fingerprint,
                entry.answer,
                _points_json(entry.key_points),
                json.dumps(list(entry.mistakes), ensure_ascii=False),
                None if entry.grade is None else entry.grade.value,
                entry.feedback,
                entry.model_seconds,
                int(entry.spoken),
                entry.external_key,
                entry.recorded_for,
                _points_json(entry.bonus_points),
            ),
        )

    def recorded_under(self, external_key: str) -> ReviewEntry | None:
        row = self._db.execute("SELECT * FROM review_log WHERE external_key = ?", (external_key,)).fetchone()
        return None if row is None else _review_entry(row)

    def save_session(self, saved: str) -> None:
        self._set(_SESSION_SETTING, saved)

    def saved_session(self) -> str | None:
        return self._setting(_SESSION_SETTING)

    def forget_session(self) -> None:
        self._db.execute("DELETE FROM settings WHERE name = ?", (_SESSION_SETTING,))
        self._db.commit()

    def reviews(self, since: datetime | None = None) -> tuple[ReviewEntry, ...]:
        if since is None:
            rows = self._db.execute("SELECT * FROM review_log ORDER BY id").fetchall()
        else:
            rows = self._db.execute("SELECT * FROM review_log WHERE at >= ? ORDER BY id", (_stamp(since),)).fetchall()
        return tuple(_review_entry(row) for row in rows)

    def introduced_on(self, day: date) -> int:
        row = self._db.execute("SELECT COUNT(*) AS total FROM card_state WHERE introduced_on = ?", (day.isoformat(),)).fetchone()
        return row["total"]

    def chosen_topics(self) -> tuple[TopicChoice, ...]:
        stored = self._setting(_TOPICS_SETTING)
        if stored is None:
            return ()
        return tuple(
            TopicChoice(topic=item["topic"], subtopics=None if item["subtopics"] is None else tuple(item["subtopics"]))
            for item in json.loads(stored)
        )

    def choose_topics(self, choices: Sequence[TopicChoice]) -> None:
        value = [{"topic": choice.topic, "subtopics": None if choice.subtopics is None else list(choice.subtopics)} for choice in choices]
        self._set(_TOPICS_SETTING, json.dumps(value, ensure_ascii=False))

    def new_per_day(self) -> int:
        stored = self._setting(_NEW_PER_DAY_SETTING)
        return DEFAULT_NEW_PER_DAY if stored is None else int(stored)

    def set_new_per_day(self, limit: int) -> None:
        if limit < 0:
            raise ValueError(f"the daily limit of new cards cannot be negative, got {limit}")
        self._set(_NEW_PER_DAY_SETTING, str(limit))

    def _insert_new(self, card_id: str, current: str) -> None:
        self._db.execute(
            "INSERT INTO card_state (card_id, active, fingerprint, stage) VALUES (?, 1, ?, ?)",
            (card_id, current, Stage.NEW),
        )

    def _setting(self, name: str) -> str | None:
        row = self._db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return None if row is None else row["value"]

    def _set(self, name: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO settings (name, value) VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET value = excluded.value",
            (name, value),
        )
        self._db.commit()


def point_results(card: Card, covered: Sequence[bool]) -> tuple[PointResult, ...]:
    if len(covered) != len(card.key_points):
        raise ValueError(f"card {card.id} has {len(card.key_points)} key points, got {len(covered)} results")
    return tuple(PointResult(point=point, covered=bool(result)) for point, result in zip(card.key_points, covered, strict=True))


def bonus_results(card: Card, covered: Sequence[bool]) -> tuple[PointResult, ...]:
    if len(covered) != len(card.bonus_points):
        raise ValueError(f"card {card.id} has {len(card.bonus_points)} bonus points, got {len(covered)} results")
    return tuple(PointResult(point=point, covered=bool(result)) for point, result in zip(card.bonus_points, covered, strict=True))


def _points_json(results: Sequence[PointResult]) -> str:
    return json.dumps([{"point": result.point, "covered": result.covered} for result in results], ensure_ascii=False)


def _points(stored: str) -> tuple[PointResult, ...]:
    return tuple(PointResult(point=item["point"], covered=item["covered"]) for item in json.loads(stored))


def story_on_file(directory: Path, card_id: str) -> str | None:
    path = directory / STATE_FILE
    if not path.exists():
        return None
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        passed = [card_id]
        while True:
            row = db.execute("SELECT story, retired_to FROM card_state WHERE card_id = ?", (passed[-1],)).fetchone()
            if row is None:
                return None
            if row[1] is None:
                return row[0]
            if row[1] in passed:
                raise ValueError(f"replaced cards point at each other: {' -> '.join([*passed, row[1]])}")
            passed.append(row[1])
    finally:
        db.close()


def _last_successor(card_id: str, retired: Mapping[str, str]) -> str:
    passed = [card_id]
    while passed[-1] in retired:
        following = retired[passed[-1]]
        if following in passed:
            raise ValueError(f"retired cards point at each other: {' -> '.join([*passed, following])}")
        passed.append(following)
    return passed[-1]


def _reviewed_at(state: CardState) -> datetime:
    if state.memory is None or state.memory.last_review is None:
        return datetime.min.replace(tzinfo=UTC)
    return state.memory.last_review


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("the learner state stores only times with a zone")
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _moment(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def _card_state(row: sqlite3.Row) -> CardState:
    memory = None
    if row["fsrs_state"] is not None:
        memory = Memory(
            state=State(row["fsrs_state"]),
            step=row["fsrs_step"],
            stability=row["stability"],
            difficulty=row["difficulty"],
            due=_moment(row["due"]),
            last_review=None if row["last_review"] is None else _moment(row["last_review"]),
        )
    return CardState(
        card_id=row["card_id"],
        active=bool(row["active"]),
        fingerprint=row["fingerprint"],
        changed=bool(row["changed"]),
        stage=Stage(row["stage"]),
        back_to_lesson=bool(row["back_to_lesson"]),
        memory=memory,
        last_grade=None if row["last_grade"] is None else Rating(row["last_grade"]),
        lapses=row["lapses"],
        story=row["story"],
        introduced_on=None if row["introduced_on"] is None else date.fromisoformat(row["introduced_on"]),
        retired_to=row["retired_to"],
    )


def _review_entry(row: sqlite3.Row) -> ReviewEntry:
    return ReviewEntry(
        card_id=row["card_id"],
        at=_moment(row["at"]),
        step=Step(row["step"]),
        source=row["source"],
        fingerprint=row["fingerprint"],
        answer=row["answer"],
        key_points=_points(row["key_points"]),
        mistakes=tuple(json.loads(row["mistakes"])),
        grade=None if row["grade"] is None else Rating(row["grade"]),
        feedback=row["feedback"],
        model_seconds=row["model_seconds"],
        spoken=bool(row["spoken"]),
        external_key=row["external_key"],
        recorded_for=row["recorded_for"],
        bonus_points=_points(row["bonus_points"]),
    )

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from fsrs import Rating

from content_scraper.cards import Card, fingerprint
from content_scraper.study.schedule import rating_for, recalled_in_full
from content_scraper.study.state import LearnerState, ReviewEntry, Stage, Step, point_results

STUDY_DIRECTORY = "study"


@dataclass(frozen=True)
class RecordedResult:
    rating: Rating
    stage: Stage
    due: datetime
    back_to_lesson: bool


def record_external_result(
    study_directory: Path,
    card: Card,
    *,
    answer: str,
    covered: Sequence[bool],
    mistakes: Sequence[str],
    at: datetime,
    source: str,
) -> RecordedResult:
    if not source.strip():
        raise ValueError("an external result names where it comes from")
    results = point_results(card, covered)
    state = LearnerState(study_directory)
    try:
        if not state.knows(card.id):
            state.enter_as_new(card)
        before = state.get(card.id)
        rating = rating_for(covered, len(mistakes), recalled_in_full(before.memory, before.last_grade))
        after = state.grade(card, rating, at)
        state.log(
            ReviewEntry(
                card_id=card.id,
                at=at,
                step=Step.EXTERNAL,
                source=source,
                fingerprint=fingerprint(card),
                answer=answer,
                key_points=results,
                mistakes=tuple(mistakes),
                grade=rating,
                feedback=None,
                model_seconds=None,
            )
        )
    finally:
        state.close()
    if after.memory is None:
        raise RuntimeError(f"card {card.id} was graded but has no schedule")
    return RecordedResult(rating=rating, stage=after.stage, due=after.memory.due, back_to_lesson=after.back_to_lesson)


def owner_story(study_directory: Path, card_id: str) -> str | None:
    state = LearnerState(study_directory)
    try:
        return state.get(card_id).story if state.knows(card_id) else None
    finally:
        state.close()

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from fsrs import Rating

from content_scraper.cards import Card, fingerprint
from content_scraper.study.schedule import rating_for
from content_scraper.study.state import (
    CardState,
    LearnerState,
    ReviewEntry,
    Stage,
    Step,
    bonus_results,
    point_results,
    story_on_file,
)

STUDY_DIRECTORY = "study"


@dataclass(frozen=True)
class RecordedResult:
    rating: Rating
    stage: Stage
    due: datetime
    back_to_lesson: bool
    repeated: bool = False


def record_external_result(
    study_directory: Path,
    card: Card,
    *,
    answer: str,
    covered: Sequence[bool],
    mistakes: Sequence[str],
    at: datetime,
    source: str,
    key: str | None = None,
    spoken: bool = False,
    bonus_covered: Sequence[bool] | None = None,
) -> RecordedResult:
    if not source.strip():
        raise ValueError("an external result names where it comes from")
    if key is not None and not key.strip():
        raise ValueError("the key of an external result must not be blank")
    results = point_results(card, covered)
    bonus = () if bonus_covered is None else bonus_results(card, bonus_covered)
    state = LearnerState(study_directory)
    try:
        if key is not None:
            recorded = state.recorded_under(key)
            if recorded is not None:
                if recorded.grade is None:
                    raise RuntimeError(f"the result recorded under {key} has no grade")
                return _result(recorded.grade, state.get(recorded.card_id), repeated=True)
        rating = rating_for(covered, len(mistakes), bonus_covered, straight_after_teaching=False)
        studied_as_twin = card.same_as is not None and state.knows(card.same_as)
        entry = ReviewEntry(
            card_id=card.same_as if studied_as_twin else card.id,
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
            spoken=spoken,
            external_key=key,
            recorded_for=card.id if studied_as_twin else None,
            bonus_points=bonus,
        )
        if studied_as_twin:
            return _result(rating, state.grade_through_a_note_and_log(entry.card_id, rating, at, entry), repeated=False)
        if not state.knows(card.id):
            state.enter_as_new(card)
        return _result(rating, state.grade_and_log(card, rating, at, entry), repeated=False)
    finally:
        state.close()


def owner_story(study_directory: Path, card_id: str) -> str | None:
    return story_on_file(study_directory, card_id)


def _result(rating: Rating, state: CardState, repeated: bool) -> RecordedResult:
    if state.memory is None:
        raise RuntimeError(f"card {state.card_id} was graded but has no schedule")
    return RecordedResult(
        rating=rating,
        stage=state.stage,
        due=state.memory.due,
        back_to_lesson=state.back_to_lesson,
        repeated=repeated,
    )

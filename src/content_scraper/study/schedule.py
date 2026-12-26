from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fsrs import Card as FsrsCard
from fsrs import Rating, Scheduler, State

DESIRED_RETENTION = 0.9
LEARNING_STEPS = (timedelta(minutes=1), timedelta(minutes=10))
RELEARNING_STEPS = (timedelta(minutes=10),)
PASSING_SHARE = 0.5


@dataclass(frozen=True)
class Memory:
    state: State
    step: int | None
    stability: float | None
    difficulty: float | None
    due: datetime
    last_review: datetime | None


@dataclass(frozen=True)
class Scheduled:
    memory: Memory
    lapsed: bool


def rating_for(covered: Sequence[bool], mistakes: int, recalled_in_full_last_time: bool) -> Rating:
    if not covered:
        raise ValueError("a graded answer needs a result for at least one key point")
    share = sum(covered) / len(covered)
    if share < PASSING_SHARE:
        return Rating.Again
    if share < 1 or mistakes:
        return Rating.Hard
    if recalled_in_full_last_time:
        return Rating.Easy
    return Rating.Good


def recalled_in_full(memory: Memory | None, last_grade: Rating | None) -> bool:
    return memory is not None and memory.state is State.Review and last_grade in (Rating.Good, Rating.Easy)


def schedule(memory: Memory | None, rating: Rating, at: datetime) -> Scheduled:
    if at.tzinfo is None:
        raise ValueError("a review needs a time with a zone")
    moment = at.astimezone(UTC)
    before = FsrsCard(card_id=0) if memory is None else _fsrs_card(memory)
    after, _ = _scheduler().review_card(before, rating, moment)
    lapsed = memory is not None and memory.state is State.Review and rating is Rating.Again
    return Scheduled(memory=_memory(after), lapsed=lapsed)


def _scheduler() -> Scheduler:
    return Scheduler(
        desired_retention=DESIRED_RETENTION,
        learning_steps=LEARNING_STEPS,
        relearning_steps=RELEARNING_STEPS,
        enable_fuzzing=False,
    )


def _fsrs_card(memory: Memory) -> FsrsCard:
    return FsrsCard(
        card_id=0,
        state=memory.state,
        step=memory.step,
        stability=memory.stability,
        difficulty=memory.difficulty,
        due=memory.due,
        last_review=memory.last_review,
    )


def _memory(card: FsrsCard) -> Memory:
    return Memory(
        state=card.state,
        step=card.step,
        stability=card.stability,
        difficulty=card.difficulty,
        due=card.due,
        last_review=card.last_review,
    )

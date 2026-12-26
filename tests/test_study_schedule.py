from datetime import timedelta

import pytest
from fsrs import Rating, State
from test_study_support import MORNING, card

from content_scraper.study.schedule import rating_for, recalled_in_full, schedule
from content_scraper.study.state import LearnerState, Stage


@pytest.mark.parametrize(
    ("covered", "mistakes", "full_last_time", "rating"),
    [
        ((False,), 0, False, Rating.Again),
        ((True,), 0, False, Rating.Good),
        ((False, False), 0, False, Rating.Again),
        ((True, False), 0, False, Rating.Hard),
        ((True, True), 0, False, Rating.Good),
        ((True, False, False), 0, False, Rating.Again),
        ((True, True, False), 0, False, Rating.Hard),
        ((True, True, False, False), 0, False, Rating.Hard),
        ((True, False, False, False), 0, True, Rating.Again),
        ((True, True, True), 1, False, Rating.Hard),
        ((True, True, True), 1, True, Rating.Hard),
        ((True, True, True), 0, True, Rating.Easy),
        ((True, True, False), 0, True, Rating.Hard),
        ((False, False, False), 2, False, Rating.Again),
    ],
)
def test_key_points_and_mistakes_map_to_the_four_ratings(covered, mistakes, full_last_time, rating):
    assert rating_for(covered, mistakes, full_last_time) is rating


def test_a_grade_needs_at_least_one_key_point():
    with pytest.raises(ValueError, match="key point"):
        rating_for((), 0, False)


def test_easy_needs_a_card_in_review_that_was_recalled_in_full_last_time():
    learning = schedule(None, Rating.Good, MORNING).memory
    in_review = schedule(learning, Rating.Good, MORNING + timedelta(minutes=10)).memory

    assert learning.state is State.Learning and in_review.state is State.Review
    assert not recalled_in_full(None, None)
    assert not recalled_in_full(learning, Rating.Good)
    assert not recalled_in_full(in_review, Rating.Hard)
    assert recalled_in_full(in_review, Rating.Good)
    assert recalled_in_full(in_review, Rating.Easy)


def test_a_card_moves_through_several_days_and_a_lapse(tmp_path):
    state = LearnerState(tmp_path / "study")
    studied = card("q-1")
    state.sync([studied])
    moment = MORNING

    first = state.grade(studied, Rating.Good, moment)
    assert first.stage is Stage.LEARNING
    assert first.memory.due == moment + timedelta(minutes=10)

    moment = first.memory.due
    second = state.grade(studied, Rating.Good, moment)
    assert second.stage is Stage.REVIEW
    assert timedelta(days=1) <= second.memory.due - moment <= timedelta(days=4)

    moment = second.memory.due
    third = state.grade(studied, Rating.Good, moment)
    first_interval = second.memory.due - second.memory.last_review
    assert third.memory.due - moment > first_interval
    assert third.lapses == 0

    moment = third.memory.due
    lapsed = state.grade(studied, Rating.Again, moment)
    assert lapsed.stage is Stage.LEARNING
    assert lapsed.memory.state is State.Relearning
    assert lapsed.memory.due == moment + timedelta(minutes=10)
    assert lapsed.lapses == 1
    assert lapsed.back_to_lesson
    assert lapsed.memory.stability < third.memory.stability

    moment = lapsed.memory.due
    recovered = state.grade(studied, Rating.Good, moment)
    assert recovered.stage is Stage.REVIEW
    assert not recovered.back_to_lesson
    assert recovered.lapses == 1
    assert recovered.memory.due - moment < third.memory.due - third.memory.last_review


def test_a_failed_first_answer_is_not_counted_as_a_lapse(tmp_path):
    state = LearnerState(tmp_path / "study")
    studied = card("q-1")
    state.sync([studied])

    failed = state.grade(studied, Rating.Again, MORNING)

    assert failed.lapses == 0
    assert failed.back_to_lesson
    assert failed.memory.due == MORNING + timedelta(minutes=1)


def test_a_harder_grade_gives_a_shorter_interval():
    learning = schedule(None, Rating.Good, MORNING).memory
    in_review = schedule(learning, Rating.Good, MORNING + timedelta(minutes=10)).memory
    at = in_review.due

    intervals = [schedule(in_review, rating, at).memory.due - at for rating in (Rating.Hard, Rating.Good, Rating.Easy)]

    assert intervals[0] < intervals[1] < intervals[2]

from datetime import timedelta

import pytest
from fsrs import Rating, State
from test_study_support import MORNING, card

from content_scraper.study.schedule import rating_for, schedule
from content_scraper.study.state import LearnerState, Stage


@pytest.mark.parametrize(
    ("must_haves", "mistakes", "bonus", "rating"),
    [
        ((False, False), 0, (), Rating.Again),
        ((True, False), 0, (), Rating.Hard),
        ((True, True), 0, (), Rating.Good),
        ((True, False, False), 0, (), Rating.Again),
        ((True, True, False), 0, (), Rating.Hard),
        ((True, True, False, False), 0, (), Rating.Hard),
        ((True, False, False, False), 0, (True, True), Rating.Again),
        ((True, True, True), 1, (), Rating.Hard),
        ((True, True, True), 1, (True, True), Rating.Hard),
        ((True, True, False), 0, (True, True), Rating.Hard),
        ((False, False, False), 2, (), Rating.Again),
        ((True, True, True), 0, (False, False, False, False), Rating.Good),
        ((True, True, True), 0, (True, False), Rating.Good),
        ((True, True, True), 0, (True, True), Rating.Easy),
        ((True, True), 0, (True,), Rating.Easy),
        ((True, True), 0, None, Rating.Good),
    ],
)
def test_must_haves_mistakes_and_bonus_points_map_to_the_four_ratings(must_haves, mistakes, bonus, rating):
    assert rating_for(must_haves, mistakes, bonus, straight_after_teaching=False) is rating


@pytest.mark.parametrize("bonus", [(), (False, False), (True, False), (True, True), None])
def test_bonus_points_never_lower_a_grade(bonus):
    assert rating_for((True, True, True), 0, bonus, straight_after_teaching=False) in (Rating.Good, Rating.Easy)
    assert rating_for((True, True, False), 0, bonus, straight_after_teaching=False) is Rating.Hard
    assert rating_for((True, False, False), 0, bonus, straight_after_teaching=False) is Rating.Again


def test_an_answer_given_straight_after_the_lesson_is_never_easy():
    assert rating_for((True, True), 0, (True, True), straight_after_teaching=True) is Rating.Good
    assert rating_for((True, True), 0, (True, True), straight_after_teaching=False) is Rating.Easy


def test_a_grade_needs_at_least_one_key_point():
    with pytest.raises(ValueError, match="key point"):
        rating_for((), 0, (), straight_after_teaching=False)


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

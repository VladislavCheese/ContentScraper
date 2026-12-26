from datetime import timedelta

import pytest
from fsrs import Rating
from test_study_support import MORNING, card

from content_scraper.cards import Verification, fingerprint
from content_scraper.study.plan import build_plan
from content_scraper.study.state import DEFAULT_NEW_PER_DAY, LearnerState, Stage, TopicChoice

GO = (TopicChoice(topic="Go", subtopics=None),)


@pytest.fixture
def state(tmp_path) -> LearnerState:
    return LearnerState(tmp_path / "study")


def _plan(state: LearnerState, cards, now=MORNING):
    return build_plan(cards, state.all(), GO, now)


def _ids(groups) -> list[str]:
    return [member.id for group in groups for member in group.cards]


def test_an_unknown_card_enters_as_new(state):
    report = state.sync([card("q-1"), card("q-2")])

    assert report.added == ("q-1", "q-2")
    assert state.get("q-1").stage is Stage.NEW
    assert state.get("q-1").fingerprint == fingerprint(card("q-1"))
    assert state.get("q-1").memory is None
    assert state.sync([card("q-1"), card("q-2")]).added == ()


def test_a_studied_card_whose_wording_changed_goes_back_to_a_check_and_keeps_its_schedule(state):
    original = card("q-1")
    state.sync([original])
    state.grade(original, Rating.Good, MORNING)
    state.grade(original, Rating.Good, MORNING + timedelta(minutes=10))
    scheduled = state.get("q-1")
    assert scheduled.stage is Stage.REVIEW
    assert scheduled.memory.due > MORNING + timedelta(days=1)
    reworded = card("q-1", answer="A corrected answer.")

    report = state.sync([reworded])

    after_sync = state.get("q-1")
    assert report.changed == ("q-1",)
    assert after_sync.changed and after_sync.needs_lesson
    assert after_sync.memory == scheduled.memory
    assert after_sync.fingerprint == fingerprint(original)
    plan = _plan(state, [reworded])
    assert _ids(plan.relearn) == ["q-1"]
    assert plan.reviews == ()

    checked = state.grade(reworded, Rating.Good, MORNING + timedelta(hours=1))

    assert not checked.changed and not checked.needs_lesson
    assert checked.fingerprint == fingerprint(reworded)
    assert checked.stage is Stage.REVIEW
    assert checked.memory.stability >= scheduled.memory.stability


def test_a_changed_card_is_reported_once_and_a_restored_wording_cancels_the_check(state):
    original = card("q-1")
    state.sync([original])
    state.grade(original, Rating.Good, MORNING)
    reworded = card("q-1", answer="A corrected answer.")

    assert state.sync([reworded]).changed == ("q-1",)
    assert state.sync([reworded]).changed == ()
    assert state.get("q-1").changed

    state.sync([original])

    assert not state.get("q-1").changed


def test_a_new_card_whose_wording_changed_stays_new(state):
    state.sync([card("q-1")])
    reworded = card("q-1", answer="A corrected answer.")

    report = state.sync([reworded])

    assert report.changed == ()
    assert state.get("q-1").stage is Stage.NEW
    assert state.get("q-1").fingerprint == fingerprint(reworded)


def test_a_card_that_left_the_file_is_kept_inactive_and_returns_with_its_schedule(state):
    kept, gone = card("q-1"), card("q-2")
    state.sync([kept, gone])
    state.grade(gone, Rating.Good, MORNING)
    scheduled = state.get("q-2")

    report = state.sync([kept])

    assert report.deactivated == ("q-2",)
    assert not state.get("q-2").active
    assert state.get("q-2").memory == scheduled.memory
    assert state.sync([kept]).deactivated == ()

    back = state.sync([kept, gone])

    assert back.reactivated == ("q-2",)
    assert back.added == ()
    assert state.get("q-2").active
    assert state.get("q-2").memory == scheduled.memory


def test_a_disputed_card_is_held_back_until_it_is_resolved(state):
    disputed = card("q-1", verification=Verification.DISPUTED)
    plain = card("q-2")

    report = state.sync([disputed, plain])

    assert report.held == ("q-1",)
    assert _ids(_plan(state, [disputed, plain]).new) == ["q-2"]

    resolved = card("q-1", verification=Verification.CORRECTED)
    report = state.sync([resolved, plain])

    assert report.held == ()
    assert sorted(_ids(_plan(state, [resolved, plain]).new)) == ["q-1", "q-2"]


def test_a_disputed_card_under_review_is_held_back_too(state):
    studied = card("q-1")
    state.sync([studied])
    state.grade(studied, Rating.Good, MORNING)
    disputed = card("q-1", verification=Verification.DISPUTED)
    state.sync([disputed])

    plan = _plan(state, [disputed], MORNING + timedelta(days=30))

    assert plan.reviews == () and plan.relearn == () and plan.new == ()


def test_the_state_survives_reopening(tmp_path):
    first = LearnerState(tmp_path / "study")
    first.sync([card("q-1")])
    first.grade(card("q-1"), Rating.Again, MORNING)
    first.choose_topics([TopicChoice(topic="Go", subtopics=("map", "slice"))])
    first.set_new_per_day(4)
    first.close()

    second = LearnerState(tmp_path / "study")

    assert second.get("q-1").stage is Stage.LEARNING
    assert second.get("q-1").back_to_lesson
    assert second.get("q-1").last_grade is Rating.Again
    assert second.chosen_topics() == (TopicChoice(topic="Go", subtopics=("map", "slice")),)
    assert second.new_per_day() == 4


def test_the_daily_limit_of_new_cards_has_a_default_and_rejects_a_negative_number(state):
    assert state.new_per_day() == DEFAULT_NEW_PER_DAY
    with pytest.raises(ValueError, match="negative"):
        state.set_new_per_day(-1)


def test_a_time_without_a_zone_is_refused(state):
    state.sync([card("q-1")])

    with pytest.raises(ValueError, match="zone"):
        state.grade(card("q-1"), Rating.Good, MORNING.replace(tzinfo=None))

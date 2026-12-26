from datetime import timedelta

import pytest
from fsrs import Rating
from test_study_support import MORNING, Study, card

from content_scraper.cards import CardKind
from content_scraper.study import RecordedResult, owner_story, record_external_result
from content_scraper.study.engine import Waiting
from content_scraper.study.progress import progress
from content_scraper.study.state import LearnerState, Stage, Step

CARD = card("q-1", key_points=("first", "second", "third"))


def _record(directory, covered, at=MORNING, mistakes=(), member=CARD) -> RecordedResult:
    return record_external_result(
        directory,
        member,
        answer="what was said at the mock interview",
        covered=covered,
        mistakes=mistakes,
        at=at,
        source="interview",
    )


def test_a_result_for_a_card_the_study_has_not_seen_enters_it_into_the_schedule(tmp_path):
    result = _record(tmp_path / "study", (True, True, True))

    assert result == RecordedResult(rating=Rating.Good, stage=Stage.LEARNING, due=MORNING + timedelta(minutes=10), back_to_lesson=False)
    state = LearnerState(tmp_path / "study")
    assert state.get("q-1").last_grade is Rating.Good
    (entry,) = state.reviews()
    assert entry.step is Step.EXTERNAL and entry.source == "interview"
    assert entry.answer == "what was said at the mock interview"
    assert [result.covered for result in entry.key_points] == [True, True, True]
    assert entry.grade is Rating.Good


def test_an_external_result_moves_the_same_schedule_the_study_uses(tmp_path):
    study = Study(tmp_path / "study", [CARD])
    study.choose("Go")
    study.engine.start()
    study.engine.reply("retold")
    study.engine.reply("+++")
    study.clock.advance(minutes=10)
    assert study.engine.plan().reviews == (CARD,)

    result = _record(tmp_path / "study", (True, True, True), at=study.clock())

    assert result.stage is Stage.REVIEW
    plan = study.engine.plan()
    assert plan.reviews == ()
    assert plan.next_due == result.due
    assert result.due - study.clock() >= timedelta(days=1)


def test_a_failed_external_answer_is_a_lapse_and_sends_the_card_to_its_lesson(tmp_path):
    study = Study(tmp_path / "study", [CARD])
    study.choose("Go")
    study.engine.start()
    study.engine.reply("retold")
    study.engine.reply("+++")
    study.clock.advance(minutes=10)
    _record(tmp_path / "study", (True, True, True), at=study.clock())
    study.clock.advance(days=5)

    result = _record(tmp_path / "study", (True, False, False), at=study.clock())

    assert result.rating is Rating.Again and result.back_to_lesson
    assert study.state.get("q-1").lapses == 1
    turn = study.engine.start()
    assert turn.waiting is Waiting.RETELLING
    assert study.tutor.lessons_written == [("q-1",)]


def test_external_ratings_follow_the_same_mapping(tmp_path):
    assert _record(tmp_path / "a", (True, True, False)).rating is Rating.Hard
    assert _record(tmp_path / "b", (True, True, True), mistakes=("said the opposite",)).rating is Rating.Hard
    assert _record(tmp_path / "c", (False, False, False)).rating is Rating.Again


def test_external_results_count_in_the_recall_share(tmp_path):
    _record(tmp_path / "study", (True, True, False))
    state = LearnerState(tmp_path / "study")

    (topic,) = progress([CARD], state.all(), state.reviews(), MORNING + timedelta(days=1))

    assert topic.recalled == pytest.approx(2 / 3)


def test_a_result_with_the_wrong_number_of_key_points_is_refused(tmp_path):
    with pytest.raises(ValueError, match="3 key points"):
        _record(tmp_path / "study", (True, True))

    assert not LearnerState(tmp_path / "study").knows("q-1")


def test_a_result_must_name_its_source(tmp_path):
    with pytest.raises(ValueError, match="where it comes from"):
        record_external_result(tmp_path / "study", CARD, answer="x", covered=(True, True, True), mistakes=(), at=MORNING, source=" ")


def test_the_interviewer_can_read_the_story_the_owner_wrote(tmp_path):
    behavioural = card("soft-1", topic="Behavioural", kind=CardKind.BEHAVIOURAL, key_points=("own actions",))
    study = Study(tmp_path / "study", [behavioural])
    study.choose("Behavioural")

    assert owner_story(tmp_path / "study", "soft-1") is None
    assert owner_story(tmp_path / "study", "unknown") is None

    study.engine.start()
    study.engine.reply("I fixed the build myself. +")

    assert owner_story(tmp_path / "study", "soft-1") == "I fixed the build myself. +"

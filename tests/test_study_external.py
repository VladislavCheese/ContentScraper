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


def _record(directory, covered, at=MORNING, mistakes=(), member=CARD, key=None) -> RecordedResult:
    return record_external_result(
        directory,
        member,
        answer="what was said at the mock interview",
        covered=covered,
        mistakes=mistakes,
        at=at,
        source="interview",
        key=key,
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
    behavioural = card("soft-1", topic="Behavioural", kind=CardKind.BEHAVIOURAL, key_points=("own actions", "result"))
    study = Study(tmp_path / "study", [behavioural])
    study.choose("Behavioural")

    assert owner_story(tmp_path / "study", "soft-1") is None
    assert owner_story(tmp_path / "study", "unknown") is None

    study.engine.start()
    study.engine.reply("I fixed the build myself. ++")

    assert owner_story(tmp_path / "study", "soft-1") == "I fixed the build myself. ++"


def test_a_result_recorded_under_a_key_is_recorded_once(tmp_path):
    first = _record(tmp_path / "study", (True, True, True), key="interview:session-1:3")
    after_first = LearnerState(tmp_path / "study").get("q-1")

    second = _record(tmp_path / "study", (False, False, False), at=MORNING + timedelta(hours=1), key="interview:session-1:3")

    state = LearnerState(tmp_path / "study")
    assert not first.repeated and second.repeated
    assert (second.rating, second.stage, second.due, second.back_to_lesson) == (first.rating, first.stage, first.due, first.back_to_lesson)
    assert state.get("q-1") == after_first
    (entry,) = state.reviews()
    assert entry.external_key == "interview:session-1:3" and entry.grade is Rating.Good


def test_results_under_different_keys_and_without_a_key_are_all_recorded(tmp_path):
    _record(tmp_path / "study", (True, True, True), key="interview:session-1:3")
    _record(tmp_path / "study", (True, True, True), at=MORNING + timedelta(minutes=10), key="interview:session-2:1")
    _record(tmp_path / "study", (True, True, True), at=MORNING + timedelta(days=5))
    _record(tmp_path / "study", (True, True, True), at=MORNING + timedelta(days=30))

    assert [entry.external_key for entry in LearnerState(tmp_path / "study").reviews()] == [
        "interview:session-1:3",
        "interview:session-2:1",
        None,
        None,
    ]


def test_a_repeat_reports_the_card_as_it_stands_now(tmp_path):
    first = _record(tmp_path / "study", (True, True, True), key="interview:session-1:3")
    later = _record(tmp_path / "study", (True, True, True), at=MORNING + timedelta(minutes=10), key="interview:session-1:4")

    repeat = _record(tmp_path / "study", (True, True, True), at=MORNING + timedelta(days=1), key="interview:session-1:3")

    assert repeat.repeated and repeat.rating is first.rating
    assert (repeat.stage, repeat.due) == (later.stage, later.due)


def test_a_blank_key_is_refused(tmp_path):
    with pytest.raises(ValueError, match="key"):
        _record(tmp_path / "study", (True, True, True), key=" ")

    assert not (tmp_path / "study").exists()


def test_an_external_result_says_whether_the_answer_was_spoken(tmp_path):
    record_external_result(
        tmp_path / "study", CARD, answer="said aloud", covered=(True, True, True), mistakes=(), at=MORNING, source="interview", spoken=True
    )
    _record(tmp_path / "study", (True, True, True), at=MORNING + timedelta(minutes=10))

    assert [entry.spoken for entry in LearnerState(tmp_path / "study").reviews()] == [True, False]


def test_reading_a_story_creates_nothing(tmp_path):
    assert owner_story(tmp_path / "study", "soft-1") is None
    assert not (tmp_path / "study").exists()

    (tmp_path / "empty").mkdir()

    assert owner_story(tmp_path / "empty", "soft-1") is None
    assert list((tmp_path / "empty").iterdir()) == []


def test_reading_a_story_does_not_change_the_state_file(tmp_path):
    state = LearnerState(tmp_path / "study")
    state.sync([CARD])
    state.save_story("q-1", "My own story.")
    state.close()
    before = sorted((path.name, path.read_bytes()) for path in (tmp_path / "study").iterdir())

    assert owner_story(tmp_path / "study", "q-1") == "My own story."
    assert owner_story(tmp_path / "study", "unknown") is None
    assert sorted((path.name, path.read_bytes()) for path in (tmp_path / "study").iterdir()) == before

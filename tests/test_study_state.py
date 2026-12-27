import sqlite3
from datetime import timedelta

import pytest
from fsrs import Rating
from test_study_support import MORNING, card, outline_of

from content_scraper.cards import Verification, fingerprint
from content_scraper.study.plan import build_plan
from content_scraper.study.state import DEFAULT_NEW_PER_DAY, STATE_FILE, LearnerState, ReviewEntry, Stage, Step, TopicChoice

GO = (TopicChoice(topic="Go", subtopics=None),)


@pytest.fixture
def state(tmp_path) -> LearnerState:
    return LearnerState(tmp_path / "study")


def _plan(state: LearnerState, cards, now=MORNING):
    return build_plan(cards, state.all(), GO, now, outline=outline_of(cards))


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


def test_a_state_file_written_before_the_new_columns_is_upgraded_in_place(tmp_path):
    directory = tmp_path / "study"
    directory.mkdir()
    old = sqlite3.connect(directory / STATE_FILE)
    old.executescript(
        """
        CREATE TABLE card_state (card_id TEXT PRIMARY KEY, active INTEGER NOT NULL, fingerprint TEXT NOT NULL,
            changed INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL, back_to_lesson INTEGER NOT NULL DEFAULT 0,
            fsrs_state INTEGER, fsrs_step INTEGER, stability REAL, difficulty REAL, due TEXT, last_review TEXT,
            last_grade INTEGER, lapses INTEGER NOT NULL DEFAULT 0, story TEXT, introduced_on TEXT);
        CREATE TABLE review_log (id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT NOT NULL, at TEXT NOT NULL,
            step TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL, answer TEXT NOT NULL,
            key_points TEXT NOT NULL, mistakes TEXT NOT NULL, grade INTEGER, feedback TEXT, model_seconds REAL);
        CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO card_state (card_id, active, fingerprint, stage, story) VALUES ('q-1', 1, 'abc', 'explained', 'My story.');
        INSERT INTO review_log (card_id, at, step, source, fingerprint, answer, key_points, mistakes, grade)
            VALUES ('q-1', '2026-03-02T09:00:00+00:00', 'question', 'study', 'abc', 'an answer', '[]', '[]', 3);
        """
    )
    old.commit()
    old.close()

    state = LearnerState(directory)
    state.close()
    state = LearnerState(directory)

    assert state.get("q-1").story == "My story." and state.get("q-1").retired_to is None
    (entry,) = state.reviews()
    assert (entry.spoken, entry.external_key, entry.recorded_for, entry.grade) == (False, None, None, Rating.Good)
    assert state.saved_session() is None


def _studied(state: LearnerState, member, *ratings, start=MORNING) -> None:
    for number, rating in enumerate(ratings):
        at = start + timedelta(minutes=10 * number)
        state.grade(member, rating, at)
        state.log(
            ReviewEntry(
                card_id=member.id,
                at=at,
                step=Step.QUESTION,
                source="study",
                fingerprint=fingerprint(member),
                answer=f"answer {number}",
                key_points=(),
                mistakes=(),
                grade=rating,
                feedback=None,
                model_seconds=None,
            )
        )


def test_a_retired_card_hands_its_schedule_story_and_history_over_to_its_successor(state):
    old, successor = card("q-old"), card("q-new", question="A merged question?")
    state.sync([old])
    _studied(state, old, Rating.Good, Rating.Good)
    state.save_story("q-old", "My own story.")
    before = state.get("q-old")

    report = state.sync([successor], retired={"q-old": "q-new"})

    after = state.get("q-new")
    assert report.handed_over == (("q-old", "q-new"),)
    assert report.added == ("q-new",) and report.deactivated == ()
    assert (after.stage, after.memory, after.last_grade, after.story) == (Stage.REVIEW, before.memory, Rating.Good, "My own story.")
    assert after.active and after.introduced_on == before.introduced_on
    retired = state.get("q-old")
    assert not retired.active and retired.retired_to == "q-new"
    assert [(entry.card_id, entry.recorded_for, entry.answer) for entry in state.reviews()] == [
        ("q-new", "q-old", "answer 0"),
        ("q-new", "q-old", "answer 1"),
    ]


def test_a_successor_worded_differently_goes_to_a_check_before_its_next_review(state):
    old, successor = card("q-old"), card("q-new", question="A merged question?")
    state.sync([old])
    _studied(state, old, Rating.Good, Rating.Good)

    report = state.sync([successor], retired={"q-old": "q-new"})

    assert report.changed == ("q-new",)
    assert state.get("q-new").changed and state.get("q-new").needs_lesson
    assert _ids(_plan(state, [successor]).relearn) == ["q-new"]
    assert not state.grade(successor, Rating.Good, MORNING + timedelta(hours=1)).changed


def test_a_successor_with_the_same_wording_is_simply_due_when_the_old_card_was(state):
    old = card("q-old", question="The same question?", answer="The same answer.")
    successor = card("q-new", question="The same question?", answer="The same answer.")
    state.sync([old])
    _studied(state, old, Rating.Good, Rating.Good)

    report = state.sync([successor], retired={"q-old": "q-new"})

    assert report.changed == () and not state.get("q-new").needs_lesson
    assert _plan(state, [successor], now=MORNING + timedelta(days=30)).reviews == (successor,)


def test_a_handover_happens_once(state):
    old, successor = card("q-old"), card("q-new")
    state.sync([old])
    _studied(state, old, Rating.Good)
    state.sync([successor], retired={"q-old": "q-new"})
    _studied(state, successor, Rating.Good, start=MORNING + timedelta(hours=1))
    moved_on = state.get("q-new")

    report = state.sync([successor], retired={"q-old": "q-new"})

    assert report.handed_over == ()
    assert state.get("q-new") == moved_on
    assert len(state.reviews()) == 2


def test_a_chain_of_retired_cards_ends_at_the_last_successor(state):
    first, last = card("q-a"), card("q-c")
    state.sync([first])
    _studied(state, first, Rating.Good)

    report = state.sync([last], retired={"q-a": "q-b", "q-b": "q-c"})

    assert report.handed_over == (("q-a", "q-c"),)
    assert state.get("q-c").stage is Stage.LEARNING and state.get("q-a").retired_to == "q-c"


def test_when_both_cards_were_studied_the_successor_keeps_the_later_schedule_and_all_the_history(state):
    old, successor = card("q-old"), card("q-new")
    state.sync([old, successor])
    _studied(state, old, Rating.Good, Rating.Good, Rating.Again, start=MORNING + timedelta(days=3))
    _studied(state, successor, Rating.Good)
    own = state.get("q-new")
    assert state.get("q-old").lapses == 1

    state.sync([successor], retired={"q-old": "q-new"})

    merged = state.get("q-new")
    assert merged.memory != own.memory
    assert merged.memory.last_review == MORNING + timedelta(days=3, minutes=20)
    assert merged.lapses == 1 and merged.back_to_lesson
    assert len([entry for entry in state.reviews() if entry.card_id == "q-new"]) == 4


def test_two_cards_merged_into_one_leave_the_schedule_reviewed_last(state):
    left, right, merged = card("q-left"), card("q-right"), card("q-merged")
    state.sync([left, right])
    _studied(state, left, Rating.Good, Rating.Good)
    _studied(state, right, Rating.Good, start=MORNING + timedelta(days=1))
    later = state.get("q-right").memory

    report = state.sync([merged], retired={"q-left": "q-merged", "q-right": "q-merged"})

    assert report.handed_over == (("q-left", "q-merged"), ("q-right", "q-merged"))
    assert state.get("q-merged").memory == later
    assert {entry.recorded_for for entry in state.reviews()} == {"q-left", "q-right"}
    assert {entry.card_id for entry in state.reviews()} == {"q-merged"}


def test_a_retired_card_that_was_never_studied_hands_over_nothing_but_is_marked(state):
    old, successor = card("q-old"), card("q-new")
    state.sync([old, successor])
    _studied(state, successor, Rating.Good)
    own = state.get("q-new")

    state.sync([successor], retired={"q-old": "q-new"})

    assert state.get("q-new") == own
    assert state.get("q-old").retired_to == "q-new" and not state.get("q-old").active


def test_a_retired_id_the_learner_never_saw_or_that_is_still_among_the_cards_is_left_alone(state):
    old, successor = card("q-old"), card("q-new")
    state.sync([old, successor])
    _studied(state, old, Rating.Good)

    report = state.sync([old, successor], retired={"q-old": "q-new", "q-unseen": "q-new"})

    assert report.handed_over == ()
    assert state.get("q-old").active and state.get("q-new").stage is Stage.NEW
    assert not state.knows("q-unseen")


def test_a_retired_card_whose_successor_is_missing_or_that_points_in_a_circle_is_an_error(state):
    state.sync([card("q-old")])

    with pytest.raises(ValueError, match="q-gone"):
        state.sync([card("q-other")], retired={"q-old": "q-gone"})
    with pytest.raises(ValueError, match="point at each other"):
        state.sync([card("q-other")], retired={"q-old": "q-mid", "q-mid": "q-old"})


TWIN = card("q-asked", question="How does a map grow?", key_points=("doubles", "evacuates", "incrementally"))
NOTE = card("q-note", question="Как растёт map?", note="go-page", same_as="q-asked")
NOTE_IS_TWIN = {"q-note": "q-asked"}


def test_a_note_studied_before_it_was_tied_to_an_interview_card_gives_that_card_its_schedule(state):
    state.sync([TWIN, NOTE])
    _studied(state, NOTE, Rating.Good, Rating.Good)
    before = state.get("q-note")

    report = state.sync([TWIN], twins=NOTE_IS_TWIN)

    after = state.get("q-asked")
    assert report.merged == (("q-note", "q-asked"),) and report.handed_over == ()
    assert (after.stage, after.memory, after.last_grade) == (Stage.REVIEW, before.memory, Rating.Good)
    assert after.fingerprint == fingerprint(TWIN) and not after.changed and report.changed == ()
    assert not state.get("q-note").active and state.get("q-note").retired_to == "q-asked"
    assert [(entry.card_id, entry.recorded_for) for entry in state.reviews()] == [("q-asked", "q-note"), ("q-asked", "q-note")]
    assert state.sync([TWIN], twins=NOTE_IS_TWIN).merged == ()


def test_when_the_note_and_its_twin_were_both_studied_the_later_schedule_stays_and_the_twin_keeps_its_wording(state):
    state.sync([TWIN, NOTE])
    _studied(state, TWIN, Rating.Good, Rating.Good)
    _studied(state, NOTE, Rating.Again, start=MORNING + timedelta(days=1))
    later = state.get("q-note")

    state.sync([TWIN], twins=NOTE_IS_TWIN)

    after = state.get("q-asked")
    assert after.memory == later.memory and after.last_grade is Rating.Again and after.back_to_lesson
    assert after.fingerprint == fingerprint(TWIN) and not after.changed
    assert len([entry for entry in state.reviews() if entry.card_id == "q-asked"]) == 3


def test_a_twin_studied_after_its_note_keeps_its_own_schedule(state):
    state.sync([TWIN, NOTE])
    _studied(state, NOTE, Rating.Again)
    _studied(state, TWIN, Rating.Good, Rating.Good, start=MORNING + timedelta(days=1))
    own = state.get("q-asked")

    state.sync([TWIN], twins=NOTE_IS_TWIN)

    assert state.get("q-asked").memory == own.memory and state.get("q-asked").lapses == own.lapses + state.get("q-note").lapses


def test_a_retired_card_whose_successor_became_a_twin_note_ends_at_the_interview_card(state):
    old = card("q-old")
    state.sync([old])
    _studied(state, old, Rating.Good)

    report = state.sync([TWIN], retired={"q-old": "q-note"}, twins=NOTE_IS_TWIN)

    assert report.handed_over == (("q-old", "q-asked"),) and report.merged == ()
    assert state.get("q-asked").stage is Stage.LEARNING

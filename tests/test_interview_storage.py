from datetime import timedelta

from test_interview_support import MAP_POINTS, STARTED_AT, plan

from content_scraper.interview import card_results, database_path
from content_scraper.interview.records import (
    Asked,
    Assessment,
    Exchange,
    Grade,
    KeyPointResult,
    Move,
    QuestionResult,
    Role,
    SessionState,
    Verdict,
)
from content_scraper.interview.storage import SessionStore


def state(session_id: str, minutes_later: int = 0, finished: bool = True) -> SessionState:
    started_at = STARTED_AT + timedelta(minutes=minutes_later)
    return SessionState(
        session_id=session_id,
        plan=plan(),
        started_at=started_at,
        deadline=None,
        asked=[
            Asked(
                card_id="q-map",
                fingerprint="fingerprint-of-the-map-card",
                exchanges=[
                    Exchange(role=Role.INTERVIEWER, move=Move.QUESTION, text="How is a map built?", spoken=False),
                    Exchange(role=Role.OWNER, move=Move.ANSWER, text="It is a hash table.", spoken=True),
                ],
                follow_ups=0,
                prepared_follow_ups_used=[],
                clarifications=0,
                skipped=False,
            )
        ],
        pending_card_id=None,
        finished_at=started_at + timedelta(minutes=5) if finished else None,
        withheld=[],
    )


def assessment(session_id: str, grades: dict[str, Grade]) -> Assessment:
    return Assessment(
        session_id=session_id,
        language="en",
        verdict=Verdict.LEAN_HIRE,
        summary="Knows the basics.",
        results=tuple(
            QuestionResult(
                position=position,
                card_id=card_id,
                fingerprint=f"fingerprint-of-{card_id}",
                question=f"Question of {card_id}?",
                answer_text="It is a hash table.",
                spoken=True,
                key_points=tuple(KeyPointResult(text=point, covered=number == 0) for number, point in enumerate(MAP_POINTS)),
                bonus_points=(KeyPointResult(text="iteration order is random", covered=True),),
                fell_into_common_mistake=card_grade is Grade.FAILED,
                grade=card_grade,
                remark="Say how it grows.",
                delivery=None,
                story_difference=None,
            )
            for position, (card_id, card_grade) in enumerate(grades.items())
        ),
        study=tuple(card_id for card_id, card_grade in grades.items() if card_grade is not Grade.PASSED),
    )


def test_a_session_is_kept_with_its_questions_answers_and_debrief(tmp_path):
    store = SessionStore(tmp_path / "interview" / "sessions.sqlite")
    saved = state("session-1")
    debrief = assessment("session-1", {"q-map": Grade.PARTIAL})

    store.save_state(saved)
    store.save_assessment(saved, debrief)
    store.close()

    reopened = SessionStore(tmp_path / "interview" / "sessions.sqlite")
    assert reopened.last_finished() == (saved, debrief)
    assert reopened.unfinished() is None


def test_an_unfinished_session_is_found_again_and_saved_over(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")
    running = state("session-1", finished=False)
    store.save_state(running)

    assert store.unfinished() == running
    assert store.last_finished() is None

    running.finished_at = STARTED_AT + timedelta(minutes=9)
    store.save_state(running)

    assert store.unfinished() is None
    assert store.last_finished() == (running, None)


def test_results_are_read_by_card_id_oldest_first(tmp_path):
    database = database_path(tmp_path)
    store = SessionStore(database)
    for number, grades in enumerate(
        [{"q-map": Grade.FAILED, "q-slice": Grade.PASSED}, {"q-map": Grade.PASSED}], start=1
    ):
        saved = state(f"session-{number}", minutes_later=60 * number)
        store.save_state(saved)
        store.save_assessment(saved, assessment(f"session-{number}", grades))
    store.close()

    results = card_results(database)

    assert set(results) == {"q-map", "q-slice"}
    assert [(result.session_id, result.grade) for result in results["q-map"]] == [
        ("session-1", Grade.FAILED),
        ("session-2", Grade.PASSED),
    ]
    first = results["q-map"][0]
    assert first.fingerprint == "fingerprint-of-q-map"
    assert first.asked_at == STARTED_AT + timedelta(minutes=60)
    assert [(point.text, point.covered) for point in first.key_points] == list(zip(MAP_POINTS, [True, False, False]))
    assert first.fell_into_common_mistake
    assert first.answer_text == "It is a hash table."


def test_reading_results_before_any_interview_gives_nothing_and_creates_nothing(tmp_path):
    database = database_path(tmp_path)

    assert card_results(database) == {}
    assert not database.exists()
    assert not database.parent.exists()


def test_a_card_comes_back_until_its_latest_answer_is_accepted(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")
    history = [
        {"q-map": Grade.FAILED, "q-slice": Grade.PASSED, "q-chan": Grade.SKIPPED},
        {"q-map": Grade.PASSED, "q-slice": Grade.PARTIAL},
    ]
    for number, grades in enumerate(history, start=1):
        saved = state(f"session-{number}", minutes_later=60 * number)
        store.save_state(saved)
        store.save_assessment(saved, assessment(f"session-{number}", grades))

    assert store.questions_to_bring_back({}) == {"q-slice", "q-chan"}


def test_an_answer_to_a_retired_card_counts_for_its_successor(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")
    history = [
        {"q-old-map": Grade.FAILED, "q-old-slice": Grade.PASSED, "q-old-chan": Grade.FAILED},
        {"q-map": Grade.PASSED, "q-slice": Grade.FAILED},
    ]
    for number, grades in enumerate(history, start=1):
        saved = state(f"session-{number}", minutes_later=60 * number)
        store.save_state(saved)
        store.save_assessment(saved, assessment(f"session-{number}", grades))

    successors = {"q-old-map": "q-map", "q-old-slice": "q-slice", "q-old-chan": "q-chan"}

    assert store.questions_to_bring_back(successors) == {"q-slice", "q-chan"}


def test_the_latest_answer_to_either_of_two_cards_with_one_question_decides_for_the_question(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")
    history = [
        {"q-map": Grade.FAILED, "note-slice": Grade.PASSED},
        {"note-map": Grade.PASSED, "q-slice": Grade.FAILED},
    ]
    for number, grades in enumerate(history, start=1):
        saved = state(f"session-{number}", minutes_later=60 * number)
        store.save_state(saved)
        store.save_assessment(saved, assessment(f"session-{number}", grades))

    question_of = {"q-map": "q-map", "note-map": "q-map", "q-slice": "q-slice", "note-slice": "q-slice"}

    assert store.questions_to_bring_back(question_of) == {"q-slice"}


def test_the_answers_of_a_debriefed_session_wait_for_the_study_schedule_until_the_session_is_marked(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")
    saved = state("session-1")
    store.save_state(saved)
    assert store.not_in_study_yet() == ()
    store.save_assessment(saved, assessment("session-1", {"q-map": Grade.PARTIAL, "q-slice": Grade.SKIPPED}))

    (waiting,) = store.not_in_study_yet()

    assert (waiting.session_id, waiting.position, waiting.card_id) == ("session-1", 0, "q-map")
    assert (waiting.answered_at, waiting.spoken, waiting.answer_text) == (saved.finished_at, True, "It is a hash table.")
    assert [point.covered for point in waiting.key_points] == [True, False, False]
    assert waiting.bonus_points == (KeyPointResult(text="iteration order is random", covered=True),)
    store.mark_in_study("session-1", STARTED_AT)
    store.close()
    assert SessionStore(tmp_path / "sessions.sqlite").not_in_study_yet() == ()


def test_a_debrief_saved_again_replaces_its_results(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")
    saved = state("session-1")
    store.save_state(saved)
    store.save_assessment(saved, assessment("session-1", {"q-map": Grade.FAILED}))
    store.save_assessment(saved, assessment("session-1", {"q-map": Grade.PASSED}))

    assert [result.grade for result in store.results()["q-map"]] == [Grade.PASSED]


def test_settings_are_remembered(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite")

    assert store.setting("kind") is None
    store.set_setting("kind", "technical")
    store.set_setting("kind", "behavioural")

    assert SessionStore(tmp_path / "sessions.sqlite").setting("kind") == "behavioural"

import random
import sqlite3

import pytest
from fsrs import Rating
from test_interview_support import (
    STARTED_AT,
    Clock,
    ScriptedInterviewer,
    ScriptedTutor,
    card,
    desk_over,
    everything_covered,
    map_card,
    moving_on,
    outline_of,
    plan,
    texts,
    told_well,
    verdict_on,
)

from content_scraper.cards import CardKind, Origin, Term, save_cards
from content_scraper.interview.assessment import assess, render_report
from content_scraper.interview.classroom import (
    ACTIVE_SETTING,
    ALREADY_RUNNING,
    CHOOSE_FIRST,
    NOT_RUNNING,
    RESTARTED,
    SHOWN_SETTING,
    wanted_topics,
)
from content_scraper.interview.desk import IDLE
from content_scraper.interview.engine import Interview, ModelBrokeContract
from content_scraper.interview.guard import secrets_of
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.plan import InterviewKind
from content_scraper.interview.records import AssessReply, Grade, Listening
from content_scraper.interview.selection import Picker
from content_scraper.interview.storage import SessionStore
from content_scraper.study.state import LearnerState, Step
from content_scraper.study.texts import ASK_TO_RETELL, CHECKING_ANSWER, RESUMED, STEP_GONE, WRITING_LESSON
from content_scraper.study.tutor import TutorError

EN = PHRASES["en"]
STUDY_BUSY = "Идёт занятие. Сначала закончи его: /stop."
INTERVIEW_BUSY = "Идёт интервью. Сначала закончи его: /end."
SLICE = card("q-slice", topic="Go", subtopic="slice", question="How does a slice grow?")
APPEND = card("q-append", topic="Go", subtopic="slice", question="What does append return?")
CHANNEL = card("q-channel", topic="Go", subtopic="channel", question="What is a channel?")
STORY = card(
    "q-conflict",
    kind=CardKind.BEHAVIOURAL,
    topic="Behaviour",
    subtopic="Conflict",
    question="Tell me about a conflict at work.",
    key_points=("names one concrete disagreement", "states the outcome"),
)
KAFKA = card("q-kafka", topic="Kafka / brokers", subtopic="Delivery, order and retries", question="What is at-least-once delivery?")
WRITTEN_STORY = "We argued about the retry policy, I measured both options and we lost no orders after the change."
RETELLING = "A slice is a view over an array."
SLICE_QUESTION = "Вопрос · Go\n\nHow does a slice grow?"


def run(desk, *messages) -> list[str]:
    said = []
    for message in messages:
        said.extend(texts(desk.handle(message)))
    return said


def study_log(tmp_path):
    state = LearnerState(tmp_path / "study")
    try:
        return state.reviews()
    finally:
        state.close()


def interview_store(tmp_path) -> SessionStore:
    return SessionStore(tmp_path / "interview" / "sessions.sqlite")


def answered_interview(cards, kind: InterviewKind = InterviewKind.TECHNICAL, session_id: str = "session-9"):
    by_id = {each.id: each for each in cards}
    chosen = plan(kind, questions=len(cards))
    model = ScriptedInterviewer([*[moving_on()] * (len(cards) - 1), moving_on(next_question=None)])
    interview, _ = Interview.begin(session_id, chosen, by_id, Picker(cards, chosen, (), random.Random(2)), model, Clock())
    for _ in cards:
        interview.hear("We argued and then agreed.")
    return interview.state, by_id, model


def debriefed_and_not_recorded(tmp_path, cards) -> None:
    state, by_id, model = answered_interview(cards)
    model.will_assess(everything_covered)
    store = interview_store(tmp_path)
    store.save_state(state)
    store.save_assessment(state, assess(state, by_id, model, {}))
    store.close()


def test_every_graded_answer_of_an_interview_goes_into_the_study_schedule_once(tmp_path):
    model = ScriptedInterviewer(
        [moving_on(), moving_on(next_question=None)],
        AssessReply(items=(verdict_on(1, [True, False, False], mistake=True), verdict_on(2, [True, True])), summary="Fine."),
    )
    cards = (map_card(asked_times=200), SLICE)
    desk = desk_over(tmp_path, cards, model)

    said = run(desk, "/language en", "/length 2", "/begin", "It is a hash table.", "It doubles.")

    assert said[-1] == "В план учёбы записано ответов: 2, из них вернутся к уроку: 1."
    first, second = study_log(tmp_path)
    assert (first.card_id, first.step, first.source, first.answer) == ("q-map", Step.EXTERNAL, "interview:session-1", "It is a hash table.")
    assert [point.covered for point in first.key_points] == [True, False, False]
    assert (first.mistakes, first.grade) == ((map_card().common_mistake,), Rating.Again)
    assert (second.card_id, second.mistakes, second.grade, second.at) == ("q-slice", (), Rating.Good, STARTED_AT)
    assert (first.external_key, second.external_key) == ("interview:session-1:0", "interview:session-1:1")

    assert run(desk, "/report")[-1].startswith("Interview debrief")
    restarted = desk_over(tmp_path, cards, ScriptedInterviewer())
    assert run(restarted, "/report")[-1].startswith("Interview debrief")
    assert len(study_log(tmp_path)) == 2


def test_an_answer_handed_to_the_schedule_twice_is_recorded_once(tmp_path):
    cards = (map_card(),)
    desk = desk_over(tmp_path, cards, ScriptedInterviewer([moving_on(next_question=None)], everything_covered))
    run(desk, "/language en", "/length 1", "/begin", "It is a hash table.")
    with sqlite3.connect(tmp_path / "interview" / "sessions.sqlite") as sessions:
        sessions.execute("UPDATE sessions SET in_study_at = NULL")

    restarted = desk_over(tmp_path, cards, ScriptedInterviewer())

    assert len(run(restarted, "/report")) == 1
    assert [entry.external_key for entry in study_log(tmp_path)] == ["interview:session-1:0"]
    assert interview_store(tmp_path).not_in_study_yet() == ()


def test_a_question_left_without_an_answer_is_not_recorded(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], AssessReply(items=(verdict_on(2, [True, True]),), summary="Half."))
    desk = desk_over(tmp_path, (map_card(asked_times=200), SLICE), model)

    said = run(desk, "/language en", "/length 2", "/begin", "/skip", "It doubles.")

    assert said[-1] == "В план учёбы записано ответов: 1, из них вернутся к уроку: 0."
    assert [entry.card_id for entry in study_log(tmp_path)] == ["q-slice"]


def test_a_debrief_saved_before_a_crash_reaches_the_study_schedule_at_the_next_start(tmp_path):
    debriefed_and_not_recorded(tmp_path, (map_card(),))
    assert not (tmp_path / "study").exists()

    desk_over(tmp_path, (map_card(),), ScriptedInterviewer())

    assert [(entry.card_id, entry.source) for entry in study_log(tmp_path)] == [("q-map", "interview:session-9")]


def test_an_answer_to_a_card_that_changed_since_is_left_out_of_the_schedule(tmp_path):
    debriefed_and_not_recorded(tmp_path, (map_card(),))

    desk = desk_over(tmp_path, (map_card(key_points=("one new point", "another new point")),), ScriptedInterviewer())

    assert run(desk, "/report")[-1].startswith("Interview debrief")
    assert not (tmp_path / "study").exists()
    save_cards(tmp_path / "cards.json", (map_card(),), (), outline_of((map_card(),)), STARTED_AT)
    assert len(run(desk, "/report")) == 1
    assert not (tmp_path / "study").exists()


def test_an_answer_given_by_voice_is_marked_as_spoken_for_the_model_and_in_the_study_log(tmp_path):
    model = ScriptedInterviewer([moving_on(), moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(asked_times=200), SLICE), model)
    run(desk, "/language en", "/length 2", "/begin")

    texts(desk.handle("it is a hash map with buckets", spoken=True))
    texts(desk.handle("It doubles."))

    assert [exchange.spoken for exchange in model.turn_requests[0].exchanges] == [False, True]
    assert [[exchange.spoken for exchange in item.exchanges] for item in model.assess_requests[0].items] == [[False, True], [False, False]]
    assert [(entry.card_id, entry.spoken) for entry in study_log(tmp_path)] == [("q-map", True), ("q-slice", False)]


def test_bonus_points_closed_at_an_interview_reach_the_schedule_and_only_there_change_the_grade(tmp_path):
    with_bonus = map_card(asked_times=200, bonus_points=("iteration order is random",))
    model = ScriptedInterviewer(
        [moving_on(), moving_on(next_question=None)],
        AssessReply(items=(verdict_on(1, [True, True, True], bonus=[True]), verdict_on(2, [True, True])), summary="Fine."),
    )
    desk = desk_over(tmp_path, (with_bonus, SLICE), model)

    said = run(desk, "/language en", "/length 2", "/begin", "It is a hash table.", "It doubles.")

    first, second = study_log(tmp_path)
    assert (first.grade, [point.covered for point in first.bonus_points]) == (Rating.Easy, [True])
    assert (second.grade, second.bonus_points) == (Rating.Good, ())
    assert "Verdict: hire" in said[-2] and "answer accepted" in said[-2]


def test_notes_of_the_owner_are_studied_from_a_refresher_and_then_asked(tmp_path):
    notes = tuple(
        card(f"note-{number}", origin=Origin.OWNER_NOTE, occurrences=(), note_url="https://example.test/notes/java", topic="Java", language="ru")
        for number in range(2)
    )
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, notes, ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1")

    begun = list(desk.handle("/study"))
    restarted = desk_over(tmp_path, notes, ScriptedInterviewer(), tutor=tutor)
    graded = run(restarted, "Кольцевой буфер под мьютексом.")

    assert begun[1].text.startswith("Справка по твоим заметкам: Java · Runtime (после неё вопросов: 2)")
    assert (begun[2].text, begun[2].choices) == ("Вопрос · Java\n\nHow does note-0 work?", ("/skip", "/stop"))
    assert restarted.listening() == Listening(language="ru", hint="Runtime")
    assert graded[0].startswith("Оценка: Good, вспомнил.")
    assert graded[-1] == "Вопрос · Java\n\nHow does note-1 work?"
    assert (tutor.refreshers_written, tutor.lessons_written) == ([("note-0", "note-1")], [])


def test_interview_results_show_up_in_the_study_progress(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(), KAFKA), model)

    before = run(desk, "/progress")
    run(desk, "/language en", "/length 1", "/begin", "It is a hash table.")
    after = run(desk, "/progress")

    assert before[0].startswith("Go: новых 1, учу 0, в повторении 0, пора повторить 0, ответов за две недели нет\nKafka / brokers: новых 1")
    assert after[0].startswith("Go: новых 0, учу 1, в повторении 0, пора повторить 0, вспомнено пунктов за две недели 100%")


def test_the_learn_command_names_topics_by_commas_and_subtopics_by_semicolons(tmp_path):
    desk = desk_over(tmp_path, (SLICE, CHANNEL, STORY, KAFKA), ScriptedInterviewer())

    assert wanted_topics("all") == ["all"]
    assert wanted_topics("2, kafka") == ["2", " kafka"]
    assert wanted_topics("2::slice; 3::Delivery, order and retries") == ["2::slice", " 3::Delivery, order and retries"]
    by_names = run(desk, "/learn 2, kafka")[0]
    assert "[x] 2. Go" in by_names and "[x] 3. Kafka / brokers" in by_names and "[ ] 1. Behaviour" in by_names
    by_subtopics = run(desk, "/learn 2::slice; go::chan; 3::Delivery, order and retries")[0]
    assert "    [x] slice" in by_subtopics and "    [x] channel" in by_subtopics and "    [x] Delivery, order and retries" in by_subtopics
    assert "[ ] 1. Behaviour" in by_subtopics
    assert "[ ] 1." not in run(desk, "/learn all")[0]
    assert run(desk, "/learn rust")[0].startswith("Темы «rust» нет.")
    assert run(desk, "/learn 7")[0].startswith("Темы с номером 7 нет")
    assert run(desk, "/learn go::map")[0].startswith("В теме «Go» нет подтемы «map»")
    assert "[ ] 1." not in run(desk, "/learn")[0]


def test_the_owner_chooses_study_topics_and_sees_the_queue(tmp_path):
    desk = desk_over(tmp_path, (SLICE, CHANNEL, STORY), ScriptedInterviewer())

    assert run(desk, "/queue", "/study") == [CHOOSE_FIRST, CHOOSE_FIRST]
    offered = list(desk.handle("/learn"))[0]
    assert "[ ] 2. Go: карточек 2, новых 2\n    [ ] channel: карточек 1, новых 1" in offered.text
    assert offered.choices == ("/learn all", "/learn 1", "/learn 2")
    chosen = run(desk, "/learn go::slice")[0]
    assert "[x] 2. Go" in chosen and "    [x] slice" in chosen and "    [ ] channel" in chosen
    assert run(desk, "/daily 3", "/daily", "/daily many") == [
        "Новых карточек в день: 3. Поменять: /daily и число.",
        "Новых карточек в день: 3. Поменять: /daily и число.",
        "Лимит — целое число новых карточек в день, например /daily 5.",
    ]
    queue = run(desk, "/queue")[0]
    assert "Новых сегодня можно ещё: 3 из 3." in queue
    assert "новое: Go · slice, карточек 1, урок готов для 0" in queue


def test_a_study_session_runs_from_the_lesson_to_the_grade(tmp_path):
    tutor = ScriptedTutor()
    notices: list[str] = []
    desk = desk_over(tmp_path, (SLICE, CHANNEL), ScriptedInterviewer(), tutor=tutor, notices=notices)
    run(desk, "/learn go::slice")

    lesson = list(desk.handle("/study"))
    retold = run(desk, RETELLING)
    graded = list(desk.handle("It doubles until 256 elements."))

    assert notices[0] == WRITING_LESSON
    assert lesson[0].text == "В базе карточек: 2."
    assert lesson[1].text.startswith("Урок: Go · slice (после него вопросов: 1)\n\nLesson about Go for q-slice.")
    assert (lesson[2].text, lesson[2].choices) == (ASK_TO_RETELL, ("/skip", "/stop"))
    assert all(out.spoken_in is None for out in lesson)
    assert retold[0].startswith(f"Feedback on: {RETELLING}")
    assert retold[1] == SLICE_QUESTION
    assert graded[0].text.startswith("Оценка: Good, вспомнил. Раскрыто ключевых пунктов: 2 из 2.")
    assert (graded[-1].text.splitlines()[:2], graded[-1].choices) == (["Сессия закончена.", "Ответов с оценкой: 1 (Good 1)."], ())
    assert (tutor.heard, tutor.heard_aloud) == ([RETELLING, "It doubles until 256 elements."], [])
    assert [(entry.step, entry.source, entry.spoken) for entry in study_log(tmp_path)] == [
        (Step.EXPLAIN, "study", False),
        (Step.QUESTION, "study", False),
    ]
    assert desk.listening() is None
    assert run(desk, "one more thought") == [IDLE]


def test_the_step_tells_the_language_of_the_answer_and_the_terms_to_listen_for(tmp_path):
    with_a_term = SLICE.model_copy(update={"terms": (Term(name="capacity", explanation="How many elements fit before a new array."),)})
    desk = desk_over(tmp_path, (with_a_term, APPEND), ScriptedInterviewer())
    run(desk, "/learn 1", "/study")

    for_the_retelling = desk.listening()
    run(desk, RETELLING)
    for_the_answer = desk.listening()

    assert for_the_retelling == Listening(language="ru", hint="capacity, slice")
    assert for_the_answer == Listening(language="en", hint="slice")


def test_a_spoken_study_answer_is_shown_as_recognised_and_checked_as_speech(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1", "/study")

    said = texts(desk.handle(RETELLING, spoken=True))
    run(desk, "It doubles until 256 elements.")

    assert said[0] == f"Распознано: {RETELLING}"
    assert said[1].startswith(f"Feedback on: {RETELLING}")
    assert tutor.heard_aloud == [RETELLING]
    assert [entry.spoken for entry in study_log(tmp_path)] == [True, False]


def test_study_and_interview_do_not_run_at_the_same_time(tmp_path):
    russian_slice = card("q-slice-ru", topic="Go", subtopic="slice", language="ru")
    desk = desk_over(tmp_path, (russian_slice, map_card()), ScriptedInterviewer([moving_on(next_question=None)], everything_covered))
    run(desk, "/learn go::slice", "/language en", "/length 1", "/study")

    during_study = run(desk, "/begin", "/kind design", "/learn 1", "/daily 2", "/report", "/end")
    shown_again = list(desk.handle("/study"))
    queue = run(desk, "/queue")
    stopped = run(desk, "/stop", "/stop")

    assert during_study == [*[STUDY_BUSY] * 5, "Интервью не идёт. Занятие заканчивает /stop."]
    assert [out.text for out in shown_again][0] == ALREADY_RUNNING
    assert shown_again[1].text.startswith("Урок: Go · slice")
    assert (shown_again[2].text, shown_again[2].choices) == (ASK_TO_RETELL, ("/skip", "/stop"))
    assert "Новых сегодня можно ещё: 10 из 10." in queue[0]
    assert stopped[0].startswith("Сессия закончена.") and stopped[1] == NOT_RUNNING

    run(desk, "/begin")
    during_interview = run(desk, "/study", "/learn 1", "/queue", "/progress", "/story", "/stop")
    assert during_interview == [*[INTERVIEW_BUSY] * 4, NOT_RUNNING, NOT_RUNNING]
    assert desk.listening() == Listening(language="en", hint="Tell me, How is a map implemented in Go?")


def test_a_study_session_goes_on_after_a_restart_from_the_step_it_showed(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE, APPEND), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1", "/study", RETELLING, "It returns the new slice.")

    restarted = desk_over(tmp_path, (SLICE, APPEND), ScriptedInterviewer(), tutor=tutor)

    assert restarted.listening() == Listening(language="en", hint="slice")
    assert run(restarted, "/begin") == [STUDY_BUSY]
    graded = run(restarted, "It doubles until 256 elements.")
    assert graded[0].startswith("Оценка: Good, вспомнил.")
    assert graded[-1].splitlines()[:2] == ["Сессия закончена.", "Ответов с оценкой: 2 (Good 2)."]
    assert tutor.lessons_written == [("q-append", "q-slice")]
    assert tutor.heard == [RETELLING, "It returns the new slice.", "It doubles until 256 elements."]
    assert restarted.listening() is None


def test_after_a_restart_the_current_step_is_shown_on_request(tmp_path):
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())
    run(desk, "/learn 1", "/study", RETELLING)

    restarted = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())
    shown = list(restarted.handle("/study"))

    assert [(out.text, out.choices) for out in shown] == [(ALREADY_RUNNING, ()), (SLICE_QUESTION, ("/skip", "/stop"))]
    assert run(restarted, "It doubles until 256 elements.")[0].startswith("Оценка: Good, вспомнил.")


def test_after_a_restart_an_answer_to_a_card_that_changed_meanwhile_is_not_counted(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1", "/study", RETELLING)
    reworded = SLICE.model_copy(update={"question": "By which rule does a slice grow?"})

    restarted = desk_over(tmp_path, (reworded,), ScriptedInterviewer(), tutor=tutor)
    said = run(restarted, "It doubles until 256 elements.")

    assert said[:2] == [RESTARTED, STEP_GONE]
    assert said[-1] == ASK_TO_RETELL
    assert tutor.heard == [RETELLING]
    assert restarted.listening() == Listening(language="ru", hint="slice")


def test_after_a_restart_a_reply_to_a_step_the_owner_never_saw_is_not_counted(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1", "/study")
    settings = interview_store(tmp_path)
    lesson_step = settings.setting(SHOWN_SETTING)
    run(desk, RETELLING)
    settings.set_setting(SHOWN_SETTING, lesson_step)

    restarted = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    said = run(restarted, RETELLING)

    assert said == [RESTARTED, SLICE_QUESTION]
    assert tutor.heard == [RETELLING]
    assert run(restarted, "It doubles until 256 elements.")[0].startswith("Оценка: Good, вспомнил.")


def test_a_study_session_stopped_after_a_restart_sums_up_the_answers_given_before_it(tmp_path):
    desk = desk_over(tmp_path, (SLICE, APPEND), ScriptedInterviewer())
    run(desk, "/learn 1", "/study", RETELLING, "It returns the new slice.")

    restarted = desk_over(tmp_path, (SLICE, APPEND), ScriptedInterviewer())

    assert run(restarted, "/stop")[0].splitlines()[:2] == ["Сессия закончена.", "Ответов с оценкой: 1 (Good 1)."]
    assert run(restarted, "/stop", "/skip", "/story") == [NOT_RUNNING, IDLE, NOT_RUNNING]
    assert restarted.listening() is None
    assert run(restarted, "/study", "/skip")[-2] == "Пропущено до следующей сессии."


def test_a_session_that_ended_elsewhere_is_not_kept_running_in_the_chat(tmp_path):
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())
    run(desk, "/learn 1", "/study")
    study = LearnerState(tmp_path / "study")
    study.forget_session()
    study.close()

    restarted = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())

    assert run(restarted, RETELLING) == [NOT_RUNNING]
    assert restarted.listening() is None
    assert run(restarted, "/study")[-1] == ASK_TO_RETELL


def test_a_session_left_unfinished_elsewhere_is_resumed_by_the_study_command(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1", "/study", RETELLING)
    interview_store(tmp_path).set_setting(ACTIVE_SETTING, "off")

    restarted = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)

    assert run(restarted, "It doubles until 256 elements.") == [IDLE]
    assert run(restarted, "/study") == ["В базе карточек: 1.", RESUMED, SLICE_QUESTION]
    assert run(restarted, "It doubles until 256 elements.")[0].startswith("Оценка: Good, вспомнил.")
    assert tutor.lessons_written == [("q-slice",)]


def test_a_step_the_tutor_failed_stays_where_it_was(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1")
    tutor.fail_next = TutorError("the lesson cites pages it did not open")

    assert run(desk, "/study") == ["Занятие не началось: the lesson cites pages it did not open"]
    assert desk.listening() is None
    run(desk, "/study")
    tutor.fail_next = TutorError("the model did not answer")

    failed = run(desk, RETELLING)

    assert failed == ["Не получилось, шаг не засчитан: the model did not answer\n\nПовтори ответ или закончи занятие: /stop."]
    assert run(desk, RETELLING)[0].startswith("Feedback on")


def test_a_behavioural_debrief_says_how_the_answer_differs_from_the_owners_story(tmp_path):
    tutor = ScriptedTutor()
    seen = []

    def judged(request):
        seen.extend(item.owner_story for item in request.items)
        return AssessReply(
            items=(verdict_on(1, [True, True], delivery=told_well(), story_difference=" The measured result was left out. "),),
            summary="Fine.",
        )

    desk = desk_over(tmp_path, (STORY,), ScriptedInterviewer([moving_on(next_question=None)], judged), tutor=tutor)
    run(desk, "/learn 1", "/study", WRITTEN_STORY, "/stop")

    said = run(desk, "/kind behavioural", "/language en", "/length 1", "/begin", "We argued and then agreed.")

    assert seen == [WRITTEN_STORY]
    assert f"\n{EN.story_difference}: The measured result was left out.\n" in said[-2]


def test_the_difference_from_a_story_is_told_exactly_when_there_is_one():
    state, cards, model = answered_interview((STORY,), InterviewKind.BEHAVIOURAL)
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True], delivery=told_well()),), summary="Fine."))

    assert assess(state, cards, model, {}).results[0].story_difference is None
    with pytest.raises(ModelBrokeContract, match="exactly when there is a story"):
        assess(state, cards, model, {"q-conflict": WRITTEN_STORY})
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True], delivery=told_well(), story_difference="Shorter."),), summary="Fine."))
    with pytest.raises(ModelBrokeContract, match="exactly when there is a story"):
        assess(state, cards, model, {})


def test_bonus_points_are_shown_as_strengths_and_never_lower_the_grade_or_the_verdict():
    with_bonus = map_card(bonus_points=("iteration order is random", "sync.Map for many readers"))
    state, cards, model = answered_interview((with_bonus,))
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True, True], bonus=[True, False]),), summary="Fine."))

    assessment = assess(state, cards, model, {})
    report = render_report(assessment, cards)

    assert model.assess_requests[0].items[0].bonus_points == ("iteration order is random", "sync.Map for many readers")
    assert model.turn_requests[0].key_points == map_card().key_points
    assert assessment.results[0].grade is Grade.PASSED
    assert f"\n{EN.also_strong}: iteration order is random\n" in report
    assert "sync.Map for many readers" not in report
    assert "iteration order is random" in secrets_of(with_bonus)
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True, True], bonus=[False, False]),), summary="Fine."))
    nothing_extra = assess(state, cards, model, {})
    assert (nothing_extra.results[0].grade, nothing_extra.verdict, nothing_extra.study) == (Grade.PASSED, assessment.verdict, ())
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True, True]),), summary="Fine."))
    with pytest.raises(ModelBrokeContract, match="0 bonus point marks for 2 bonus points"):
        assess(state, cards, model, {})


def test_the_grade_reaches_the_owner_before_the_next_lesson_starts_being_written(tmp_path):
    notices: list[str] = []
    desk = desk_over(tmp_path, (SLICE, CHANNEL), ScriptedInterviewer(), tutor=ScriptedTutor(), notices=notices)
    run(desk, "/learn go::slice; go::channel", "/study", RETELLING)
    told_before = len(notices)

    after_the_answer = run(desk, "It doubles until 256 elements.")

    told = notices[told_before:]
    assert told[0] == CHECKING_ANSWER
    assert told[1].startswith("Оценка: Good, вспомнил.")
    assert told[2] == WRITING_LESSON
    assert after_the_answer[0].startswith("Урок: Go · channel")
    assert not any(text.startswith("Оценка:") for text in after_the_answer)

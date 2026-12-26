import random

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
    plan,
    texts,
    told_well,
    verdict_on,
)

from content_scraper.cards import Card, CardFile, CardKind, save_cards
from content_scraper.interview.assessment import assess, render_report
from content_scraper.interview.classroom import (
    ALREADY_RUNNING,
    CHOOSE_FIRST,
    NOT_RUNNING,
    RESTARTED,
    STOPPED_AFTER_RESTART,
    BadChoice,
    topic_choices,
)
from content_scraper.interview.contract import asked_at_a_recruiter_stage, bonus_points, successors
from content_scraper.interview.desk import IDLE
from content_scraper.interview.engine import Interview, ModelBrokeContract
from content_scraper.interview.guard import secrets_of
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.plan import InterviewKind
from content_scraper.interview.records import AssessReply, Grade, Listening
from content_scraper.interview.selection import Picker
from content_scraper.interview.storage import SessionStore
from content_scraper.study.state import LearnerState, Step, TopicChoice
from content_scraper.study.texts import ASK_TO_RETELL, WRITING_LESSON
from content_scraper.study.tutor import TutorError

EN = PHRASES["en"]
STUDY_BUSY = "Идёт занятие. Сначала закончите его: /stop."
INTERVIEW_BUSY = "Идёт интервью. Сначала закончите его: /end."
SLICE = card("q-slice", topic="Go", subtopic="slice", question="How does a slice grow?")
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


class CardWithBonus(Card):
    bonus_points: tuple[str, ...]


class FileWithRetired(CardFile):
    retired: dict[str, str | None]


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
    store = SessionStore(tmp_path / "interview" / "sessions.sqlite")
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

    assert run(desk, "/report")[-1].startswith("Interview debrief")
    restarted = desk_over(tmp_path, cards, ScriptedInterviewer())
    assert run(restarted, "/report")[-1].startswith("Interview debrief")
    assert len(study_log(tmp_path)) == 2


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

    desk = desk_over(tmp_path, (map_card(key_points=("one new point",)),), ScriptedInterviewer())

    assert run(desk, "/report")[-1].startswith("Interview debrief")
    assert not (tmp_path / "study").exists()
    save_cards(tmp_path / "cards.json", (map_card(),), STARTED_AT)
    assert len(run(desk, "/report")) == 1
    assert not (tmp_path / "study").exists()


def test_interview_results_show_up_in_the_study_progress(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(), KAFKA), model)

    before = run(desk, "/progress")
    run(desk, "/language en", "/length 1", "/begin", "It is a hash table.")
    after = run(desk, "/progress")

    assert before[0].startswith("Go: новых 1, учу 0, в повторении 0, пора повторить 0, ответов за две недели нет\nKafka / brokers: новых 1")
    assert after[0].startswith("Go: новых 0, учу 1, в повторении 0, пора повторить 0, вспомнено пунктов за две недели 100%")


def test_study_topics_are_chosen_by_number_name_or_subtopic():
    cards = (SLICE, CHANNEL, STORY, KAFKA)

    assert topic_choices(cards, "all") == tuple(TopicChoice(topic, None) for topic in ("Behaviour", "Go", "Kafka / brokers"))
    assert topic_choices(cards, "2, kafka") == (TopicChoice("Go", None), TopicChoice("Kafka / brokers", None))
    assert topic_choices(cards, "2::slice; go::chan; 3::Delivery, order and retries") == (
        TopicChoice("Go", ("slice", "channel")),
        TopicChoice("Kafka / brokers", ("Delivery, order and retries",)),
    )
    for unclear in ("7", "o", "rust", "go::map", ","):
        with pytest.raises(BadChoice):
            topic_choices(cards, unclear)


def test_the_owner_chooses_study_topics_and_sees_the_queue(tmp_path):
    desk = desk_over(tmp_path, (SLICE, CHANNEL, STORY), ScriptedInterviewer())

    assert run(desk, "/queue", "/study") == [CHOOSE_FIRST, CHOOSE_FIRST]
    offered = list(desk.handle("/learn"))[0]
    assert "[ ] 2. Go: карточек 2, новых 2\n    [ ] channel: карточек 1, новых 1" in offered.text
    assert offered.choices == ("/learn all", "/learn 1", "/learn 2")
    assert run(desk, "/learn rust") == ["Не нашёл одну тему по словам «rust». Список: /learn"]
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
    retold = run(desk, "A slice is a view over an array.")
    graded = list(desk.handle("It doubles until 256 elements."))

    assert notices[0] == WRITING_LESSON
    assert lesson[0].text == "В базе карточек: 2."
    assert lesson[1].text.startswith("Урок: Go · slice (после него вопросов: 1)\n\nLesson about Go for q-slice.")
    assert (lesson[2].text, lesson[2].choices) == (ASK_TO_RETELL, ("/skip", "/stop"))
    assert all(out.spoken_in is None for out in lesson)
    assert retold[0].startswith("Feedback on: A slice is a view over an array.")
    assert retold[1] == "Вопрос · Go\n\nHow does a slice grow?"
    assert graded[0].text.startswith("Оценка: Good, вспомнил. Раскрыто ключевых пунктов: 2 из 2.")
    assert (graded[-1].text.splitlines()[:2], graded[-1].choices) == (["Сессия закончена.", "Ответов с оценкой: 1 (Good 1)."], ())
    assert tutor.heard == ["A slice is a view over an array.", "It doubles until 256 elements."]
    assert [(entry.step, entry.source) for entry in study_log(tmp_path)] == [(Step.EXPLAIN, "study"), (Step.QUESTION, "study")]
    assert desk.listening() is None
    assert run(desk, "one more thought") == [IDLE]


def test_the_step_tells_in_which_language_the_answer_is_spoken(tmp_path):
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())
    run(desk, "/learn 1", "/study")

    for_the_retelling = desk.listening()
    run(desk, "A slice is a view over an array.")
    for_the_answer = desk.listening()

    assert for_the_retelling == Listening(language="ru", question="Урок: Go · slice (после него вопросов: 1)")
    assert for_the_answer == Listening(language="en", question="How does a slice grow?")


def test_a_spoken_study_answer_is_shown_as_it_was_recognised(tmp_path):
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())
    run(desk, "/learn 1", "/study")

    said = texts(desk.handle("A slice is a view over an array.", spoken=True))

    assert said[0] == "Распознано: A slice is a view over an array."
    assert said[1].startswith("Feedback on: A slice is a view over an array.")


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
    assert stopped == ["Сессия закончена.", NOT_RUNNING]

    run(desk, "/begin")
    during_interview = run(desk, "/study", "/learn 1", "/queue", "/progress", "/story", "/stop")
    assert during_interview == [*[INTERVIEW_BUSY] * 4, NOT_RUNNING, NOT_RUNNING]
    assert desk.listening() == Listening(language="en", question="Tell me, How is a map implemented in Go?")


def test_a_study_session_survives_a_restart_and_takes_the_answer_to_the_step_it_showed(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1", "/study")
    run(desk, "A slice is a view over an array.")

    restarted = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)

    assert restarted.listening() == Listening(language="en", question="How does a slice grow?")
    assert run(restarted, "/begin") == [STUDY_BUSY]
    assert run(restarted, "It doubles until 256 elements.")[0].startswith("Оценка: Good, вспомнил.")
    assert tutor.lessons_written == [("q-slice",)]
    assert tutor.heard == ["A slice is a view over an array.", "It doubles until 256 elements."]
    assert restarted.listening() is None


def test_after_a_restart_an_answer_to_a_step_that_is_gone_is_not_counted(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (STORY,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1", "/study")
    assert run(desk, WRITTEN_STORY)[-1].startswith("История сохранена.")

    restarted = desk_over(tmp_path, (STORY,), ScriptedInterviewer(), tutor=tutor)
    said = run(restarted, "дальше")

    assert said[0] == RESTARTED
    assert said[1].startswith("Вопрос · Behaviour\n\nTell me about a conflict at work.")
    assert tutor.heard == [WRITTEN_STORY]
    assert run(restarted, WRITTEN_STORY)[0].startswith("Оценка: Good, вспомнил.")
    assert tutor.heard == [WRITTEN_STORY, WRITTEN_STORY]


def test_a_study_session_is_stopped_by_command_also_after_a_restart(tmp_path):
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())
    run(desk, "/learn 1", "/study")

    restarted = desk_over(tmp_path, (SLICE,), ScriptedInterviewer())

    assert run(restarted, "/stop") == [STOPPED_AFTER_RESTART]
    assert run(restarted, "/stop", "/skip", "/story") == [NOT_RUNNING, IDLE, NOT_RUNNING]
    assert restarted.listening() is None
    assert run(restarted, "/study", "/skip")[-2:] == ["Пропущено до следующей сессии.", "Сессия закончена."]


def test_a_step_the_tutor_failed_stays_where_it_was(tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (SLICE,), ScriptedInterviewer(), tutor=tutor)
    run(desk, "/learn 1")
    tutor.fail_next = TutorError("the lesson cites pages it did not open")

    assert run(desk, "/study") == ["Занятие не началось: the lesson cites pages it did not open"]
    assert desk.listening() is None
    run(desk, "/study")
    tutor.fail_next = TutorError("the model did not answer")

    failed = run(desk, "A slice is a view over an array.")

    assert failed == ["Не получилось, шаг не засчитан: the model did not answer\n\nПовторите ответ или закончите занятие: /stop."]
    assert run(desk, "A slice is a view over an array.")[0].startswith("Feedback on")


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


def test_bonus_points_are_shown_as_strengths_and_never_lower_the_grade():
    with_bonus = CardWithBonus(**map_card().model_dump(), bonus_points=("iteration order is random", "sync.Map for many readers"))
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
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True, True]),), summary="Fine."))
    with pytest.raises(ModelBrokeContract, match="0 bonus point marks for 2 bonus points"):
        assess(state, cards, model, {})


def test_the_fields_of_the_next_card_contract_read_as_empty_until_the_cards_carry_them():
    current = CardFile(version=1, generated_at=STARTED_AT, cards=(map_card(),))
    next_version = FileWithRetired(
        version=1, generated_at=STARTED_AT, cards=(map_card(),), retired={"q-old-map": "q-map", "q-dropped": None}
    )

    assert bonus_points(map_card()) == ()
    assert successors(current) == {}
    assert successors(next_version) == {"q-old-map": "q-map"}
    assert asked_at_a_recruiter_stage(card("at-hr", stage="hr screening"))
    assert asked_at_a_recruiter_stage(card("at-manager", stage="hiring manager"))
    assert not asked_at_a_recruiter_stage(card("at-technical-screening", stage="technical screening"))
    assert not asked_at_a_recruiter_stage(card("nowhere", stage=None))

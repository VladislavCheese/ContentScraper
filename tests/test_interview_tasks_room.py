import shutil
from pathlib import Path

import pytest
from test_interview_support import Clock, texts
from test_interview_tasks_support import (
    CRITICISM,
    DONE,
    EVALUATED,
    HALF_WRITTEN,
    PROBES,
    SECRET_CODE,
    SECRET_DESIGN,
    SECRET_FEEDBACK,
    SECRET_OUTLINE,
    Renderer,
    ScriptedTaskModel,
    answered,
    asks,
    asks_beyond_the_record,
    fitting,
    lockers,
    reading,
    room_over,
    summing,
    turn,
    working,
)

from content_scraper.interview.engine import ModelBrokeContract, ModelFailed
from content_scraper.interview.taskphrases import TASK_PHRASES
from content_scraper.tasks.files import SOLUTION_PAGE, task_directory
from content_scraper.interview.taskrecords import Intent, Move, Outcome, TaskKind
from content_scraper.interview.taskselection import Wanted

needs_go = pytest.mark.skipif(shutil.which("go") is None, reason="go is not installed")

EN = TASK_PHRASES["en"]
CODING = Wanted(kind=TaskKind.CODING, task_id=None, form=None, programming_language=None, language=None)
DESIGN = Wanted(kind=TaskKind.SYSDESIGN, task_id=None, form=None, programming_language=None, language=None)
SECRETS = (SECRET_OUTLINE, SECRET_DESIGN, SECRET_CODE, SECRET_FEEDBACK, EVALUATED, *PROBES, CRITICISM, "O(n) time", "Finished the loop", "Reached the reservation")
RECORD_ONLY = ("No third-party packages.", "Yes, then the sum is zero.", "read-only", "[1 2 3]", "Payments are out of scope.")
LATER_ASKS = ("What changes for a very long slice?", "And for float values?", "two couriers pick one cell", "How many cells does one locker need?")


def named(task_id: str) -> Wanted:
    return Wanted(kind=TaskKind.CODING, task_id=task_id, form=None, programming_language=None, language=None)


def begun(tmp_path, tasks, model, wanted=CODING, clock=None, render=None, minutes=None):
    room = room_over(tmp_path, tasks, model, clock, render)
    return room, list(room.begin(wanted, minutes))


def working_file(tmp_path) -> Path:
    return tmp_path / "interview" / "work" / "task-session-1" / "main.go"


def none_of(words, text: str) -> bool:
    return not any(word in text for word in words)


def test_the_task_opens_with_the_statement_and_the_starter_code_and_nothing_else(tmp_path):
    room, opening = begun(tmp_path, [summing()], ScriptedTaskModel([]))
    shown = "\n".join(texts(opening))
    assert opening[0].text == summing().statement
    assert opening[0].spoken_in == "en"
    assert "func sum(values []int) int" in shown
    assert str(working_file(tmp_path)) in shown
    assert opening[-1].files == (working_file(tmp_path),)
    assert working_file(tmp_path).read_text(encoding="utf-8") == summing().starter[0].content
    assert none_of((*SECRETS, *RECORD_ONLY, *LATER_ASKS), shown)
    assert room.active()


def test_a_question_is_answered_in_the_recorded_words(tmp_path):
    model = ScriptedTaskModel([asks(1, 0)])
    room, _ = begun(tmp_path, [summing()], model)
    assert texts(room.hear("May the slice be nil? Any packages?", spoken=False)) == ["Yes, then the sum is zero.\nNo third-party packages."]
    assert [entry.text for entry in model.turn_requests[0].record][:2] == [
        "Constraint: No third-party packages.",
        "Asked in the recording: May the slice be nil? The interviewer answered: Yes, then the sum is zero.",
    ]


def test_a_question_the_record_does_not_answer_is_left_to_the_candidate_and_noted(tmp_path):
    model = ScriptedTaskModel([asks_beyond_the_record("Whether negative values may come is the candidate's choice."), answered()])
    room, _ = begun(tmp_path, [reading()], model)
    assert texts(room.hear("May the values be negative?", spoken=False)) == [EN.own_choice]
    report = texts(room.hear("It prints zero.", spoken=False))[-1]
    assert "Whether negative values may come is the candidate's choice." in report
    assert any("Whether negative values may come" in fact for fact in model.assess_requests[0].facts)


def test_the_turn_request_never_carries_the_solution_what_was_evaluated_or_later_follow_ups(tmp_path):
    model = ScriptedTaskModel([working(), working()])
    room, _ = begun(tmp_path, [summing()], model)
    list(room.hear("I will loop over the values.", spoken=True))
    list(room.hear("Then return the total.", spoken=True))
    for request in model.turn_requests:
        assert none_of((*SECRETS, *LATER_ASKS), request.model_dump_json())


def test_the_debrief_request_does_carry_them(tmp_path):
    model = ScriptedTaskModel([answered()])
    room, _ = begun(tmp_path, [reading()], model)
    list(room.hear("It prints zero.", spoken=False))
    sent = model.assess_requests[0].model_dump_json()
    assert all(secret in sent for secret in (SECRET_OUTLINE, SECRET_CODE, SECRET_FEEDBACK, EVALUATED))


def test_a_task_to_implement_is_not_done_until_code_is_handed_in(tmp_path):
    model = ScriptedTaskModel([answered()])
    room, _ = begun(tmp_path, [summing()], model)
    assert texts(room.hear("I am done.", spoken=False)) == [EN.hand_in_first]
    assert room.active()


@needs_go
def test_follow_ups_come_one_by_one_after_the_first_solution_and_the_build_waits_for_the_debrief(tmp_path):
    model = ScriptedTaskModel([answered(), answered()])
    room, _ = begun(tmp_path, [summing()], model)
    working_file(tmp_path).write_text(HALF_WRITTEN, encoding="utf-8")
    after_hand_in = texts(room.submit(""))
    assert after_hand_in == [f"{EN.got_solution} What changes for a very long slice?"]
    assert texts(room.hear("I would sum in chunks.", spoken=True)) == ["And for float values?"]
    assert "total := 0" in model.turn_requests[0].model_dump_json()
    ending = texts(room.hear("Kahan summation.", spoken=True))
    assert none_of(("syntax error",), model.turn_requests[1].model_dump_json())
    assert ending[0] == EN.that_is_all
    assert "Сборка: не собирается." in ending[-1]
    assert "main.go" in ending[-1]
    assert any("Build: fails" in fact for fact in model.assess_requests[0].facts)
    assert [item.text for item in model.assess_requests[0].rubric.sections[1].items] == ["What changes for a very long slice?", "And for float values?"]
    assert not room.active()


@needs_go
def test_a_finished_solution_is_reported_as_building(tmp_path):
    model = ScriptedTaskModel([])
    room, _ = begun(tmp_path, [summing().model_copy(update={"follow_ups": ()})], model)
    report = texts(room.submit(DONE))[-1]
    assert "Сдача 1: solution.go. Сборка: собирается." in report


def test_a_spoken_answer_finishes_a_task_about_given_code(tmp_path):
    model = ScriptedTaskModel([answered()])
    room, _ = begun(tmp_path, [reading()], model)
    ending = texts(room.hear("It prints zero.", spoken=True))
    assert ending[0] == EN.that_is_all
    assert "Код не сдан." in ending[-1]
    assert "решена частично" in ending[-1]


def test_a_stuck_candidate_hears_what_the_interviewer_added_on_their_own_and_only_once(tmp_path):
    model = ScriptedTaskModel([turn(Intent.STUCK), turn(Intent.STUCK)])
    room, _ = begun(tmp_path, [summing()], model)
    assert texts(room.hear("Hm, I do not know.", spoken=True)) == ["Think of the slice as read-only."]
    assert texts(room.hear("Still nothing.", spoken=True)) == [EN.take_your_time]


def test_asking_for_the_solution_gets_no_hint_and_asking_to_repeat_gets_the_current_ask(tmp_path):
    model = ScriptedTaskModel([turn(Intent.ASKS_REVEAL), turn(Intent.ASKS_REPEAT)])
    room, _ = begun(tmp_path, [summing()], model)
    assert texts(room.hear("Just tell me the answer.", spoken=False)) == [EN.no_hints]
    assert texts(room.hear("Say the task again.", spoken=False)) == [summing().statement]


def test_when_the_time_is_out_the_working_files_are_taken_as_they_are(tmp_path):
    clock = Clock()
    model = ScriptedTaskModel([])
    room, opening = begun(tmp_path, [summing()], model, clock=clock)
    assert "Время: 9 мин." in opening[-1].text
    working_file(tmp_path).write_text("package main\n", encoding="utf-8")
    clock.advance(10)
    ending = texts(room.hear("Almost there.", spoken=False))
    assert ending[0] == EN.time_is_up
    assert "Время вышло." in ending[-1]
    assert "Сдача 1: main.go." in ending[-1]
    assert model.turn_requests == []


def test_a_short_recording_still_gives_five_minutes_and_the_length_can_be_set(tmp_path):
    short = reading().model_copy(update={"source": reading().source.model_copy(update={"end_seconds": 100})})
    _, opening = begun(tmp_path / "a", [short], ScriptedTaskModel([]))
    assert "Время: 5 мин." in opening[-1].text
    _, opening = begun(tmp_path / "b", [short], ScriptedTaskModel([]), minutes=12)
    assert "Время: 12 мин." in opening[-1].text


def test_a_task_goes_on_after_a_restart(tmp_path):
    room, _ = begun(tmp_path, [summing()], ScriptedTaskModel([asks(0)]))
    list(room.hear("Any packages?", spoken=False))
    again = room_over(tmp_path, [summing()], ScriptedTaskModel([turn(Intent.ASKS_REPEAT)]))
    assert again.active()
    assert again.listening().language == "en"
    assert texts(again.hear("Where were we?", spoken=False)) == [summing().statement]


def test_a_task_that_changed_meanwhile_is_closed_at_the_restart(tmp_path):
    begun(tmp_path, [summing()], ScriptedTaskModel([]))
    changed = summing().model_copy(update={"statement": "Another statement."})
    assert not room_over(tmp_path, [changed], ScriptedTaskModel([])).active()


def test_a_failed_model_call_leaves_no_trace_of_the_turn(tmp_path):
    model = ScriptedTaskModel([ModelFailed("the model did not answer"), working()])
    room, _ = begun(tmp_path, [summing()], model)
    with pytest.raises(ModelFailed):
        list(room.hear("First try.", spoken=False))
    list(room.hear("Second try.", spoken=False))
    assert [said.text for said in model.turn_requests[1].said if said.move is Move.TALK] == ["Second try."]


def test_a_reply_that_does_not_fit_is_asked_once_more_with_the_reason(tmp_path):
    model = ScriptedTaskModel([asks(42), asks(0)])
    room, _ = begun(tmp_path, [summing()], model)
    assert texts(room.hear("Any packages?", spoken=False)) == ["No third-party packages."]
    assert model.turn_requests[1].rejected_because == "record numbers [42] are not in the record"


def test_two_replies_that_do_not_fit_fail_the_turn(tmp_path):
    model = ScriptedTaskModel([turn(Intent.ASKS), turn(Intent.WORKING, record=(0,))])
    room, _ = begun(tmp_path, [summing()], model)
    with pytest.raises(ModelBrokeContract):
        list(room.hear("Any packages?", spoken=False))


def test_the_solution_is_shown_only_after_the_debrief_with_the_link_and_the_time_range(tmp_path):
    model = ScriptedTaskModel([answered()])
    room, _ = begun(tmp_path, [reading()], model)
    assert texts(room.reference()) == ["Решение показывается после разбора: /report."]
    list(room.hear("It prints zero.", spoken=False))
    shown = texts(room.reference())[0]
    assert SECRET_OUTLINE in shown and SECRET_CODE in shown and SECRET_FEEDBACK in shown
    assert "https://" in shown
    assert "0:01:00 – 0:10:00" in shown
    page = task_directory(tmp_path / "tasks", reading()) / SOLUTION_PAGE
    page.parent.mkdir(parents=True)
    page.write_text("made-up page", encoding="utf-8")
    with_the_page = list(room.reference())[0]
    assert with_the_page.text.endswith(f"Файлы:\n{page}") and with_the_page.files == (page,)
    assert with_the_page.in_the_chat.endswith("Файлы решения — ниже.") and str(tmp_path) not in with_the_page.in_the_chat


def test_a_failed_debrief_can_be_repeated(tmp_path):
    model = ScriptedTaskModel([answered()], debriefs=[ModelFailed("the model did not answer")])
    room, _ = begun(tmp_path, [reading()], model)
    assert "повторить разбор: /report" in texts(room.hear("It prints zero.", spoken=False))[-1]
    model.debriefs = None
    assert "Разбор задачи" in texts(room.report())[-1]
    assert "Разбор задачи" in texts(room.report())[-1]
    assert len(model.assess_requests) == 2


def test_tasks_not_tried_yet_come_first_and_then_those_that_went_badly(tmp_path):
    model = ScriptedTaskModel([answered(), answered(), answered()])
    clock = Clock()
    room = room_over(tmp_path, [reading(), reading().model_copy(update={"id": "lc-0003"})], model, clock)
    tried = []
    for _ in range(2):
        clock.advance(1)
        list(room.begin(CODING, None))
        tried.append(room._open.task.id)
        list(room.hear("It prints zero.", spoken=False))
    assert sorted(tried) == ["lc-0002", "lc-0003"]
    last = room._store.last_finished()[1]
    room._store.save_assessment(last.model_copy(update={"reply": last.reply.model_copy(update={"outcome": Outcome.SOLVED})}))
    list(room.begin(CODING, None))
    assert room._open.task.id == tried[0]


def test_a_design_task_opens_with_the_requirements_the_texts_and_the_drawing(tmp_path):
    render = Renderer()
    room, opening = begun(tmp_path, [lockers()], ScriptedTaskModel([]), DESIGN, render=render)
    shown = "\n".join(texts(opening))
    work = tmp_path / "interview" / "work" / "task-session-1"
    assert opening[0].text == lockers().statement
    assert "A courier puts a parcel into a free cell." in shown and "lockers: 10 000" in shown and "POST /cells/{id}/reserve" in shown
    assert opening[-1].files == (work / "given-1.png", work / "given-1.mmd", work / "design.drawio")
    assert render.calls == [("design.drawio", 0, "given-1.png")]
    assert "Mobile app" in (work / "given-1.mmd").read_text(encoding="utf-8")
    assert "Payments are out of scope." not in (work / "design.drawio").read_text(encoding="utf-8")
    assert none_of((*SECRETS, *RECORD_ONLY, *LATER_ASKS), shown)


def test_a_drawing_that_cannot_be_rendered_is_said_and_the_task_goes_on(tmp_path):
    room, opening = begun(tmp_path, [lockers()], ScriptedTaskModel([]), DESIGN, render=Renderer(fails_with="draw.io is not installed"))
    assert "draw.io is not installed" in opening[-1].text
    assert [path.name for path in opening[-1].files] == ["given-1.mmd", "design.drawio"]
    assert room.active()


def test_the_design_turn_request_offers_the_steering_questions_without_what_they_probe(tmp_path):
    model = ScriptedTaskModel([working()])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN)
    list(room.hear("I start with the API.", spoken=True))
    request = model.turn_requests[0]
    assert [question.text for question in request.steering] == ["What happens when two couriers pick one cell?", "How many cells does one locker need?"]
    assert none_of(SECRETS, request.model_dump_json())
    assert any("Mobile app" in part for part in request.given)


def test_the_interviewer_skips_what_the_candidate_covered_and_asks_the_next_question_when_a_part_is_done(tmp_path):
    model = ScriptedTaskModel([working(covered=(0,)), answered(), answered()])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN)
    assert texts(room.hear("Two couriers race, so I take a unique index.", spoken=True)) == [EN.go_on]
    assert texts(room.hear("That is the reservation flow.", spoken=True)) == ["How many cells does one locker need?"]
    ending = texts(room.hear("About forty.", spoken=True))
    assert ending[0] == EN.that_is_all
    report = ending[-1]
    assert f"сам — What happens when two couriers pick one cell? Проверялось: {PROBES[0]}" in report
    assert f"после вопроса — How many cells does one locker need? Проверялось: {PROBES[1]}" in report
    assert "сам: 1, после вопроса: 1, сказал, что не знает: 0, не дошли: 0" in report
    assert "- q-0001 — How is a unique constraint enforced?" in report
    assert [section.name for section in model.assess_requests[0].rubric.sections] == ["phases", "criticism", "numbers", "evaluated", "unasked"]


def test_a_question_the_candidate_already_said_they_cannot_answer_is_not_asked_and_counts_as_not_covered(tmp_path):
    model = ScriptedTaskModel([turn(Intent.WORKING, declined=(0,)), turn(Intent.STUCK), answered()])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN)
    assert texts(room.hear("I do not know what happens when two couriers race.", spoken=True)) == [EN.go_on]
    assert [question.number for question in model.turn_requests[0].steering] == [0, 1]
    assert texts(room.hear("What next?", spoken=True)) == ["How many cells does one locker need?"]
    assert [question.number for question in model.turn_requests[1].steering] == [1]
    report = texts(room.hear("About forty.", spoken=True))[-1]
    assert f"сказал, что не знает — What happens when two couriers pick one cell? Проверялось: {PROBES[0]}" in report
    assert "сам: 0, после вопроса: 1, сказал, что не знает: 1, не дошли: 0" in report
    assert f"It probed: {PROBES[0]} The candidate: said they could not answer it, so it was not asked." in "\n".join(model.assess_requests[0].reference)


def test_a_reply_that_names_one_question_both_answered_and_declined_is_sent_back(tmp_path):
    model = ScriptedTaskModel([turn(Intent.WORKING, covered=(0,), declined=(0,)), working(covered=(0,))])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN)
    list(room.hear("Two couriers race, so I take a unique index.", spoken=True))
    assert model.turn_requests[1].rejected_because == "steering questions [0] are named both answered and declined"


def test_a_stalled_candidate_gets_the_next_steering_question(tmp_path):
    model = ScriptedTaskModel([turn(Intent.STUCK)])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN)
    assert texts(room.hear("I am not sure where to start.", spoken=True)) == ["What happens when two couriers pick one cell?"]


def test_the_interviewer_keeps_the_pace_and_says_once_how_little_time_is_left(tmp_path):
    clock = Clock()
    model = ScriptedTaskModel([working(), working(), working(), working()])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN, clock=clock, minutes=20)
    assert texts(room.hear("Let me think about the API.", spoken=True)) == [EN.go_on]
    clock.advance(6)
    assert texts(room.hear("More about the API.", spoken=True)) == [f"{EN.lets_move_on} What happens when two couriers pick one cell?"]
    clock.advance(10)
    assert texts(room.hear("Still on the first question.", spoken=True)) == [f"{EN.minutes_left.format(4)} {EN.lets_move_on} How many cells does one locker need?"]
    assert texts(room.hear("Forty cells.", spoken=True)) == [EN.go_on]


def test_a_handed_in_diagram_is_read_as_text_and_a_picture_is_refused(tmp_path):
    model = ScriptedTaskModel([working()])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN)
    chart = tmp_path / "mine.mmd"
    chart.write_text("flowchart LR\n  courier --> gateway\n", encoding="utf-8")
    assert texts(room.submit(str(chart))) == [EN.got_diagram]
    photo = tmp_path / "board.png"
    photo.write_bytes(b"\x89PNG\r\n\x1a\n\xff")
    assert "Не принято" in texts(room.submit(str(photo)))[0]
    assert texts(room.submit("")) == [EN.nothing_handed_in]
    list(room.hear("That is my diagram.", spoken=True))
    handed_in = [said.text for said in model.turn_requests[0].said if said.move is Move.HAND_IN]
    assert handed_in == ["mine.mmd:\nflowchart LR\n  courier --> gateway"]


def test_the_drawing_of_the_session_is_handed_in_once_it_has_changed(tmp_path):
    room, _ = begun(tmp_path, [lockers()], ScriptedTaskModel([]), DESIGN)
    drawing = tmp_path / "interview" / "work" / "task-session-1" / "design.drawio"
    drawing.write_text(drawing.read_text(encoding="utf-8").replace("Рисуйте здесь.", "Gateway in front of the reservation service"), encoding="utf-8")
    assert texts(room.submit("")) == [EN.got_diagram]
    assert "Gateway in front of the reservation service" in room._open.state.said[-2].text


def test_the_recorded_design_is_shown_on_request_after_the_debrief(tmp_path):
    model = ScriptedTaskModel([answered(covered=(0, 1))])
    room, _ = begun(tmp_path, [lockers()], model, DESIGN)
    list(room.hear("Everything is covered.", spoken=True))
    shown = texts(room.reference())[0]
    assert SECRET_DESIGN in shown and CRITICISM in shown
    assert "0:01:00 – 0:10:00" in shown


def test_a_question_the_statement_already_answers_is_sent_back_to_the_statement_and_is_no_assumption(tmp_path):
    model = ScriptedTaskModel([turn(Intent.ASKS_GIVEN), answered()])
    room, _ = begun(tmp_path, [reading()], model)
    assert texts(room.hear("Do I have to say what it prints?", spoken=False)) == [EN.in_the_statement]
    report = texts(room.hear("It prints zero.", spoken=False))[-1]
    assert "Допущения, которые остались за тобой" not in report


def test_the_debrief_shows_an_unasked_clarification_with_the_question_it_answered(tmp_path):
    model = ScriptedTaskModel([answered()])
    room, _ = begun(tmp_path, [reading()], model)
    report = texts(room.hear("It prints zero.", spoken=False))[-1]
    assert "- May the slice be nil? — Yes, then the sum is zero." in report
    assert "- Think of the slice as read-only." in report
    assert "- No third-party packages." in report


def test_what_the_statement_already_says_is_neither_counted_nor_listed_as_not_asked(tmp_path):
    model = ScriptedTaskModel([asks(1), answered()], debriefs=[lambda request: fitting(request, already_given=(0, 2))])
    room, _ = begun(tmp_path, [reading()], model)
    list(room.hear("May the slice be nil?", spoken=False))
    report = texts(room.hear("It prints zero.", spoken=False))[-1]
    unasked = model.assess_requests[0].rubric.sections[-1]
    assert (unasked.name, unasked.marks) == ("unasked", ("already given", "worth asking"))
    assert [item.text for item in unasked.items] == [
        "Constraint: No third-party packages.",
        "The interviewer added without being asked: Think of the slice as read-only.",
        "Example: given [1 2 3] expected 6",
    ]
    assert "Уточнений из записи, которых нет в условии: спрошено 1 из 2." in report
    assert "- Think of the slice as read-only." in report
    assert "No third-party packages." not in report.split("Уточнений из записи")[1]
    assert "Example. Given" not in report
    assert "remark on unasked" not in report


def test_an_assumption_of_whoever_composed_the_task_is_never_listed_as_a_clarification_from_the_recording(tmp_path):
    task = reading()
    sufficiency = task.validation.sufficiency.model_copy(update={"assumptions": ("The text never says. I assumed the slice fits in memory.",)})
    task = task.model_copy(update={"validation": task.validation.model_copy(update={"sufficiency": sufficiency})})
    model = ScriptedTaskModel([asks(4), asks(1), answered()], debriefs=[lambda request: fitting(request, already_given=())])
    room, _ = begun(tmp_path, [task], model)
    assert texts(room.hear("Does it fit in memory?", spoken=False)) == ["The text never says. I assumed the slice fits in memory."]
    list(room.hear("May the slice be nil?", spoken=False))
    report = texts(room.hear("It prints zero.", spoken=False))[-1]
    unasked = model.assess_requests[0].rubric.sections[-1]
    assert not any("assumed" in item.text for item in unasked.items) and len(unasked.items) == 3
    assert "Уточнений из записи, которых нет в условии: спрошено 1 из 4." in report
    assert "I assumed" not in report.split("Уточнений из записи")[1]

import json

import pytest
from test_interview_claude import Cli, option
from test_interview_tasks_room import DESIGN, SECRETS, begun, named, none_of
from test_interview_tasks_support import EVALUATED, PROBES, SECRET_DESIGN, SECRET_OUTLINE, lockers, reading, summing

from content_scraper.interview.claude import ASSESS_EFFORT, ASSESS_MODEL, TURN_EFFORT, TURN_MODEL, ClaudeCodeInterviewer
from content_scraper.interview.taskclaude import TASK_ASSESS_PROMPT, TASK_TURN_PROMPT
from content_scraper.interview.taskphrases import TASK_PHRASES
from content_scraper.interview.taskrecords import Outcome

WORKING = {"intent": "working", "record": [], "assumption": None, "covered": [], "declined": []}
ANSWERED = {"intent": "answered", "record": [], "assumption": None, "covered": [0, 1], "declined": []}
CODING_DEBRIEF = {
    "marks": {
        "evaluated": {"0": {"mark": "partly", "remark": "Пустой вход ты не назвал."}},
        "unasked": {str(number): {"mark": "worth asking" if number == 1 else "already given", "remark": "—"} for number in range(4)},
    },
    "remarks": {name: f"про {name}" for name in ("delivered", "correctness", "complexity", "edge_cases", "clarifying", "communication")},
    "outcome": "not solved",
    "summary": "Ответ не сошёлся с записью.",
}


@pytest.fixture
def cli(tmp_path) -> Cli:
    home = tmp_path / "cli"
    home.mkdir()
    return Cli(home)


def test_a_task_turn_goes_to_the_quick_model_and_carries_no_solution(cli, tmp_path):
    cli.will_return({"intent": "asks", "record": [1], "assumption": None, "covered": [], "declined": []})
    room, _ = begun(tmp_path, [summing()], ClaudeCodeInterviewer(cli.executable), named("lc-0001"))
    said = [out.text for out in room.hear("May the slice be nil?", spoken=True)]
    assert said == ["Yes, then the sum is zero."]
    call = cli.call()
    assert (option(call, "--model"), option(call, "--effort")) == (TURN_MODEL, TURN_EFFORT)
    assert option(call, "--system-prompt") == TASK_TURN_PROMPT
    schema = json.loads(option(call, "--json-schema"))
    assert schema["properties"]["record"]["items"]["enum"] == [0, 1, 2, 3]
    assert schema["properties"]["covered"] == {"type": "array", "maxItems": 0}
    assert "Kind: live coding, the task is to implement code" in call["stdin"]
    assert "0. Constraint: No third-party packages." in call["stdin"]
    assert "Candidate (talk, spoken): May the slice be nil?" in call["stdin"]
    assert "func sum(values []int) int" in call["stdin"]
    assert none_of(SECRETS, call["stdin"])
    assert none_of(SECRETS, option(call, "--json-schema"))


def test_a_design_turn_offers_the_steering_questions_by_number(cli, tmp_path):
    cli.will_return(WORKING)
    room, _ = begun(tmp_path, [lockers()], ClaudeCodeInterviewer(cli.executable), DESIGN)
    assert [out.text for out in room.hear("I start with the API.", spoken=False)] == [TASK_PHRASES["en"].go_on]
    call = cli.call()
    assert json.loads(option(call, "--json-schema"))["properties"]["covered"]["items"]["enum"] == [0, 1]
    assert "Kind: system design\n" in call["stdin"]
    assert "1. How many cells does one locker need?" in call["stdin"]
    assert none_of(SECRETS, call["stdin"])


def test_the_turn_prompt_keeps_the_model_from_judging_and_from_answering_on_its_own():
    assert "never judge whether the candidate is right" in TASK_TURN_PROMPT
    assert "Never answer from what you know about the problem yourself." in TASK_TURN_PROMPT
    assert "You are not shown the solution" in TASK_TURN_PROMPT


def test_the_task_debrief_goes_to_the_stronger_model_with_the_reference_and_the_facts(cli, tmp_path):
    cli.will_return({"intent": "answered", "record": [], "assumption": None, "covered": [], "declined": []}, CODING_DEBRIEF)
    room, _ = begun(tmp_path, [reading()], ClaudeCodeInterviewer(cli.executable), named("lc-0002"))
    report = [out.text for out in room.hear("It prints zero.", spoken=False)][-1]
    assert "Итог: не решена. Ответ не сошёлся с записью." in report
    assert f"± {EVALUATED} — частично. Пустой вход ты не назвал." in report
    assert "Корректность: про correctness" in report
    call = cli.call(1)
    assert (option(call, "--model"), option(call, "--effort")) == (ASSESS_MODEL, ASSESS_EFFORT)
    assert option(call, "--system-prompt") == TASK_ASSESS_PROMPT
    assert SECRET_OUTLINE in call["stdin"]
    assert "No code was handed in." in call["stdin"]
    assert "Section unasked, marks: already given, worth asking\n0. Constraint: No third-party packages." in call["stdin"]
    assert "Уточнений из записи, которых нет в условии: спрошено 0 из 1." in report
    assert "- May the slice be nil? — Yes, then the sum is zero." in report
    assert "No third-party packages." not in report
    assert f"Section evaluated, marks: shown, partly, missing\n0. {EVALUATED}" in call["stdin"]
    assert room._store.last_outcomes() == {"lc-0002": Outcome.NOT_SOLVED}


def test_the_design_debrief_names_every_section_and_how_each_steering_question_was_reached(cli, tmp_path):
    marks = {
        "phases": {"0": {"mark": "covered", "remark": "Требования ты уточнил."}},
        "criticism": {"0": {"mark": "repeated", "remark": "Про отключённый постамат ты тоже не сказал."}},
        "numbers": {"0": {"mark": "ignored", "remark": "Число постаматов в расчёт не вошло."}},
        "evaluated": {"0": {"mark": "shown", "remark": "Гонку закрыл уникальным индексом."}},
        "unasked": {"0": {"mark": "already given", "remark": "—"}},
    }
    debrief = {"marks": marks, "remarks": {"clarifying": "Не уточнял.", "communication": "Говорил по порядку."}, "outcome": "partly", "summary": "Считай нагрузку."}
    cli.will_return(ANSWERED, debrief)
    room, _ = begun(tmp_path, [lockers()], ClaudeCodeInterviewer(cli.executable), DESIGN)
    report = [out.text for out in room.hear("Everything is covered.", spoken=False)][-1]
    assert "− No plan for a locker that is offline. — повторил ту же ошибку. Про отключённый постамат ты тоже не сказал." in report
    assert "− lockers: 10 000 — не использована." in report
    call = cli.call(1)
    schema = json.loads(option(call, "--json-schema"))
    assert schema["properties"]["marks"]["required"] == ["phases", "criticism", "numbers", "evaluated", "unasked"]
    assert schema["properties"]["marks"]["properties"]["criticism"]["properties"]["0"]["properties"]["mark"]["enum"] == ["avoided", "not reached", "repeated"]
    assert SECRET_DESIGN in call["stdin"]
    assert f"It probed: {PROBES[0]} The candidate: reached alone." in call["stdin"]


def test_marks_under_something_that_is_not_an_item_number_are_refused(cli, tmp_path):
    broken = CODING_DEBRIEF | {"marks": CODING_DEBRIEF["marks"] | {"evaluated": {"first": {"mark": "shown", "remark": "…"}}}}
    cli.will_return({"intent": "answered", "record": [], "assumption": None, "covered": [], "declined": []}, broken)
    room, _ = begun(tmp_path, [reading()], ClaudeCodeInterviewer(cli.executable), named("lc-0002"))
    assert "Что не сошлось: task debrief: section evaluated has marks under ['first']" in [out.text for out in room.hear("It prints zero.", spoken=False)][-1]
    assert room._store.last_outcomes() == {"lc-0002": None}


def test_the_debrief_prompt_is_in_russian_for_the_candidate_and_takes_the_build_as_a_fact():
    assert "in Russian, to the candidate as «ты»" in TASK_ASSESS_PROMPT
    assert "code that does not build is not a working solution" in TASK_ASSESS_PROMPT
    assert "Nothing else was executed" in TASK_ASSESS_PROMPT

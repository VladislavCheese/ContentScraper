import pytest
from test_tasks_files import with_frames
from test_tasks_pipeline import builder, work
from test_tasks_support import GENERATED_AT, NO_FINDINGS, SOLVED, ScriptedModel, coding_reply, coding_task, design_task

from content_scraper.tasks.__main__ import validated
from content_scraper.tasks.files import store

from content_scraper.tasks.contract import TASKS_FILE, Clarification, Example, FollowUp, Note, Place, RaisedBy, Withheld, load_tasks
from content_scraper.tasks.giveaways import ROUNDS, UnknownItem, giveaway_problems, giveaways, noted_before_attempt, noted_giveaways, shown_before_attempt, without_any_giveaway, without_giveaways, without_noted_giveaways
from content_scraper.tasks.render import coding_solution_page, coding_task_page

TELLING = "The second message was not printed. Why?"
REVEALED = "that the second message is not printed"


def telling_task():
    return coding_task().model_copy(update={"follow_ups": (FollowUp(request=TELLING, at_seconds=90), FollowUp(request="What else matters?", at_seconds=95))})


def found(**changes: object) -> dict:
    return {"giveaways": [{"place": "follow-up", "number": 1, "gives_away": REVEALED, "kept": "Why did it end this way?"} | changes]}


def test_everything_read_before_the_attempt_is_numbered_by_place():
    task = telling_task()

    items = shown_before_attempt(task)

    assert [(item.place, item.number) for item in items if item.place is Place.FOLLOW_UP] == [(Place.FOLLOW_UP, 1), (Place.FOLLOW_UP, 2)]
    assert items[0].place is Place.STATEMENT and items[0].text == task.statement
    assert Place.CLARIFICATION in {item.place for item in shown_before_attempt(design_task())}


def test_the_checker_reads_the_expected_answer_and_the_numbered_items():
    model = ScriptedModel({"giveaways": [found()]})

    giveaways(model, "lc-0001", telling_task())

    request = model.asked[0].request
    assert f"follow-up 1: {TELLING}" in request
    assert telling_task().solution.outline in request


def test_a_follow_up_that_tells_the_result_keeps_its_question_and_the_rest_goes_behind_the_solution():
    task = telling_task()
    cleaned, withheld = without_giveaways(task, giveaways(ScriptedModel({"giveaways": [found()]}), "lc-0001", task))

    assert [item.request for item in cleaned.follow_ups] == ["Why did it end this way?", "What else matters?"]
    assert cleaned.follow_ups[0].at_seconds == 90
    assert withheld == (Withheld(place=Place.FOLLOW_UP, said=TELLING, gives_away=REVEALED),)


def test_an_item_that_is_nothing_but_the_result_is_taken_out():
    spoiled = Clarification(raised_by=RaisedBy.INTERVIEWER, question=None, answer="It prints 5 five times.", at_seconds=70)
    task = coding_task().model_copy(update={"clarifications": (spoiled,)})
    reply = {"giveaways": [{"place": "clarification", "number": 1, "gives_away": "the output", "kept": ""}]}

    cleaned, withheld = without_giveaways(task, giveaways(ScriptedModel({"giveaways": [reply]}), "lc-0001", task))

    assert cleaned.clarifications == ()
    assert withheld[0].said == "It prints 5 five times."


def test_a_giveaway_in_an_item_the_task_does_not_have_is_refused():
    with pytest.raises(UnknownItem, match="follow-up 7"):
        giveaways(ScriptedModel({"giveaways": [found(number=7)]}), "lc-0001", telling_task())


def test_the_statement_cannot_be_taken_out_whole():
    reply = {"giveaways": [{"place": "statement", "number": 1, "gives_away": "the output", "kept": " "}]}

    with pytest.raises(UnknownItem, match="statement"):
        giveaways(ScriptedModel({"giveaways": [reply]}), "lc-0001", telling_task())


def test_a_built_task_shows_the_solver_and_the_owner_the_cleaned_wording(tmp_path):
    composed = coding_reply(follow_ups=[{"request": TELLING, "at_seconds": 40}])
    again = {"giveaways": [{"place": "follow-up", "number": 1, "gives_away": "that it ended", "kept": "Why?"}]}
    model = ScriptedModel({"compose": [composed], "audit": [NO_FINDINGS], "giveaways": [found(), again, {"giveaways": []}], "solve": [SOLVED], "link": [{"card_ids": []}]})

    task = builder(tmp_path, model).build(work(tmp_path))

    assert model.stages() == ["compose", "audit", "giveaways", "giveaways", "giveaways", "solve", "link", "notes"]
    assert "follow-up 1: Why did it end this way?" in model.asked[3].request
    assert TELLING not in model.asked[5].request and "Why did it end this way?" not in model.asked[5].request
    assert [item.request for item in task.follow_ups] == ["Why?"]
    assert task.withheld == (
        Withheld(place=Place.FOLLOW_UP, said=TELLING, gives_away=REVEALED),
        Withheld(place=Place.FOLLOW_UP, said="Why did it end this way?", gives_away="that it ended"),
    )
    assert TELLING not in coding_task_page(task)
    assert f"- Продолжение: {TELLING}" in coding_solution_page(task)


def test_validate_names_every_item_that_still_tells_the_result():
    task = telling_task()

    assert giveaway_problems(ScriptedModel({"giveaways": [found()]}), task) == [f"follow-up 1 tells the result ({REVEALED}): {TELLING}"]
    assert giveaway_problems(ScriptedModel({"giveaways": [{"giveaways": []}]}), task) == []


def test_the_validate_command_reports_a_task_whose_wording_tells_the_result(tmp_path, capsys):
    store(tmp_path, [with_frames(tmp_path, telling_task())], True, GENERATED_AT)
    stored = load_tasks(tmp_path / TASKS_FILE)

    assert validated(tmp_path, stored, False, ScriptedModel({"giveaways": [found()]})) == 1
    assert f"    follow-up 1 tells the result ({REVEALED}): {TELLING}" in capsys.readouterr().out
    assert validated(tmp_path, stored, False, ScriptedModel({"giveaways": [{"giveaways": []}]})) == 0


def test_the_check_stops_after_a_few_rounds_when_the_checker_never_agrees():
    task = telling_task()
    model = ScriptedModel({"giveaways": lambda question: found()})

    cleaned, withheld = without_any_giveaway(model, "lc-0001", task)

    assert len(model.asked) == ROUNDS == len(withheld)
    assert cleaned.follow_ups[0].request == "Why did it end this way?"


RESTORED = "The words «when the second message is not printed» in the question about the fix: speech has only «how do we fix it»."
ASSUMED = "What did the third run print? I took it that the second message is missing."
RESTORED_KEPT = "The wording of the question about the fix: speech has only «how do we fix it»."


def noted_task():
    task = telling_task()
    sufficiency = task.validation.sufficiency.model_copy(update={"assumptions": (ASSUMED,)})
    return task.model_copy(
        update={
            "inferred": (RESTORED, "The order of the variants."),
            "unrecovered": ("The code of the second variant.",),
            "examples": (Example(given="run it", expected="one message"),),
            "validation": task.validation.model_copy(update={"sufficiency": sufficiency}),
        }
    )


def noted(*findings: dict) -> dict:
    return {"giveaways": list(findings)}


RESTORED_FOUND = {"place": "restored from context", "number": 1, "gives_away": REVEALED, "kept": RESTORED_KEPT}
ASSUMED_FOUND = {"place": "solver's assumption", "number": 1, "gives_away": REVEALED, "kept": "What did the third run print?"}


def test_every_other_line_read_before_the_attempt_is_numbered_too():
    items = {(item.place, item.number): item.text for item in noted_before_attempt(noted_task())}

    assert items == {
        (Note.TITLE, 1): "Sum of a slice",
        (Note.EXAMPLE, 1): "run it → one message",
        (Note.UNRECOVERED, 1): "The code of the second variant.",
        (Note.INFERRED, 1): RESTORED,
        (Note.INFERRED, 2): "The order of the variants.",
        (Note.ASSUMPTION, 1): ASSUMED,
    }
    design = {item.place for item in noted_before_attempt(design_task())}
    assert {Note.TITLE, Note.NUMBER} <= design and Note.EXAMPLE not in design


def test_a_note_that_tells_the_result_keeps_its_honest_part_and_the_rest_goes_behind_the_solution():
    task = noted_task()
    model = ScriptedModel({"notes": [noted(RESTORED_FOUND, ASSUMED_FOUND)]})

    cleaned, withheld = without_noted_giveaways(task, noted_giveaways(model, "lc-0001", task))

    assert f"restored from context 1: {RESTORED}" in model.asked[0].request and task.solution.outline in model.asked[0].request
    assert cleaned.inferred == (RESTORED_KEPT, "The order of the variants.")
    assert cleaned.validation.sufficiency.assumptions == ("What did the third run print?",)
    assert withheld == (Withheld(place=Note.INFERRED, said=RESTORED, gives_away=REVEALED), Withheld(place=Note.ASSUMPTION, said=ASSUMED, gives_away=REVEALED))
    page = coding_task_page(cleaned)
    assert "second message" not in page.replace(TELLING, "") and RESTORED_KEPT in page


def test_an_example_that_is_the_answer_is_taken_out_whole_and_the_title_is_never_left_empty():
    task = noted_task()
    example = {"place": "example", "number": 1, "gives_away": "the output", "kept": "run it"}

    cleaned, withheld = without_noted_giveaways(task, noted_giveaways(ScriptedModel({"notes": [noted(example)]}), "lc-0001", task))

    assert cleaned.examples == () and withheld[0].said == "run it → one message"
    with pytest.raises(UnknownItem, match="title"):
        noted_giveaways(ScriptedModel({"notes": [noted({"place": "title", "number": 1, "gives_away": "the fix", "kept": ""})]}), "lc-0001", task)


def test_a_built_task_has_its_notes_cleaned_after_the_solver_and_keeps_the_original_behind_the_solution(tmp_path):
    assumed = SOLVED | {"verdict": "sufficient with assumptions", "assumptions": [ASSUMED]}
    model = ScriptedModel(
        {"compose": [coding_reply()], "audit": [NO_FINDINGS], "solve": [assumed, assumed], "revise": [{"task": coding_reply(), "resolutions": [{"finding": "A solver assumed", "applied": False, "reason": "not in the recording"}]}], "link": [{"card_ids": []}], "notes": [noted(ASSUMED_FOUND), noted()]}
    )

    task = builder(tmp_path, model).build(work(tmp_path))

    assert model.stages() == ["compose", "audit", "giveaways", "solve", "revise", "giveaways", "solve", "link", "notes", "notes"]
    assert task.validation.sufficiency.assumptions == ("What did the third run print?",)
    assert task.withheld == (Withheld(place=Note.ASSUMPTION, said=ASSUMED, gives_away=REVEALED),)
    assert ASSUMED not in coding_task_page(task) and f"- Допущение проверяющего: {ASSUMED}" in coding_solution_page(task)


def test_validate_names_a_note_that_still_tells_the_result():
    model = ScriptedModel({"notes": [noted(RESTORED_FOUND)]})

    assert giveaway_problems(model, noted_task()) == [f"restored from context 1 tells the result ({REVEALED}): {RESTORED}"]

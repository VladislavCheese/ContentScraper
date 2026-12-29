import pytest
from test_tasks_files import with_frames
from test_tasks_pipeline import builder, work
from test_tasks_support import GENERATED_AT, NO_FINDINGS, SOLVED, ScriptedModel, coding_reply, coding_task, design_task

from content_scraper.tasks.__main__ import validated
from content_scraper.tasks.files import store

from content_scraper.tasks.contract import TASKS_FILE, Clarification, FollowUp, Place, RaisedBy, Withheld, load_tasks
from content_scraper.tasks.giveaways import ROUNDS, UnknownItem, giveaway_problems, giveaways, shown_before_attempt, without_any_giveaway, without_giveaways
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

    assert model.stages() == ["compose", "audit", "giveaways", "giveaways", "giveaways", "solve", "link"]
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

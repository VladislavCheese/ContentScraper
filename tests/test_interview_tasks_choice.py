import random
from datetime import timedelta

import pytest
from test_interview_support import STARTED_AT
from test_tasks_support import GENERATED_AT, coding_task, design_task

from content_scraper.interview.taskrecords import Outcome, Rubric, TaskAssessment, TaskAssessReply, TaskKind, TaskSessionState
from content_scraper.interview.taskselection import NoTasks, Wanted, fingerprint, matching, pick
from content_scraper.interview.taskstore import TaskStore
from content_scraper.tasks.contract import TASKS_VERSION, CodingForm, TaskFile


def bank() -> TaskFile:
    reading = coding_task("lc-0002").model_copy(update={"form": CodingForm.READ, "language": "ru"})
    query = coding_task("lc-0003").model_copy(update={"programming_language": "SQL"})
    return TaskFile(version=TASKS_VERSION, generated_at=GENERATED_AT, coding=(coding_task("lc-0001"), reading, query), design=(design_task("sd-0001"),))


def any_coding(**narrowed) -> Wanted:
    return Wanted(**({"kind": TaskKind.CODING, "task_id": None, "form": None, "programming_language": None, "language": None} | narrowed))


def session(session_id: str, task_id: str, minutes: int, finished: bool = True) -> TaskSessionState:
    started = STARTED_AT + timedelta(minutes=minutes)
    return TaskSessionState(
        session_id=session_id,
        kind=TaskKind.CODING,
        task_id=task_id,
        fingerprint="f",
        language="en",
        started_at=started,
        deadline=started + timedelta(minutes=5),
        workspace="",
        said=[],
        told=[],
        assumptions=[],
        follow_ups_asked=0,
        steering_prompted=[],
        steering_alone=[],
        hand_ins=[],
        pace_warned=False,
        timed_out=False,
        finished_at=started + timedelta(minutes=1) if finished else None,
    )


def debrief(session_id: str, outcome: Outcome) -> TaskAssessment:
    reply = TaskAssessReply(marks={}, remarks={}, outcome=outcome, summary="A synthetic debrief.")
    return TaskAssessment(session_id=session_id, rubric=Rubric(sections=(), remarks=()), reply=reply)


def ids(tasks) -> list[str]:
    return [task.id for task in tasks]


def test_tasks_are_narrowed_by_form_programming_language_and_language():
    assert ids(matching(bank(), any_coding())) == ["lc-0001", "lc-0002", "lc-0003"]
    assert ids(matching(bank(), any_coding(form=CodingForm.READ))) == ["lc-0002"]
    assert ids(matching(bank(), any_coding(programming_language="sql"))) == ["lc-0003"]
    assert ids(matching(bank(), any_coding(language="ru"))) == ["lc-0002"]
    assert ids(matching(bank(), any_coding(kind=TaskKind.SYSDESIGN))) == ["sd-0001"]


def test_a_task_named_by_id_is_taken_whatever_the_other_filters_say():
    assert pick(bank(), any_coding(task_id="lc-0003", language="ru"), {}, random.Random(1)).id == "lc-0003"


def test_a_design_task_cannot_be_named_for_live_coding():
    with pytest.raises(NoTasks):
        pick(bank(), any_coding(task_id="sd-0001"), {}, random.Random(1))


def test_untried_tasks_come_first():
    outcomes = {"lc-0001": Outcome.NOT_SOLVED, "lc-0003": Outcome.PARTLY}
    assert {pick(bank(), any_coding(), outcomes, random.Random(seed)).id for seed in range(20)} == {"lc-0002"}


def test_then_come_the_tasks_that_went_worst():
    outcomes = {"lc-0001": Outcome.SOLVED, "lc-0002": Outcome.PARTLY, "lc-0003": None}
    assert {pick(bank(), any_coding(), outcomes, random.Random(seed)).id for seed in range(20)} == {"lc-0003"}
    outcomes["lc-0003"] = Outcome.SOLVED
    assert {pick(bank(), any_coding(), outcomes, random.Random(seed)).id for seed in range(20)} == {"lc-0002"}


def test_a_changed_task_has_another_fingerprint():
    assert fingerprint(coding_task()) == fingerprint(coding_task())
    assert fingerprint(coding_task()) != fingerprint(coding_task().model_copy(update={"statement": "Another statement."}))


def test_the_store_keeps_the_last_outcome_of_every_tried_task(tmp_path):
    store = TaskStore(tmp_path / "sessions.sqlite")
    store.save_state(session("s1", "lc-0001", 0))
    store.save_assessment(debrief("s1", Outcome.NOT_SOLVED))
    store.save_state(session("s2", "lc-0001", 10))
    store.save_assessment(debrief("s2", Outcome.SOLVED))
    store.save_state(session("s3", "lc-0002", 20))
    store.save_state(session("s4", "lc-0003", 30, finished=False))
    assert store.last_outcomes() == {"lc-0001": Outcome.SOLVED, "lc-0002": None}
    assert store.unfinished().session_id == "s4"
    state, assessment = store.last_finished()
    assert (state.session_id, assessment) == ("s3", None)
    store.close()
    again = TaskStore(tmp_path / "sessions.sqlite")
    assert again.last_outcomes() == {"lc-0001": Outcome.SOLVED, "lc-0002": None}

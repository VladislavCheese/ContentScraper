from datetime import date

import pytest
from pydantic import ValidationError

from content_scraper.cards import Outcome
from content_scraper.tasks.contract import (
    TASKS_VERSION,
    Arrow,
    Clarification,
    Diagram,
    Edge,
    Node,
    NodeKind,
    RaisedBy,
    Source,
    State,
    TaskFile,
    load_tasks,
    save_tasks,
)
from test_tasks_support import GENERATED_AT, coding_task, design_task


def test_a_task_file_survives_saving_and_loading(tmp_path):
    path = tmp_path / "tasks.json"

    save_tasks(path, (coding_task(),), (design_task(),), GENERATED_AT)

    stored = load_tasks(path)
    assert stored.version == TASKS_VERSION
    assert stored.coding == (coding_task(),)
    assert stored.design == (design_task(),)


def test_a_task_file_of_another_version_is_refused():
    with pytest.raises(ValidationError, match="version 7"):
        TaskFile(version=7, generated_at=GENERATED_AT, coding=(), design=())


def test_two_tasks_cannot_share_an_id():
    with pytest.raises(ValidationError, match="repeats a task id"):
        TaskFile(version=TASKS_VERSION, generated_at=GENERATED_AT, coding=(coding_task(), coding_task()), design=())


def test_an_incomplete_task_says_what_is_missing():
    with pytest.raises(ValidationError, match="without saying what is missing"):
        type(coding_task()).model_validate(coding_task().model_dump() | {"state": "incomplete"})


def test_a_complete_task_lists_nothing_missing():
    with pytest.raises(ValidationError, match="lists missing information"):
        type(coding_task()).model_validate(coding_task().model_dump() | {"missing": ("the starting file",)})


def test_a_task_with_missing_information_is_incomplete():
    assert coding_task(missing=("the second half of the file",)).state is State.INCOMPLETE


def test_a_coding_id_cannot_name_a_design_task():
    with pytest.raises(ValidationError):
        type(design_task()).model_validate(design_task().model_dump() | {"id": "lc-0001"})


def test_a_clarification_by_the_candidate_carries_the_question():
    with pytest.raises(ValidationError, match="carries the question"):
        Clarification(raised_by=RaisedBy.CANDIDATE, question=None, answer="Yes.", at_seconds=5)


def test_a_condition_added_by_the_interviewer_needs_no_question():
    added = Clarification(raised_by=RaisedBy.INTERVIEWER, question=None, answer="Memory is limited to 1 GB.", at_seconds=5)

    assert added.question is None


def test_an_edge_cannot_leave_the_diagram():
    with pytest.raises(ValidationError, match="leaves the diagram"):
        Diagram(
            title="Board",
            frame="frames/t00001.jpg",
            at_seconds=1,
            groups=(),
            nodes=(Node(id="api", label="API", kind=NodeKind.SERVICE, group=None, x=0.5, y=0.5),),
            edges=(Edge(source="api", target="db", label="", arrow=Arrow.FORWARD),),
            texts=(),
        )


def test_a_node_cannot_sit_in_an_unknown_group():
    with pytest.raises(ValidationError, match="not in the diagram"):
        Diagram(
            title="Board",
            frame="frames/t00001.jpg",
            at_seconds=1,
            groups=(),
            nodes=(Node(id="api", label="API", kind=NodeKind.SERVICE, group="zone", x=0.5, y=0.5),),
            edges=(),
            texts=(),
        )


def test_a_task_ends_after_it_starts():
    with pytest.raises(ValidationError, match="ends after it starts"):
        Source(
            post_id="p",
            media_id="m",
            published_on=date(2026, 5, 1),
            title="t",
            url="u",
            company=None,
            stage=None,
            outcome=Outcome.UNKNOWN,
            start_seconds=50,
            end_seconds=50,
        )

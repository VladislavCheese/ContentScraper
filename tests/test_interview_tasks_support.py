import random
from pathlib import Path

from test_interview_support import Clock
from test_tasks_support import GENERATED_AT, GO_PROGRAM, coding_task, design_task

from content_scraper.interview.taskrecords import (
    Intent,
    Mark,
    Outcome,
    TaskAssessReply,
    TaskAssessRequest,
    TaskTurnReply,
    TaskTurnRequest,
)
from content_scraper.interview.taskroom import RenderFailed, TaskRoom
from content_scraper.interview.taskstore import TaskStore
from content_scraper.tasks.contract import (
    Clarification,
    CodeFile,
    CodingForm,
    Example,
    FollowUp,
    RaisedBy,
    Steering,
    save_tasks,
)

SECRET_OUTLINE = "SECRET-OUTLINE"
SECRET_DESIGN = "SECRET-DESIGN"
SECRET_CODE = "SECRET-FINAL-CODE"
SECRET_FEEDBACK = "SECRET-FEEDBACK"
EVALUATED = "Handling of the empty input"
PROBES = ("SECRET-PROBE concurrency control", "SECRET-PROBE capacity planning")
CRITICISM = "No plan for a locker that is offline."
DONE = GO_PROGRAM.replace("return 0", "total := 0\n\tfor _, value := range values {\n\t\ttotal += value\n\t}\n\treturn total")
HALF_WRITTEN = GO_PROGRAM.replace("return 0", "total := 0\n\tfor _, value := range values {\n\treturn total")
CARD_QUESTIONS = {"q-0001": "How is a unique constraint enforced?"}


def summing() -> object:
    task = coding_task()
    solution = task.solution.model_copy(
        update={"final_code": (CodeFile(path="main.go", language="Go", content=f"// {SECRET_CODE}\n{DONE}", frame=None),), "feedback": (SECRET_FEEDBACK,)}
    )
    return task.model_copy(
        update={
            "clarifications": (
                *task.clarifications,
                Clarification(raised_by=RaisedBy.INTERVIEWER, question=None, answer="Think of the slice as read-only.", at_seconds=95),
            ),
            "examples": (Example(given="[1 2 3]", expected="6"),),
            "follow_ups": (FollowUp(request="What changes for a very long slice?", at_seconds=300), FollowUp(request="And for float values?", at_seconds=400)),
            "solution": solution,
        }
    )


def reading() -> object:
    return summing().model_copy(update={"id": "lc-0002", "form": CodingForm.READ, "statement": "What will this program print?", "follow_ups": ()})


def lockers() -> object:
    task = design_task()
    steering = (
        Steering(at_seconds=200, question="What happens when two couriers pick one cell?", probes=PROBES[0]),
        Steering(at_seconds=300, question="How many cells does one locker need?", probes=PROBES[1]),
    )
    return task.model_copy(update={"steering": steering})


class ScriptedTaskModel:
    def __init__(self, turns: list[TaskTurnReply | Exception], debriefs: list[TaskAssessReply | Exception] | None = None):
        self.turns = list(turns)
        self.debriefs = debriefs
        self.turn_requests: list[TaskTurnRequest] = []
        self.assess_requests: list[TaskAssessRequest] = []

    def task_turn(self, request: TaskTurnRequest) -> TaskTurnReply:
        self.turn_requests.append(request)
        reply = self.turns.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def task_assess(self, request: TaskAssessRequest) -> TaskAssessReply:
        self.assess_requests.append(request)
        if self.debriefs is None:
            return fitting(request)
        reply = self.debriefs.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(request) if callable(reply) else reply


def fitting(request: TaskAssessRequest, outcome: Outcome = Outcome.PARTLY, already_given: tuple[int, ...] = ()) -> TaskAssessReply:
    def mark_of(section, number: int) -> str:
        if section.name != "unasked":
            return section.marks[0]
        return "already given" if number in already_given else "worth asking"

    return TaskAssessReply(
        marks={
            section.name: tuple(Mark(number=item.number, mark=mark_of(section, item.number), remark=f"remark on {section.name} {item.number}") for item in section.items)
            for section in request.rubric.sections
        },
        remarks={name: f"remark about {name}" for name in request.rubric.remarks},
        outcome=outcome,
        summary="A synthetic summary.",
    )


def turn(
    intent: Intent, record: tuple[int, ...] = (), assumption: str | None = None, covered: tuple[int, ...] = (), declined: tuple[int, ...] = ()
) -> TaskTurnReply:
    return TaskTurnReply(intent=intent, record=record, assumption=assumption, covered=covered, declined=declined)


def working(covered: tuple[int, ...] = ()) -> TaskTurnReply:
    return turn(Intent.WORKING, covered=covered)


def answered(covered: tuple[int, ...] = ()) -> TaskTurnReply:
    return turn(Intent.ANSWERED, covered=covered)


def asks(*record: int) -> TaskTurnReply:
    return turn(Intent.ASKS, record=record)


def asks_beyond_the_record(assumption: str) -> TaskTurnReply:
    return turn(Intent.ASKS, assumption=assumption)


class Renderer:
    def __init__(self, fails_with: str | None = None):
        self.calls: list[tuple[str, int, str]] = []
        self.fails_with = fails_with

    def __call__(self, drawing: Path, page: int, picture: Path) -> None:
        self.calls.append((drawing.name, page, picture.name))
        if self.fails_with is not None:
            raise RenderFailed(self.fails_with)
        picture.write_bytes(b"png")


def session_ids():
    numbers = iter(range(1, 1000))
    return lambda: f"task-session-{next(numbers)}"


def room_over(tmp_path: Path, tasks, model: ScriptedTaskModel, clock: Clock | None = None, render: Renderer | None = None) -> TaskRoom:
    home = tmp_path / "tasks"
    home.mkdir(parents=True, exist_ok=True)
    save_tasks(home / "tasks.json", tuple(task for task in tasks if task.id.startswith("lc-")), tuple(task for task in tasks if task.id.startswith("sd-")), GENERATED_AT)
    return TaskRoom(
        data_directory=tmp_path,
        store=TaskStore(tmp_path / "interview" / "sessions.sqlite"),
        model=model,
        clock=clock if clock is not None else Clock(),
        rng=random.Random(7),
        new_session_id=session_ids(),
        render=render if render is not None else Renderer(),
        card_questions=lambda: CARD_QUESTIONS,
    )

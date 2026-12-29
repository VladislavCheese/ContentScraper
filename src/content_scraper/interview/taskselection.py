import hashlib
import random
from collections.abc import Mapping
from dataclasses import dataclass

from content_scraper.interview.taskrecords import Outcome, TaskKind
from content_scraper.tasks.contract import CodingForm, CodingTask, DesignTask, TaskFile

Task = CodingTask | DesignTask

WENT_BADLY_FIRST = {None: 0, Outcome.NOT_SOLVED: 0, Outcome.PARTLY: 1, Outcome.SOLVED: 2}


class NoTasks(Exception):
    pass


@dataclass(frozen=True)
class Wanted:
    kind: TaskKind
    task_id: str | None
    form: CodingForm | None
    programming_language: str | None
    language: str | None


def fingerprint(task: Task) -> str:
    return hashlib.sha256(task.model_dump_json().encode("utf-8")).hexdigest()[:16]


def kind_of(task: Task) -> TaskKind:
    return TaskKind.CODING if isinstance(task, CodingTask) else TaskKind.SYSDESIGN


def task_by_id(file: TaskFile) -> dict[str, Task]:
    return {task.id: task for task in (*file.coding, *file.design)}


def _fits(task: Task, wanted: Wanted) -> bool:
    if wanted.task_id is not None:
        return task.id == wanted.task_id
    if wanted.language is not None and task.language != wanted.language:
        return False
    if isinstance(task, DesignTask):
        return True
    if wanted.form is not None and task.form is not wanted.form:
        return False
    return wanted.programming_language is None or task.programming_language.casefold() == wanted.programming_language.casefold()


def matching(file: TaskFile, wanted: Wanted) -> tuple[Task, ...]:
    of_kind = file.coding if wanted.kind is TaskKind.CODING else file.design
    return tuple(task for task in of_kind if _fits(task, wanted))


def pick(file: TaskFile, wanted: Wanted, last_outcomes: Mapping[str, Outcome | None], rng: random.Random) -> Task:
    fitting = matching(file, wanted)
    if not fitting:
        raise NoTasks
    untried = [task for task in fitting if task.id not in last_outcomes]
    if untried:
        return rng.choice(untried)
    worst = min(WENT_BADLY_FIRST[last_outcomes[task.id]] for task in fitting)
    return rng.choice([task for task in fitting if WENT_BADLY_FIRST[last_outcomes[task.id]] == worst])

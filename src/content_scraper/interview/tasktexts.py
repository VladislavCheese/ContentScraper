from dataclasses import dataclass

from content_scraper.interview.taskphrases import TaskPhrases
from content_scraper.tasks.contract import Clarification, CodingTask, DesignTask, RaisedBy
from content_scraper.tasks.render import diagram_text

Task = CodingTask | DesignTask

HEADINGS = {
    "ru": ("Функциональные требования", "Нефункциональные требования", "Цифры", "Дано"),
    "en": ("Functional requirements", "Non-functional requirements", "Numbers", "Given"),
}


@dataclass(frozen=True)
class Entry:
    for_model: str
    for_candidate: str
    volunteered: bool
    in_the_debrief: str
    from_the_recording: bool = True


def fenced(path: str, content: str) -> str:
    return f"`{path}`\n```\n{content.rstrip()}\n```"


def _clarified(item: Clarification) -> Entry:
    if item.raised_by is RaisedBy.CANDIDATE:
        return Entry(f"Asked in the recording: {item.question} The interviewer answered: {item.answer}", item.answer, False, f"{item.question} — {item.answer}")
    return Entry(f"The interviewer added without being asked: {item.answer}", item.answer, True, item.answer)


def record_of(task: Task, phrases: TaskPhrases) -> tuple[Entry, ...]:
    entries: list[Entry] = []
    if isinstance(task, CodingTask):
        entries += [Entry(f"Constraint: {constraint}", constraint, False, constraint) for constraint in task.constraints]
    entries += [_clarified(item) for item in task.clarifications]
    if isinstance(task, CodingTask):
        for example in task.examples:
            shown = phrases.example.format(example.given, example.expected)
            entries.append(Entry(f"Example: given {example.given} expected {example.expected}", shown, False, shown))
    entries += [
        Entry(f"An assumption a solver needed: {assumption}", assumption, False, assumption, from_the_recording=False)
        for assumption in task.validation.sufficiency.assumptions
    ]
    return tuple(entries)


def _listed(title: str, items: tuple[str, ...]) -> list[str]:
    return [f"{title}:", *[f"- {item}" for item in items]] if items else []


def _requirements(task: DesignTask) -> str:
    functional, non_functional, numbers, _ = HEADINGS[task.language]
    lines = _listed(functional, task.functional)
    lines += _listed(non_functional, task.non_functional)
    lines += _listed(numbers, tuple(f"{number.what}: {number.value}" for number in task.numbers))
    return "\n".join(lines)


def given_to_the_candidate(task: Task) -> tuple[str, ...]:
    if isinstance(task, CodingTask):
        return ("\n\n".join(fenced(code.path, code.content) for code in task.starter),) if task.starter else ()
    given = HEADINGS[task.language][3]
    requirements = _requirements(task)
    texts = tuple(f"{given}: {text.what}\n```\n{text.content.rstrip()}\n```" for text in task.supplied_texts)
    return ((requirements,) if requirements else ()) + texts


def given_to_the_model(task: Task) -> tuple[str, ...]:
    if isinstance(task, CodingTask):
        return given_to_the_candidate(task)
    return given_to_the_candidate(task) + tuple(diagram_text(diagram) for diagram in task.supplied_diagrams)

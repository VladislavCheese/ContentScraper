from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from content_scraper.tasks.compose import CodingDraft, DesignDraft
from content_scraper.tasks.contract import Clarification, CodingTask, DesignTask, Note, Place, Withheld
from content_scraper.tasks.model import Model, Question

STAGE = "giveaways"
ROUNDS = 3

SYSTEM = """You check a practice task that was written from the recording of a job interview, before a candidate sees it. You get the answer the task asks for and, numbered by place, everything the candidate reads before the attempt: the statement, the constraints or requirements, the clarifications, and the follow-ups the interviewer asked after the first solution.

Find every item whose wording tells the candidate the result they are asked to find, or a part of it: what the program prints or does, where the defect is, which fix, data structure or design decision is expected. A follow-up often does this in passing: it states what happened and then asks why.

These are not giveaways:
- a condition, a limit or a requirement the interviewer set, even when it narrows the solution;
- the interviewer's answer to a question about the conditions of the task;
- a follow-up that only asks to go further (another case, a simpler way, what else matters) and does not state the outcome of the task or of an earlier follow-up;
- a change of the task the interviewer made on the way (another version of the code, a new requirement).

For each giveaway return its place and number, `gives_away` (what it reveals, one short phrase) and `kept`: the same item with the revealing part removed, so that what it asks or sets stays. Build `kept` from the item's own words; where the removed result was what a question is about, refer to it neutrally ("this result", «такой результат»). Keep the language of the item. For a clarification `kept` replaces the answer. Leave `kept` empty when nothing but the giveaway is left; the statement is never left empty. Never add a fact, a condition or a hint that the item did not have.

Return an empty list when nothing gives the result away."""

NOTES_STAGE = "notes"

NOTES_SYSTEM = """You check a practice task that was written from the recording of a job interview, before a candidate sees it. You get the answer the task asks for and, numbered by place, the lines the candidate reads before the attempt besides the statement: the title, the examples, the numbers, the captions of the supplied texts and diagrams, and the notes about how the task was written down: what the task lacks, what could not be recovered from the recording, what was restored from context, and the questions a solver had to settle alone.

Find every line whose wording tells the candidate the result they are asked to find, or a part of it: what the program prints or does, where the defect is, which fix, data structure or design decision is expected. A note often does this in passing: it quotes a revealing phrase to say where a wording came from, or it states the outcome a solver assumed.

These are not giveaways:
- a title, an example, a number or a caption that only states what the interviewer gave or asked;
- a note that says what is absent, unclear or restored without stating the result.

For each giveaway return its place and number, `gives_away` (what it reveals, one short phrase) and `kept`: the same line with the revealing words removed, so that the note still says honestly what was restored, what is lacking or which question was left open. Build `kept` from the line's own words and keep its language. Leave `kept` empty when nothing but the giveaway is left; a title and a caption are never left empty. An example or a number is taken out whole, its `kept` is not used. Never add a fact, a condition or a hint that the line did not have.

Return an empty list when nothing gives the result away."""

WHOLE = (Note.EXAMPLE, Note.NUMBER)
NEVER_EMPTY = (Note.TITLE, Note.SUPPLIED_TEXT, Note.DIAGRAM)

Shown = CodingDraft | DesignDraft | CodingTask | DesignTask


class UnknownItem(Exception):
    pass


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Giveaway(_Reply):
    place: Place
    number: int = Field(ge=1)
    gives_away: str = Field(min_length=1)
    kept: str


class Found(_Reply):
    giveaways: tuple[Giveaway, ...]


class NotedGiveaway(_Reply):
    place: Note
    number: int = Field(ge=1)
    gives_away: str = Field(min_length=1)
    kept: str


class NotedFound(_Reply):
    giveaways: tuple[NotedGiveaway, ...]


@dataclass(frozen=True)
class Item:
    place: Place | Note
    number: int
    text: str


def shown_before_attempt(task: Shown) -> list[Item]:
    return [Item(place, number, text) for place, texts in _texts(task).items() for number, text in enumerate(texts, start=1)]


def giveaways(model: Model, label: str, task: Shown) -> tuple[Giveaway, ...]:
    items = shown_before_attempt(task)
    listed = "\n".join(f"{item.place} {item.number}: {item.text}" for item in items)
    reply = model.answer(
        Question(
            stage=STAGE,
            label=f"giveaways {label}",
            system=SYSTEM,
            request=f"The answer the task asks for:\n{_answer(task)}\n\nWhat the candidate reads before the attempt:\n{listed}",
            schema=Found.model_json_schema(),
            effort="medium",
        )
    )
    found = Found.model_validate(reply).giveaways
    known = {(item.place, item.number) for item in items}
    for giveaway in found:
        if (giveaway.place, giveaway.number) not in known:
            raise UnknownItem(f"{label}: the task has no {giveaway.place} {giveaway.number}")
        if giveaway.place is Place.STATEMENT and not giveaway.kept.strip():
            raise UnknownItem(f"{label}: the statement cannot be taken out whole")
    if len({(giveaway.place, giveaway.number) for giveaway in found}) != len(found):
        raise UnknownItem(f"{label}: one item is named twice")
    return found


def without_giveaways[T: Shown](task: T, found: Sequence[Giveaway]) -> tuple[T, tuple[Withheld, ...]]:
    kept = {(giveaway.place, giveaway.number): giveaway.kept.strip() for giveaway in found}
    said = {(item.place, item.number): item.text for item in shown_before_attempt(task)}
    withheld = tuple(Withheld(place=giveaway.place, said=said[giveaway.place, giveaway.number], gives_away=giveaway.gives_away) for giveaway in found)

    def cleaned(place: Place, texts: Sequence[str]) -> tuple[str, ...]:
        replaced = [kept.get((place, number), text) for number, text in enumerate(texts, start=1)]
        return tuple(text for text in replaced if text)

    clarifications = []
    for number, clarification in enumerate(task.clarifications, start=1):
        answer = kept.get((Place.CLARIFICATION, number), clarification.answer)
        if answer:
            clarifications.append(clarification.model_copy(update={"answer": answer}))
    changes: dict[str, object] = {"statement": kept.get((Place.STATEMENT, 1), task.statement), "clarifications": tuple(clarifications)}
    if isinstance(task, CodingDraft | CodingTask):
        follow_ups = []
        for number, follow_up in enumerate(task.follow_ups, start=1):
            request = kept.get((Place.FOLLOW_UP, number), follow_up.request)
            if request:
                follow_ups.append(follow_up.model_copy(update={"request": request}))
        changes |= {"constraints": cleaned(Place.CONSTRAINT, task.constraints), "follow_ups": tuple(follow_ups)}
    else:
        changes |= {"functional": cleaned(Place.FUNCTIONAL, task.functional), "non_functional": cleaned(Place.NON_FUNCTIONAL, task.non_functional)}
    return task.model_copy(update=changes), withheld


def without_any_giveaway[T: Shown](model: Model, label: str, task: T) -> tuple[T, tuple[Withheld, ...]]:
    withheld: tuple[Withheld, ...] = ()
    for _ in range(ROUNDS):
        found = giveaways(model, label, task)
        if not found:
            break
        task, taken = without_giveaways(task, found)
        withheld += taken
    return task, withheld


def noted_before_attempt(task: CodingTask | DesignTask) -> list[Item]:
    return [Item(place, number, text) for place, texts in _notes(task).items() for number, text in enumerate(texts, start=1)]


def noted_giveaways(model: Model, label: str, task: CodingTask | DesignTask) -> tuple[NotedGiveaway, ...]:
    items = noted_before_attempt(task)
    listed = "\n".join(f"{item.place} {item.number}: {item.text}" for item in items)
    reply = model.answer(
        Question(
            stage=NOTES_STAGE,
            label=f"notes {label}",
            system=NOTES_SYSTEM,
            request=f"The answer the task asks for:\n{_answer(task)}\n\nThe other lines the candidate reads before the attempt:\n{listed}",
            schema=NotedFound.model_json_schema(),
            effort="medium",
        )
    )
    found = NotedFound.model_validate(reply).giveaways
    known = {(item.place, item.number) for item in items}
    for giveaway in found:
        if (giveaway.place, giveaway.number) not in known:
            raise UnknownItem(f"{label}: the task has no {giveaway.place} {giveaway.number}")
        if giveaway.place in NEVER_EMPTY and not giveaway.kept.strip():
            raise UnknownItem(f"{label}: the {giveaway.place} cannot be taken out whole")
    if len({(giveaway.place, giveaway.number) for giveaway in found}) != len(found):
        raise UnknownItem(f"{label}: one line is named twice")
    return found


def without_noted_giveaways[T: CodingTask | DesignTask](task: T, found: Sequence[NotedGiveaway]) -> tuple[T, tuple[Withheld, ...]]:
    kept = {(giveaway.place, giveaway.number): giveaway.kept.strip() for giveaway in found}
    said = {(item.place, item.number): item.text for item in noted_before_attempt(task)}
    withheld = tuple(Withheld(place=giveaway.place, said=said[giveaway.place, giveaway.number], gives_away=giveaway.gives_away) for giveaway in found)

    def reworded(place: Note, texts: Sequence[str]) -> tuple[str, ...]:
        replaced = [kept.get((place, number), text) for number, text in enumerate(texts, start=1)]
        return tuple(text for text in replaced if text)

    def left[E](place: Note, entries: Sequence[E]) -> tuple[E, ...]:
        return tuple(entry for number, entry in enumerate(entries, start=1) if (place, number) not in kept)

    sufficiency = task.validation.sufficiency
    assumptions = reworded(Note.ASSUMPTION, sufficiency.assumptions)
    changes: dict[str, object] = {
        "title": kept.get((Note.TITLE, 1), task.title),
        "missing": reworded(Note.MISSING, task.missing),
        "unrecovered": reworded(Note.UNRECOVERED, task.unrecovered),
        "inferred": reworded(Note.INFERRED, task.inferred),
        "validation": task.validation.model_copy(update={"sufficiency": sufficiency.model_copy(update={"assumptions": assumptions})}),
    }
    if isinstance(task, CodingTask):
        changes["examples"] = left(Note.EXAMPLE, task.examples)
    else:
        changes["numbers"] = left(Note.NUMBER, task.numbers)
        changes["supplied_texts"] = tuple(
            text.model_copy(update={"what": kept.get((Note.SUPPLIED_TEXT, number), text.what)}) for number, text in enumerate(task.supplied_texts, start=1)
        )
        changes["supplied_diagrams"] = tuple(
            diagram.model_copy(update={"title": kept.get((Note.DIAGRAM, number), diagram.title)}) for number, diagram in enumerate(task.supplied_diagrams, start=1)
        )
    return task.model_copy(update=changes), withheld


def without_any_noted_giveaway[T: CodingTask | DesignTask](model: Model, label: str, task: T) -> T:
    for _ in range(ROUNDS):
        found = noted_giveaways(model, label, task)
        if not found:
            break
        task, taken = without_noted_giveaways(task, found)
        task = task.model_copy(update={"withheld": task.withheld + taken})
    return task


def giveaway_problems(model: Model, task: CodingTask | DesignTask) -> list[str]:
    said = {(item.place, item.number): item.text for item in [*shown_before_attempt(task), *noted_before_attempt(task)]}
    found = [*giveaways(model, task.id, task), *noted_giveaways(model, task.id, task)]
    return [f"{item.place} {item.number} tells the result ({item.gives_away}): {said[item.place, item.number]}" for item in found]


def _notes(task: CodingTask | DesignTask) -> dict[Note, tuple[str, ...]]:
    notes: dict[Note, tuple[str, ...]] = {Note.TITLE: (task.title,)}
    if isinstance(task, CodingTask):
        notes[Note.EXAMPLE] = tuple(f"{example.given} → {example.expected}" for example in task.examples)
    else:
        notes[Note.NUMBER] = tuple(f"{number.what}: {number.value}" for number in task.numbers)
        notes[Note.SUPPLIED_TEXT] = tuple(text.what for text in task.supplied_texts)
        notes[Note.DIAGRAM] = tuple(diagram.title for diagram in task.supplied_diagrams)
    notes[Note.MISSING] = task.missing
    notes[Note.UNRECOVERED] = task.unrecovered
    notes[Note.INFERRED] = task.inferred
    notes[Note.ASSUMPTION] = task.validation.sufficiency.assumptions
    return notes


def _texts(task: Shown) -> dict[Place, tuple[str, ...]]:
    texts: dict[Place, tuple[str, ...]] = {Place.STATEMENT: (task.statement,)}
    if isinstance(task, CodingDraft | CodingTask):
        texts[Place.CONSTRAINT] = task.constraints
    else:
        texts[Place.FUNCTIONAL] = task.functional
        texts[Place.NON_FUNCTIONAL] = task.non_functional
    texts[Place.CLARIFICATION] = tuple(_clarification(item) for item in task.clarifications)
    if isinstance(task, CodingDraft | CodingTask):
        texts[Place.FOLLOW_UP] = tuple(item.request for item in task.follow_ups)
    return texts


def _clarification(item: Clarification) -> str:
    return f"{item.question} → {item.answer}" if item.question else item.answer


def _answer(task: Shown) -> str:
    if isinstance(task, CodingDraft | CodingTask):
        return task.solution.outline
    return "\n".join([task.solution.summary, *task.solution.decisions])

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from content_scraper.tasks.compose import CodingDraft, DesignDraft
from content_scraper.tasks.contract import Clarification, CodingTask, DesignTask, Place, Withheld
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


@dataclass(frozen=True)
class Item:
    place: Place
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


def giveaway_problems(model: Model, task: CodingTask | DesignTask) -> list[str]:
    said = {(item.place, item.number): item.text for item in shown_before_attempt(task)}
    return [f"{found.place} {found.number} tells the result ({found.gives_away}): {said[found.place, found.number]}" for found in giveaways(model, task.id, task)]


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

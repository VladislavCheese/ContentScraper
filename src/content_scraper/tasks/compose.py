from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from content_scraper.tasks.contract import (
    Arrow,
    Clarification,
    CodingForm,
    Difference,
    Example,
    FollowUp,
    NodeKind,
    Number,
    Phase,
    Steering,
)
from content_scraper.tasks.frames import Frame
from content_scraper.tasks.locate import Kind, Span
from content_scraper.tasks.model import Model, Question

COMPOSE_STAGE = "compose"
REVISE_STAGE = "revise"

COMMON = """You turn one task from the recording of a real job interview into a practice task for an engineer who was not there and wants to solve it on their own.
You get what was said (speech recognition, every line starts with its second from the start of the recording; technical words may be misheard) and frames of the shared screen as image files in the current directory. The file name of a frame carries its second: t01234.jpg was taken at second 1234. Open every listed frame with the Read tool before you answer, in order.

The rule above all others: nothing is added. Every sentence of the statement, every constraint, clarification, example, number and line of code comes from the speech or from a frame. When the recording leaves something open, it stays open in the task; when something was given but cannot be recovered (the code is cut off, the text is too small, the screen was not shared), name it in `unrecovered` instead of filling the gap. Do not repair, tidy or complete code that was on the screen.

How to write:
- The statement, the constraints, the clarifications and every other text are in the language the interview was held in. The statement is written anew, as a task addressed to the reader, not as a retelling of the conversation: no "the interviewer asked", no names of people, no company secrets beyond what the task needs.
- Code and any text on the screen that belongs to the task (starting code, schema, API, examples) are copied exactly, character for character, with the indentation; say which frame each piece was read from. Prefer the frame where the piece is seen whole and before the candidate changed it.
- Keep apart what the reader gets and what the answer is. Everything the interviewer gave before and during the work is the task. What the candidate wrote, drew or concluded, the interviewer's verdict on it and your outline of the expected solution go to `solution` only, so that the reader can work blind.
- `clarifications`: questions the candidate asked about the task with the interviewer's answers, and conditions the interviewer added on the way, each with its second. `follow_ups`: what the interviewer asked for after the first solution was there.
- `evaluated`: what the interviewer was checking, only as far as the recording shows it (remarks, hints, feedback).
- `differences`: every place where the screen and the speech disagree about the task (a number, a name, a condition).
- `evidence`: the frames that back the task, with what each shows.
- `inferred`: every part of the task that nobody said or showed outright and that you worked out from the context (the wording of a question known only from its answer, a condition implied by the solution). Keep such parts to the minimum the task cannot stand without.
- `unrecovered`: what was given in the recording but you could not recover (code that is cut off, a word of the statement that was not recognised, a requirement read aloud from a document never shown). Empty when nothing is lost.
Timings are seconds from the start of the recording."""

CODING = """This is a coding task: code was given or asked for.
- `form`: implement (write code), read (say what the given code prints or does), fix (find and fix a defect in the given code), review (review, refactor or defend existing code).
- `starter`: the code the candidate started from, exactly as on the screen, one entry per file or snippet. When there is no file name on the screen, name it by its content (main.go, query.sql). Empty when the candidate started from a blank editor.
- `examples`: input and expected output given by the interviewer or on the screen.
- `solution.outline`: how the task is expected to be solved, judging by the solution reached in the recording and the interviewer's reaction; for a read task the answer and the reason for it. `solution.complexity`: time and memory when they were discussed or follow directly from the solution. `solution.final_code`: the candidate's code in its last state on the screen, exactly. `solution.candidate_progress`: how far the candidate got. `solution.feedback`: the interviewer's remarks on the solution."""

DESIGN = """This is a design task: a system, a schema or an API is designed in discussion.
- `functional`, `non_functional`: the requirements as given, each in one sentence, with the numbers. `numbers`: every figure given for sizing (users, requests per second, data size, latency, retention).
- `supplied_diagrams`, `supplied_texts`: what the interviewer supplied at the start or handed over on the way - a diagram, an API, a schema, a template of the board, code - taken from the frames. A diagram the candidate drew is not supplied; it goes to `solution.diagrams`.
- A diagram is reproduced as a structure: `nodes` (every box, cylinder, cloud or other shape with a label; `kind` is the closest of the offered kinds), `edges` (every arrow or line between two nodes with its label and direction: forward from source to target, both, or none for a plain line), `groups` (frames, zones or lanes that contain nodes, such as a network boundary), `texts` (free text blocks on the diagram that are not shapes). Node and group ids are short latin slugs unique within the diagram. For every node give `x` and `y`: where the centre of the shape is on the frame, as fractions of the frame's width and height from its top left corner (0.5 and 0.5 is the middle); shapes that stand in one column on the frame get the same x, shapes in one row the same y, so that the drawing can be laid out as it was on the screen. A shape without a caption keeps an empty label; what it stands for goes to `inferred`. Take the frame where the diagram is most complete and name it. Leave out the user interface of the drawing tool and its palette of unused shapes.
- `steering`: the interviewer's steering questions in the order they came, each with its second and what it was probing. `phases`: the stages the discussion went through, with their seconds.
- `solution.summary`: the design the candidate reached. `solution.decisions`: the decisions with their reasons as argued in the recording. `solution.diagrams`: the candidate's diagram in its final state. `solution.texts`: schemas, APIs or code the candidate wrote. `solution.criticism`: what the interviewer criticised or doubted. `solution.candidate_progress`: how far the discussion got."""

REVISION = """You wrote the task below from this recording. A reviewer who worked independently, or a reader who tried to do the task from its text alone, left findings. Go through every finding against the recording: open the frames again, read the speech again.
- A finding that the recording supports is applied to the task.
- A finding that the recording refutes is rejected, with the place in the recording that refutes it.
- A question the recording answers is answered in the task (as a constraint, a clarification or an example) with its second; a question the recording does not answer changes nothing - the task keeps the gap.
Return the whole task after the changes, and one resolution per finding in the same order. Nothing is added that is not in the recording."""


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceDraft(_Reply):
    frame: str = Field(min_length=1)
    shows: str = Field(min_length=1)


class CodeDraft(_Reply):
    path: str = Field(min_length=1)
    language: str = Field(min_length=1)
    content: str = Field(min_length=1)
    frame: str | None


class CodingSolutionDraft(_Reply):
    outline: str = Field(min_length=1)
    complexity: str | None
    final_code: tuple[CodeDraft, ...]
    candidate_progress: str = Field(min_length=1)
    feedback: tuple[str, ...]


class CodingDraft(_Reply):
    title: str = Field(min_length=1)
    language: str = Field(min_length=2, max_length=2)
    programming_language: str = Field(min_length=1)
    form: CodingForm
    statement: str = Field(min_length=1)
    constraints: tuple[str, ...]
    clarifications: tuple[Clarification, ...]
    starter: tuple[CodeDraft, ...]
    examples: tuple[Example, ...]
    follow_ups: tuple[FollowUp, ...]
    evaluated: tuple[str, ...]
    solution: CodingSolutionDraft
    differences: tuple[Difference, ...]
    evidence: tuple[EvidenceDraft, ...]
    inferred: tuple[str, ...]
    unrecovered: tuple[str, ...]

    def cited_frames(self) -> list[str]:
        cited = [code.frame for code in (*self.starter, *self.solution.final_code) if code.frame is not None]
        return _unique(cited + [item.frame for item in self.evidence])

    def exact_frames(self) -> list[str]:
        return _unique([code.frame for code in self.starter if code.frame is not None])


class NodeDraft(_Reply):
    id: str = Field(min_length=1)
    label: str
    kind: NodeKind
    group: str | None
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class EdgeDraft(_Reply):
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    label: str
    arrow: Arrow


class GroupDraft(_Reply):
    id: str = Field(min_length=1)
    label: str


class DiagramDraft(_Reply):
    title: str = Field(min_length=1)
    frame: str = Field(min_length=1)
    groups: tuple[GroupDraft, ...]
    nodes: tuple[NodeDraft, ...] = Field(min_length=1)
    edges: tuple[EdgeDraft, ...]
    texts: tuple[str, ...]


class TextDraft(_Reply):
    what: str = Field(min_length=1)
    language: str | None
    content: str = Field(min_length=1)
    frame: str | None


class DesignSolutionDraft(_Reply):
    summary: str = Field(min_length=1)
    decisions: tuple[str, ...]
    diagrams: tuple[DiagramDraft, ...]
    texts: tuple[TextDraft, ...]
    criticism: tuple[str, ...]
    candidate_progress: str = Field(min_length=1)


class DesignDraft(_Reply):
    title: str = Field(min_length=1)
    language: str = Field(min_length=2, max_length=2)
    statement: str = Field(min_length=1)
    functional: tuple[str, ...]
    non_functional: tuple[str, ...]
    numbers: tuple[Number, ...]
    clarifications: tuple[Clarification, ...]
    supplied_diagrams: tuple[DiagramDraft, ...]
    supplied_texts: tuple[TextDraft, ...]
    steering: tuple[Steering, ...]
    phases: tuple[Phase, ...]
    evaluated: tuple[str, ...]
    solution: DesignSolutionDraft
    differences: tuple[Difference, ...]
    evidence: tuple[EvidenceDraft, ...]
    inferred: tuple[str, ...]
    unrecovered: tuple[str, ...]

    def cited_frames(self) -> list[str]:
        diagrams = [diagram.frame for diagram in (*self.supplied_diagrams, *self.solution.diagrams)]
        texts = [text.frame for text in (*self.supplied_texts, *self.solution.texts) if text.frame is not None]
        return _unique(diagrams + texts + [item.frame for item in self.evidence])

    def exact_frames(self) -> list[str]:
        diagrams = [diagram.frame for diagram in (*self.supplied_diagrams, *self.solution.diagrams)]
        return _unique(diagrams + [text.frame for text in self.supplied_texts if text.frame is not None])


Draft = CodingDraft | DesignDraft


class Resolution(_Reply):
    finding: str = Field(min_length=1)
    applied: bool
    reason: str = Field(min_length=1)


class CodingRevision(_Reply):
    task: CodingDraft
    resolutions: tuple[Resolution, ...]


class DesignRevision(_Reply):
    task: DesignDraft
    resolutions: tuple[Resolution, ...]


class UnknownFrame(Exception):
    pass


@dataclass(frozen=True)
class Seen:
    label: str
    speech: str
    frames_directory: Path
    frames: tuple[Frame, ...]

    def names(self) -> tuple[str, ...]:
        return tuple(frame.name for frame in self.frames)


def compose(model: Model, span: Span, seen: Seen) -> Draft:
    draft_type = CodingDraft if span.kind is Kind.CODING else DesignDraft
    reply = model.answer(
        Question(
            stage=COMPOSE_STAGE,
            label=f"compose {seen.label}",
            system=_system(span.kind),
            request=_recording_text(span, seen),
            schema=draft_type.model_json_schema(),
            effort="high",
            frames_directory=seen.frames_directory,
            frames=seen.names(),
            must_open=seen.names(),
        )
    )
    return _checked(draft_type.model_validate(reply), seen)


def revise(model: Model, span: Span, seen: Seen, draft: Draft, findings: Sequence[str]) -> tuple[Draft, tuple[Resolution, ...]]:
    revision_type = CodingRevision if isinstance(draft, CodingDraft) else DesignRevision
    request = "\n\n".join(
        [
            _recording_text(span, seen),
            f"The task as you wrote it:\n{draft.model_dump_json(indent=1)}",
            "Findings:\n" + "\n".join(f"{position}. {finding}" for position, finding in enumerate(findings, start=1)),
        ]
    )
    reply = model.answer(
        Question(
            stage=REVISE_STAGE,
            label=f"revise {seen.label}",
            system=f"{_system(span.kind)}\n\n{REVISION}",
            request=request,
            schema=revision_type.model_json_schema(),
            effort="high",
            frames_directory=seen.frames_directory,
            frames=seen.names(),
            must_open=tuple(draft.exact_frames()),
        )
    )
    revision = revision_type.model_validate(reply)
    return _checked(revision.task, seen), revision.resolutions


def _system(kind: Kind) -> str:
    return f"{COMMON}\n\n{CODING if kind is Kind.CODING else DESIGN}"


def _recording_text(span: Span, seen: Seen) -> str:
    frames = "\n".join(f"{frame.name} (second {frame.seconds})" for frame in seen.frames)
    return "\n\n".join(
        [
            f"The task as it was found in the recording: {span.label}. It runs from second {span.start_seconds} to second {span.end_seconds}.",
            f"Frames of the screen in the current directory:\n{frames}" if frames else "There are no frames of the screen for this task.",
            f"Speech:\n{seen.speech}",
        ]
    )


def _checked(draft: Draft, seen: Seen) -> Draft:
    unknown = sorted(set(draft.cited_frames()) - set(seen.names()))
    if unknown:
        raise UnknownFrame(f"{seen.label}: the task cites frames that were not given: {', '.join(unknown)}")
    return draft


def _unique(names: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(names))

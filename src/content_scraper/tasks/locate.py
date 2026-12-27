from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from content_scraper.cards import Outcome, Stage
from content_scraper.tasks.contract import CodingForm
from content_scraper.tasks.model import Model, Question
from content_scraper.tasks.recordings import Recording, spoken

LOCATE_STAGE = "locate"
MIN_TASK_SECONDS = 45

SYSTEM = """You map recordings of job interviews for a software engineer who wants to practise on the tasks that were really given.
You get the text of a post and the transcript of one recording from it; every transcript line starts with its second from the start of the recording in square brackets. The transcript comes from speech recognition: names of technologies may be misheard.

Find every TASK in the recording. There are two kinds.

coding: the interviewer gives code or asks for code - to write a function or a program, to say what a given piece of code prints or does, to find a bug in it, to review or refactor it, to write an SQL query, or the candidate defends a take-home assignment by walking through its code. The code lives on a shared screen or in a shared editor, so speech refers to it ("here", "this line", "вот здесь", "в этой функции"). One piece of code or one problem is one task, together with its follow-up extensions. Several unrelated snippets are several tasks.
design: the interviewer asks to design a system, a service, a database schema or an API and the discussion develops it - requirements, numbers, components, trade-offs. A whole system-design interview is usually one task; a design problem inside another interview counts when it has a problem statement and the candidate develops a design for several minutes.

Not tasks: theory questions answered in words, questions about experience and past projects, behavioural questions, a single "how would you scale X" answered in one go, the author's commentary before or after the interview, talk about salary and logistics.

For each task give the seconds where its discussion starts (the interviewer begins to present it) and where it ends (the last remark about it, including follow-ups and feedback on it). Give the moments inside it where, judging by speech, the screen is worth looking at: the task is first shown, a new piece of code or a diagram appears, the candidate says the solution is ready, the final state before moving on.

If the recording is not an interview or holds no tasks, return an empty list. Do not invent tasks: when you are unsure whether there was code or a design problem, leave it out.
Company, stage and outcome are filled only from what the post or the recording says. Labels and notes are written in English and name the task without retelling the recording."""


class Kind(StrEnum):
    CODING = "coding"
    DESIGN = "design"


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Moment(_Reply):
    seconds: int = Field(ge=0)
    what: str = Field(min_length=1)


class Span(_Reply):
    kind: Kind
    form: CodingForm | None
    label: str = Field(min_length=1)
    programming_language: str | None
    start_seconds: int = Field(ge=0)
    end_seconds: int = Field(gt=0)
    on_screen: bool
    moments: tuple[Moment, ...]


class Located(_Reply):
    is_interview: bool
    company: str | None
    stage: Stage | None
    outcome: Outcome
    tasks: tuple[Span, ...]


def locate(model: Model, recording: Recording) -> Located:
    request = "\n\n".join(
        [
            f"Post title: {recording.fact.title}",
            f"Post text:\n{recording.post_text}",
            f"Recording {recording.media_id}, {recording.duration_seconds} seconds long. Transcript:",
            spoken(recording.transcript, 0, recording.duration_seconds),
        ]
    )
    reply = model.answer(
        Question(
            stage=LOCATE_STAGE,
            label=f"locate {recording.post_id[:8]}/{recording.media_id[:8]}",
            system=SYSTEM,
            request=request,
            schema=Located.model_json_schema(),
            effort="medium",
        )
    )
    located = Located.model_validate(reply)
    return located.model_copy(update={"tasks": tuple(_kept(located.tasks, recording.duration_seconds))})


def _kept(spans: tuple[Span, ...], duration_seconds: int) -> list[Span]:
    kept = []
    for span in sorted(spans, key=lambda item: item.start_seconds):
        end = min(span.end_seconds, duration_seconds)
        if end - span.start_seconds < MIN_TASK_SECONDS:
            continue
        moments = tuple(moment for moment in span.moments if span.start_seconds <= moment.seconds <= end)
        kept.append(span.model_copy(update={"end_seconds": end, "moments": moments}))
    return kept

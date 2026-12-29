import subprocess
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

from content_scraper.cards import Card, CardKind, Occurrence, Origin, Outcome, Stage, TopicOutline, Verification, save_cards
from content_scraper.models import Transcript, TranscriptSegment
from content_scraper.tasks.contract import (
    Agreement,
    Arrow,
    Audit,
    Build,
    BuildCheck,
    Clarification,
    CodeFile,
    CodingForm,
    CodingSolution,
    CodingTask,
    CodingValidation,
    DesignSolution,
    DesignTask,
    DesignValidation,
    Diagram,
    Edge,
    Evidence,
    Group,
    Node,
    NodeKind,
    Number,
    Phase,
    RaisedBy,
    Source,
    State,
    Steering,
    Sufficiency,
    SuppliedText,
    Verdict,
)
from content_scraper.tasks.model import Question
from content_scraper.tasks.recordings import CatalogFact, Recording

GENERATED_AT = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
POST_ID = "post-1"
MEDIA_ID = "media-1"
GO_PROGRAM = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println(sum(nil))\n}\n\nfunc sum(values []int) int {\n\treturn 0\n}\n'


def source(post_id: str = POST_ID, start_seconds: int = 60, end_seconds: int = 600) -> Source:
    return Source(
        post_id=post_id,
        media_id=MEDIA_ID,
        published_on=date(2026, 5, 1),
        title="A synthetic interview",
        url=f"https://example.test/posts/{post_id}",
        company="Acme",
        stage=Stage.TECHNICAL,
        outcome=Outcome.PASSED,
        start_seconds=start_seconds,
        end_seconds=end_seconds,
    )


def sufficiency(verdict: Verdict = Verdict.SUFFICIENT) -> Sufficiency:
    return Sufficiency(verdict=verdict, assumptions=(), missing=(), looks=1)


def agreed() -> Audit:
    return Audit(state=Agreement.AGREES, corrections=(), disputed=())


def coding_task(task_id: str = "lc-0001", starter: str = GO_PROGRAM, missing: tuple[str, ...] = ()) -> CodingTask:
    return CodingTask(
        id=task_id,
        form=CodingForm.IMPLEMENT,
        title="Sum of a slice",
        language="en",
        programming_language="Go",
        source=source(),
        statement="Fill in sum so that it returns the sum of the values.",
        constraints=("No third-party packages.",),
        clarifications=(Clarification(raised_by=RaisedBy.CANDIDATE, question="May the slice be nil?", answer="Yes, then the sum is zero.", at_seconds=90),),
        starter=(CodeFile(path="main.go", language="Go", content=starter, frame="frames/post-1/media-1/t00070.jpg"),),
        examples=(),
        follow_ups=(),
        evaluated=("Handling of the empty input",),
        solution=CodingSolution(
            outline="SECRET-OUTLINE: one loop that adds every value.",
            complexity="O(n) time, O(1) memory",
            final_code=(),
            candidate_progress="Finished the loop.",
            feedback=(),
        ),
        card_ids=(),
        evidence=(Evidence(frame="frames/post-1/media-1/t00070.jpg", at_seconds=70, shows="The starting file"),),
        validation=CodingValidation(
            screen_against_speech=(),
            build=BuildCheck(state=Build.BUILDS, tool="go build, go vet", output=""),
            audit=agreed(),
            sufficiency=sufficiency(),
        ),
        inferred=(),
        unrecovered=(),
        withheld=(),
        state=State.INCOMPLETE if missing else State.COMPLETE,
        missing=missing,
    )


def diagram(title: str = "Starting board") -> Diagram:
    return Diagram(
        title=title,
        frame="frames/post-1/media-1/t00070.jpg",
        at_seconds=70,
        groups=(Group(id="inner", label="Internal network"),),
        nodes=(
            Node(id="app", label="Mobile app", kind=NodeKind.CLIENT, group=None, x=0.1, y=0.5),
            Node(id="orders", label="Order service", kind=NodeKind.SERVICE, group="inner", x=0.4, y=0.5),
            Node(id="db", label="Orders DB", kind=NodeKind.DATABASE, group="inner", x=0.7, y=0.3),
            Node(id="bus", label="Broker", kind=NodeKind.QUEUE, group="inner", x=0.71, y=0.7),
        ),
        edges=(
            Edge(source="app", target="orders", label="POST /orders", arrow=Arrow.FORWARD),
            Edge(source="orders", target="db", label="", arrow=Arrow.BOTH),
            Edge(source="orders", target="bus", label="order created", arrow=Arrow.FORWARD),
        ),
        texts=('A note with "quotes" & <angles>',),
    )


def design_task(task_id: str = "sd-0001") -> DesignTask:
    return DesignTask(
        id=task_id,
        title="A parcel locker network",
        language="en",
        source=source(),
        statement="Design the backend of a parcel locker network.",
        functional=("A courier puts a parcel into a free cell.",),
        non_functional=("A cell must not be given to two parcels.",),
        numbers=(Number(what="lockers", value="10 000"),),
        clarifications=(Clarification(raised_by=RaisedBy.INTERVIEWER, question=None, answer="Payments are out of scope.", at_seconds=120),),
        supplied_diagrams=(diagram(),),
        supplied_texts=(SuppliedText(what="API draft", language="http", content="POST /cells/{id}/reserve\n  -> 200", frame=None),),
        steering=(Steering(at_seconds=200, question="What happens when two couriers pick one cell?", probes="Concurrency control"),),
        phases=(Phase(name="Requirements", start_seconds=60, end_seconds=180, summary="Scope was agreed."),),
        evaluated=("Consistency under concurrency",),
        solution=DesignSolution(
            summary="SECRET-DESIGN: a reservation table with a unique constraint.",
            decisions=("A unique index instead of a distributed lock.",),
            diagrams=(diagram("Final design"),),
            texts=(),
            criticism=("No plan for a locker that is offline.",),
            candidate_progress="Reached the reservation flow.",
        ),
        card_ids=("q-0001",),
        evidence=(Evidence(frame="frames/post-1/media-1/t00070.jpg", at_seconds=70, shows="The starting board"),),
        validation=DesignValidation(screen_against_speech=(), audit=agreed(), sufficiency=sufficiency()),
        inferred=(),
        unrecovered=(),
        withheld=(),
        state=State.COMPLETE,
        missing=(),
    )


def coding_reply(**changes: object) -> dict:
    reply = {
        "title": "Sum of a slice",
        "language": "en",
        "programming_language": "Go",
        "form": "implement",
        "statement": "Fill in sum so that it returns the sum of the values.",
        "constraints": [],
        "clarifications": [],
        "starter": [{"path": "main.go", "language": "Go", "content": GO_PROGRAM, "frame": "t00000.jpg"}],
        "examples": [],
        "follow_ups": [],
        "evaluated": [],
        "solution": {"outline": "One loop.", "complexity": None, "final_code": [], "candidate_progress": "Finished.", "feedback": []},
        "differences": [],
        "evidence": [{"frame": "t00000.jpg", "shows": "The starting file"}],
        "inferred": [],
        "unrecovered": [],
    }
    reply.update(changes)
    return reply


def design_reply(**changes: object) -> dict:
    board = {
        "title": "Starting board",
        "frame": "t00000.jpg",
        "groups": [],
        "nodes": [{"id": "app", "label": "App", "kind": "client", "group": None, "x": 0.2, "y": 0.5}, {"id": "api", "label": "API", "kind": "service", "group": None, "x": 0.6, "y": 0.5}],
        "edges": [{"source": "app", "target": "api", "label": "", "arrow": "forward"}],
        "texts": [],
    }
    reply = {
        "title": "A parcel locker network",
        "language": "en",
        "statement": "Design the backend of a parcel locker network.",
        "functional": ["A courier puts a parcel into a free cell."],
        "non_functional": [],
        "numbers": [],
        "clarifications": [],
        "supplied_diagrams": [board],
        "supplied_texts": [],
        "steering": [],
        "phases": [],
        "evaluated": [],
        "solution": {"summary": "A reservation table.", "decisions": [], "diagrams": [], "texts": [], "criticism": [], "candidate_progress": "Reached the flow."},
        "differences": [],
        "evidence": [{"frame": "t00000.jpg", "shows": "The board"}],
        "inferred": [],
        "unrecovered": [],
    }
    reply.update(changes)
    return reply


NO_FINDINGS = {"unsupported": [], "misread": [], "diagram": [], "omitted": [], "leaked": [], "differences": []}
NO_GIVEAWAYS = {"giveaways": []}
SOLVED = {"verdict": "sufficient", "assumptions": [], "missing": [], "answer": "A loop."}


class ScriptedModel:
    def __init__(self, replies: dict[str, list[object] | Callable[[Question], object]]):
        self._replies = {"giveaways": lambda question: NO_GIVEAWAYS, "notes": lambda question: NO_GIVEAWAYS, **replies}
        self.asked: list[Question] = []

    def answer(self, question: Question) -> object:
        self.asked.append(question)
        scripted = self._replies[question.stage]
        if callable(scripted):
            return scripted(question)
        return scripted.pop(0)

    def stages(self) -> list[str]:
        return [question.stage for question in self.asked]


class PaintedStills:
    def __init__(self) -> None:
        self.taken: list[int] = []

    def still(self, post_id: str, media_id: str, seconds: int, target: Path) -> None:
        self.taken.append(seconds)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"frame {post_id} {media_id} {seconds}".encode())


def two_screen_video(directory: Path, seconds_each: int = 30) -> Path:
    target = directory / f"{MEDIA_ID}.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black:s=256x144:r=5:d={seconds_each}",
            "-f",
            "lavfi",
            "-i",
            f"color=c=white:s=256x144:r=5:d={seconds_each}",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-pix_fmt",
            "yuv420p",
            str(target),
        ],
        check=True,
        capture_output=True,
    )
    return target


def recording(video: Path | None, seconds: int = 60) -> Recording:
    segments = tuple(TranscriptSegment(float(start), float(start + 5), f"spoken line {start}") for start in range(0, seconds, 5))
    fact = CatalogFact(POST_ID, "A synthetic interview", date(2026, 5, 1), f"https://example.test/posts/{POST_ID}")
    return Recording(fact, "A synthetic post.", Transcript(MEDIA_ID, "en", segments), video)


def study_card(card_id: str, question: str, post_id: str) -> Card:
    return Card(
        id=card_id,
        origin=Origin.INTERVIEW,
        kind=CardKind.THEORY,
        topic="Go",
        subtopic="slice",
        language="en",
        question=question,
        answer="A short answer.",
        answer_post_id=post_id,
        answer_by_author=True,
        key_points=("first point", "second point"),
        bonus_points=(),
        follow_ups=(),
        common_mistake=None,
        terms=(),
        verification=Verification.UNCHECKED,
        verification_note=None,
        verified_on=None,
        sources=(),
        occurrences=(
            Occurrence(post_id=post_id, asked_on=date(2026, 5, 1), title="t", url="u", company="Acme", stage=Stage.TECHNICAL, outcome=Outcome.PASSED),
        ),
        note_url=None,
        same_as=None,
    )


def cards_file(directory: Path, post_id: str = POST_ID) -> Path:
    path = directory / "cards.json"
    cards = (study_card("q-0001", "How does append grow a slice?", post_id), study_card("q-0002", "What is a mutex?", post_id))
    save_cards(path, cards, (), (TopicOutline(topic="Go", subtopics=("slice",)),), GENERATED_AT)
    return path

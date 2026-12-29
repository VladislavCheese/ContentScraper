import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from content_scraper.cards import Outcome
from content_scraper.tasks.checks import Solved, audit, build_check, solve
from content_scraper.tasks.compose import (
    CodeDraft,
    CodingDraft,
    DesignDraft,
    DiagramDraft,
    Draft,
    EvidenceDraft,
    Resolution,
    Seen,
    TextDraft,
    UnknownFrame,
    compose,
    revise,
)
from content_scraper.tasks.contract import (
    CODING_PREFIX,
    DESIGN_PREFIX,
    Agreement,
    Audit,
    CodeFile,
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
    Source,
    State,
    Sufficiency,
    SuppliedText,
    Verdict,
    Withheld,
)
from content_scraper.tasks.frames import FramesError, Stills, chosen_seconds, frames_at, samples_of
from content_scraper.tasks.giveaways import UnknownItem, without_any_giveaway, without_any_noted_giveaway
from content_scraper.tasks.inventory import Inventory
from content_scraper.tasks.ledger import Ledger
from content_scraper.tasks.links import CardIndex, UnknownCard, linked_cards
from content_scraper.tasks.locate import Kind, Located, Span
from content_scraper.tasks.model import Model, ModelError
from content_scraper.tasks.recordings import Recording, spoken
from content_scraper.tasks.render import coding_body, design_body, diagram_text, unrecovered_text

logger = logging.getLogger(__name__)

FRAMES_DIRECTORY = "frames"
SPEECH_LEAD_SECONDS = 20
SPEECH_TAIL_SECONDS = 10
SECOND_LOOK_SECONDS = 120
SECOND_LOOK_GAP_SECONDS = 10
SECOND_LOOK_FRAMES = 60
SAME_SPAN_SECONDS = 60

Task = CodingTask | DesignTask


@dataclass(frozen=True)
class Work:
    task_id: str
    recording: Recording
    located: Located
    span: Span

    @property
    def label(self) -> str:
        return f"{self.task_id} {self.recording.post_id[:8]}"


def planned(inventory: Inventory, ledger: Ledger) -> tuple[list[Work], list[str]]:
    work: list[Work] = []
    duplicates: list[str] = []
    for recording, located, span in inventory.spans():
        twin = next(
            (
                item
                for item in work
                if item.recording.post_id == recording.post_id
                and item.recording.media_id != recording.media_id
                and item.span.kind is span.kind
                and abs(item.span.start_seconds - span.start_seconds) <= SAME_SPAN_SECONDS
                and abs(item.span.end_seconds - span.end_seconds) <= SAME_SPAN_SECONDS
            ),
            None,
        )
        if twin is not None:
            duplicates.append(f"{recording.post_id}/{recording.media_id} repeats {twin.task_id} at second {span.start_seconds}")
            continue
        prefix = CODING_PREFIX if span.kind is Kind.CODING else DESIGN_PREFIX
        work.append(Work(ledger.id_for(prefix, recording.post_id, recording.media_id, span.start_seconds), recording, located, span))
    return work, duplicates


class Builder:
    def __init__(self, model: Model, stills: Stills, home: Path, cards: CardIndex):
        self._model = model
        self._stills = stills
        self._home = home
        self._cards = cards

    def build_all(self, work: Sequence[Work], workers: int) -> tuple[list[Task], list[str]]:
        def attempted(item: Work) -> Task | str:
            try:
                return self.build(item)
            except (ModelError, FramesError, UnknownFrame, UnknownCard, UnknownItem, ValidationError) as error:
                logger.error("%s: %s", item.label, error)
                return f"{item.label}: {type(error).__name__}: {str(error)[:400]}"

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(attempted, work))
        return [item for item in results if not isinstance(item, str)], [item for item in results if isinstance(item, str)]

    def build(self, work: Work) -> Task:
        span = work.span
        recording = work.recording
        if recording.video is None:
            raise FramesError(f"{work.label}: the recording is not on disk")
        directory = self._home / FRAMES_DIRECTORY / recording.post_id / recording.media_id
        samples = samples_of(recording.video, span.start_seconds, span.end_seconds)
        moments = [moment.seconds for moment in span.moments]
        frames = frames_at(self._stills, directory, recording.post_id, recording.media_id, chosen_seconds(samples, moments))
        seen = Seen(
            work.label,
            spoken(recording.transcript, span.start_seconds - SPEECH_LEAD_SECONDS, span.end_seconds + SPEECH_TAIL_SECONDS),
            directory,
            tuple(frames),
        )
        draft = compose(self._model, span, seen)
        findings = audit(self._model, seen, draft).findings()
        resolutions: tuple[Resolution, ...] = ()
        if findings:
            draft, resolutions = revise(self._model, span, seen, draft, findings)
        shown, withheld = without_any_giveaway(self._model, work.label, draft)
        solved = self._solved(work.label, shown)
        looks = 1
        if solved.verdict is not Verdict.SUFFICIENT:
            closer = frames_at(
                self._stills,
                directory,
                recording.post_id,
                recording.media_id,
                chosen_seconds(samples, moments, SECOND_LOOK_GAP_SECONDS, SECOND_LOOK_FRAMES),
            )
            wider = Seen(
                work.label,
                spoken(recording.transcript, span.start_seconds - SECOND_LOOK_SECONDS, span.end_seconds + SECOND_LOOK_SECONDS),
                directory,
                tuple(sorted({*frames, *closer}, key=lambda frame: frame.seconds)),
            )
            draft, _ = revise(self._model, span, wider, draft, solved.questions())
            shown, withheld = without_any_giveaway(self._model, work.label, draft)
            solved = self._solved(work.label, shown)
            looks = 2
        card_ids = linked_cards(self._model, work.label, shown.title, shown.statement, self._cards.cards_of(recording.post_id))
        return without_any_noted_giveaway(self._model, work.label, self._task(work, shown, withheld, resolutions, bool(findings), solved, looks, card_ids))

    def _solved(self, label: str, draft: Draft) -> Solved:
        if isinstance(draft, CodingDraft):
            return solve(self._model, label, coding_body(draft) + unrecovered_text(draft.unrecovered), True)
        shown = [design_body(draft, draft.supplied_diagrams), *[diagram_text(_diagram(diagram, "")) for diagram in draft.supplied_diagrams]]
        return solve(self._model, label, "\n\n".join(shown) + unrecovered_text(draft.unrecovered), False)

    def _task(
        self,
        work: Work,
        draft: Draft,
        withheld: tuple[Withheld, ...],
        resolutions: Sequence[Resolution],
        audited_with_findings: bool,
        solved: Solved,
        looks: int,
        card_ids: tuple[str, ...],
    ) -> Task:
        recording = work.recording
        prefix = f"{FRAMES_DIRECTORY}/{recording.post_id}/{recording.media_id}/"
        facts = self._cards.facts_of(recording.post_id)
        source = Source(
            post_id=recording.post_id,
            media_id=recording.media_id,
            published_on=recording.fact.published_on,
            title=recording.fact.title,
            url=recording.fact.url,
            company=facts.company if facts else work.located.company,
            stage=facts.stage if facts else work.located.stage,
            outcome=facts.outcome if facts else Outcome(work.located.outcome),
            start_seconds=work.span.start_seconds,
            end_seconds=work.span.end_seconds,
        )
        applied = tuple(f"{item.finding} → {item.reason}" for item in resolutions if item.applied)
        rejected = tuple(f"{item.finding} → {item.reason}" for item in resolutions if not item.applied)
        state = Agreement.AGREES if not audited_with_findings else Agreement.DISPUTED if rejected else Agreement.CORRECTED
        checked = Audit(state=state, corrections=applied, disputed=rejected)
        sufficiency = Sufficiency(verdict=solved.verdict, assumptions=solved.assumptions, missing=solved.missing, looks=looks)
        missing = solved.missing if solved.verdict is Verdict.INSUFFICIENT else ()
        evidence = tuple(_evidence(item, prefix) for item in draft.evidence)
        completeness = State.INCOMPLETE if missing else State.COMPLETE
        if isinstance(draft, CodingDraft):
            return CodingTask(
                id=work.task_id,
                form=draft.form,
                title=draft.title,
                language=draft.language,
                programming_language=draft.programming_language,
                source=source,
                statement=draft.statement,
                constraints=draft.constraints,
                clarifications=draft.clarifications,
                starter=tuple(_code(code, prefix) for code in draft.starter),
                examples=draft.examples,
                follow_ups=draft.follow_ups,
                evaluated=draft.evaluated,
                solution=CodingSolution(
                    outline=draft.solution.outline,
                    complexity=draft.solution.complexity,
                    final_code=tuple(_code(code, prefix) for code in draft.solution.final_code),
                    candidate_progress=draft.solution.candidate_progress,
                    feedback=draft.solution.feedback,
                ),
                card_ids=card_ids,
                evidence=evidence,
                validation=CodingValidation(screen_against_speech=draft.differences, build=build_check(draft.starter), audit=checked, sufficiency=sufficiency),
                inferred=draft.inferred,
                unrecovered=draft.unrecovered,
                withheld=withheld,
                state=completeness,
                missing=missing,
            )
        return DesignTask(
            id=work.task_id,
            title=draft.title,
            language=draft.language,
            source=source,
            statement=draft.statement,
            functional=draft.functional,
            non_functional=draft.non_functional,
            numbers=draft.numbers,
            clarifications=draft.clarifications,
            supplied_diagrams=tuple(_diagram(diagram, prefix) for diagram in draft.supplied_diagrams),
            supplied_texts=tuple(_text(text, prefix) for text in draft.supplied_texts),
            steering=draft.steering,
            phases=draft.phases,
            evaluated=draft.evaluated,
            solution=DesignSolution(
                summary=draft.solution.summary,
                decisions=draft.solution.decisions,
                diagrams=tuple(_diagram(diagram, prefix) for diagram in draft.solution.diagrams),
                texts=tuple(_text(text, prefix) for text in draft.solution.texts),
                criticism=draft.solution.criticism,
                candidate_progress=draft.solution.candidate_progress,
            ),
            card_ids=card_ids,
            evidence=evidence,
            validation=DesignValidation(screen_against_speech=draft.differences, audit=checked, sufficiency=sufficiency),
            inferred=draft.inferred,
            unrecovered=draft.unrecovered,
            withheld=withheld,
            state=completeness,
            missing=missing,
        )


def seconds_of(frame_name: str) -> int:
    return int(frame_name.removeprefix("t").removesuffix(".jpg"))


def _evidence(item: EvidenceDraft, prefix: str) -> Evidence:
    return Evidence(frame=f"{prefix}{item.frame}", at_seconds=seconds_of(item.frame), shows=item.shows)


def _code(code: CodeDraft, prefix: str) -> CodeFile:
    return CodeFile(path=code.path, language=code.language, content=code.content, frame=f"{prefix}{code.frame}" if code.frame else None)


def _text(text: TextDraft, prefix: str) -> SuppliedText:
    return SuppliedText(what=text.what, language=text.language, content=text.content, frame=f"{prefix}{text.frame}" if text.frame else None)


def _diagram(diagram: DiagramDraft, prefix: str) -> Diagram:
    return Diagram(
        title=diagram.title,
        frame=f"{prefix}{diagram.frame}",
        at_seconds=seconds_of(diagram.frame),
        groups=tuple(Group(id=group.id, label=group.label) for group in diagram.groups),
        nodes=tuple(Node(id=node.id, label=node.label, kind=node.kind, group=node.group, x=node.x, y=node.y) for node in diagram.nodes),
        edges=tuple(Edge(source=edge.source, target=edge.target, label=edge.label, arrow=edge.arrow) for edge in diagram.edges),
        texts=diagram.texts,
    )

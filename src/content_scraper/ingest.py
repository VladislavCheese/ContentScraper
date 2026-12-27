import logging
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import urlsplit

import httpx

from content_scraper.contract import (
    Classifier,
    Collector,
    ExperienceExtractor,
    Extractor,
    Publisher,
    SoftExtractor,
    Source,
    Transcriber,
)
from content_scraper.media import is_attachment
from content_scraper.models import (
    CatalogEntry,
    Classification,
    FetchedPost,
    Kind,
    Maker,
    RegistryRow,
    Stage,
    Status,
    Step,
    StepRecord,
    StepState,
)
from content_scraper.registry import Registry
from content_scraper.sources.boosty import TokenRejected
from content_scraper.stages.assets import AssetDownloadFailed
from content_scraper.stages.transcribe import DownloadFailed
from content_scraper.store import Store

EXPIRED_LINK_STATUSES = frozenset({400, 403})
MAX_REASON_CHARS = 200
INTERVIEW_ROUTE = (Step.FETCH, Step.ASSETS, Step.TRANSCRIBE, Step.NOTES, Step.PUBLISH, Step.SOFT, Step.EXPERIENCE)
SCREENING_ROUTE = (Step.FETCH, Step.ASSETS, Step.TRANSCRIBE, Step.SOFT, Step.EXPERIENCE)
KEPT_ONLY_ROUTE = (Step.FETCH, Step.ASSETS)
KINDS_WITH_QUESTIONS = frozenset({Kind.INTERVIEW, Kind.MOCK})
STAGES_WITHOUT_HARD_SKILLS = frozenset({Stage.RECRUITER, Stage.BEHAVIOURAL})
NO_RECORDING = "the post has no recording"
FINISHED_STATES = frozenset({StepState.DONE, StepState.SKIPPED})
STEPS_MADE_BY_A_MODEL = (Step.TRANSCRIBE, Step.NOTES, Step.SOFT, Step.EXPERIENCE)

logger = logging.getLogger(__name__)


class NoAccess(Exception):
    pass


class NotOnRoute(Exception):
    pass


class StepFailed(Exception):
    def __init__(self, entry: CatalogEntry, step: Step, reason: str):
        super().__init__(f"{entry.external_id} failed at {step.value}: {reason}")
        self.entry = entry
        self.step = step
        self.reason = reason


class Progress(StrEnum):
    NEW = "new"
    CLOSED = "closed"
    UNSORTED = "unsorted"
    PENDING = "pending"
    FAILED = "failed"
    WAITING = "waiting"
    DONE = "done"


@dataclass(frozen=True)
class Stages:
    source: Source
    classifier: Classifier
    collector: Collector
    transcriber: Transcriber
    extractor: Extractor
    publisher: Publisher
    soft: SoftExtractor
    experience: ExperienceExtractor


@dataclass(frozen=True)
class StepOutcome:
    state: StepState
    reason: str | None


@dataclass(frozen=True)
class Processed:
    entry: CatalogEntry
    classification: Classification
    steps: tuple[tuple[Step, StepOutcome], ...]


@dataclass(frozen=True)
class Batch:
    processed: tuple[Processed, ...]
    failed: tuple[StepFailed, ...]
    closed: tuple[CatalogEntry, ...]


def route(classification: Classification) -> tuple[Step, ...]:
    if classification.kind not in KINDS_WITH_QUESTIONS:
        return KEPT_ONLY_ROUTE
    if classification.stage in STAGES_WITHOUT_HARD_SKILLS:
        return SCREENING_ROUTE
    return INTERVIEW_ROUTE


def progress(row: RegistryRow) -> tuple[Progress, str]:
    if row.status is Status.NO_ACCESS:
        return Progress.CLOSED, f"closed: the level «{row.entry.access_level}» is not in the subscription"
    records = {record.step: record for record in row.steps}
    fetch = records.get(Step.FETCH)
    if fetch is None:
        return Progress.NEW, "not fetched"
    if fetch.state is StepState.FAILED:
        return Progress.FAILED, f"failed at fetch on {fetch.at:%d.%m %H:%M}: {fetch.reason}"
    if row.classification is None:
        return Progress.UNSORTED, "fetched, not classified"
    steps = route(row.classification)
    for step in steps[1:]:
        record = records.get(step)
        if record is None:
            return Progress.PENDING, f"next step: {step.value}"
        if record.state is StepState.FAILED:
            return Progress.FAILED, f"failed at {step.value} on {record.at:%d.%m %H:%M}: {record.reason}"
        if record.state is StepState.WAITING:
            return Progress.WAITING, f"needs the owner's decision at {step.value}: {record.reason}"
    if steps == KEPT_ONLY_ROUTE:
        return Progress.DONE, f"kept as is: no questions are taken from a post of kind {row.classification.kind.value}"
    told = [
        f"{record.step.value}: {record.reason}"
        for record in row.steps
        if record.step in steps and record.reason and record.step not in KEPT_ONLY_ROUTE
    ]
    return Progress.DONE, "finished" + (f" ({'; '.join(told)})" if told else "")


def unfinished(row: RegistryRow) -> bool:
    return progress(row)[0] in (Progress.NEW, Progress.UNSORTED, Progress.PENDING, Progress.FAILED)


def _now() -> datetime:
    return datetime.now()


def _short(error: BaseException) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code} from {error.request.url.host}"
    if isinstance(error, httpx.HTTPError):
        return f"{type(error).__name__}: the network request did not go through"
    text = " ".join(str(error).split()) or type(error).__name__
    if not isinstance(error, (DownloadFailed, AssetDownloadFailed, NoAccess)):
        text = f"{type(error).__name__}: {text}"
    return text[:MAX_REASON_CHARS]


def _done(row: RegistryRow, step: Step) -> bool:
    return any(record.step is step and record.state is StepState.DONE for record in row.steps)


def _fetched(entry: CatalogEntry, stages: Stages, registry: Registry, store: Store) -> FetchedPost:
    post = stages.source.fetch(entry)
    if not post.has_access:
        raise NoAccess(f"the subscription no longer opens {entry.url}")
    store.save_post(stages.source.name, post)
    registry.record_fetched(entry, len(post.media), len(post.text), _now())
    return post


def fetch(entry: CatalogEntry, source: Source, registry: Registry, store: Store) -> FetchedPost:
    try:
        post = source.fetch(entry)
    except TokenRejected:
        raise
    except Exception as error:
        reason = _short(error)
        registry.record_step(entry, Step.FETCH, StepState.FAILED, reason, _now())
        logger.warning("%s: fetch failed: %s", entry.external_id, reason)
        raise StepFailed(entry, Step.FETCH, reason) from error
    if not post.has_access:
        registry.record_no_access(entry, _now())
        raise NoAccess(f"the subscription does not open {entry.url}")
    store.save_post(source.name, post)
    registry.record_fetched(entry, len(post.media), len(post.text), _now())
    return post


def _usable_post(entry: CatalogEntry, stages: Stages, registry: Registry, store: Store) -> FetchedPost:
    post = store.load_post(stages.source.name, entry.external_id)
    if stages.source.current(post, datetime.now(UTC)):
        return post
    logger.info("%s: the stored copy is out of date, fetching the post again", entry.external_id)
    return _fetched(entry, stages, registry, store)


def _with_valid_links[Result](
    entry: CatalogEntry, stages: Stages, registry: Registry, store: Store, download: Callable[[FetchedPost], Result]
) -> Result:
    post = _usable_post(entry, stages, registry, store)
    try:
        return download(post)
    except (DownloadFailed, AssetDownloadFailed) as refused:
        if refused.status not in EXPIRED_LINK_STATUSES:
            raise
        logger.info("%s: a download was refused with %s, fetching the post again", entry.external_id, refused.status)
        return download(_fetched(entry, stages, registry, store))


def _speech(store: Store, source: str, external_id: str) -> bool:
    return any(transcript.segments for transcript in store.load_transcripts(source, external_id))


def _collect(entry, classification, stages, registry, store, forced) -> StepOutcome:
    index = _with_valid_links(entry, stages, registry, store, stages.collector.collect)
    store.save_assets_index(stages.source.name, entry.external_id, index)
    read = sum(1 for item in index["attachments"] if item["text_file"] is not None)
    return StepOutcome(
        StepState.DONE, f"{len(index['images'])} images, {len(index['attachments'])} attachments, {read} read"
    )


def _transcribe(entry, classification, stages, registry, store, forced) -> StepOutcome:
    source = stages.source.name

    def recognized(post: FetchedPost) -> tuple | None:
        if post.external_videos and all(is_attachment(block) for block in post.media):
            return None
        return stages.transcriber.transcribe(post)

    transcripts = _with_valid_links(entry, stages, registry, store, recognized)
    if transcripts is None:
        videos = store.load_post(source, entry.external_id).external_videos
        hosts = ", ".join(dict.fromkeys(urlsplit(url).hostname or url for url in videos))
        return StepOutcome(StepState.WAITING, f"the recording is on another site ({hosts}) and is not downloaded")
    store.save_transcripts(source, entry.external_id, transcripts)
    if not transcripts:
        return StepOutcome(StepState.SKIPPED, NO_RECORDING)
    store.save_maker(source, entry.external_id, Step.TRANSCRIBE, stages.transcriber.maker, _now())
    return StepOutcome(StepState.DONE, f"{len(transcripts)} recordings")


def _extract(entry, classification, stages, registry, store, forced) -> StepOutcome:
    source = stages.source.name
    post = store.load_post(source, entry.external_id)
    if not _speech(store, source, entry.external_id) and not post.text.strip():
        return StepOutcome(StepState.SKIPPED, "no recording and no text")
    notes = stages.extractor.extract(
        entry, post, store.load_transcripts(source, entry.external_id), stages.publisher.topics()
    )
    store.save_notes(source, entry.external_id, notes)
    store.save_maker(source, entry.external_id, Step.NOTES, stages.extractor.maker, _now())
    return StepOutcome(StepState.DONE, f"{len(notes)} notes")


def _publish(entry, classification, stages, registry, store, forced) -> StepOutcome:
    if not store.has_notes(stages.source.name, entry.external_id):
        return StepOutcome(StepState.SKIPPED, "no notes")
    stages.publisher.publish(entry, store.load_notes(stages.source.name, entry.external_id))
    return StepOutcome(StepState.DONE, None)


def _soft(entry, classification, stages, registry, store, forced) -> StepOutcome:
    source = stages.source.name
    if not _speech(store, source, entry.external_id):
        return StepOutcome(StepState.SKIPPED, NO_RECORDING)
    if forced or not store.has_soft_answers(source, entry.external_id):
        answers = stages.soft.answers(entry, store.load_transcripts(source, entry.external_id))
        store.save_soft_answers(source, entry.external_id, answers)
        store.save_maker(source, entry.external_id, Step.SOFT, stages.soft.maker, _now())
    return StepOutcome(StepState.DONE, f"{len(store.load_soft_answers(source, entry.external_id))} answers")


def recorded_questions(store: Store, source: str, external_id: str) -> tuple[str, ...]:
    notes = store.load_notes(source, external_id) if store.has_notes(source, external_id) else ()
    answers = store.load_soft_answers(source, external_id) if store.has_soft_answers(source, external_id) else ()
    return (*(note.question for note in notes), *(answer.question for answer in answers))


def _experience(entry, classification, stages, registry, store, forced) -> StepOutcome:
    source = stages.source.name
    if not _speech(store, source, entry.external_id):
        return StepOutcome(StepState.SKIPPED, NO_RECORDING)
    if forced or not store.has_experience_notes(source, entry.external_id):
        notes = stages.experience.extract(
            entry,
            classification.stage,
            store.load_transcripts(source, entry.external_id),
            recorded_questions(store, source, entry.external_id),
        )
        store.save_experience_notes(source, entry.external_id, notes)
        store.save_maker(source, entry.external_id, Step.EXPERIENCE, stages.experience.maker, _now())
    return StepOutcome(StepState.DONE, f"{len(store.load_experience_notes(source, entry.external_id))} notes")


RUNNERS = {
    Step.ASSETS: _collect,
    Step.TRANSCRIBE: _transcribe,
    Step.NOTES: _extract,
    Step.PUBLISH: _publish,
    Step.SOFT: _soft,
    Step.EXPERIENCE: _experience,
}


def process(
    entry: CatalogEntry, stages: Stages, registry: Registry, store: Store, start: Step | None, through: Step | None = None
) -> Processed:
    source = stages.source.name
    registry.add_catalog([entry], _now())
    row = registry.find(source, entry.external_id)
    ran: list[tuple[Step, StepOutcome]] = []
    if start is Step.FETCH or not _done(row, Step.FETCH):
        post = fetch(entry, stages.source, registry, store)
        ran.append((Step.FETCH, StepOutcome(StepState.DONE, None)))
        row = registry.find(source, entry.external_id)
    else:
        post = store.load_post(source, entry.external_id)
    classification = row.classification
    if classification is None:
        classification = stages.classifier.classify([(entry, post)])[entry.external_id]
        registry.set_classification(entry, classification)
    steps = route(classification)
    forced: tuple[Step, ...] = ()
    if start is not None:
        if start not in steps:
            raise NotOnRoute(
                f"a post of kind {classification.kind.value} has no step {start.value}: its steps are "
                + ", ".join(step.value for step in steps)
            )
        forced = steps[max(steps.index(start), 1) :]
        registry.forget_steps(entry, forced)
    states = {record.step: record.state for record in registry.find(source, entry.external_id).steps}
    last = steps.index(through) if through in steps else len(steps) - 1
    for step in steps[1 : last + 1]:
        state = states.get(step)
        if state in FINISHED_STATES:
            continue
        if state is StepState.WAITING:
            break
        try:
            outcome = RUNNERS[step](entry, classification, stages, registry, store, step in forced)
        except TokenRejected:
            raise
        except Exception as error:
            reason = _short(error)
            registry.record_step(entry, step, StepState.FAILED, reason, _now())
            logger.warning("%s: %s failed: %s", entry.external_id, step.value, reason)
            logger.debug("%s: %s failed", entry.external_id, step.value, exc_info=error)
            raise StepFailed(entry, step, reason) from error
        registry.record_step(entry, step, outcome.state, outcome.reason, _now())
        logger.info("%s: %s %s%s", entry.external_id, step.value, outcome.state.value, f" ({outcome.reason})" if outcome.reason else "")
        ran.append((step, outcome))
        if outcome.state is StepState.WAITING:
            break
    return Processed(entry=entry, classification=classification, steps=tuple(ran))


def process_all(
    entries: Iterable[CatalogEntry],
    stages: Stages,
    registry: Registry,
    store: Store,
    start: Step | None,
    through: Step | None = None,
) -> Batch:
    processed, failed, closed = [], [], []
    for entry in entries:
        try:
            processed.append(process(entry, stages, registry, store, start, through))
        except StepFailed as failure:
            failed.append(failure)
        except NoAccess:
            closed.append(entry)
    return Batch(processed=tuple(processed), failed=tuple(failed), closed=tuple(closed))


def classify_unsorted(rows: list[RegistryRow], classifier: Classifier, registry: Registry, store: Store) -> dict[str, Classification]:
    unsorted = [
        (row.entry, store.load_post(row.entry.source, row.entry.external_id))
        for row in rows
        if progress(row)[0] is Progress.UNSORTED
    ]
    if not unsorted:
        return {}
    found = classifier.classify(unsorted)
    for entry, _ in unsorted:
        registry.set_classification(entry, found[entry.external_id])
    return found


def made_by_another(rows: list[RegistryRow], store: Store, step: Step, current: Maker) -> tuple[list[RegistryRow], list[RegistryRow]]:
    another, unknown = [], []
    for row in rows:
        if not _done(row, step):
            continue
        maker = store.load_makers(row.entry.source, row.entry.external_id).get(step)
        if maker is None:
            unknown.append(row)
        elif maker != current:
            another.append(row)
    return another, unknown


def last_record(row: RegistryRow, step: Step) -> StepRecord | None:
    return next((record for record in row.steps if record.step is step), None)


def take_experience_notes(
    rows: list[RegistryRow], extractor: ExperienceExtractor, registry: Registry, store: Store, workers: int
) -> tuple[int, dict[str, str]]:
    waiting = [
        row
        for row in rows
        if row.classification is not None
        and Step.EXPERIENCE in route(row.classification)
        and _done(row, Step.TRANSCRIBE)
        and not store.has_experience_notes(row.entry.source, row.entry.external_id)
    ]
    taken = 0
    failed: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        asked = {
            pool.submit(
                extractor.extract,
                row.entry,
                row.classification.stage,
                store.load_transcripts(row.entry.source, row.entry.external_id),
                recorded_questions(store, row.entry.source, row.entry.external_id),
            ): row.entry
            for row in waiting
        }
        for future in as_completed(asked):
            entry = asked[future]
            try:
                notes = future.result()
            except Exception as error:
                failed[entry.external_id] = _short(error)
                registry.record_step(entry, Step.EXPERIENCE, StepState.FAILED, failed[entry.external_id], _now())
                logger.warning("%s: experience failed: %s", entry.external_id, failed[entry.external_id])
                continue
            store.save_experience_notes(entry.source, entry.external_id, notes)
            store.save_maker(entry.source, entry.external_id, Step.EXPERIENCE, extractor.maker, _now())
            registry.record_step(entry, Step.EXPERIENCE, StepState.DONE, f"{len(notes)} notes", _now())
            logger.info("%s: experience done (%s notes)", entry.external_id, len(notes))
            taken += 1
    return taken, failed

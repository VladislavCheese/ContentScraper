from dataclasses import dataclass
from datetime import datetime

from content_scraper.contract import Extractor, Publisher, Source, Transcriber
from content_scraper.models import CatalogEntry, RegistryRow, SoftQuestion, Status
from content_scraper.registry import Registry
from content_scraper.stages.soft import SoftSkills
from content_scraper.store import Store


class NoAccess(Exception):
    pass


@dataclass(frozen=True)
class Stages:
    source: Source
    transcriber: Transcriber
    extractor: Extractor
    publisher: Publisher


def process(entry: CatalogEntry, stages: Stages, registry: Registry, store: Store, again: bool) -> int:
    source = stages.source.name
    registry.add_catalog([entry], datetime.now())
    status = registry.find(source, entry.external_id).status
    if again:
        status = Status.DISCOVERED

    if status in (Status.DISCOVERED, Status.NO_ACCESS):
        post = stages.source.fetch(entry)
        if not post.has_access:
            registry.record_outcome(entry, Status.NO_ACCESS, 0, 0, datetime.now())
            raise NoAccess(f"the subscription does not open {entry.url}")
        store.save_post(source, post)
        registry.record_outcome(entry, Status.FETCHED, len(post.media), len(post.text), datetime.now())
        status = Status.FETCHED

    if status == Status.FETCHED:
        transcripts = stages.transcriber.transcribe(store.load_post(source, entry.external_id))
        store.save_transcripts(source, entry.external_id, transcripts)
        registry.set_status(entry, Status.TRANSCRIBED, datetime.now())
        status = Status.TRANSCRIBED

    if status == Status.TRANSCRIBED:
        notes = stages.extractor.extract(
            entry,
            store.load_post(source, entry.external_id),
            store.load_transcripts(source, entry.external_id),
            stages.publisher.topics(),
        )
        store.save_notes(source, entry.external_id, notes)
        registry.set_status(entry, Status.EXTRACTED, datetime.now())
        status = Status.EXTRACTED

    notes = store.load_notes(source, entry.external_id)
    if status == Status.EXTRACTED:
        stages.publisher.publish(entry, notes)
        registry.set_status(entry, Status.PUBLISHED, datetime.now())
    return len(notes)


def soft_questions(
    rows: list[RegistryRow], soft: SoftSkills, store: Store
) -> tuple[tuple[SoftQuestion, ...], dict[str, CatalogEntry]]:
    answers_by_interview = {}
    interviews = {}
    for row in rows:
        entry = row.entry
        if not store.has_soft_answers(entry.source, entry.external_id):
            transcripts = store.load_transcripts(entry.source, entry.external_id)
            store.save_soft_answers(entry.source, entry.external_id, soft.answers(entry, transcripts))
        answers = store.load_soft_answers(entry.source, entry.external_id)
        if answers:
            answers_by_interview[entry.external_id] = answers
            interviews[entry.external_id] = entry
    questions = soft.merged(answers_by_interview)
    store.save_soft_questions(questions)
    return questions, interviews

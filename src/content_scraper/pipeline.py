from dataclasses import dataclass
from datetime import datetime

from content_scraper.cards import Occurrence
from content_scraper.contract import Extractor, Publisher, Source, Transcriber
from content_scraper.models import CatalogEntry, RegistryRow, SoftQuestion, Status
from content_scraper.registry import Registry
from content_scraper.stages.card_ids import EMPTY_LEDGER, assigned
from content_scraper.stages.cards import (
    BEHAVIOURAL_POOL,
    TECHNICAL_POOL,
    BehaviouralDraft,
    CandidateAnswer,
    CardBuilder,
    GroupItem,
    Recording,
    TechnicalDraft,
    asked_notes,
    asked_soft,
)
from content_scraper.stages.soft import SoftSkills
from content_scraper.store import Store


class NoAccess(Exception):
    pass


@dataclass(frozen=True)
class CardsRun:
    cards: int
    new_ids: tuple[str, ...]
    retired_ids: tuple[str, ...]
    contradictions: dict[str, str]
    file_rewritten: bool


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


def build_cards(rows: list[RegistryRow], builder: CardBuilder, store: Store, regroup: bool, now: datetime) -> CardsRun:
    recordings = []
    for row in sorted(rows, key=lambda row: (row.entry.published_on, row.entry.external_id)):
        entry = row.entry
        source, post_id = entry.source, entry.external_id
        notes = asked_notes(post_id, store.load_notes(source, post_id)) if store.has_notes(source, post_id) else ()
        soft = (
            asked_soft(post_id, store.load_soft_answers(source, post_id))
            if store.has_soft_answers(source, post_id)
            else ()
        )
        if notes or soft:
            transcripts = store.load_transcripts(source, post_id) if store.has_transcripts(source, post_id) else ()
            recordings.append(Recording(entry=entry, transcripts=transcripts, notes=notes, soft=soft))

    facts = builder.facts(
        [
            (recording.entry, store.load_post(recording.entry.source, recording.entry.external_id).text)
            for recording in recordings
        ]
    )
    details = builder.details(recordings)
    occurrences = {
        recording.entry.external_id: Occurrence(
            post_id=recording.entry.external_id,
            asked_on=recording.entry.published_on,
            title=recording.entry.title,
            url=recording.entry.url,
            company=facts[recording.entry.external_id].company,
            stage=facts[recording.entry.external_id].stage,
            outcome=facts[recording.entry.external_id].outcome,
        )
        for recording in recordings
    }

    before = store.load_card_ledger()
    known = {pool: [] for pool in (TECHNICAL_POOL, BEHAVIOURAL_POOL)}
    for keys in (EMPTY_LEDGER if regroup else before).members.values():
        known[keys[0].split(":", 1)[0]].append(keys)
    notes_by_key = {asked.key: asked for recording in recordings for asked in recording.notes}
    soft_by_key = {asked.key: asked for recording in recordings for asked in recording.soft}
    technical_groups = builder.groups(
        [GroupItem(key=asked.key, label=asked.note.topic, question=asked.note.question) for asked in notes_by_key.values()],
        known[TECHNICAL_POOL],
    )
    behavioural_groups = builder.groups(
        [GroupItem(key=asked.key, label=None, question=asked.answer.question) for asked in soft_by_key.values()],
        known[BEHAVIOURAL_POOL],
    )
    ledger, identifiers = assigned(before, [*technical_groups, *behavioural_groups])
    store.save_card_ledger(ledger)

    def asked_at(post_ids: list[str]) -> tuple[Occurrence, ...]:
        return tuple(occurrences[post_id] for post_id in dict.fromkeys(post_ids))

    def offered(post_ids: list[str], keys: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                question
                for post_id, key in zip(post_ids, keys, strict=True)
                for question in details[post_id].follow_ups.get(key, ())
            )
        )

    technical_drafts = []
    for card_id, keys in zip(identifiers[: len(technical_groups)], technical_groups, strict=True):
        notes = tuple(notes_by_key[key] for key in keys)
        post_ids = [asked.post_id for asked in notes]
        technical_drafts.append(
            TechnicalDraft(card_id=card_id, notes=notes, follow_ups=offered(post_ids, keys), occurrences=asked_at(post_ids))
        )
    behavioural_drafts = []
    for card_id, keys in zip(identifiers[len(technical_groups) :], behavioural_groups, strict=True):
        asked = tuple(soft_by_key[key] for key in keys)
        post_ids = [item.post_id for item in asked]
        behavioural_drafts.append(
            BehaviouralDraft(
                card_id=card_id,
                answers=tuple(
                    CandidateAnswer(
                        asked=item,
                        candidate=facts[item.post_id].candidate,
                        given=details[item.post_id].given[item.key],
                    )
                    for item in asked
                ),
                follow_ups=offered(post_ids, keys),
                occurrences=asked_at(post_ids),
            )
        )

    technical = builder.technical(technical_drafts)
    cards = tuple(sorted((*technical.cards, *builder.behavioural(behavioural_drafts)), key=lambda card: card.id))
    rewritten = store.stored_cards() != cards
    if rewritten:
        store.save_cards(cards, now)
    return CardsRun(
        cards=len(cards),
        new_ids=tuple(identifier for identifier in identifiers if identifier not in before.members),
        retired_ids=tuple(identifier for identifier in ledger.retired if identifier not in before.retired),
        contradictions=technical.contradictions,
        file_rewritten=rewritten,
    )

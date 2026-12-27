from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from content_scraper.cards import Card, Occurrence, Origin, Retired, TopicOutline
from content_scraper.contract import Extractor, Publisher, Source, Transcriber
from content_scraper.models import CatalogEntry, RegistryRow, SoftQuestion, Status
from content_scraper.registry import Registry
from content_scraper.stages.card_ids import EMPTY_LEDGER, Ledger, assigned
from content_scraper.stages.cards import (
    BEHAVIOURAL_POOL,
    OWNER_POOL,
    TECHNICAL_POOL,
    BehaviouralDraft,
    CandidateAnswer,
    CardBuilder,
    GroupItem,
    Recording,
    TechnicalDraft,
    asked_notes,
    asked_soft,
    owner_cards,
    topic_subtopics,
    with_one_explanation_per_term,
)
from content_scraper.stages.owner_notes import OwnerPage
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
    owner_cards: dict[str, int]
    skipped_blocks: dict[str, int]
    pairs: tuple[tuple[str, str], ...]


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


def retired_cards(ledger: Ledger) -> tuple[Retired, ...]:
    return tuple(
        Retired(id=identifier, successor=successor)
        for identifier, successor in sorted(ledger.retired.items())
        if successor is not None
    )


def _joined(
    groups: Sequence[tuple[str, ...]], identifiers: Sequence[str], same: Sequence[Sequence[str]], position: dict[str, int]
) -> list[tuple[str, ...]]:
    place = {identifier: index for index, identifier in enumerate(identifiers)}
    joined: list[tuple[str, ...] | None] = list(groups)
    for group in same:
        indexes = sorted(place[identifier] for identifier in group if identifier in place)
        if len(indexes) < 2:
            continue
        keys = [key for index in indexes for key in groups[index]]
        joined[indexes[0]] = tuple(sorted(keys, key=position.__getitem__))
        for index in indexes[1:]:
            joined[index] = None
    return [group for group in joined if group is not None]


def build_cards(
    rows: list[RegistryRow],
    builder: CardBuilder,
    store: Store,
    regroup: bool,
    now: datetime,
    owner_pages: Sequence[OwnerPage],
) -> CardsRun:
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

    subtopics = topic_subtopics(owner_pages)
    owner = builder.owner_notes(owner_pages, subtopics)

    before = store.load_card_ledger()
    known = {pool: [] for pool in (TECHNICAL_POOL, BEHAVIOURAL_POOL, OWNER_POOL)}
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
    owner_groups = [note.keys for note in owner.notes]
    position = {key: index for index, key in enumerate((*notes_by_key, *soft_by_key))}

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

    ledger = before
    contradictions: dict[str, str] = {}
    while True:
        ledger, identifiers = assigned(ledger, [*technical_groups, *behavioural_groups, *owner_groups])
        store.save_card_ledger(ledger)
        technical_ids = identifiers[: len(technical_groups)]
        behavioural_ids = identifiers[len(technical_groups) : len(technical_groups) + len(behavioural_groups)]
        owner_ids = identifiers[len(technical_groups) + len(behavioural_groups) :]

        technical_drafts = []
        for card_id, keys in zip(technical_ids, technical_groups, strict=True):
            notes = tuple(notes_by_key[key] for key in keys)
            post_ids = [asked.post_id for asked in notes]
            technical_drafts.append(
                TechnicalDraft(
                    card_id=card_id,
                    notes=notes,
                    candidates=tuple(facts[post_id].candidate for post_id in post_ids),
                    follow_ups=offered(post_ids, keys),
                    occurrences=asked_at(post_ids),
                )
            )
        behavioural_drafts = []
        for card_id, keys in zip(behavioural_ids, behavioural_groups, strict=True):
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

        technical = builder.technical(technical_drafts, subtopics)
        contradictions = technical.contradictions
        cards: tuple[Card, ...] = (
            *technical.cards,
            *builder.behavioural(behavioural_drafts),
            *owner_cards(owner.notes, owner_ids),
        )
        same = builder.duplicates(cards)
        joined_technical = _joined(technical_groups, technical_ids, same, position)
        joined_behavioural = _joined(behavioural_groups, behavioural_ids, same, position)
        if len(joined_technical) == len(technical_groups) and len(joined_behavioural) == len(behavioural_groups):
            break
        technical_groups, behavioural_groups = joined_technical, joined_behavioural

    origin = {card.id: card.origin for card in cards}
    pairs = tuple(
        (noted, asked)
        for group in same
        for noted in group
        if origin[noted] is Origin.OWNER_NOTE
        for asked in group
        if origin[asked] is Origin.INTERVIEW
    )
    cards = tuple(sorted(with_one_explanation_per_term(cards), key=lambda card: card.id))
    retired = retired_cards(ledger)
    outline = tuple(TopicOutline(topic=topic, subtopics=listed) for topic, listed in subtopics.items())
    stored = store.stored_card_file()
    rewritten = stored is None or (stored.cards, stored.retired, stored.outline) != (cards, retired, outline)
    if rewritten:
        store.save_cards(cards, retired, outline, now)
    titles = {page.page_id: page.title for page in owner_pages}
    cards_of_page: dict[str, int] = {}
    for note in owner.notes:
        cards_of_page[titles[note.page_id]] = cards_of_page.get(titles[note.page_id], 0) + 1
    skipped_of_page: dict[str, int] = {}
    for page_id, blocks in owner.skipped_blocks.items():
        skipped_of_page[titles[page_id]] = skipped_of_page.get(titles[page_id], 0) + blocks
    return CardsRun(
        cards=len(cards),
        new_ids=tuple(identifier for identifier in ledger.members if identifier not in before.members),
        retired_ids=tuple(identifier for identifier in ledger.retired if identifier not in before.retired),
        contradictions=contradictions,
        file_rewritten=rewritten,
        owner_cards=cards_of_page,
        skipped_blocks=skipped_of_page,
        pairs=pairs,
    )

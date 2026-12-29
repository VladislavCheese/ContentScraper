from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from content_scraper.cards import NEEDS_A_NOTE, Card, CardKind, Occurrence, Origin, Retired, TopicOutline, Verification
from content_scraper.ingest import NoAccess, Stages, process
from content_scraper.models import CatalogEntry, RegistryRow, SoftQuestion
from content_scraper.stages.card_ids import EMPTY_LEDGER, Ledger, assigned
from content_scraper.stages.cards import (
    BEHAVIOURAL_POOL,
    COMPANY_POOL,
    EXPERIENCE_POOL,
    OWNER_POOL,
    TECHNICAL_POOL,
    AdviceDraft,
    BehaviouralDraft,
    CandidateAnswer,
    CardBuilder,
    CompanyQuestionsDraft,
    GroupItem,
    Recording,
    TechnicalDraft,
    AskedExperience,
    asked_experience,
    asked_in,
    asked_notes,
    asked_soft,
    owner_cards,
    topic_subtopics,
    with_one_explanation_per_sense,
)
from content_scraper.stages.extract import _question_key, _transcript_lines
from content_scraper.stages.owner_notes import OwnerPage, note_url
from content_scraper.stages.publish_notion import CODE_MARK
from content_scraper.stages.recheck import CardReviewer, CorrectionAuditor, RetellingChecker
from content_scraper.stages.verify import (
    Audit,
    CardVerifier,
    EditedField,
    GoldAgreement,
    Review,
    Verdict,
    batches,
    gold_agreement,
    gold_card,
    gold_entries,
    pending,
    pending_retelling,
    repeat_difference,
    repeat_sample,
    verified,
    waiting_for_audit,
    waiting_for_review,
)
from content_scraper.stages.publish_cards import CardBasePublisher, Published
from content_scraper.stages.publish_fixes import FixesPublished, NoteFix, NoteFixesPublisher
from content_scraper.stages.soft import SoftSkills
from content_scraper.store import Store


VERDICTS = "verification"
GOLD_VERDICTS = "verification_gold"
REPEAT_VERDICTS = "verification_repeat"
REVIEWS = "verification_review"
AUDITS = "verification_audit"
MIN_COMPANY_QUESTIONS = 2
PERSONAL_KINDS = (CardKind.BEHAVIOURAL, CardKind.EXPERIENCE)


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
    unverified: tuple[Card, ...]
    retired: tuple[Retired, ...]
    outline: tuple[TopicOutline, ...]
    recordings: dict[str, str]
    advice_cards: int
    company_cards: int
    notes_joined: int


@dataclass(frozen=True)
class Checkers:
    verifier: CardVerifier
    retelling: RetellingChecker
    reviewer: CardReviewer
    auditor: CorrectionAuditor

    @property
    def model_calls(self) -> int:
        return sum(checker.model_calls for checker in (self.verifier, self.retelling, self.reviewer, self.auditor))


@dataclass(frozen=True)
class VerifyRun:
    waiting: int
    checked: int
    retold: tuple[int, int]
    reviewed: tuple[int, int]
    audited: tuple[int, int]
    refused: dict[str, str]
    file_rewritten: bool


@dataclass(frozen=True)
class RepeatRun:
    compared: int
    differing: tuple[tuple[str, str, str], ...]
    refused: dict[str, str]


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


def _pool(key: str) -> str:
    return key.split(":", 1)[0]


def _carrying(groups: Sequence[tuple[str, ...]], riders: dict[str, tuple[str, ...]]) -> list[tuple[str, ...]]:
    return [(*group, *(rider for key in group for rider in riders.get(key, ()))) for group in groups]


def _asked_where(card: Card, more: Sequence[Occurrence]) -> Card:
    known = {occurrence.post_id for occurrence in card.occurrences}
    added = {occurrence.post_id: occurrence for occurrence in more if occurrence.post_id not in known}
    if not added:
        return card
    everywhere = sorted((*card.occurrences, *added.values()), key=lambda occurrence: (occurrence.asked_on, occurrence.post_id))
    return card.model_copy(update={"occurrences": tuple(everywhere)})


def _without_ids_no_reader_saw(ledger: Ledger, store: Store) -> Ledger:
    if not store.cards_path.exists():
        shown: set[str] = set()
    else:
        stored = store.stored_card_file()
        if stored is None:
            return ledger
        shown = {card.id for card in stored.cards} | {entry.id for entry in stored.retired}
    retired = {old: new for old, new in ledger.retired.items() if new is None or old in shown}
    return Ledger(next_number=ledger.next_number, members=ledger.members, retired=retired)


def pointing_at_the_same_question(cards: Sequence[Card], pairs: Sequence[tuple[str, str]]) -> tuple[Card, ...]:
    asked_the_same: dict[str, str] = {}
    for noted, asked in pairs:
        if asked_the_same.setdefault(noted, asked) != asked:
            raise ValueError(f"the owner's note {noted} repeats two interview cards: {asked_the_same[noted]} and {asked}")
    return tuple(
        Card.model_validate(card.model_dump() | {"same_as": asked_the_same[card.id]}) if card.id in asked_the_same else card
        for card in cards
    )


def build_cards(
    rows: list[RegistryRow],
    builder: CardBuilder,
    store: Store,
    regroup: bool,
    now: datetime,
    owner_pages: Sequence[OwnerPage],
) -> CardsRun:
    recordings = []
    told_by_key: dict[str, AskedExperience] = {}
    kinds = {row.entry.external_id: row.classification for row in rows}
    for row in sorted(rows, key=lambda row: (row.entry.published_on, row.entry.external_id)):
        entry = row.entry
        source, post_id = entry.source, entry.external_id
        notes = asked_notes(post_id, store.load_notes(source, post_id)) if store.has_notes(source, post_id) else ()
        soft = (
            asked_soft(post_id, store.load_soft_answers(source, post_id))
            if store.has_soft_answers(source, post_id)
            else ()
        )
        told = (
            asked_experience(post_id, store.load_experience_notes(source, post_id))
            if store.has_experience_notes(source, post_id)
            else ()
        )
        if notes or soft or told:
            transcripts = store.load_transcripts(source, post_id) if store.has_transcripts(source, post_id) else ()
            recordings.append(Recording(entry=entry, transcripts=transcripts, notes=notes, soft=soft))
            told_by_key.update({asked.key: asked for asked in told})

    written = {
        recording.entry.external_id: store.load_post(recording.entry.source, recording.entry.external_id).text
        for recording in recordings
    }
    spoken = {recording.entry.external_id: " ".join(_transcript_lines(recording.transcripts)) for recording in recordings}
    facts = builder.facts([(recording.entry, written[recording.entry.external_id]) for recording in recordings])
    details = builder.details([recording for recording in recordings if recording.notes or recording.soft])
    occurrences = {
        recording.entry.external_id: asked_in(
            recording.entry, kinds[recording.entry.external_id], facts[recording.entry.external_id]
        )
        for recording in recordings
    }

    subtopics = topic_subtopics(owner_pages)
    owner = builder.owner_notes(owner_pages, subtopics)

    before = store.load_card_ledger()
    known = {pool: [] for pool in (TECHNICAL_POOL, BEHAVIOURAL_POOL, OWNER_POOL, EXPERIENCE_POOL, COMPANY_POOL)}
    riders: dict[str, tuple[str, ...]] = {}
    for keys in (EMPTY_LEDGER if regroup else before).members.values():
        known[_pool(keys[0])].append(keys)
        joined_before = tuple(key for key in keys if _pool(key) == EXPERIENCE_POOL and key in told_by_key)
        if joined_before and _pool(keys[0]) in (TECHNICAL_POOL, BEHAVIOURAL_POOL):
            riders[keys[0]] = joined_before
    settled = {key for groups in known.values() for keys in groups for key in keys}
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
    position = {key: index for index, key in enumerate((*notes_by_key, *soft_by_key, *told_by_key))}
    riding = {rider for joined_before in riders.values() for rider in joined_before}
    experience_groups = builder.groups(
        [
            GroupItem(key=asked.key, label=asked.note.theme, question=asked.note.question)
            for asked in told_by_key.values()
            if _pool(asked.key) == EXPERIENCE_POOL and asked.key not in riding
        ],
        known[EXPERIENCE_POOL],
    )
    fresh_groups = [group for group in experience_groups if settled.isdisjoint(group)]
    experience_groups = [group for group in experience_groups if not settled.isdisjoint(group)]
    asked_of_company: dict[str, list[str]] = {}
    for asked in told_by_key.values():
        if _pool(asked.key) == COMPANY_POOL:
            asked_of_company.setdefault(asked.note.theme, []).append(asked.key)
    company_groups = [tuple(keys) for _, keys in sorted(asked_of_company.items()) if len(keys) >= MIN_COMPANY_QUESTIONS]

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
        ledger, identifiers = assigned(
            ledger,
            [
                *_carrying(technical_groups, riders),
                *_carrying(behavioural_groups, riders),
                *owner_groups,
                *experience_groups,
                *company_groups,
            ],
        )
        store.save_card_ledger(ledger)
        handed = iter(identifiers)
        technical_ids, behavioural_ids, owner_ids, experience_ids, company_ids = (
            tuple(next(handed) for _ in groups)
            for groups in (technical_groups, behavioural_groups, owner_groups, experience_groups, company_groups)
        )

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
        anchors = dict(zip((*technical_ids, *behavioural_ids), (*technical_groups, *behavioural_groups), strict=True))
        asked_directly = (*technical.cards, *builder.behavioural(behavioural_drafts))
        if fresh_groups:
            repeats = builder.repeated(
                {group[0]: told_by_key[group[0]].note.question for group in fresh_groups},
                [card for card in asked_directly if card.kind in PERSONAL_KINDS],
            )
            for group in fresh_groups:
                repeated_card = repeats[group[0]]
                if repeated_card is None:
                    experience_groups.append(group)
                else:
                    anchor = anchors[repeated_card][0]
                    riders[anchor] = (*riders.get(anchor, ()), *group)
            fresh_groups = []
            continue

        advice_drafts = []
        for card_id, keys in zip(experience_ids, experience_groups, strict=True):
            told = tuple(told_by_key[key] for key in keys)
            in_the_group = {_question_key(asked.note.question) for asked in told}
            advice_drafts.append(
                AdviceDraft(
                    card_id=card_id,
                    notes=told,
                    follow_ups=tuple(
                        dict.fromkeys(
                            asked.asked_next
                            for asked in told
                            if asked.asked_next is not None and _question_key(asked.asked_next) not in in_the_group
                        )
                    ),
                    occurrences=asked_at([asked.post_id for asked in told]),
                )
            )
        company_drafts = [
            CompanyQuestionsDraft(
                card_id=card_id,
                theme=told_by_key[keys[0]].note.theme,
                notes=tuple(told_by_key[key] for key in keys),
                occurrences={told_by_key[key].post_id: occurrences[told_by_key[key].post_id] for key in keys},
            )
            for card_id, keys in zip(company_ids, company_groups, strict=True)
        ]
        joined_at = {
            card_id: [occurrences[told_by_key[rider].post_id] for key in keys for rider in riders.get(key, ())]
            for card_id, keys in anchors.items()
        }
        cards: tuple[Card, ...] = (
            *(_asked_where(card, joined_at[card.id]) for card in asked_directly),
            *owner_cards(owner.notes, owner_ids),
            *builder.advice(advice_drafts, subtopics),
            *builder.company_questions(company_drafts),
        )
        same = [
            tuple(identifier for identifier in group if identifier not in company_ids)
            for group in builder.duplicates(cards)
        ]
        written_from = dict(zip(experience_ids, experience_groups, strict=True))
        moved = set()
        for group in same:
            asked_already = sorted(identifier for identifier in group if identifier in anchors)
            if not asked_already:
                continue
            anchor = anchors[asked_already[0]][0]
            for identifier in group:
                if identifier in written_from:
                    riders[anchor] = (*riders.get(anchor, ()), *written_from[identifier])
                    moved.add(identifier)
        kept_groups = [group for identifier, group in written_from.items() if identifier not in moved]
        kept_ids = [identifier for identifier in written_from if identifier not in moved]
        joined_technical = _joined(technical_groups, technical_ids, same, position)
        joined_behavioural = _joined(behavioural_groups, behavioural_ids, same, position)
        joined_experience = _joined(kept_groups, kept_ids, same, position)
        if (
            not moved
            and len(joined_technical) == len(technical_groups)
            and len(joined_behavioural) == len(behavioural_groups)
            and len(joined_experience) == len(experience_groups)
        ):
            break
        technical_groups, behavioural_groups, experience_groups = joined_technical, joined_behavioural, joined_experience

    ledger = _without_ids_no_reader_saw(ledger, store)
    store.save_card_ledger(ledger)
    origin = {card.id: card.origin for card in cards}
    pairs = tuple(
        (noted, asked)
        for group in same
        for noted in group
        if origin[noted] is Origin.OWNER_NOTE
        for asked in group
        if origin[asked] is Origin.INTERVIEW
    )
    cards = builder.in_own_words(pointing_at_the_same_question(cards, pairs), written, spoken)
    cards = tuple(sorted(with_one_explanation_per_sense(cards, builder.senses(cards)), key=lambda card: card.id))
    retired = retired_cards(ledger)
    outline = tuple(TopicOutline(topic=topic, subtopics=listed) for topic, listed in subtopics.items())
    rewritten = _saved_when_changed(store, judged(store, cards), retired, outline, now)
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
        unverified=cards,
        retired=retired,
        outline=outline,
        recordings={recording.entry.external_id: recording.entry.source for recording in recordings},
        advice_cards=len(experience_groups),
        company_cards=len(company_groups),
        notes_joined=sum(len(joined_now) for joined_now in riders.values()),
    )


def stored_verdicts(store: Store, kind: str) -> dict[str, Verdict]:
    return {name: Verdict.model_validate(record) for name, record in store.load_records(kind).items()}


def stored_reviews(store: Store) -> dict[str, Review]:
    return {name: Review.model_validate(record) for name, record in store.load_records(REVIEWS).items()}


def stored_audits(store: Store) -> dict[str, Audit]:
    return {name: Audit.model_validate(record) for name, record in store.load_records(AUDITS).items()}


def judged(store: Store, cards: Sequence[Card]) -> tuple[Card, ...]:
    return verified(cards, stored_verdicts(store, VERDICTS), stored_reviews(store), stored_audits(store))


def verify_cards(built: CardsRun, checkers: Checkers, store: Store, limit: int | None, now: datetime) -> VerifyRun:
    flagged = store.cards_lessons_disagree_with()
    raw = built.unverified
    waiting = pending(raw, stored_verdicts(store, VERDICTS))
    chosen = [card for batch in batches(waiting, flagged) for card in batch][:limit]
    checked = checkers.verifier.check(chosen, flagged, _kept(store, VERDICTS))

    retold = pending_retelling(raw, stored_verdicts(store, VERDICTS))
    told = checkers.retelling.check(
        retold[:limit],
        lambda post_id: _transcript_lines(store.load_transcripts(built.recordings[post_id], post_id)),
        _kept(store, VERDICTS),
    )

    verdicts = stored_verdicts(store, VERDICTS)
    doubted = waiting_for_review(raw, verdicts, stored_reviews(store))
    reviewed = checkers.reviewer.check(doubted[:limit], _kept(store, REVIEWS))

    corrected = waiting_for_audit(raw, verdicts, stored_audits(store))
    reasons = {card.id: verdicts[card.id].reason for card in corrected}
    audited = checkers.auditor.check(corrected[:limit], reasons, _kept(store, AUDITS))

    return VerifyRun(
        waiting=len(waiting),
        checked=len(checked.verdicts),
        retold=(len(retold), len(told.verdicts)),
        reviewed=(len(doubted), len(reviewed.verdicts)),
        audited=(len(corrected), len(audited.verdicts)),
        refused=checked.refused | told.refused | reviewed.refused | audited.refused,
        file_rewritten=_saved_when_changed(store, judged(store, raw), built.retired, built.outline, now),
    )


def verify_gold(verifier: CardVerifier, store: Store) -> tuple[GoldAgreement, dict[str, str]]:
    entries = gold_entries()
    waiting = pending([gold_card(entry) for entry in entries], stored_verdicts(store, GOLD_VERDICTS))
    checked = verifier.check(waiting, (), _kept(store, GOLD_VERDICTS))
    return gold_agreement(entries, stored_verdicts(store, GOLD_VERDICTS)), checked.refused


def verify_again(built: CardsRun, verifier: CardVerifier, store: Store, size: int) -> RepeatRun:
    first = stored_verdicts(store, VERDICTS)
    sample = repeat_sample(built.unverified, first, size)
    checked = verifier.check(pending(sample, stored_verdicts(store, REPEAT_VERDICTS)), (), _kept(store, REPEAT_VERDICTS))
    compared, differing = repeat_difference(sample, first, stored_verdicts(store, REPEAT_VERDICTS))
    return RepeatRun(
        compared=compared,
        differing=tuple((card_id, before.value, after.value) for card_id, before, after in differing),
        refused=checked.refused,
    )


def publish_card_base(publisher: CardBasePublisher, store: Store) -> Published:
    stored = store.stored_card_file()
    if stored is None:
        raise ValueError(f"{store.cards_path} is not there or is of another version: build the cards first")
    return publisher.publish(stored.cards, stored.retired)


def _as_written(text: str) -> str:
    return " ".join(text.replace(CODE_MARK, "").split())


def _line_of(fragment: str, page_id: str, lines: Sequence[tuple[str, str]]) -> str | None:
    holding = [block_id for block_id, text in lines if _as_written(fragment) in _as_written(text)]
    return note_url(page_id, holding[0]) if len(holding) == 1 else None


def note_fixes(
    cards: Sequence[Card],
    reviews: dict[str, Review],
    page_titles: dict[str, str],
    page_lines: Mapping[str, Sequence[tuple[str, str]]],
) -> tuple[NoteFix, ...]:
    fixes = []
    for card in cards:
        if card.origin is not Origin.OWNER_NOTE or card.verification not in NEEDS_A_NOTE:
            continue
        page_id = card.note_url.rsplit("/", 1)[1].split("#", 1)[0]
        if page_id not in page_titles:
            raise ValueError(f"card {card.id}: no page of the owner is known under {page_id}")
        review = reviews.get(card.id)
        told = review is not None and review.reason == card.verification_note
        corrected = card.verification is Verification.CORRECTED
        fixes.append(
            NoteFix(
                card_id=card.id,
                page_title=page_titles[page_id],
                question=card.question,
                note_url=card.note_url,
                corrected=corrected,
                what_is_wrong=card.verification_note,
                source_says=review.source_says if told else None,
                replacements=tuple(
                    (edit.old, edit.new, _line_of(edit.old, page_id, page_lines[page_id]))
                    for edit in review.edits
                    if edit.field is EditedField.ANSWER
                )
                if told and corrected
                else (),
                sources=card.sources,
            )
        )
    return tuple(sorted(fixes, key=lambda fix: (fix.page_title, fix.card_id)))


def publish_note_fixes(publisher: NoteFixesPublisher, store: Store) -> FixesPublished:
    stored = store.stored_card_file()
    if stored is None:
        raise ValueError(f"{store.cards_path} is not there or is of another version: build the cards first")
    return publisher.publish(
        note_fixes(stored.cards, stored_reviews(store), store.owner_page_titles(), store.owner_page_lines())
    )


def _kept(store: Store, kind: str) -> Callable[[Verdict | Review | Audit], None]:
    return lambda record: store.save_record(kind, record.card_id, record.model_dump(mode="json"))


def _saved_when_changed(
    store: Store, cards: tuple[Card, ...], retired: tuple[Retired, ...], outline: tuple[TopicOutline, ...], now: datetime
) -> bool:
    stored = store.stored_card_file()
    changed = stored is None or (stored.cards, stored.retired, stored.outline) != (cards, retired, outline)
    if changed:
        store.save_cards(cards, retired, outline, now)
    return changed

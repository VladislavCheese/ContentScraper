import json
import logging
import random
import re
import threading
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from importlib import resources
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from content_scraper.cards import (
    MAX_BONUS_POINTS,
    MAX_KEY_POINTS,
    MIN_KEY_POINTS,
    NEEDS_A_NOTE,
    Card,
    CardKind,
    Occurrence,
    Origin,
    Outcome,
    Term,
    Verification,
    fingerprint,
)
from content_scraper.stages import verify_prompts as prompts
from content_scraper.stages.card_prompts import NO_ANSWER_GIVEN
from content_scraper.stages.extract import ExtractError, opened_page

logger = logging.getLogger(__name__)

CHECKED_KINDS = (CardKind.THEORY, CardKind.CODE, CardKind.DESIGN)
VERIFY_BATCH = 6
REVIEW_BATCH = 2
AUDIT_BATCH = 3
VERIFY_BATCH_CHARS = 12_000
MAX_SOURCES = 4
GOLD_FILE = "verification_gold.json"
GOLD_POST = "gold"
REPEAT_SEED = 20261227
QUESTION_CHARS = 90
CODE_MARK = "`"
RUSSIAN = "ru"
CYRILLIC = re.compile("[а-яё]", re.IGNORECASE)
BLANK_LINES = re.compile(r"\n{3,}")
TRAILING_SPACES = re.compile(r"[ \t]+\n")
DOUBLE_SPACES = re.compile(r"(?<=\S) {2,}")
CODE_FENCE = "```"
FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)

AskWithWeb = Callable[[str, dict, str, str], tuple[object, frozenset[str]]]


class Finding(StrEnum):
    CONFIRMED = "confirmed"
    WRONG = "wrong"
    DISPUTED = "disputed"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("*", mode="before")
    @classmethod
    def _stripped(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class Correction(_Strict):
    answer: str = Field(min_length=1)
    key_points: tuple[str, ...]
    bonus_points: tuple[str, ...]
    common_mistake: str | None
    terms: tuple[Term, ...]


class Verdict(_Strict):
    card_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    finding: Finding
    reason: str
    sources: tuple[str, ...] = Field(min_length=1)
    correction: Correction | None
    checked_at: datetime


class EditedField(StrEnum):
    ANSWER = "answer"
    KEY_POINTS = "key_points"
    BONUS_POINTS = "bonus_points"
    COMMON_MISTAKE = "common_mistake"
    TERMS = "terms"


class Edit(_Strict):
    field: EditedField
    old: str = Field(min_length=1)
    new: str


class Review(_Strict):
    card_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    finding: Finding
    reason: str
    source_says: str
    depends_on_version: bool
    sources: tuple[str, ...] = Field(min_length=1)
    edits: tuple[Edit, ...]
    correction: Correction | None
    checked_at: datetime


class Audit(_Strict):
    card_id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    supported: bool
    reason: str
    depends_on_version: bool
    version: str
    sources: tuple[str, ...] = Field(min_length=1)
    edits: tuple[Edit, ...]
    correction: Correction | None
    checked_at: datetime


class GoldEntry(_Strict):
    id: str = Field(min_length=1)
    expected: Verification
    altered: bool
    why: str = Field(min_length=1)
    references: tuple[str, ...] = Field(min_length=1)
    kind: CardKind
    topic: str = Field(min_length=1)
    subtopic: str = Field(min_length=1)
    language: str = Field(min_length=2)
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    key_points: tuple[str, ...]
    bonus_points: tuple[str, ...]
    common_mistake: str | None
    terms: tuple[Term, ...]


class _EntryReply(_Strict):
    number: int
    finding: Finding
    reason: str
    sources: list[str]
    correction: Correction | None


class _Listed(_Strict):
    cards: list[dict]


class _Refused(Exception):
    pass


@dataclass(frozen=True)
class Checked[Record]:
    verdicts: tuple[Record, ...]
    refused: dict[str, str]


@dataclass(frozen=True)
class Standing:
    text: Card
    verification: Verification
    note: str | None
    checked_at: datetime
    sources: tuple[str, ...]


@dataclass(frozen=True)
class GoldAgreement:
    checked: int
    agreed: int
    altered_caught: int
    altered_checked: int
    misses: tuple[tuple[str, Verification, Verification], ...]


def checkable(card: Card) -> bool:
    return card.kind in CHECKED_KINDS or (card.kind is CardKind.EXPERIENCE and card.origin is Origin.INTERVIEW)


def verification_of(card: Card, verdict: Verdict) -> Verification:
    if verdict.finding is Finding.CONFIRMED:
        return Verification.CONFIRMED
    if verdict.finding is Finding.WRONG and card.origin is Origin.INTERVIEW:
        return Verification.CORRECTED
    return Verification.DISPUTED


def advises(card: Card) -> bool:
    asked_about_the_person = card.kind is CardKind.BEHAVIOURAL and card.origin is Origin.INTERVIEW
    return asked_about_the_person and card.answer_post_id is None and card.answer != NO_ANSWER_GIVEN


def retold(card: Card) -> bool:
    return card.kind is CardKind.BEHAVIOURAL and card.origin is Origin.INTERVIEW and not advises(card)


def own_story(card: Card) -> bool:
    return card.origin is Origin.OWNER_NOTE and card.kind not in CHECKED_KINDS


def states_nothing_to_check(card: Card) -> bool:
    return own_story(card) or advises(card)


def applies(card: Card, verdict: Verdict | None) -> bool:
    return verdict is not None and (checkable(card) or retold(card)) and verdict.fingerprint == fingerprint(card)


def pending(cards: Sequence[Card], verdicts: Mapping[str, Verdict]) -> list[Card]:
    return [card for card in cards if checkable(card) and not applies(card, verdicts.get(card.id))]


def pending_retelling(cards: Sequence[Card], verdicts: Mapping[str, Verdict]) -> list[Card]:
    return [card for card in cards if retold(card) and not applies(card, verdicts.get(card.id))]


def after(card: Card, correction: Correction | None) -> Card:
    if correction is None:
        return card
    return card.model_copy(
        update={
            "answer": correction.answer,
            "key_points": correction.key_points,
            "bonus_points": correction.bonus_points,
            "common_mistake": correction.common_mistake,
            "terms": correction.terms,
        }
    )


def after_the_first_check(card: Card, verdict: Verdict) -> Standing:
    verification = verification_of(card, verdict)
    return Standing(
        text=after(card, verdict.correction),
        verification=verification,
        note=verdict.reason if verification in NEEDS_A_NOTE else None,
        checked_at=verdict.checked_at,
        sources=verdict.sources,
    )


def waiting_for_review(
    cards: Sequence[Card], verdicts: Mapping[str, Verdict], reviews: Mapping[str, Review]
) -> list[Card]:
    return [
        first.text
        for first in _first_checks(cards, verdicts)
        if first.verification is Verification.DISPUTED and not _given_for(reviews.get(first.text.id), first.text)
    ]


def waiting_for_audit(cards: Sequence[Card], verdicts: Mapping[str, Verdict], audits: Mapping[str, Audit]) -> list[Card]:
    return [
        first.text
        for first in _first_checks(cards, verdicts)
        if first.verification is Verification.CORRECTED
        and checkable(first.text)
        and not _given_for(audits.get(first.text.id), first.text)
    ]


def standing(card: Card, verdict: Verdict | None, review: Review | None, audit: Audit | None) -> Standing | None:
    if verdict is None or not applies(card, verdict):
        return None
    first = after_the_first_check(card, verdict)
    if first.verification is Verification.DISPUTED and review is not None and _given_for(review, first.text):
        if review.finding is Finding.CONFIRMED:
            return Standing(after(first.text, review.correction), Verification.CONFIRMED, None, review.checked_at, review.sources)
        if review.finding is Finding.WRONG and verdict.finding is Finding.WRONG:
            return Standing(
                after(first.text, review.correction), Verification.CORRECTED, review.reason, review.checked_at, review.sources
            )
        kept = first.text if review.finding is Finding.WRONG else after(first.text, review.correction)
        return Standing(kept, Verification.DISPUTED, review.reason, review.checked_at, review.sources)
    if first.verification is Verification.CORRECTED and checkable(card) and audit is not None and _given_for(audit, first.text):
        if audit.supported:
            sources = tuple(dict.fromkeys((*first.sources, *audit.sources)))
            return Standing(after(first.text, audit.correction), Verification.CORRECTED, first.note, audit.checked_at, sources)
        return Standing(card, Verification.DISPUTED, audit.reason, audit.checked_at, audit.sources)
    return first


def verified(
    cards: Sequence[Card], verdicts: Mapping[str, Verdict], reviews: Mapping[str, Review], audits: Mapping[str, Audit]
) -> tuple[Card, ...]:
    fixed_terms: dict[tuple[str, str, str], Term] = {}
    checked: dict[str, Card] = {}
    for card in sorted(cards, key=lambda card: card.id):
        if states_nothing_to_check(card):
            checked[card.id] = Card.model_validate(card.model_dump() | {"verification": Verification.NOT_APPLICABLE})
            continue
        found = standing(card, verdicts.get(card.id), reviews.get(card.id), audits.get(card.id))
        if found is None:
            continue
        for before, fixed in zip(card.terms, found.text.terms, strict=True):
            if before.explanation != fixed.explanation:
                fixed_terms.setdefault((card.language, fixed.name.casefold(), before.explanation), fixed)
        checked[card.id] = Card.model_validate(
            found.text.model_dump()
            | {
                "verification": found.verification,
                "verification_note": found.note,
                "verified_on": found.checked_at.date(),
                "sources": found.sources,
            }
        )
    return tuple(
        card.model_copy(
            update={
                "terms": tuple(
                    fixed_terms.get((card.language, term.name.casefold(), term.explanation), term) for term in card.terms
                )
            }
        )
        for card in (checked.get(card.id, card) for card in cards)
    )


def in_order(cards: Sequence[Card], flagged: Collection[str]) -> list[Card]:
    return [card for batch in batches(cards, flagged) for card in batch]


def batches(cards: Sequence[Card], flagged: Collection[str], size: int = VERIFY_BATCH) -> list[tuple[Card, ...]]:
    only_rejected = Counter(_posts(card) for card in cards if _asked_only_where_rejected(card))

    def rank(card: Card) -> tuple:
        if card.id in flagged:
            return (0, 0, "")
        if card.origin is Origin.OWNER_NOTE:
            return (3, 0, "")
        if _asked_only_where_rejected(card):
            posts = _posts(card)
            return (1, -only_rejected[posts], ",".join(posts))
        return (2, -len(card.occurrences), "")

    buckets: dict[tuple, list[Card]] = {}
    for card in sorted(cards, key=lambda card: (rank(card), card.id)):
        buckets.setdefault((rank(card)[0], card.topic, card.subtopic), []).append(card)
    cut: list[tuple[Card, ...]] = []
    for bucket in buckets.values():
        batch: list[Card] = []
        for card in bucket:
            if batch and (len(batch) == size or sum(map(_size, batch)) + _size(card) > VERIFY_BATCH_CHARS):
                cut.append(tuple(batch))
                batch = []
            batch.append(card)
        cut.append(tuple(batch))
    return sorted(cut, key=lambda batch: (rank(batch[0]), batch[0].id))


def subtopic_section(card: Card) -> str:
    return f"<subtopic>\nTopic: {card.topic}\nSubtopic: {card.subtopic}\n</subtopic>"


def card_section(number: int, card: Card, attribute: str, closing: Sequence[str] = ()) -> str:
    lines = [
        f'<card number="{number}" kind="{card.kind}" language="{card.language}" {attribute}>',
        f"Question: {card.question}",
        f"Answer:\n{card.answer}",
        "Must-have points:",
        *(f"- {point}" for point in card.key_points),
    ]
    if card.bonus_points:
        lines.append("Bonus points:")
        lines.extend(f"- {point}" for point in card.bonus_points)
    if card.common_mistake is not None:
        lines.append(f"Common mistake: {card.common_mistake}")
    if card.terms:
        lines.append("Terms:")
        lines.extend(f"- {term.name}: {term.explanation}" for term in card.terms)
    lines.extend(closing)
    lines.append("</card>")
    return "\n".join(lines)


def verify_request(batch: Sequence[Card]) -> str:
    sections = [subtopic_section(batch[0])]
    for number, card in enumerate(batch, start=1):
        rewrite = "yes" if card.origin is Origin.INTERVIEW else "no"
        sections.append(card_section(number, card, f'rewrite="{rewrite}"'))
    sections.append("Check these cards against primary sources.")
    return "\n\n".join(sections)


class BatchedCheck:
    def __init__(self, ask: AskWithWeb, *, workers: int, now: Callable[[], datetime]):
        self._ask = ask
        self._workers = workers
        self._now = now
        self._guard = threading.Lock()
        self.model_calls = 0

    def _checked[Entry: BaseModel, Record: BaseModel](
        self,
        what: str,
        cut: Sequence[tuple[Card, ...]],
        prompt: str,
        schema: dict,
        request: Callable[[tuple[Card, ...]], str],
        entry_model: type[Entry],
        record: Callable[[Card, Entry, frozenset[str], datetime], Record],
        keep: Callable[[Record], None],
    ) -> Checked[Record]:
        records: list[Record] = []
        refused: dict[str, str] = {}

        def job(batch: tuple[Card, ...]) -> None:
            label = f"{what} {batch[0].topic} / {batch[0].subtopic} ({batch[0].id} and {len(batch) - 1} more)"
            with self._guard:
                self.model_calls += 1
            logger.info("%s: asking the model", label)
            try:
                output, opened = self._ask(prompt, schema, request(batch), label)
                listed = [entry_model.model_validate(entry) for entry in _Listed.model_validate(output).cards]
                entries = {entry.number: entry for entry in listed}
                if len(entries) != len(listed) or sorted(entries) != list(range(1, len(batch) + 1)):
                    raise _Refused(f"expected the numbers 1 to {len(batch)} once each")
            except ExtractError as problem:
                with self._guard:
                    refused.update({card.id: _one_line(str(problem)) for card in batch})
                return
            except (ValidationError, _Refused) as problem:
                with self._guard:
                    refused.update({card.id: f"{label}: {_one_line(str(problem))}" for card in batch})
                return
            for number, card in enumerate(batch, start=1):
                try:
                    made = record(card, entries[number], opened, self._now())
                except (_Refused, ValidationError) as problem:
                    with self._guard:
                        refused[card.id] = _one_line(str(problem))
                    continue
                with self._guard:
                    keep(made)
                    records.append(made)

        if cut:
            with ThreadPoolExecutor(max_workers=self._workers) as pool:
                futures = [pool.submit(job, batch) for batch in cut]
            for future in futures:
                future.result()
        return Checked(verdicts=tuple(records), refused=refused)


class CardVerifier(BatchedCheck):
    def check(self, cards: Sequence[Card], flagged: Collection[str], keep: Callable[[Verdict], None]) -> Checked[Verdict]:
        return self._checked(
            "verify",
            batches(cards, flagged),
            prompts.VERIFY_PROMPT,
            prompts.VERIFY_SCHEMA,
            verify_request,
            _EntryReply,
            _verdict,
            keep,
        )


def gold_entries() -> tuple[GoldEntry, ...]:
    raw = json.loads(resources.files("content_scraper.stages").joinpath(GOLD_FILE).read_text(encoding="utf-8"))
    entries = tuple(GoldEntry.model_validate(entry) for entry in raw)
    if len({entry.id for entry in entries}) != len(entries):
        raise ValueError("a gold card id is repeated")
    return entries


def gold_card(entry: GoldEntry) -> Card:
    return Card(
        id=entry.id,
        origin=Origin.INTERVIEW,
        kind=entry.kind,
        topic=entry.topic,
        subtopic=entry.subtopic,
        language=entry.language,
        question=entry.question,
        answer=entry.answer,
        answer_post_id=None,
        answer_by_author=None,
        key_points=entry.key_points,
        bonus_points=entry.bonus_points,
        follow_ups=(),
        common_mistake=entry.common_mistake,
        terms=entry.terms,
        verification=Verification.UNCHECKED,
        verification_note=None,
        verified_on=None,
        sources=(),
        occurrences=(
            Occurrence(
                post_id=GOLD_POST,
                asked_on=date(2026, 1, 1),
                title=GOLD_POST,
                url=GOLD_POST,
                company=None,
                stage=None,
                outcome=Outcome.UNKNOWN,
            ),
        ),
        note_url=None,
        same_as=None,
    )


def gold_agreement(entries: Sequence[GoldEntry], verdicts: Mapping[str, Verdict]) -> GoldAgreement:
    misses = []
    checked = agreed = altered_checked = altered_caught = 0
    for entry in entries:
        card = gold_card(entry)
        verdict = verdicts.get(entry.id)
        if verdict is None or not applies(card, verdict):
            continue
        got = verification_of(card, verdict)
        checked += 1
        altered_checked += entry.altered
        if got is entry.expected:
            agreed += 1
            altered_caught += entry.altered
        else:
            misses.append((entry.id, entry.expected, got))
    return GoldAgreement(
        checked=checked, agreed=agreed, altered_caught=altered_caught, altered_checked=altered_checked, misses=tuple(misses)
    )


def repeat_sample(cards: Sequence[Card], verdicts: Mapping[str, Verdict], size: int) -> list[Card]:
    checked = sorted((card for card in cards if applies(card, verdicts.get(card.id))), key=lambda card: card.id)
    if len(checked) < size:
        raise ValueError(f"{len(checked)} cards have a verdict, the repeat run needs {size}")
    return sorted(random.Random(REPEAT_SEED).sample(checked, size), key=lambda card: card.id)


def repeat_difference(
    cards: Sequence[Card], first: Mapping[str, Verdict], second: Mapping[str, Verdict]
) -> tuple[int, tuple[tuple[str, Finding, Finding], ...]]:
    compared = [card for card in cards if applies(card, first.get(card.id)) and applies(card, second.get(card.id))]
    differing = tuple(
        (card.id, first[card.id].finding, second[card.id].finding)
        for card in compared
        if first[card.id].finding is not second[card.id].finding
    )
    return len(compared), differing


def report_lines(cards: Sequence[Card]) -> list[str]:
    def counted(chosen: Sequence[Card]) -> str:
        counts = Counter(card.verification for card in chosen)
        return ", ".join(f"{verification.value} {counts[verification]}" for verification in Verification)

    lines = [f"verification of {len(cards)} cards: {counted(cards)}"]
    unchecked = [card for card in cards if card.verification is Verification.UNCHECKED]
    lines.append(
        f"unchecked: {sum(checkable(card) for card in unchecked)} wait for a check against sources, "
        f"{sum(retold(card) for card in unchecked)} for a check against the recording"
    )
    for origin in Origin:
        lines.append(f"{origin.value}: {counted([card for card in cards if card.origin is origin])}")
        for topic in dict.fromkeys(card.topic for card in cards if card.origin is origin):
            lines.append(f"  {topic}: {counted([card for card in cards if card.origin is origin and card.topic == topic])}")
    for verification in (Verification.CORRECTED, Verification.DISPUTED):
        chosen = [card for card in cards if card.verification is verification]
        lines.append(f"{verification.value}: {len(chosen)}")
        for card in chosen:
            lines.append(f"  {card.id} [{card.topic}] {_one_line(card.question)[:QUESTION_CHARS]} — {card.verification_note}")
    return lines


def opened_sources(card: Card, cited: Sequence[str], opened: frozenset[str]) -> tuple[str, ...]:
    sources = tuple(dict.fromkeys(source.strip() for source in cited if source.strip()))
    if not sources:
        raise _Refused(f"card {card.id}: a verdict without an opened source")
    if len(sources) > MAX_SOURCES:
        raise _Refused(f"card {card.id}: {len(sources)} sources")
    for source in sources:
        if opened_page(source) not in opened:
            raise _Refused(f"card {card.id}: the verdict cites a page that was not opened: {source}")
        host = (urlsplit(source).hostname or "").casefold()
        if any(host == secondary or host.endswith("." + secondary) for secondary in prompts.SECONDARY_HOSTS):
            raise _Refused(f"card {card.id}: {host} is not a primary source")
    return sources


def said_why(card: Card, text: str, what: str) -> str:
    line = _one_line(text)
    if not line:
        raise _Refused(f"card {card.id}: {what} without a reason")
    if card.language == RUSSIAN and not CYRILLIC.search(line):
        raise _Refused(f"card {card.id}: the reason is not in the language of the card")
    return line


def edited(card: Card, edits: Sequence[Edit]) -> Correction:
    texts: dict[EditedField, list[str]] = {
        EditedField.ANSWER: [card.answer],
        EditedField.KEY_POINTS: list(card.key_points),
        EditedField.BONUS_POINTS: list(card.bonus_points),
        EditedField.COMMON_MISTAKE: [] if card.common_mistake is None else [card.common_mistake],
        EditedField.TERMS: [term.explanation for term in card.terms],
    }
    for edit in edits:
        fragment = re.compile(r"\s+".join(re.escape(word) for word in edit.old.split()))
        places = [(index, match) for index, text in enumerate(texts[edit.field]) for match in fragment.finditer(text)]
        if len(places) != 1:
            raise _Refused(f"card {card.id}: the text to replace is found {len(places)} times in {edit.field.value}")
        ((index, match),) = places
        text = texts[edit.field][index]
        replaced = text[: match.start()] + edit.new + text[match.end() :]
        if edit.field is EditedField.ANSWER:
            texts[edit.field][index] = BLANK_LINES.sub("\n\n", TRAILING_SPACES.sub("\n", replaced)).strip()
        else:
            texts[edit.field][index] = DOUBLE_SPACES.sub(" ", replaced).strip()
    mistake = [text for text in texts[EditedField.COMMON_MISTAKE] if text]
    try:
        correction = Correction(
            answer=texts[EditedField.ANSWER][0],
            key_points=tuple(point for point in texts[EditedField.KEY_POINTS] if point),
            bonus_points=tuple(point for point in texts[EditedField.BONUS_POINTS] if point),
            common_mistake=mistake[0] if mistake else None,
            terms=tuple(
                Term(name=term.name, explanation=explanation)
                for term, explanation in zip(card.terms, texts[EditedField.TERMS], strict=True)
            ),
        )
    except ValidationError as problem:
        raise _Refused(f"card {card.id}: the edits leave a part of the card empty: {_one_line(str(problem))}") from problem
    _check_correction(card, correction)
    return correction


def _first_checks(cards: Sequence[Card], verdicts: Mapping[str, Verdict]) -> list[Standing]:
    return [after_the_first_check(card, verdicts[card.id]) for card in cards if applies(card, verdicts.get(card.id))]


def _given_for(record: Review | Audit | None, text: Card) -> bool:
    return record is not None and record.fingerprint == fingerprint(text)


def _verdict(card: Card, entry: _EntryReply, opened: frozenset[str], now: datetime) -> Verdict:
    sources = opened_sources(card, entry.sources, opened)
    correction = entry.correction
    reason = "" if entry.finding is Finding.CONFIRMED else said_why(card, entry.reason, f"a {entry.finding} verdict")
    rewritten = entry.finding is Finding.WRONG and card.origin is Origin.INTERVIEW
    if rewritten and correction is None:
        raise _Refused(f"card {card.id}: a wrong card without a correction")
    if not rewritten and correction is not None:
        raise _Refused(f"card {card.id}: a correction for a card that is not rewritten")
    if correction is not None:
        _check_correction(card, correction)
    return Verdict(
        card_id=card.id,
        fingerprint=fingerprint(card),
        finding=entry.finding,
        reason=reason,
        sources=sources,
        correction=correction,
        checked_at=now,
    )


def _check_correction(card: Card, correction: Correction) -> None:
    if not MIN_KEY_POINTS <= len(correction.key_points) <= MAX_KEY_POINTS:
        raise _Refused(f"card {card.id}: the correction has {len(correction.key_points)} key points")
    if len(correction.bonus_points) > MAX_BONUS_POINTS:
        raise _Refused(f"card {card.id}: the correction has {len(correction.bonus_points)} bonus points")
    statements = [_one_line(point).casefold() for point in (*correction.key_points, *correction.bonus_points)]
    if "" in statements or len(set(statements)) != len(statements):
        raise _Refused(f"card {card.id}: the correction has an empty or repeated point")
    if correction.common_mistake == "":
        raise _Refused(f"card {card.id}: the correction has an empty common mistake")
    outside_code = FENCED_CODE.sub("", correction.answer)
    worded = (outside_code, *correction.key_points, *correction.bonus_points, correction.common_mistake or "")
    if CODE_FENCE in outside_code or any(text.count(CODE_MARK) % 2 for text in worded):
        raise _Refused(f"card {card.id}: the correction has a code mark without its pair")
    if [term.name for term in correction.terms] != [term.name for term in card.terms]:
        raise _Refused(f"card {card.id}: the correction changes the list of terms")
    if fingerprint(after(card, correction)) == fingerprint(card):
        raise _Refused(f"card {card.id}: a wrong card came back unchanged")


def _posts(card: Card) -> tuple[str, ...]:
    return tuple(sorted({occurrence.post_id for occurrence in card.occurrences}))


def _asked_only_where_rejected(card: Card) -> bool:
    return card.origin is Origin.INTERVIEW and all(occurrence.outcome is Outcome.REJECTED for occurrence in card.occurrences)


def _size(card: Card) -> int:
    return len(verify_request((card,)))


def _one_line(text: str) -> str:
    return " ".join(text.split())

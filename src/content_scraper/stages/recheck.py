from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

from content_scraper.cards import Card, Origin, fingerprint
from content_scraper.stages import verify_prompts as prompts
from content_scraper.stages.extract import ExtractError
from content_scraper.stages.verify import (
    AUDIT_BATCH,
    REVIEW_BATCH,
    Audit,
    BatchedCheck,
    Checked,
    Edit,
    EditedField,
    Finding,
    Review,
    Verdict,
    _one_line,
    _Refused,
    _Strict,
    batches,
    card_section,
    edited,
    opened_sources,
    said_why,
    subtopic_section,
)

RETELLING_BATCH = 8
RECORDING_CHARS = 400_000

Ask = Callable[[str, dict, str, str], object]


class _ReviewEntry(_Strict):
    number: int
    finding: Finding
    reason: str
    source_says: str
    depends_on_version: bool
    sources: list[str]
    edits: list[Edit]


class _AuditEntry(_Strict):
    number: int
    supported: bool
    depends_on_version: bool
    version: str
    reason: str
    sources: list[str]
    edits: list[Edit]


class _RetellingEntry(_Strict):
    number: int
    finding: Finding
    reason: str
    edits: list[Edit]


def recordings_of(card: Card) -> tuple[str, ...]:
    if card.answer_post_id is not None:
        return (card.answer_post_id,)
    return tuple(sorted({occurrence.post_id for occurrence in card.occurrences}))


def review_request(batch: Sequence[Card]) -> str:
    sections = [subtopic_section(batch[0])]
    for number, card in enumerate(batch, start=1):
        written = "own" if card.origin is Origin.OWNER_NOTE else "retold"
        sections.append(card_section(number, card, f'answer="{written}"'))
    sections.append("Check these cards afresh against primary sources.")
    return "\n\n".join(sections)


def audit_request(batch: Sequence[Card], reasons: Mapping[str, str]) -> str:
    sections = [subtopic_section(batch[0])]
    for number, card in enumerate(batch, start=1):
        sections.append(card_section(number, card, 'rewritten="yes"', (f"Changed by the earlier check: {reasons[card.id]}",)))
    sections.append("Open the official pages again and say whether they support each correction.")
    return "\n\n".join(sections)


def retelling_request(batch: Sequence[Card], spoken: Callable[[str], Sequence[str]]) -> str:
    sections = []
    for number, post_id in enumerate(recordings_of(batch[0]), start=1):
        lines = spoken(post_id)
        if not lines:
            raise ExtractError(f"recording {post_id} has no transcript to check card {batch[0].id} against")
        sections.append(f'<transcript recording="{number}">\n' + "\n".join(lines) + "\n</transcript>")
    if sum(map(len, sections)) > RECORDING_CHARS:
        raise ExtractError(f"the recordings of card {batch[0].id} take more than {RECORDING_CHARS} characters")
    sections.extend(card_section(number, card, 'answer="retold"') for number, card in enumerate(batch, start=1))
    sections.append("Check the answers of these cards against the transcripts.")
    return "\n\n".join(sections)


class CardReviewer(BatchedCheck):
    def check(self, cards: Sequence[Card], keep: Callable[[Review], None]) -> Checked[Review]:
        return self._checked(
            "review",
            batches(cards, (), REVIEW_BATCH),
            prompts.REVIEW_PROMPT,
            prompts.REVIEW_SCHEMA,
            review_request,
            _ReviewEntry,
            _review,
            keep,
        )


class CorrectionAuditor(BatchedCheck):
    def check(self, cards: Sequence[Card], reasons: Mapping[str, str], keep: Callable[[Audit], None]) -> Checked[Audit]:
        return self._checked(
            "audit",
            batches(cards, (), AUDIT_BATCH),
            prompts.AUDIT_PROMPT,
            prompts.AUDIT_SCHEMA,
            lambda batch: audit_request(batch, reasons),
            _AuditEntry,
            _audit,
            keep,
        )


class RetellingChecker(BatchedCheck):
    def __init__(self, ask: Ask, *, workers: int, now: Callable[[], datetime]):
        super().__init__(
            lambda prompt, schema, request, label: (ask(prompt, schema, request, label), frozenset()),
            workers=workers,
            now=now,
        )

    def check(
        self, cards: Sequence[Card], spoken: Callable[[str], Sequence[str]], keep: Callable[[Verdict], None]
    ) -> Checked[Verdict]:
        together: dict[tuple[str, ...], list[Card]] = {}
        for card in sorted(cards, key=lambda card: card.id):
            together.setdefault(recordings_of(card), []).append(card)
        cut = [
            tuple(group[start : start + RETELLING_BATCH])
            for group in together.values()
            for start in range(0, len(group), RETELLING_BATCH)
        ]
        return self._checked(
            "retelling",
            cut,
            prompts.RETELLING_PROMPT,
            prompts.RETELLING_SCHEMA,
            lambda batch: retelling_request(batch, spoken),
            _RetellingEntry,
            _retelling,
            keep,
        )


def _review(card: Card, entry: _ReviewEntry, opened: frozenset[str], now: datetime) -> Review:
    sources = opened_sources(card, entry.sources, opened)
    own = card.origin is Origin.OWNER_NOTE
    in_answer = any(edit.field is EditedField.ANSWER for edit in entry.edits)
    reason = source_says = ""
    if entry.finding is not Finding.CONFIRMED:
        reason = said_why(card, entry.reason, f"a {entry.finding} review")
        source_says = _one_line(entry.source_says)
        if not source_says:
            raise _Refused(f"card {card.id}: a {entry.finding} review does not say what the source says")
    if entry.finding is Finding.WRONG:
        if not (in_answer if own else entry.edits):
            raise _Refused(f"card {card.id}: a wrong card without an edit of its answer")
    elif in_answer or (entry.edits and not own):
        raise _Refused(f"card {card.id}: a {entry.finding} card with an edit of what was found right")
    return Review(
        card_id=card.id,
        fingerprint=fingerprint(card),
        finding=entry.finding,
        reason=reason,
        source_says=source_says,
        depends_on_version=entry.depends_on_version,
        sources=sources,
        edits=tuple(entry.edits),
        correction=edited(card, entry.edits) if entry.edits else None,
        checked_at=now,
    )


def _audit(card: Card, entry: _AuditEntry, opened: frozenset[str], now: datetime) -> Audit:
    sources = opened_sources(card, entry.sources, opened)
    version = _one_line(entry.version)
    if entry.depends_on_version and not version:
        raise _Refused(f"card {card.id}: the correction depends on a version that the audit does not name")
    if not entry.supported and entry.edits:
        raise _Refused(f"card {card.id}: edits for a correction that is not supported")
    return Audit(
        card_id=card.id,
        fingerprint=fingerprint(card),
        supported=entry.supported,
        reason="" if entry.supported else said_why(card, entry.reason, "a correction that is not supported"),
        depends_on_version=entry.depends_on_version,
        version=version if entry.depends_on_version else "",
        sources=sources,
        edits=tuple(entry.edits),
        correction=edited(card, entry.edits) if entry.edits else None,
        checked_at=now,
    )


def _retelling(card: Card, entry: _RetellingEntry, opened: frozenset[str], now: datetime) -> Verdict:
    if entry.finding is Finding.DISPUTED:
        raise _Refused(f"card {card.id}: a retelling is faithful or it is not")
    wrong = entry.finding is Finding.WRONG
    if wrong != bool(entry.edits):
        raise _Refused(f"card {card.id}: a {entry.finding} retelling with {len(entry.edits)} edits")
    recordings = recordings_of(card)
    return Verdict(
        card_id=card.id,
        fingerprint=fingerprint(card),
        finding=entry.finding,
        reason=said_why(card, entry.reason, "a wrong retelling") if wrong else "",
        sources=tuple(dict.fromkeys(occurrence.url for occurrence in card.occurrences if occurrence.post_id in recordings)),
        correction=edited(card, entry.edits) if wrong else None,
        checked_at=now,
    )

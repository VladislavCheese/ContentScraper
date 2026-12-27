import hashlib
import json
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

CARDS_FILE = "cards.json"
CARDS_VERSION = 3
MIN_KEY_POINTS = 2
MAX_KEY_POINTS = 4
MAX_BONUS_POINTS = 4


class CardKind(StrEnum):
    THEORY = "theory"
    CODE = "code"
    DESIGN = "design"
    EXPERIENCE = "experience"
    BEHAVIOURAL = "behavioural"


class Origin(StrEnum):
    INTERVIEW = "interview"
    OWNER_NOTE = "owner_note"


class Verification(StrEnum):
    UNCHECKED = "unchecked"
    CONFIRMED = "confirmed"
    CORRECTED = "corrected"
    DISPUTED = "disputed"
    NOT_APPLICABLE = "not_applicable"


class Outcome(StrEnum):
    PASSED = "passed"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDREW = "withdrew"
    UNKNOWN = "unknown"


class Stage(StrEnum):
    HR_SCREENING = "hr screening"
    TECHNICAL_SCREENING = "technical screening"
    TECHNICAL = "technical"
    SYSTEM_DESIGN = "system design"
    TAKE_HOME_REVIEW = "take-home review"
    BEHAVIOURAL = "behavioural"
    HIRING_MANAGER = "hiring manager"
    FINAL = "final"
    MOCK = "mock"


CHECKED_AGAINST_SOURCES = (Verification.CONFIRMED, Verification.CORRECTED, Verification.DISPUTED)
NEEDS_A_NOTE = (Verification.CORRECTED, Verification.DISPUTED)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Term(_Frozen):
    name: str = Field(min_length=1)
    explanation: str = Field(min_length=1)


class Occurrence(_Frozen):
    post_id: str = Field(min_length=1)
    asked_on: date
    title: str = Field(min_length=1)
    url: str = Field(min_length=1)
    company: str | None
    stage: Stage | None
    outcome: Outcome


class Card(_Frozen):
    id: str = Field(min_length=1)
    origin: Origin
    kind: CardKind
    topic: str = Field(min_length=1)
    subtopic: str = Field(min_length=1)
    language: str = Field(min_length=2)
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    answer_post_id: str | None
    answer_by_author: bool | None
    key_points: tuple[str, ...] = Field(min_length=MIN_KEY_POINTS, max_length=MAX_KEY_POINTS)
    bonus_points: tuple[str, ...] = Field(max_length=MAX_BONUS_POINTS)
    follow_ups: tuple[str, ...]
    common_mistake: str | None
    terms: tuple[Term, ...]
    verification: Verification
    verification_note: str | None = Field(min_length=1)
    verified_on: date | None
    sources: tuple[str, ...]
    occurrences: tuple[Occurrence, ...]
    note_url: str | None
    same_as: str | None = Field(min_length=1)

    @model_validator(mode="after")
    def _origin_names_where_the_card_comes_from(self) -> "Card":
        if self.origin is Origin.INTERVIEW and (not self.occurrences or self.note_url is not None):
            raise ValueError("a card from interviews lists where it was asked and has no note_url")
        if self.origin is Origin.OWNER_NOTE and not self.note_url:
            raise ValueError("a card from the owner's note needs note_url")
        if self.origin is Origin.INTERVIEW and self.same_as is not None:
            raise ValueError("a card from interviews does not point at another card with same_as")
        return self

    @model_validator(mode="after")
    def _verdict_says_when_and_why(self) -> "Card":
        if self.verification in NEEDS_A_NOTE and (self.verification_note is None or not self.verification_note.strip()):
            raise ValueError(f"a {self.verification.value} card says in verification_note what was wrong")
        if (self.verified_on is not None) != (self.verification in CHECKED_AGAINST_SOURCES):
            raise ValueError("verified_on is set exactly when the card is confirmed, corrected or disputed")
        return self


class Retired(_Frozen):
    id: str = Field(min_length=1)
    successor: str = Field(min_length=1)


class TopicOutline(_Frozen):
    topic: str = Field(min_length=1)
    subtopics: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _each_subtopic_once(self) -> "TopicOutline":
        if len(set(self.subtopics)) != len(self.subtopics):
            raise ValueError(f"the outline of {self.topic!r} lists a subtopic twice")
        return self


class CardFile(_Frozen):
    version: int
    generated_at: datetime
    outline: tuple[TopicOutline, ...]
    cards: tuple[Card, ...]
    retired: tuple[Retired, ...]

    @model_validator(mode="after")
    def _known_version_and_unique_ids(self) -> "CardFile":
        if self.version != CARDS_VERSION:
            raise ValueError(f"cards file version {self.version}, expected {CARDS_VERSION}")
        ids = [card.id for card in self.cards]
        repeated = sorted({card_id for card_id in ids if ids.count(card_id) > 1})
        if repeated:
            raise ValueError(f"card ids used more than once: {', '.join(repeated)}")
        alive = set(ids)
        for retired in self.retired:
            if retired.id in alive:
                raise ValueError(f"retired id {retired.id} is still among the cards")
            if retired.successor not in alive:
                raise ValueError(f"successor {retired.successor} of retired id {retired.id} is not among the cards")
        topics = [outline.topic for outline in self.outline]
        if len(set(topics)) != len(topics):
            raise ValueError("the outline lists a topic twice")
        origin = {card.id: card.origin for card in self.cards}
        for card in self.cards:
            if card.same_as is not None and origin.get(card.same_as) is not Origin.INTERVIEW:
                raise ValueError(f"card {card.id}: same_as {card.same_as} is not a card from interviews")
        places = {(outline.topic, subtopic) for outline in self.outline for subtopic in outline.subtopics}
        for card in self.cards:
            if (card.topic, card.subtopic) not in places:
                raise ValueError(f"card {card.id}: {card.topic!r}, {card.subtopic!r} is not in the outline")
        return self


def fingerprint(card: Card) -> str:
    wording = json.dumps(
        [
            card.question,
            card.answer,
            list(card.key_points),
            list(card.bonus_points),
            card.common_mistake,
            [[term.name, term.explanation] for term in card.terms],
        ],
        ensure_ascii=False,
    )
    return hashlib.sha256(wording.encode()).hexdigest()


def load_cards(path: Path) -> CardFile:
    return CardFile.model_validate_json(path.read_text(encoding="utf-8"))


def save_cards(
    path: Path,
    cards: tuple[Card, ...],
    retired: tuple[Retired, ...],
    outline: tuple[TopicOutline, ...],
    generated_at: datetime,
) -> None:
    content = CardFile(version=CARDS_VERSION, generated_at=generated_at, outline=outline, cards=cards, retired=retired)
    path.write_text(content.model_dump_json(indent=2), encoding="utf-8")

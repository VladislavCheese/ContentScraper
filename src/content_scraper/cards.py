import hashlib
import json
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

CARDS_FILE = "cards.json"
CARDS_VERSION = 1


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


class Outcome(StrEnum):
    PASSED = "passed"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDREW = "withdrew"
    UNKNOWN = "unknown"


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
    stage: str | None
    outcome: Outcome


class Card(_Frozen):
    id: str = Field(min_length=1)
    origin: Origin
    kind: CardKind
    topic: str = Field(min_length=1)
    subtopic: str | None
    language: str = Field(min_length=2)
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    key_points: tuple[str, ...] = Field(min_length=1)
    follow_ups: tuple[str, ...]
    common_mistake: str | None
    terms: tuple[Term, ...]
    verification: Verification
    sources: tuple[str, ...]
    occurrences: tuple[Occurrence, ...]
    note_url: str | None

    @model_validator(mode="after")
    def _origin_names_where_the_card_comes_from(self) -> "Card":
        if self.origin is Origin.INTERVIEW and (not self.occurrences or self.note_url is not None):
            raise ValueError("a card from interviews lists where it was asked and has no note_url")
        if self.origin is Origin.OWNER_NOTE and not self.note_url:
            raise ValueError("a card from the owner's note needs note_url")
        return self


class CardFile(_Frozen):
    version: int
    generated_at: datetime
    cards: tuple[Card, ...]

    @model_validator(mode="after")
    def _known_version_and_unique_ids(self) -> "CardFile":
        if self.version != CARDS_VERSION:
            raise ValueError(f"cards file version {self.version}, expected {CARDS_VERSION}")
        ids = [card.id for card in self.cards]
        repeated = sorted({card_id for card_id in ids if ids.count(card_id) > 1})
        if repeated:
            raise ValueError(f"card ids used more than once: {', '.join(repeated)}")
        return self


def fingerprint(card: Card) -> str:
    wording = json.dumps([card.question, card.answer, list(card.key_points)], ensure_ascii=False)
    return hashlib.sha256(wording.encode()).hexdigest()


def load_cards(path: Path) -> CardFile:
    return CardFile.model_validate_json(path.read_text(encoding="utf-8"))


def save_cards(path: Path, cards: tuple[Card, ...], generated_at: datetime) -> None:
    content = CardFile(version=CARDS_VERSION, generated_at=generated_at, cards=cards)
    path.write_text(content.model_dump_json(indent=2), encoding="utf-8")

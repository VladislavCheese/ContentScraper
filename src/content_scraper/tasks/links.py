import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from content_scraper.cards import Outcome, Stage
from content_scraper.tasks.model import Model, Question

LINK_STAGE = "link"

SYSTEM = """You match a practice task taken from an interview recording with the question cards that were written earlier from the same recording.
Return the ids of the cards whose question was asked inside the discussion of this task: the task itself as a question, a question about its code, a follow-up on its design. Cards about other parts of the interview are left out. Return only ids from the list; an empty list is a fine answer."""


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Linked(_Reply):
    card_ids: tuple[str, ...]


@dataclass(frozen=True)
class CardOfPost:
    id: str
    question: str


@dataclass(frozen=True)
class PostFacts:
    company: str | None
    stage: Stage | None
    outcome: Outcome


class CardIndex:
    def __init__(self, cards_file: Path):
        self._by_post: dict[str, list[CardOfPost]] = {}
        self._facts: dict[str, PostFacts] = {}
        for card in json.loads(cards_file.read_text(encoding="utf-8"))["cards"]:
            for occurrence in card["occurrences"]:
                post_id = occurrence["post_id"]
                self._by_post.setdefault(post_id, []).append(CardOfPost(card["id"], card["question"]))
                self._facts[post_id] = PostFacts(
                    occurrence["company"],
                    Stage(occurrence["stage"]) if occurrence["stage"] else None,
                    Outcome(occurrence["outcome"]),
                )

    def cards_of(self, post_id: str) -> list[CardOfPost]:
        return self._by_post.get(post_id, [])

    def facts_of(self, post_id: str) -> PostFacts | None:
        return self._facts.get(post_id)


class UnknownCard(Exception):
    pass


def linked_cards(model: Model, label: str, title: str, statement: str, candidates: list[CardOfPost]) -> tuple[str, ...]:
    if not candidates:
        return ()
    listed = "\n".join(f"{card.id}: {card.question}" for card in candidates)
    reply = model.answer(
        Question(
            stage=LINK_STAGE,
            label=f"link {label}",
            system=SYSTEM,
            request=f"The task: {title}\n{statement}\n\nCards from the same recording:\n{listed}",
            schema=Linked.model_json_schema(),
            effort="low",
        )
    )
    linked = Linked.model_validate(reply).card_ids
    unknown = sorted(set(linked) - {card.id for card in candidates})
    if unknown:
        raise UnknownCard(f"{label}: the model linked cards that are not from this recording: {', '.join(unknown)}")
    return tuple(card.id for card in candidates if card.id in set(linked))

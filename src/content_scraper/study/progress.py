from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from content_scraper.cards import Card, Verification
from content_scraper.study.state import CardState, ReviewEntry, Stage, Step

RECALL_WINDOW = timedelta(days=14)
WEAKEST_PER_TOPIC = 3
GRADED_STEPS = (Step.QUESTION, Step.EXTERNAL)


@dataclass(frozen=True)
class WeakCard:
    card_id: str
    question: str
    recalled: float
    lapses: int


@dataclass(frozen=True)
class TopicProgress:
    topic: str
    new: int
    learning: int
    in_review: int
    due: int
    held: int
    recalled: float | None
    weakest: tuple[WeakCard, ...]


def progress(
    cards: Sequence[Card],
    states: Mapping[str, CardState],
    reviews: Sequence[ReviewEntry],
    now: datetime,
) -> tuple[TopicProgress, ...]:
    points: dict[str, list[bool]] = {}
    for entry in reviews:
        if entry.step in GRADED_STEPS and entry.at >= now - RECALL_WINDOW:
            points.setdefault(entry.card_id, []).extend(result.covered for result in entry.key_points)
    topics: dict[str, list[Card]] = {}
    for card in cards:
        topics.setdefault(card.topic, []).append(card)
    return tuple(_topic_progress(topic, topic_cards, states, points, now) for topic, topic_cards in sorted(topics.items()))


def _topic_progress(
    topic: str,
    cards: Sequence[Card],
    states: Mapping[str, CardState],
    points: Mapping[str, list[bool]],
    now: datetime,
) -> TopicProgress:
    studied = [card for card in cards if card.verification is not Verification.DISPUTED]
    stages = [states[card.id].stage for card in studied]
    answered = [result for card in studied for result in points.get(card.id, [])]
    weak = [
        WeakCard(
            card_id=card.id,
            question=card.question,
            recalled=sum(points[card.id]) / len(points[card.id]),
            lapses=states[card.id].lapses,
        )
        for card in studied
        if points.get(card.id)
    ]
    weakest = sorted((card for card in weak if card.recalled < 1 or card.lapses), key=lambda card: (card.recalled, -card.lapses, card.card_id))
    return TopicProgress(
        topic=topic,
        new=stages.count(Stage.NEW),
        learning=stages.count(Stage.EXPLAINED) + stages.count(Stage.LEARNING),
        in_review=stages.count(Stage.REVIEW),
        due=sum(1 for card in studied if _is_due(states[card.id], now)),
        held=len(cards) - len(studied),
        recalled=sum(answered) / len(answered) if answered else None,
        weakest=tuple(weakest[:WEAKEST_PER_TOPIC]),
    )


def _is_due(state: CardState, now: datetime) -> bool:
    if state.stage is Stage.NEW:
        return False
    return state.needs_lesson or state.memory is None or state.memory.due <= now

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from content_scraper.cards import Card, CardKind, Origin, TopicOutline, Verification
from content_scraper.study.state import CardState, Stage, TopicChoice

KIND_ORDER = {
    CardKind.THEORY: 0,
    CardKind.CODE: 1,
    CardKind.DESIGN: 2,
    CardKind.EXPERIENCE: 3,
    CardKind.BEHAVIOURAL: 4,
}
ORIGIN_ORDER = {Origin.INTERVIEW: 0, Origin.OWNER_NOTE: 1}


@dataclass(frozen=True)
class Group:
    topic: str
    subtopic: str
    origin: Origin
    cards: tuple[Card, ...]


@dataclass(frozen=True)
class Plan:
    reviews: tuple[Card, ...]
    relearn: tuple[Group, ...]
    new: tuple[Group, ...]
    next_due: datetime | None


def build_plan(
    cards: Sequence[Card],
    states: Mapping[str, CardState],
    choices: Sequence[TopicChoice],
    now: datetime,
    set_aside: Collection[str] = (),
    *,
    outline: Sequence[TopicOutline],
) -> Plan:
    eligible = [
        card
        for card in cards
        if card.verification is not Verification.DISPUTED
        and card.id not in set_aside
        and any(choice.includes(card) for choice in choices)
    ]
    reviews, relearn, new, later = [], [], [], []
    for card in eligible:
        state = states[card.id]
        if state.stage is Stage.NEW:
            new.append(card)
        elif state.needs_lesson:
            relearn.append(card)
        elif state.memory is None or state.memory.due <= now:
            reviews.append(card)
        else:
            later.append(state.memory.due)
    return Plan(
        reviews=_interleaved_by_topic(sorted(reviews, key=lambda card: (_due_key(states[card.id]), card.id))),
        relearn=_groups_in_learning_order(relearn, choices, outline),
        new=_groups_in_learning_order(new, choices, outline),
        next_due=min(later) if later else None,
    )


def _due_key(state: CardState) -> str:
    return "" if state.memory is None else state.memory.due.isoformat()


def _interleaved_by_topic(cards: Sequence[Card]) -> tuple[Card, ...]:
    waiting: dict[str, list[Card]] = {}
    for card in cards:
        waiting.setdefault(card.topic, []).append(card)
    first_seen = {topic: position for position, topic in enumerate(waiting)}
    ordered: list[Card] = []
    previous: str | None = None
    while waiting:
        candidates = [topic for topic in waiting if topic != previous] or list(waiting)
        topic = min(candidates, key=lambda name: (-len(waiting[name]), first_seen[name]))
        ordered.append(waiting[topic].pop(0))
        if not waiting[topic]:
            del waiting[topic]
        previous = topic
    return tuple(ordered)


def _groups_in_learning_order(cards: Sequence[Card], choices: Sequence[TopicChoice], outline: Sequence[TopicOutline]) -> tuple[Group, ...]:
    chosen = {choice.topic: position for position, choice in enumerate(choices)}
    place = {(listed.topic, subtopic): position for listed in outline for position, subtopic in enumerate(listed.subtopics)}
    members: dict[tuple[int, int, int], list[Card]] = {}
    for card in cards:
        if (card.topic, card.subtopic) not in place:
            raise ValueError(f"card {card.id}: {card.topic!r}, {card.subtopic!r} is not in the outline")
        members.setdefault((chosen[card.topic], place[card.topic, card.subtopic], ORIGIN_ORDER[card.origin]), []).append(card)
    groups = []
    for key in sorted(members):
        by_id = {card.id: card for card in members[key]}
        card_rank = {card.id: (KIND_ORDER[card.kind], -len(card.occurrences), card.id) for card in members[key]}
        builds_on = {card_id: Counter(basics) for card_id, basics in _builds_on(members[key]).items()}
        first = members[key][0]
        ordered = tuple(by_id[card_id] for card_id in _basics_first(list(by_id), builds_on, card_rank))
        groups.append(Group(topic=first.topic, subtopic=first.subtopic, origin=first.origin, cards=ordered))
    return tuple(groups)


def _builds_on(cards: Sequence[Card]) -> dict[str, set[str]]:
    names = {term.name.casefold() for card in cards for term in card.terms}
    questions = [(card.id, card.question.casefold()) for card in cards]
    about = {name: {card_id for card_id, question in questions if _is_about(question, name)} for name in names}
    builds_on: dict[str, set[str]] = {card.id: set() for card in cards}
    for card in cards:
        for term in card.terms:
            teaching = about[term.name.casefold()]
            if card.id not in teaching:
                builds_on[card.id] |= teaching
    return builds_on


def _is_about(question: str, name: str) -> bool:
    return name in question and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", question) is not None


def _basics_first[Key](keys: list[Key], builds_on: Mapping[Key, Mapping[Key, int]], rank: Mapping[Key, tuple]) -> list[Key]:
    leans_on = {
        key: {basic: links - builds_on[basic].get(key, 0) for basic, links in builds_on[key].items() if links > builds_on[basic].get(key, 0)}
        for key in keys
    }
    remaining = set(keys)
    ordered: list[Key] = []
    while remaining:
        missing = {key: sum(links for basic, links in leans_on[key].items() if basic in remaining) for key in remaining}
        chosen = min(remaining, key=lambda key: (missing[key], rank[key]))
        ordered.append(chosen)
        remaining.remove(chosen)
    return ordered

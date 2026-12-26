from collections.abc import Sequence

from content_scraper.cards import Card
from content_scraper.study.state import TopicChoice

SUBTOPIC_SEPARATOR = "::"
ALL_TOPICS = "all"


class BadTopicChoice(Exception):
    pass


def topic_names(cards: Sequence[Card]) -> tuple[str, ...]:
    return tuple(sorted({card.topic for card in cards}))


def subtopic_names(cards: Sequence[Card], topic: str) -> tuple[str, ...]:
    return tuple(sorted({card.subtopic for card in cards if card.topic == topic and card.subtopic is not None}))


def topic_choices(cards: Sequence[Card], wanted: Sequence[str]) -> tuple[TopicChoice, ...]:
    names = topic_names(cards)
    items = [item.strip() for item in wanted if item.strip()]
    if not items:
        raise BadTopicChoice(f"Назови темы: номер или название из списка, подтему через «{SUBTOPIC_SEPARATOR}», или {ALL_TOPICS}.")
    if any(item.casefold() == ALL_TOPICS for item in items):
        if len(items) > 1:
            raise BadTopicChoice(f"«{ALL_TOPICS}» выбирает все темы, другие вместе с ним не называй.")
        return tuple(TopicChoice(topic=name, subtopics=None) for name in names)
    chosen: dict[str, list[str] | None] = {}
    for item in items:
        named, narrowed, subtopic = item.partition(SUBTOPIC_SEPARATOR)
        topic = _topic(named.strip(), names)
        if not narrowed:
            chosen[topic] = None
            continue
        found = _one_of(subtopic.strip(), subtopic_names(cards, topic), f"В теме «{topic}» нет подтемы «{{}}»", "подтем")
        subtopics = chosen.setdefault(topic, [])
        if subtopics is not None and found not in subtopics:
            subtopics.append(found)
    return tuple(TopicChoice(topic=topic, subtopics=None if subtopics is None else tuple(subtopics)) for topic, subtopics in chosen.items())


def _topic(named: str, names: Sequence[str]) -> str:
    if named.isascii() and named.isdigit():
        if not 1 <= int(named) <= len(names):
            raise BadTopicChoice(f"Темы с номером {named} нет, всего тем {len(names)}.")
        return names[int(named) - 1]
    return _one_of(named, names, "Темы «{}» нет", "тем")


def _one_of(named: str, on_offer: Sequence[str], missing: str, many: str) -> str:
    exact = [offered for offered in on_offer if offered.casefold() == named.casefold()]
    found = exact or [offered for offered in on_offer if named and named.casefold() in offered.casefold()]
    if not found:
        raise BadTopicChoice(f"{missing.format(named)}. Есть: {'; '.join(on_offer)}.")
    if len(found) > 1:
        raise BadTopicChoice(f"По словам «{named}» подходит несколько {many}: {'; '.join(found)}.")
    return found[0]

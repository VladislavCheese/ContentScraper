import re
from collections.abc import Iterable

from content_scraper.cards import Card

MAX_NAMES = 30
MAX_NAME_CHARS = 48
MIN_NAME_CHARS = 2
MIN_DOTTED_PART_CHARS = 3
NAMES_SEPARATOR = ", "

IN_BACKTICKS = re.compile(r"`([^`\n]+)`")
WORD_OF_CODE = re.compile(
    r"@?[A-Za-z_][A-Za-z0-9_]*(?:(?:\.|::|#)[A-Za-z_][A-Za-z0-9_]*)*(?:\([A-Za-z0-9_, ]*\))?"
)
JOINED_BY = re.compile(r"\.|::|#")
CAMEL_HUMP = re.compile(r"[a-z][A-Z]")
LATIN_LETTER = re.compile(r"[A-Za-z]")


def _looks_like_code(word: str) -> bool:
    name = word.partition("(")[0].lstrip("@")
    parts = JOINED_BY.split(name)
    if len(parts) > 1:
        return max(len(part) for part in parts) >= MIN_DOTTED_PART_CHARS
    if word.startswith("@") or "_" in name.strip("_"):
        return True
    if word.endswith(")"):
        return len(name) >= MIN_NAME_CHARS
    return bool(CAMEL_HUMP.search(name))


def identifiers(text: str) -> list[str]:
    quoted = [name.strip() for name in IN_BACKTICKS.findall(text)]
    found = [name for name in quoted if MIN_NAME_CHARS <= len(name) <= MAX_NAME_CHARS and LATIN_LETTER.search(name)]
    found.extend(word for word in WORD_OF_CODE.findall(IN_BACKTICKS.sub(" ", text)) if _looks_like_code(word))
    return found


def _each_once(names: Iterable[str]) -> tuple[str, ...]:
    first_spelling: dict[str, str] = {}
    for name in names:
        first_spelling.setdefault(name.casefold(), name)
    return tuple(first_spelling.values())


def names_to_recognise(card: Card) -> tuple[str, ...]:
    told = (card.question, *card.key_points, *card.bonus_points, card.answer)
    names = [term.name.strip() for term in card.terms]
    names.extend(name for text in told for name in identifiers(text))
    return _each_once(names)[:MAX_NAMES]


def names_hint(names: Iterable[str]) -> str | None:
    return NAMES_SEPARATOR.join(_each_once(name for name in names if name)) or None


def hint_after_a_question(question: str, card: Card, answer_mentions: str) -> str:
    names = names_hint(names_to_recognise(card))
    return question if names is None else f"{question} {answer_mentions.format(names)}"

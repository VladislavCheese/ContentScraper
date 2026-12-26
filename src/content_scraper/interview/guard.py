import re
from collections.abc import Iterable, Sequence

from content_scraper.cards import Card
from content_scraper.interview.contract import bonus_points

MIN_WORD_CHARS = 4
STEM_CHARS = 5
LONE_TERM_CHARS = 7
REVEALING_SHARE = 0.6
VERBATIM_RUN_WORDS = 4
MAX_UTTERANCE_CHARS = 500


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _stems(text: str, min_chars: int = MIN_WORD_CHARS) -> set[str]:
    return {word[:STEM_CHARS] for word in _words(text) if len(word) >= min_chars}


def _runs(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[start : start + VERBATIM_RUN_WORDS]) for start in range(len(words) - VERBATIM_RUN_WORDS + 1)}


def secrets_of(card: Card) -> tuple[str, ...]:
    answer_lines = [line.strip() for line in re.split(r"[\n.;]+", card.answer) if line.strip()]
    mistake = [card.common_mistake] if card.common_mistake is not None else []
    return (*card.key_points, *bonus_points(card), *mistake, *answer_lines)


def _tells(secret: str, spoken_stems: set[str], said_stems: set[str]) -> bool:
    stems = _stems(secret)
    hidden = stems - said_stems
    told = len(hidden & spoken_stems)
    if len(hidden) > 2:
        return told / len(hidden) >= REVEALING_SHARE
    if len(hidden) == 2:
        return told == 2
    return len(stems) <= 2 and bool((_stems(secret, LONE_TERM_CHARS) - said_stems) & spoken_stems)


def reveals(utterance: str, secrets: Sequence[str], already_said: Iterable[str]) -> bool:
    if len(utterance) > MAX_UTTERANCE_CHARS:
        return True
    said = list(already_said)
    said_stems = set().union(*(_stems(text) for text in said))
    said_runs = set().union(*(_runs(_words(text)) for text in said))
    spoken_stems = _stems(utterance)
    spoken_runs = _runs(_words(utterance))
    return any(
        bool((_runs(_words(secret)) - said_runs) & spoken_runs) or _tells(secret, spoken_stems, said_stems) for secret in secrets
    )

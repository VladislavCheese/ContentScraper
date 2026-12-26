from content_scraper.cards import Card, CardFile

RECRUITER_STAGES = frozenset({"hr screening", "hiring manager"})


# Version 2 of the card contract adds Card.bonus_points and CardFile.retired; until cards.py carries them both read as empty.
def bonus_points(card: Card) -> tuple[str, ...]:
    return tuple(getattr(card, "bonus_points", ()))


def successors(file: CardFile) -> dict[str, str]:
    return {old: new for old, new in getattr(file, "retired", {}).items() if new is not None}


def asked_at_a_recruiter_stage(card: Card) -> bool:
    return any(occurrence.stage in RECRUITER_STAGES for occurrence in card.occurrences)

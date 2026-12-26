import random
import re
from collections import Counter
from collections.abc import Collection, Sequence

from content_scraper.cards import Card, CardKind, Verification
from content_scraper.interview.plan import InterviewKind, Plan

FAILED_BOOST = 3
MIXED_OPENS_WITH_EXPERIENCE_FROM = 3
MIXED_DESIGN_EVERY = 5
RECRUITER_STAGE_WORDS = frozenset({"hr", "recruiter", "recruiting", "screening", "screen", "рекрутер", "скрининг", "эйчар"})

TECHNICAL_KINDS = frozenset({CardKind.THEORY, CardKind.CODE})
DESIGN_KINDS = frozenset({CardKind.DESIGN})
EXPERIENCE_KINDS = frozenset({CardKind.EXPERIENCE})
PERSONAL_KINDS = frozenset({CardKind.BEHAVIOURAL, CardKind.EXPERIENCE})
KINDS_OF = {
    InterviewKind.TECHNICAL: TECHNICAL_KINDS,
    InterviewKind.DESIGN: DESIGN_KINDS,
    InterviewKind.BEHAVIOURAL: frozenset({CardKind.BEHAVIOURAL}),
    InterviewKind.RECRUITER: PERSONAL_KINDS,
}


class NoCards(Exception):
    pass


def _same(left: str, right: str) -> bool:
    return left.strip().casefold() == right.strip().casefold()


def asked_at_a_recruiter_stage(card: Card) -> bool:
    return any(
        occurrence.stage is not None and RECRUITER_STAGE_WORDS & set(re.findall(r"\w+", occurrence.stage.casefold()))
        for occurrence in card.occurrences
    )


def _slot(plan: Plan, position: int) -> frozenset[CardKind] | None:
    if plan.questions is not None and position >= plan.questions:
        return None
    if plan.kind is not InterviewKind.MIXED:
        return KINDS_OF[plan.kind]
    if plan.questions is None:
        if position == 0:
            return EXPERIENCE_KINDS
        return DESIGN_KINDS if position % MIXED_DESIGN_EVERY == 0 else TECHNICAL_KINDS
    if plan.questions < MIXED_OPENS_WITH_EXPERIENCE_FROM:
        return TECHNICAL_KINDS
    if position == 0:
        return EXPERIENCE_KINDS
    return DESIGN_KINDS if position == plan.questions - 1 else TECHNICAL_KINDS


def usable(card: Card, plan: Plan) -> bool:
    if card.verification is Verification.DISPUTED or card.language != plan.language:
        return False
    if plan.kind is InterviewKind.MIXED:
        if card.kind is CardKind.EXPERIENCE:
            return True
        if card.kind not in TECHNICAL_KINDS | DESIGN_KINDS:
            return False
    elif card.kind not in KINDS_OF[plan.kind]:
        return False
    if plan.kind is InterviewKind.RECRUITER and not asked_at_a_recruiter_stage(card):
        return False
    if plan.topics and not any(_same(card.topic, topic) for topic in plan.topics):
        return False
    return plan.subtopic is None or (card.subtopic is not None and _same(card.subtopic, plan.subtopic))


def weight(card: Card, failed_before: Collection[str]) -> int:
    asked_at = max(len(card.occurrences), 1)
    return asked_at * FAILED_BOOST if card.id in failed_before else asked_at


def topics_on_offer(cards: Sequence[Card], plan: Plan) -> list[tuple[str, int]]:
    open_plan = plan.model_copy(update={"topics": (), "subtopic": None})
    return Counter(card.topic for card in cards if usable(card, open_plan)).most_common()


class Picker:
    def __init__(self, cards: Sequence[Card], plan: Plan, failed_before: Collection[str], rng: random.Random):
        unknown = [topic for topic in plan.topics if not any(_same(card.topic, topic) for card in cards)]
        if unknown:
            raise NoCards(f"the base has no topic named {', '.join(unknown)}")
        self._plan = plan
        self._pool = [card for card in cards if usable(card, plan)]
        self._failed_before = frozenset(failed_before)
        self._rng = rng
        if not self._pool:
            raise NoCards(f"the base has no {plan.language} cards for a {plan.kind} interview with these topics")

    def available(self) -> int:
        return len(self._pool)

    def next(self, position: int, asked: Collection[str]) -> Card | None:
        slot = _slot(self._plan, position)
        if slot is None:
            return None
        remaining = [card for card in self._pool if card.id not in asked]
        fitting = [card for card in remaining if card.kind in slot]
        if not fitting and self._plan.kind is InterviewKind.MIXED:
            fitting = [card for card in remaining if card.kind in TECHNICAL_KINDS]
        if not fitting:
            return None
        weights = [weight(card, self._failed_before) for card in fitting]
        return self._rng.choices(fitting, weights=weights)[0]

import random
from collections import Counter
from collections.abc import Collection, Sequence

from content_scraper.cards import Card, CardKind, Origin, Stage, Verification
from content_scraper.interview.plan import InterviewKind, Plan

NOTE_WEIGHT = 1
WEIGHT_PER_INTERVIEW = 3
FAILED_BOOST = 3
RECRUITER_STAGES = frozenset({Stage.HR_SCREENING, Stage.HIRING_MANAGER})
MIXED_OPENS_WITH_EXPERIENCE_FROM = 3
MIXED_DESIGN_EVERY = 5

TECHNICAL_KINDS = frozenset({CardKind.THEORY, CardKind.CODE})
DESIGN_KINDS = frozenset({CardKind.DESIGN})
EXPERIENCE_KINDS = frozenset({CardKind.EXPERIENCE})
PERSONAL_KINDS = frozenset({CardKind.BEHAVIOURAL, CardKind.EXPERIENCE})
KINDS_OF = {
    InterviewKind.TECHNICAL: TECHNICAL_KINDS,
    InterviewKind.DESIGN: DESIGN_KINDS,
    InterviewKind.BEHAVIOURAL: frozenset({CardKind.BEHAVIOURAL}),
    InterviewKind.RECRUITER: frozenset(CardKind),
}


class NoCards(Exception):
    pass


def _same(left: str, right: str) -> bool:
    return left.strip().casefold() == right.strip().casefold()


def question_of(card: Card) -> str:
    return card.id if card.same_as is None else card.same_as


def asked_at_a_recruiter_stage(card: Card) -> bool:
    return any(occurrence.stage in RECRUITER_STAGES for occurrence in card.occurrences)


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
    elif plan.kind is InterviewKind.RECRUITER:
        if card.kind is not CardKind.BEHAVIOURAL and not asked_at_a_recruiter_stage(card):
            return False
    elif card.kind not in KINDS_OF[plan.kind]:
        return False
    if plan.topics and not any(_same(card.topic, topic) for topic in plan.topics):
        return False
    return plan.subtopic is None or _same(card.subtopic, plan.subtopic)


def weight(card: Card, questions_failed_before: Collection[str]) -> int:
    own_note = NOTE_WEIGHT if card.origin is Origin.OWNER_NOTE else 0
    asked_for = own_note + WEIGHT_PER_INTERVIEW * len(card.occurrences)
    return asked_for * FAILED_BOOST if question_of(card) in questions_failed_before else asked_for


def topics_on_offer(cards: Sequence[Card], plan: Plan) -> list[tuple[str, int]]:
    open_plan = plan.model_copy(update={"topics": (), "subtopic": None})
    return Counter(card.topic for card in cards if usable(card, open_plan)).most_common()


class Picker:
    def __init__(self, cards: Sequence[Card], plan: Plan, questions_failed_before: Collection[str], rng: random.Random):
        unknown = [topic for topic in plan.topics if not any(_same(card.topic, topic) for card in cards)]
        if unknown:
            raise NoCards(f"the base has no topic named {', '.join(unknown)}")
        self._plan = plan
        self._pool = [card for card in cards if usable(card, plan)]
        self._question_of = {card.id: question_of(card) for card in cards}
        self._failed_before = frozenset(questions_failed_before)
        self._rng = rng
        if not self._pool:
            raise NoCards(f"the base has no {plan.language} cards for a {plan.kind} interview with these topics")

    def available(self) -> int:
        return len(self._pool)

    def next(self, position: int, asked: Collection[str]) -> Card | None:
        slot = _slot(self._plan, position)
        if slot is None:
            return None
        asked_questions = {self._question_of[card_id] for card_id in asked}
        remaining = [card for card in self._pool if question_of(card) not in asked_questions]
        fitting = [card for card in remaining if card.kind in slot]
        if not fitting and self._plan.kind is InterviewKind.MIXED:
            fitting = [card for card in remaining if card.kind in TECHNICAL_KINDS]
        if not fitting:
            return None
        weights = [weight(card, self._failed_before) for card in fitting]
        return self._rng.choices(fitting, weights=weights)[0]

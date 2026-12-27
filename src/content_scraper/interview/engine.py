from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from content_scraper.cards import Card, fingerprint
from content_scraper.interview.guard import reveals, secrets_of
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.plan import Plan
from content_scraper.interview.records import (
    Asked,
    Decision,
    Exchange,
    Intent,
    Interviewer,
    Move,
    PreparedFollowUp,
    Role,
    SessionState,
    TurnReply,
    TurnRequest,
)
from content_scraper.interview.selection import NoCards, Picker

MAX_FOLLOW_UPS = 2
MAX_CLARIFICATIONS = 2


class InterviewOver(Exception):
    pass


class ModelFailed(Exception):
    pass


class ModelBrokeContract(ModelFailed):
    pass


class StaleSession(Exception):
    pass


@dataclass(frozen=True)
class Reply:
    text: str
    finished: bool


def answered(asked: Asked) -> bool:
    return any(exchange.move is Move.ANSWER for exchange in asked.exchanges)


def answered_aloud(asked: Asked) -> bool:
    return any(exchange.move is Move.ANSWER and exchange.spoken for exchange in asked.exchanges)


def last_question(asked: Asked) -> str:
    return next(
        exchange.text for exchange in reversed(asked.exchanges) if exchange.move in (Move.QUESTION, Move.FOLLOW_UP)
    )


class Interview:
    def __init__(
        self,
        cards: Mapping[str, Card],
        picker: Picker,
        model: Interviewer,
        clock: Callable[[], datetime],
        state: SessionState,
    ):
        for asked in state.asked:
            if asked.card_id not in cards or fingerprint(cards[asked.card_id]) != asked.fingerprint:
                raise StaleSession(f"card {asked.card_id} changed or left the base after it was asked")
        if state.pending_card_id is not None and state.pending_card_id not in cards:
            raise StaleSession(f"card {state.pending_card_id} left the base before it was asked")
        self._cards = cards
        self._picker = picker
        self._model = model
        self._clock = clock
        self._state = state
        self._phrases = PHRASES[state.plan.language]

    @classmethod
    def begin(
        cls,
        session_id: str,
        plan: Plan,
        cards: Mapping[str, Card],
        picker: Picker,
        model: Interviewer,
        clock: Callable[[], datetime],
    ) -> tuple["Interview", Reply]:
        first = picker.next(0, ())
        if first is None:
            raise NoCards("the base has no card for the first question")
        now = clock()
        state = SessionState(
            session_id=session_id,
            plan=plan,
            started_at=now,
            deadline=None if plan.minutes is None else now + timedelta(minutes=plan.minutes),
            asked=[],
            pending_card_id=None,
            finished_at=None,
            withheld=[],
        )
        interview = cls(cards, picker, model, clock, state)
        wording = interview._ask(state, first, model.phrase(first.question, plan.language), ())
        return interview, Reply(f"{interview._phrases.opening} {wording}", False)

    @property
    def state(self) -> SessionState:
        return self._state

    def listening_to(self) -> str:
        return last_question(self._open(self._state))

    def hear(self, said: str, *, spoken: bool = False) -> Reply:
        state = self._state.model_copy(deep=True)
        current = self._open(state)
        card = self._cards[current.card_id]
        now = self._clock()
        upcoming = self._upcoming(state, now)
        unused = [number for number in range(len(card.follow_ups)) if number not in current.prepared_follow_ups_used]
        request = TurnRequest(
            kind=state.plan.kind,
            language=state.plan.language,
            key_points=card.key_points,
            prepared_follow_ups=tuple(PreparedFollowUp(number=number, text=card.follow_ups[number]) for number in unused),
            exchanges=(*current.exchanges, Exchange(role=Role.OWNER, move=Move.ANSWER, text=said, spoken=spoken)),
            may_follow_up=current.follow_ups < MAX_FOLLOW_UPS,
            next_question=None if upcoming is None else upcoming.question,
            rejected_because=None,
        )
        try:
            turn = self._checked_turn(request)
        except ModelBrokeContract as error:
            turn = self._checked_turn(request.model_copy(update={"rejected_because": str(error)}))
        if turn.intent in (Intent.ANSWER, Intent.NO_ANSWER):
            reply = self._after_answer(state, current, card, upcoming, turn, said, spoken, now)
        else:
            reply = self._aside(state, current, card, turn.intent, said, spoken)
        self._state = state
        return reply

    def skip(self) -> Reply:
        state = self._state.model_copy(deep=True)
        current = self._open(state)
        now = self._clock()
        current.skipped = not answered(current)
        upcoming = self._upcoming(state, now)
        if upcoming is None:
            reply = self._finish(state, now)
        else:
            wording = self._ask(state, upcoming, self._model.phrase(upcoming.question, state.plan.language), ())
            reply = Reply(f"{self._phrases.skipped} {wording}", False)
        self._state = state
        return reply

    def end(self) -> Reply:
        state = self._state.model_copy(deep=True)
        current = self._open(state)
        current.skipped = not answered(current)
        reply = self._finish(state, self._clock())
        self._state = state
        return reply

    def _open(self, state: SessionState) -> Asked:
        if state.finished_at is not None:
            raise InterviewOver(f"interview {state.session_id} is over")
        return state.asked[-1]

    def _upcoming(self, state: SessionState, now: datetime) -> Card | None:
        if state.pending_card_id is None or (state.deadline is not None and now >= state.deadline):
            return None
        return self._cards[state.pending_card_id]

    def _checked_turn(self, request: TurnRequest) -> TurnReply:
        turn = self._model.turn(request)
        self._check(turn, request)
        return turn

    def _check(self, turn: TurnReply, request: TurnRequest) -> None:
        if any(number not in range(len(request.key_points)) for number in turn.covered):
            raise ModelBrokeContract(f"covered key points {turn.covered} of {len(request.key_points)}")
        if request.next_question is not None and not turn.next_question:
            raise ModelBrokeContract("the next question came back without its wording")
        if turn.intent not in (Intent.ANSWER, Intent.NO_ANSWER) or turn.decision is Decision.MOVE_ON:
            return
        if not request.may_follow_up:
            raise ModelBrokeContract(f"a follow-up beyond the limit of {MAX_FOLLOW_UPS}")
        if not turn.follow_up:
            raise ModelBrokeContract("a follow-up was decided and not worded")
        if turn.prepared_follow_up is not None and turn.prepared_follow_up not in {
            prepared.number for prepared in request.prepared_follow_ups
        }:
            raise ModelBrokeContract(f"prepared follow-up {turn.prepared_follow_up} is not on offer")

    def _after_answer(
        self,
        state: SessionState,
        current: Asked,
        card: Card,
        upcoming: Card | None,
        turn: TurnReply,
        said: str,
        spoken: bool,
        now: datetime,
    ) -> Reply:
        current.exchanges.append(Exchange(role=Role.OWNER, move=Move.ANSWER, text=said, spoken=spoken))
        if turn.decision is Decision.FOLLOW_UP:
            follow_up = self._follow_up(state, current, card, turn)
            if follow_up is not None:
                current.follow_ups += 1
                current.exchanges.append(Exchange(role=Role.INTERVIEWER, move=Move.FOLLOW_UP, text=follow_up, spoken=False))
                return Reply(follow_up, False)
        if upcoming is None:
            return self._finish(state, now)
        acknowledgements = self._phrases.acknowledgements
        acknowledgement = acknowledgements[(len(state.asked) - 1) % len(acknowledgements)]
        wording = self._ask(state, upcoming, turn.next_question, secrets_of(card))
        return Reply(f"{acknowledgement} {wording}", False)

    def _follow_up(self, state: SessionState, current: Asked, card: Card, turn: TurnReply) -> str | None:
        prepared = turn.prepared_follow_up
        if prepared is None and len(set(turn.covered)) == len(card.key_points):
            return None
        already_said = [card.question, *card.follow_ups, *(exchange.text for exchange in current.exchanges)]
        if reveals(turn.follow_up, secrets_of(card), already_said):
            state.withheld.append(turn.follow_up)
            unused = [number for number in range(len(card.follow_ups)) if number not in current.prepared_follow_ups_used]
            if prepared is None and not unused:
                return None
            prepared = unused[0] if prepared is None else prepared
            current.prepared_follow_ups_used.append(prepared)
            return card.follow_ups[prepared]
        if prepared is not None:
            current.prepared_follow_ups_used.append(prepared)
        return turn.follow_up

    def _aside(self, state: SessionState, current: Asked, card: Card, intent: Intent, said: str, spoken: bool) -> Reply:
        asked_again = last_question(current)
        current.exchanges.append(Exchange(role=Role.OWNER, move=Move.ASIDE, text=said, spoken=spoken))
        if intent is Intent.ASKS_REPEAT:
            return Reply(asked_again, False)
        answer = self._phrases.no_reveal
        if intent is Intent.ASKS_CLARIFICATION:
            answer = self._phrases.no_clarification
            if current.clarifications < MAX_CLARIFICATIONS:
                current.clarifications += 1
                clarified = self._model.clarify(asked_again, said, state.plan.language)
                already_said = [card.question, *card.follow_ups, *(exchange.text for exchange in current.exchanges)]
                if reveals(clarified, secrets_of(card), already_said):
                    state.withheld.append(clarified)
                else:
                    answer = clarified
        current.exchanges.append(Exchange(role=Role.INTERVIEWER, move=Move.ASIDE, text=answer, spoken=False))
        return Reply(answer, False)

    def _ask(self, state: SessionState, card: Card, wording: str, seen_secrets: tuple[str, ...]) -> str:
        if reveals(wording, (*seen_secrets, *secrets_of(card)), [card.question, *card.follow_ups]):
            state.withheld.append(wording)
            wording = card.question
        state.asked.append(
            Asked(
                card_id=card.id,
                fingerprint=fingerprint(card),
                exchanges=[Exchange(role=Role.INTERVIEWER, move=Move.QUESTION, text=wording, spoken=False)],
                follow_ups=0,
                prepared_follow_ups_used=[],
                clarifications=0,
                skipped=False,
            )
        )
        following = self._picker.next(len(state.asked), [asked.card_id for asked in state.asked])
        state.pending_card_id = None if following is None else following.id
        return wording

    def _finish(self, state: SessionState, now: datetime) -> Reply:
        state.finished_at = now
        state.pending_card_id = None
        return Reply(self._phrases.closing, True)

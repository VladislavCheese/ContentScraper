from collections.abc import Mapping, Sequence

from content_scraper.cards import Card, Verification, fingerprint
from content_scraper.interview.engine import ModelBrokeContract, answered, answered_aloud
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.records import (
    Asked,
    AssessItem,
    AssessRequest,
    Assessment,
    Grade,
    Interviewer,
    ItemVerdict,
    KeyPointResult,
    Move,
    NothingToJudge,
    QuestionResult,
    SessionState,
    SpokenLength,
    StanceDelivery,
    StanceTold,
    StoryDelivery,
    StoryTold,
    Verdict,
)
from content_scraper.interview.selection import PERSONAL_KINDS

PASSED_FROM_SHARE = 0.8
SHORT_UNDER_WORDS = 40
LONG_OVER_WORDS = 350
PARTIAL_FROM_SHARE = 0.5
COMMON_MISTAKE_COSTS = 0.25
VERDICT_FROM_SCORE = ((0.8, Verdict.HIRE), (0.65, Verdict.LEAN_HIRE), (0.45, Verdict.LEAN_NO), (0.0, Verdict.NO))


class NoSuchQuestion(Exception):
    pass


def grade(covered: Sequence[bool], fell_into_common_mistake: bool) -> Grade:
    share = sum(covered) / len(covered)
    if share >= PASSED_FROM_SHARE and not fell_into_common_mistake:
        return Grade.PASSED
    return Grade.PARTIAL if share >= PARTIAL_FROM_SHARE else Grade.FAILED


def _worth(result: QuestionResult) -> float:
    share = sum(point.covered for point in result.key_points) / len(result.key_points)
    return max(share - COMMON_MISTAKE_COSTS, 0.0) if result.fell_into_common_mistake else share


def overall_verdict(results: Sequence[QuestionResult]) -> Verdict:
    score = sum(_worth(result) for result in results) / len(results)
    return next(verdict for threshold, verdict in VERDICT_FROM_SCORE if score >= threshold)


def _answer_text(asked: Asked) -> str:
    return "\n\n".join(exchange.text for exchange in asked.exchanges if exchange.move is Move.ANSWER)


def _unanswered(position: int, asked: Asked, card: Card) -> QuestionResult:
    return QuestionResult(
        position=position,
        card_id=card.id,
        fingerprint=asked.fingerprint,
        question=card.question,
        answer_text="",
        spoken=False,
        key_points=tuple(KeyPointResult(text=point, covered=False) for point in card.key_points),
        bonus_points=tuple(KeyPointResult(text=point, covered=False) for point in card.bonus_points),
        fell_into_common_mistake=False,
        grade=Grade.SKIPPED,
        remark="",
        delivery=None,
        story_difference=None,
    )


def _judged(position: int, asked: Asked, card: Card, verdict: ItemVerdict, owner_story: str | None) -> QuestionResult:
    if len(verdict.key_points) != len(card.key_points):
        raise ModelBrokeContract(
            f"question {position + 1}: {len(verdict.key_points)} key point marks for {len(card.key_points)} key points"
        )
    if len(verdict.bonus_points) != len(card.bonus_points):
        raise ModelBrokeContract(
            f"question {position + 1}: {len(verdict.bonus_points)} bonus point marks for {len(card.bonus_points)} bonus points"
        )
    difference = None if verdict.story_difference is None else verdict.story_difference.strip()
    if bool(difference) != (owner_story is not None):
        raise ModelBrokeContract(f"question {position + 1}: the difference from the written story is told exactly when there is a story")
    if (verdict.delivery is not None) != (card.kind in PERSONAL_KINDS):
        raise ModelBrokeContract(f"question {position + 1}: delivery is judged for behavioural and experience questions only")
    answer = _answer_text(asked)
    mistake = verdict.fell_into_common_mistake
    if mistake and card.common_mistake is None:
        raise ModelBrokeContract(f"question {position + 1}: a common mistake is marked and the card names none")
    return QuestionResult(
        position=position,
        card_id=card.id,
        fingerprint=asked.fingerprint,
        question=card.question,
        answer_text=answer,
        spoken=answered_aloud(asked),
        key_points=tuple(
            KeyPointResult(text=point, covered=covered) for point, covered in zip(card.key_points, verdict.key_points)
        ),
        bonus_points=tuple(
            KeyPointResult(text=point, covered=covered) for point, covered in zip(card.bonus_points, verdict.bonus_points)
        ),
        fell_into_common_mistake=mistake,
        grade=grade(verdict.key_points, mistake),
        remark=verdict.remark.strip(),
        delivery=_delivery(verdict.delivery, answer),
        story_difference=difference or None,
    )


def assess(state: SessionState, cards: Mapping[str, Card], model: Interviewer, owner_stories: Mapping[str, str]) -> Assessment:
    to_judge = [position for position, asked in enumerate(state.asked) if answered(asked)]
    language = state.plan.language
    if not to_judge:
        results = tuple(_unanswered(position, asked, cards[asked.card_id]) for position, asked in enumerate(state.asked))
        return Assessment(
            session_id=state.session_id,
            language=language,
            verdict=None,
            summary=PHRASES[language].nothing_answered,
            results=results,
            study=tuple(result.card_id for result in results),
        )
    request = AssessRequest(
        kind=state.plan.kind,
        language=language,
        items=tuple(
            AssessItem(
                number=position + 1,
                kind=cards[state.asked[position].card_id].kind,
                question=cards[state.asked[position].card_id].question,
                reference_answer=cards[state.asked[position].card_id].answer,
                key_points=cards[state.asked[position].card_id].key_points,
                bonus_points=cards[state.asked[position].card_id].bonus_points,
                common_mistake=cards[state.asked[position].card_id].common_mistake,
                owner_story=owner_stories.get(state.asked[position].card_id),
                exchanges=tuple(state.asked[position].exchanges),
            )
            for position in to_judge
        ),
        unanswered=len(state.asked) - len(to_judge),
        rejected_because=None,
    )
    try:
        return _fitted(state, cards, model, owner_stories, request)
    except ModelBrokeContract as first:
        try:
            return _fitted(state, cards, model, owner_stories, request.model_copy(update={"rejected_because": str(first)}))
        except ModelBrokeContract as second:
            raise ModelBrokeContract(f"{first}; asked again with this reason, and then: {second}") from second


def _fitted(
    state: SessionState, cards: Mapping[str, Card], model: Interviewer, owner_stories: Mapping[str, str], request: AssessRequest
) -> Assessment:
    reply = model.assess(request)
    asked_for = [item.number for item in request.items]
    verdicts = {verdict.number: verdict for verdict in reply.items}
    if sorted(verdicts) != asked_for or len(verdicts) != len(reply.items):
        raise ModelBrokeContract(f"verdicts for questions {sorted(verdict.number for verdict in reply.items)}, asked for {asked_for}")
    results = tuple(
        _judged(position, asked, cards[asked.card_id], verdicts[position + 1], owner_stories.get(asked.card_id))
        if position + 1 in verdicts
        else _unanswered(position, asked, cards[asked.card_id])
        for position, asked in enumerate(state.asked)
    )
    return Assessment(
        session_id=state.session_id,
        language=request.language,
        verdict=overall_verdict(results),
        summary=reply.summary.strip(),
        results=results,
        study=tuple(result.card_id for result in results if result.grade is not Grade.PASSED),
    )


def words_in(answer: str) -> int:
    return len(answer.split())


def spoken_length(words: int) -> SpokenLength:
    if words < SHORT_UNDER_WORDS:
        return SpokenLength.SHORT
    return SpokenLength.LONG if words > LONG_OVER_WORDS else SpokenLength.FINE


def _delivery(told: StoryTold | StanceTold | NothingToJudge | None, answer: str) -> StoryDelivery | StanceDelivery | None:
    if told is None or isinstance(told, NothingToJudge):
        return None
    counted = StoryDelivery if isinstance(told, StoryTold) else StanceDelivery
    return counted(**told.model_dump(), length=spoken_length(words_in(answer)))


def _delivery_line(delivery: StoryDelivery | StanceDelivery, answer: str, language: str) -> str:
    phrases = PHRASES[language]
    if isinstance(delivery, StoryDelivery):
        missing = [name for part, name in phrases.structure_parts.items() if not getattr(delivery, part)]
        parts = [f"{phrases.structure_missing}: {', '.join(missing)}" if missing else phrases.structure_complete]
        if not delivery.concrete_result:
            parts.append(phrases.no_concrete_result)
    else:
        missing = [name for part, name in phrases.stance_parts.items() if not getattr(delivery, part)]
        parts = [f"{phrases.stance_missing}: {', '.join(missing)}" if missing else phrases.stance_complete]
    words = words_in(answer)
    parts.append(f"{phrases.words_in_the_answer}: {words}, {phrases.lengths[spoken_length(words)]}")
    line = f"{phrases.delivery}: {'; '.join(parts)}."
    return f"{line} {delivery.remark.strip()}" if delivery.remark.strip() else line


def _id_today(result: QuestionResult, cards: Mapping[str, Card]) -> str:
    card = cards.get(result.card_id)
    return result.card_id if card is None else card.id


def render_report(assessment: Assessment, cards: Mapping[str, Card]) -> str:
    phrases = PHRASES[assessment.language]
    lines = [phrases.report_title]
    if assessment.verdict is not None:
        lines.append(f"{phrases.verdict}: {assessment.verdict}")
    lines.append(assessment.summary)
    for result in assessment.results:
        lines.append("")
        lines.append(f"{result.position + 1}. {result.question}")
        lines.append(phrases.grades[result.grade])
        if result.grade is not Grade.SKIPPED:
            lines.extend(f"{phrases.covered if point.covered else phrases.missed} {point.text}" for point in result.key_points)
        if result.fell_into_common_mistake:
            card = cards.get(result.card_id)
            lines.append(
                phrases.common_mistake
                if card is None or card.common_mistake is None
                else f"{phrases.common_mistake}: {card.common_mistake}"
            )
        strong = [point.text for point in result.bonus_points if point.covered]
        if strong:
            lines.append(f"{phrases.also_strong}: {'; '.join(strong)}")
        if result.remark:
            lines.append(result.remark)
        if result.delivery is not None:
            lines.append(_delivery_line(result.delivery, result.answer_text, assessment.language))
        if result.story_difference is not None:
            lines.append(f"{phrases.story_difference}: {result.story_difference}")
        if result.grade is not Grade.SKIPPED and _corrected(cards.get(result.card_id)):
            lines.append(f"{phrases.reference_corrected} {result.position + 1}")
    lines.append("")
    to_study = [result for result in assessment.results if result.card_id in assessment.study]
    if to_study:
        lines.append(f"{phrases.study}:")
        lines.extend(f"- {result.position + 1}. {result.question} ({_id_today(result, cards)})" for result in to_study)
    else:
        lines.append(phrases.nothing_to_study)
    lines.append(phrases.reference_hint)
    return "\n".join(lines)


def _corrected(card: Card | None) -> bool:
    return card is not None and card.verification is Verification.CORRECTED


def render_reference(assessment: Assessment, cards: Mapping[str, Card], number: int) -> str:
    phrases = PHRASES[assessment.language]
    if number not in range(1, len(assessment.results) + 1):
        raise NoSuchQuestion(f"question {number} of {len(assessment.results)}")
    result = assessment.results[number - 1]
    lines = [f"{phrases.question_title} {number}. {result.question}", ""]
    lines.extend([f"{phrases.your_answer}:", result.answer_text] if result.answer_text else [phrases.no_answer_given])
    lines.append("")
    card = cards.get(result.card_id)
    if card is None:
        lines.append(phrases.card_gone)
        return "\n".join(lines)
    if fingerprint(card) != result.fingerprint:
        lines.append(phrases.card_changed)
    lines.extend([f"{phrases.reference_title}:", card.answer])
    if _corrected(card):
        lines.extend(
            [
                "",
                phrases.corrected[card.origin],
                f"{phrases.what_was_corrected}: {card.verification_note}",
                f"{phrases.checked_on}: {card.verified_on:{phrases.date_format}}",
            ]
        )
    if card.terms:
        lines.append("")
        lines.extend(f"{term.name}: {term.explanation}" for term in card.terms)
    if card.sources:
        lines.extend(["", f"{phrases.sources_title}:", *card.sources])
    return "\n".join(lines)

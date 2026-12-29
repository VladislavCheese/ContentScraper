import random

import pytest
from pydantic import ValidationError
from test_interview_support import (
    MAP_ANSWER,
    MAP_MISTAKE,
    MAP_POINTS,
    Clock,
    ScriptedInterviewer,
    card,
    following_up,
    map_card,
    moving_on,
    plan,
    nothing_to_judge,
    put_well,
    told_well,
    verdict_on,
)

from content_scraper.cards import CardKind, Origin, Term, Verification
from content_scraper.interview.assessment import NoSuchQuestion, assess, grade, overall_verdict, render_reference, render_report
from content_scraper.interview.claude import assess_request_text
from content_scraper.interview.engine import Interview, ModelBrokeContract
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.plan import InterviewKind
from content_scraper.interview.records import AssessReply, Grade, ItemVerdict, KeyPointResult, QuestionResult, SpokenLength, StoryDelivery, StoryTold, Verdict
from content_scraper.interview.selection import Picker

STORY = card(
    "q-story",
    kind=CardKind.BEHAVIOURAL,
    topic="Conflict",
    question="Tell me about a conflict with a colleague.",
    answer="A disagreement about a migration plan, settled with a measured experiment.",
    key_points=("names a concrete disagreement", "explains own actions", "states the outcome"),
)
GOROUTINE = card("q-goroutine", question="What is a goroutine?", key_points=("lightweight thread", "scheduled by the runtime"))
EN = PHRASES["en"]


def finished_session(cards, turns, answers, kind=InterviewKind.TECHNICAL, skip_at=()):
    by_id = {each.id: each for each in cards}
    chosen_plan = plan(kind, questions=len(cards))
    model = ScriptedInterviewer(turns)
    picker = Picker(cards, chosen_plan, (), random.Random(2))
    interview, _ = Interview.begin("session-1", chosen_plan, by_id, picker, model, Clock())
    for number, answer in enumerate(answers):
        if number in skip_at:
            interview.skip()
        else:
            interview.hear(answer)
    if interview.state.finished_at is None:
        interview.end()
    return interview.state, by_id, model


def two_questions():
    cards = (map_card(asked_times=80), GOROUTINE)
    return finished_session(
        cards,
        [following_up("And what about iteration?", prepared=0), moving_on(), moving_on(next_question=None)],
        ["It is a hash table with buckets.", "The order is random on purpose.", "It is a lightweight thread run by the Go scheduler."],
    )


def test_the_debrief_marks_each_key_point_grades_each_question_and_lists_what_to_study():
    state, cards, model = two_questions()
    model.will_assess(
        AssessReply(
            items=(
                verdict_on(1, [True, False, False], mistake=True, remark="Growth and concurrency were not mentioned."),
                verdict_on(2, [True, True]),
            ), summary="Knows the basics, misses how a map grows.",
        )
    )

    assessment = assess(state, cards, model, {})

    first, second = assessment.results
    assert [(point.text, point.covered) for point in first.key_points] == list(zip(MAP_POINTS, [True, False, False]))
    assert (first.grade, first.fell_into_common_mistake) == (Grade.FAILED, True)
    assert first.answer_text == "It is a hash table with buckets.\n\nThe order is random on purpose."
    assert (first.card_id, first.fingerprint) == ("q-map", state.asked[0].fingerprint)
    assert second.grade is Grade.PASSED
    assert assessment.verdict is Verdict.LEAN_NO
    assert assessment.study == ("q-map",)


def test_the_debrief_call_gets_the_card_and_the_whole_conversation():
    state, cards, model = two_questions()
    model.will_assess(
        AssessReply(items=(verdict_on(1, [True] * 3), verdict_on(2, [True] * 2)), summary="Strong.")
    )

    assess(state, cards, model, {})

    request = model.assess_requests[0]
    sent = assess_request_text(request)
    assert [item.number for item in request.items] == [1, 2]
    assert request.items[0].reference_answer == MAP_ANSWER
    assert MAP_MISTAKE in sent
    assert "Interviewer: And what about iteration?" in sent
    assert "Candidate (typed): The order is random on purpose." in sent
    assert "Question 1 (theory, delivery is null)" in sent


@pytest.mark.parametrize(
    ("covered", "mistake", "expected"),
    [
        ([True, True, True], False, Grade.PASSED),
        ([True, True, True], True, Grade.PARTIAL),
        ([True, True, False], False, Grade.PARTIAL),
        ([True, True, True, True, True, False], False, Grade.PASSED),
        ([True, True, True, True, False, False], False, Grade.PARTIAL),
        ([True, True, False, False, False, False], False, Grade.FAILED),
        ([True, False], False, Grade.PARTIAL),
        ([True, False, False], False, Grade.FAILED),
        ([False], False, Grade.FAILED),
    ],
)
def test_the_grade_follows_the_share_of_key_points_covered(covered, mistake, expected):
    assert grade(covered, mistake) is expected


def answered_with(covered: int, of: int = 6, mistake: bool = False) -> QuestionResult:
    marks = [number < covered for number in range(of)]
    return QuestionResult(
        position=0,
        card_id="q",
        fingerprint="f",
        question="Question?",
        answer_text="Answer.",
        spoken=False,
        key_points=tuple(KeyPointResult(text=f"point {number}", covered=mark) for number, mark in enumerate(marks)),
        bonus_points=(),
        fell_into_common_mistake=mistake,
        grade=grade(marks, mistake),
        remark="",
        delivery=None,
        story_difference=None,
    )


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ([answered_with(6), answered_with(5), answered_with(5)], Verdict.HIRE),
        ([answered_with(5)] * 3, Verdict.HIRE),
        ([answered_with(4)] * 3, Verdict.LEAN_HIRE),
        ([answered_with(6), answered_with(6), answered_with(0)], Verdict.LEAN_HIRE),
        ([answered_with(6), answered_with(6, mistake=True), answered_with(0)], Verdict.LEAN_NO),
        ([answered_with(3)] * 3, Verdict.LEAN_NO),
        ([answered_with(6), answered_with(0)], Verdict.LEAN_NO),
        ([answered_with(2)] * 3, Verdict.NO),
        ([answered_with(0, mistake=True)], Verdict.NO),
    ],
)
def test_the_verdict_follows_the_share_of_key_points_so_that_the_same_answers_get_the_same_verdict(results, expected):
    assert overall_verdict(results) is expected


def test_a_behavioural_answer_gets_a_remark_on_how_it_was_told():
    state, cards, model = finished_session(
        (STORY,), [moving_on(next_question=None)], ["We argued about a migration and I ran an experiment."], InterviewKind.BEHAVIOURAL
    )
    told = StoryTold(form="story", situation=True, task=False, action=True, result=False, concrete_result=False, remark="Name the numbers.")
    model.will_assess(
        AssessReply(items=(verdict_on(1, [True, True, False], delivery=told),), summary="Too thin.")
    )

    assessment = assess(state, cards, model, {})
    report = render_report(assessment, cards)

    assert assessment.results[0].delivery == StoryDelivery(**told.model_dump(), length=SpokenLength.SHORT)
    assert "Delivery: the story lacks: task, result; no concrete result; words in the answer: 10, too short. Name the numbers." in report
    assert "Question 1 (behavioural, delivery is judged)" in assess_request_text(model.assess_requests[0])


def test_delivery_is_required_for_a_behavioural_answer_and_refused_for_a_technical_one():
    state, cards, model = finished_session((STORY,), [moving_on(next_question=None)], ["We argued."], InterviewKind.BEHAVIOURAL)
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True, True]),), summary="Fine."))
    with pytest.raises(ModelBrokeContract, match="delivery"):
        assess(state, cards, model, {})

    state, cards, model = finished_session((GOROUTINE,), [moving_on(next_question=None)], ["A thread."])
    model.will_assess(
        AssessReply(items=(verdict_on(1, [True, True], delivery=told_well()),), summary="Fine.")
    )
    with pytest.raises(ModelBrokeContract, match="delivery"):
        assess(state, cards, model, {})


@pytest.mark.parametrize(
    ("items", "complaint"),
    [
        ((verdict_on(1, [True, True]),), "key point marks"),
        ((verdict_on(2, [True, True]),), "verdicts for questions"),
        ((verdict_on(1, [True, True, True]), verdict_on(1, [True, True, True])), "verdicts for questions"),
    ],
)
def test_a_debrief_that_does_not_match_the_questions_is_an_error(items, complaint):
    state, cards, model = finished_session((map_card(),), [moving_on(next_question=None)], ["A hash table."])
    model.will_assess(AssessReply(items=items, summary="Fine."))

    with pytest.raises(ModelBrokeContract, match=complaint):
        assess(state, cards, model, {})


def test_a_common_mistake_marked_on_a_card_that_names_none_is_an_error():
    state, cards, model = finished_session((GOROUTINE,), [moving_on(next_question=None)], ["A thread."])
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True], mistake=True),), summary="Fine."))

    with pytest.raises(ModelBrokeContract, match="common mistake"):
        assess(state, cards, model, {})


def test_a_skipped_question_is_not_sent_for_judging_and_counts_as_unanswered():
    state, cards, model = finished_session(
        (map_card(asked_times=80), GOROUTINE), [moving_on(next_question=None)], [None, "A lightweight thread."], skip_at=(0,)
    )
    model.will_assess(AssessReply(items=(verdict_on(2, [True, False]),), summary="Half."))

    assessment = assess(state, cards, model, {})

    assert [item.number for item in model.assess_requests[0].items] == [2]
    assert model.assess_requests[0].unanswered == 1
    assert [result.grade for result in assessment.results] == [Grade.SKIPPED, Grade.PARTIAL]
    assert assessment.study == ("q-map", "q-goroutine")


def test_an_interview_without_a_single_answer_is_not_sent_to_the_model():
    state, cards, model = finished_session((map_card(),), [], [])

    assessment = assess(state, cards, model, {})

    assert model.assess_requests == []
    assert assessment.verdict is None
    assert assessment.summary == EN.nothing_answered
    assert [result.grade for result in assessment.results] == [Grade.SKIPPED]


def test_the_report_shows_key_points_and_keeps_the_reference_answer_for_a_request():
    state, cards, model = two_questions()
    model.will_assess(
        AssessReply(
            items=(verdict_on(1, [True, False, False], mistake=True, remark="Say how it grows."), verdict_on(2, [True, True])), summary="Knows the basics.",
        )
    )
    assessment = assess(state, cards, model, {})

    report = render_report(assessment, cards)

    assert report.splitlines()[:3] == ["Interview debrief", "Verdict: lean no", "Knows the basics."]
    assert "1. How is a map implemented in Go?\nanswer not accepted\n+ hash table with buckets of eight entries\n− doubles" in report
    assert f"Fell into the common mistake: {MAP_MISTAKE}" in report
    assert "Say how it grows." in report
    assert "2. What is a goroutine?\nanswer accepted" in report
    assert "To study:\n- 1. How is a map implemented in Go? (q-map)" in report
    assert MAP_ANSWER not in report
    assert "load factor" not in report


def test_the_reference_answer_is_shown_per_question_with_what_was_recognised():
    state, cards, model = two_questions()
    model.will_assess(
        AssessReply(items=(verdict_on(1, [True] * 3), verdict_on(2, [True] * 2)), summary="Strong.")
    )
    assessment = assess(state, cards, model, {})
    explained = cards | {"q-map": map_card(terms=(Term(name="bucket", explanation="A group of eight slots."),), sources=("https://go.dev/blog/maps",))}

    reference = render_reference(assessment, explained, 1)

    assert "Your answer as it was recognised:\nIt is a hash table with buckets." in reference
    assert f"Reference answer:\n{MAP_ANSWER}" in reference
    assert "bucket: A group of eight slots." in reference
    assert "https://go.dev/blog/maps" in reference
    with pytest.raises(NoSuchQuestion):
        render_reference(assessment, cards, 3)


def test_the_reference_of_a_corrected_card_says_what_was_corrected_and_against_which_sources():
    state, cards, model = finished_session((map_card(),), [moving_on(next_question=None)], ["It is a hash table."])
    model.will_assess(AssessReply(items=(verdict_on(1, [True, False, False]),), summary="Thin."))
    assessment = assess(state, cards, model, {})
    correction = {
        "verification": Verification.CORRECTED,
        "verification_note": "Buckets hold eight entries, not sixteen.",
        "sources": ("https://go.dev/src/runtime/map.go",),
    }
    from_interview = {"q-map": map_card(**correction)}
    from_a_note = {
        "q-map": map_card(origin=Origin.OWNER_NOTE, occurrences=(), note_url="https://example.test/notes/map", **correction)
    }

    reference = render_reference(assessment, from_interview, 1)

    assert (
        f"{MAP_ANSWER}\n\n{EN.corrected['interview']}\nWhat was corrected: Buckets hold eight entries, not sixteen.\nChecked on: 2026-12-26"
        in reference
    )
    assert reference.endswith("Primary sources:\nhttps://go.dev/src/runtime/map.go")
    assert EN.corrected["owner_note"] in render_reference(assessment, from_a_note, 1)
    assert "against primary sources, see what changed: /answer 1" in render_report(assessment, from_interview)
    assert "corrected" not in render_reference(assessment, cards, 1)
    assert "corrected" not in render_report(assessment, cards)


def test_a_card_that_changed_or_left_the_base_is_said_so_in_the_reference():
    state, cards, model = two_questions()
    model.will_assess(
        AssessReply(items=(verdict_on(1, [True] * 3), verdict_on(2, [True] * 2)), summary="Strong.")
    )
    assessment = assess(state, cards, model, {})
    rewritten = {"q-map": map_card(answer="A Swiss table since Go 1.24.")}

    assert EN.card_changed in render_reference(assessment, rewritten, 1)
    assert "A Swiss table since Go 1.24." in render_reference(assessment, rewritten, 1)
    assert EN.card_gone in render_reference(assessment, rewritten, 2)


LEAVING = card(
    "q-leaving",
    kind=CardKind.BEHAVIOURAL,
    topic="Reasons for changing jobs",
    question="Why are you leaving?",
    key_points=("forward-looking reason", "no complaints about the employer"),
)


def report_on_leaving(told, language="en", answer="I want more scale.") -> str:
    asked = LEAVING.model_copy(update={"language": language})
    by_id = {asked.id: asked}
    chosen_plan = plan(InterviewKind.BEHAVIOURAL, questions=1, language=language)
    model = ScriptedInterviewer([moving_on(next_question=None)])
    interview, _ = Interview.begin("session-1", chosen_plan, by_id, Picker((asked,), chosen_plan, (), random.Random(2)), model, Clock())
    interview.hear(answer)
    model.will_assess(AssessReply(items=(verdict_on(1, [True, True], delivery=told),), summary="Fine."))
    return render_report(assess(interview.state, by_id, model, {}), by_id)


def test_an_answer_about_motives_is_judged_by_directness_reasons_and_specifics_and_not_as_a_story():
    vague = put_well().model_copy(update={"direct": False, "concrete": False, "remark": "Start with the reason."})
    fifty_seven_words = " ".join(["word"] * 57)
    four_hundred_words = " ".join(["word"] * 400)

    assert "Delivery: direct, with reasons and specifics; words in the answer: 57, length is fine." in report_on_leaving(put_well(), answer=fifty_seven_words)
    assert "Delivery: the answer lacks: a direct answer to the question, specifics; words in the answer: 400, too long. Start with the reason." in report_on_leaving(
        vague, answer=four_hundred_words
    )
    assert "Подача: в ответе не хватает: прямого ответа на вопрос, конкретики; слов в ответе: 400, слишком длинно." in report_on_leaving(vague, "ru", four_hundred_words)
    assert "Подача: отвечено прямо, с причинами и конкретикой; слов в ответе: 4, слишком коротко." in report_on_leaving(put_well(), "ru")
    assert all(part not in report_on_leaving(vague) for part in ("situation", "the story lacks", "concrete result"))


def test_a_factual_question_or_questions_to_the_company_get_no_remark_on_delivery():
    report = report_on_leaving(nothing_to_judge())

    assert "Delivery" not in report and "words in the answer" not in report


def test_a_delivery_that_mixes_the_two_forms_does_not_pass_as_a_reply():
    with pytest.raises(ValidationError):
        ItemVerdict.model_validate(
            {
                "number": 1,
                "key_points": [True],
                "bonus_points": [],
                "fell_into_common_mistake": False,
                "remark": "",
                "story_difference": None,
                "delivery": {"form": "stance", "situation": True, "task": True, "action": True, "result": True, "concrete_result": True, "remark": ""},
            }
        )


BONUS_MAP = map_card(bonus_points=("iteration order is random", "sync.Map for many readers", "Swiss tables since Go 1.24"))


def replies_in_turn(*replies):
    left = list(replies)
    return lambda request: left.pop(0)


def test_a_debrief_that_does_not_fit_the_card_is_asked_for_once_more_with_the_reason():
    state, cards, model = finished_session((BONUS_MAP,), [moving_on(next_question=None)], ["A hash table."])
    model.will_assess(
        replies_in_turn(
            AssessReply(items=(verdict_on(1, [True, True, True], bonus=[True, False]),), summary="First try."),
            AssessReply(items=(verdict_on(1, [True, True, True], bonus=[True, False, False]),), summary="Second try."),
        )
    )

    assessment = assess(state, cards, model, {})

    first, second = model.assess_requests
    assert assessment.summary == "Second try."
    assert [point.covered for point in assessment.results[0].bonus_points] == [True, False, False]
    assert first.rejected_because is None
    assert second.rejected_because == "question 1: 2 bonus point marks for 3 bonus points"
    assert second.items == first.items
    assert "Your previous reply was not accepted: question 1: 2 bonus point marks for 3 bonus points" in assess_request_text(second)
    assert "previous reply" not in assess_request_text(first)


def test_a_debrief_that_does_not_fit_the_card_twice_is_one_error_that_names_both_reasons():
    state, cards, model = finished_session((BONUS_MAP,), [moving_on(next_question=None)], ["A hash table."])
    model.will_assess(
        replies_in_turn(
            AssessReply(items=(verdict_on(1, [True, True, True], bonus=[True, False]),), summary="First try."),
            AssessReply(items=(verdict_on(1, [True, True], bonus=[True, False, False]),), summary="Second try."),
        )
    )

    with pytest.raises(ModelBrokeContract, match="2 bonus point marks for 3 bonus points.*asked again.*2 key point marks for 3 key points"):
        assess(state, cards, model, {})

    assert len(model.assess_requests) == 2

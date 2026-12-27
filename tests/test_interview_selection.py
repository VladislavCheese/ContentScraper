import random
from collections import Counter

import pytest
from pydantic import ValidationError
from test_interview_support import card, plan

from content_scraper.cards import CardKind, Origin, Verification
from content_scraper.interview.plan import InterviewKind
from content_scraper.interview.selection import (
    FAILED_BOOST,
    NOTE_WEIGHT,
    WEIGHT_PER_INTERVIEW,
    NoCards,
    Picker,
    topics_on_offer,
    weight,
)


def drawn_first(cards, chosen_plan, failed_before=(), draws=3000) -> Counter:
    picker = Picker(cards, chosen_plan, failed_before, random.Random(11))
    return Counter(picker.next(0, ()).id for _ in range(draws))


def asked_in_order(cards, chosen_plan, positions) -> list:
    picker = Picker(cards, chosen_plan, (), random.Random(3))
    asked = []
    for position in range(positions):
        picked = picker.next(position, [card.id for card in asked])
        if picked is None:
            break
        asked.append(picked)
    return asked


def test_a_technical_interview_asks_theory_and_code_of_the_chosen_topics_in_its_language():
    cards = (
        card("go-theory"),
        card("go-code", kind=CardKind.CODE),
        card("go-design", kind=CardKind.DESIGN),
        card("go-russian", language="ru"),
        card("kafka-theory", topic="Kafka"),
        card("sql-theory", topic="PostgreSQL"),
        card("story", kind=CardKind.BEHAVIOURAL, topic="Conflict"),
    )

    drawn = drawn_first(cards, plan(topics=("go", "Kafka")))

    assert set(drawn) == {"go-theory", "go-code", "kafka-theory"}


def test_a_disputed_card_is_never_asked():
    cards = (card("sound"), card("disputed", verification=Verification.DISPUTED, asked_times=9))

    assert set(drawn_first(cards, plan())) == {"sound"}


def test_a_card_with_nothing_to_check_against_sources_is_asked_like_any_other():
    cards = (card("sound"), card("own-story", verification=Verification.NOT_APPLICABLE), card("unchecked", verification=Verification.UNCHECKED))

    drawn = drawn_first(cards, plan())

    assert set(drawn) == {"sound", "own-story", "unchecked"}
    assert 0.8 * drawn["sound"] < drawn["own-story"] < 1.2 * drawn["sound"]


def test_a_question_asked_at_more_interviews_comes_up_more_often():
    cards = (card("rare", asked_times=1), card("frequent", asked_times=5))

    drawn = drawn_first(cards, plan())

    assert 4 * drawn["rare"] < drawn["frequent"] < 6 * drawn["rare"]


def test_a_card_failed_in_an_earlier_session_comes_back_more_often():
    cards = (card("passed-before"), card("failed-before"))

    drawn = drawn_first(cards, plan(), failed_before={"failed-before"})

    assert 2.5 * drawn["passed-before"] < drawn["failed-before"] < 3.5 * drawn["passed-before"]


def note(card_id: str, **fields):
    return card(card_id, origin=Origin.OWNER_NOTE, occurrences=(), note_url=f"https://example.test/notes/{card_id}", **fields)


def test_a_question_met_at_an_interview_outweighs_a_note_of_the_owner():
    cards = (note("owner-note"), card("met-once"), card("met-twice", asked_times=2))

    drawn = drawn_first(cards, plan(), draws=7000)

    assert (NOTE_WEIGHT, WEIGHT_PER_INTERVIEW, FAILED_BOOST) == (1, 3, 3)
    assert [weight(each, ()) for each in cards] == [1, 3, 6]
    assert [weight(each, {"owner-note", "met-twice"}) for each in cards] == [3, 3, 18]
    assert 2.5 * drawn["owner-note"] < drawn["met-once"] < 3.5 * drawn["owner-note"]
    assert 5 * drawn["owner-note"] < drawn["met-twice"] < 7 * drawn["owner-note"]


def test_a_note_and_the_interview_card_with_the_same_question_are_never_both_asked_in_one_session():
    cards = (card("met"), note("note-of-met", same_as="met"), note("second-note-of-met", same_as="met"), card("other"))

    for seed in range(30):
        picker = Picker(cards, plan(questions=4), (), random.Random(seed))
        asked = []
        while (picked := picker.next(len(asked), asked)) is not None:
            asked.append(picked.id)

        assert len(asked) == 2
        assert "other" in asked
        assert len({"met", "note-of-met", "second-note-of-met"} & set(asked)) == 1


def test_a_failed_answer_to_either_twin_brings_the_question_back_under_both():
    cards = (card("met"), note("note-of-met", same_as="met"), card("other"), note("lone-note"))

    assert [weight(each, {"met"}) for each in cards] == [9, 3, 3, 1]


def test_a_topic_that_has_only_notes_of_the_owner_makes_an_interview():
    cards = (
        note("java-memory", topic="Java", language="ru"),
        note("java-threads", topic="Java", language="ru"),
        note("java-story", topic="Java", language="ru", kind=CardKind.BEHAVIOURAL),
        card("go-map", language="ru"),
    )
    java_in_russian = plan(topics=("Java",), language="ru")

    asked = asked_in_order(cards, java_in_russian, positions=3)

    assert {picked.id for picked in asked} == {"java-memory", "java-threads"}
    assert topics_on_offer(cards, java_in_russian) == [("Java", 2), ("Go", 1)]


def test_a_subtopic_narrows_the_topic():
    cards = (card("maps", subtopic="map"), card("slices", subtopic="slice"), card("no-subtopic"))

    assert set(drawn_first(cards, plan(topics=("Go",), subtopic="Map"))) == {"maps"}


def test_a_subtopic_without_exactly_one_topic_is_rejected():
    with pytest.raises(ValidationError, match="subtopic"):
        plan(topics=(), subtopic="map")


def test_a_plan_has_one_length():
    with pytest.raises(ValidationError, match="questions or a number of minutes"):
        plan(questions=3, minutes=20)
    with pytest.raises(ValidationError, match="questions or a number of minutes"):
        plan(questions=None, minutes=None)


def test_each_kind_of_interview_takes_its_own_cards():
    cards = (
        card("theory"),
        card("design", kind=CardKind.DESIGN),
        card("story", kind=CardKind.BEHAVIOURAL, topic="Conflict"),
        card("story-at-screening", kind=CardKind.BEHAVIOURAL, topic="Reasons for changing jobs", stage="hr screening"),
        card("experience-with-manager", kind=CardKind.EXPERIENCE, topic="Background", stage="hiring manager"),
        card("theory-at-screening", topic="Background", stage="hr screening"),
        card("experience", kind=CardKind.EXPERIENCE, topic="Background"),
        card("story-at-technical-screening", kind=CardKind.BEHAVIOURAL, topic="Conflict", stage="technical screening"),
    )

    assert set(drawn_first(cards, plan(InterviewKind.DESIGN))) == {"design"}
    assert set(drawn_first(cards, plan(InterviewKind.BEHAVIOURAL))) == {"story", "story-at-screening", "story-at-technical-screening"}
    assert set(drawn_first(cards, plan(InterviewKind.RECRUITER))) == {
        "story",
        "story-at-screening",
        "story-at-technical-screening",
        "experience-with-manager",
        "theory-at-screening",
    }


def test_a_mixed_interview_opens_with_experience_and_closes_with_design():
    cards = (
        *(card(f"theory-{number}") for number in range(6)),
        card("code", kind=CardKind.CODE),
        card("design-1", kind=CardKind.DESIGN),
        card("design-2", kind=CardKind.DESIGN),
        card("experience", kind=CardKind.EXPERIENCE, topic="Background"),
        card("story", kind=CardKind.BEHAVIOURAL, topic="Conflict"),
    )

    asked = asked_in_order(cards, plan(InterviewKind.MIXED, questions=5), positions=9)

    assert [picked.kind for picked in asked][0] is CardKind.EXPERIENCE
    assert [picked.kind for picked in asked][-1] is CardKind.DESIGN
    assert {picked.kind for picked in asked[1:-1]} <= {CardKind.THEORY, CardKind.CODE}
    assert len(asked) == 5
    assert len({picked.id for picked in asked}) == 5


def test_a_mixed_interview_by_the_clock_returns_to_design_every_fifth_question():
    cards = (
        *(card(f"theory-{number}") for number in range(12)),
        *(card(f"design-{number}", kind=CardKind.DESIGN) for number in range(3)),
        card("experience", kind=CardKind.EXPERIENCE, topic="Background"),
    )

    asked = asked_in_order(cards, plan(InterviewKind.MIXED, questions=None, minutes=45), positions=11)

    assert [position for position, picked in enumerate(asked) if picked.kind is CardKind.DESIGN] == [5, 10]
    assert asked[0].kind is CardKind.EXPERIENCE


def test_a_mixed_interview_without_experience_cards_stays_technical():
    cards = tuple(card(f"theory-{number}") for number in range(4))

    asked = asked_in_order(cards, plan(InterviewKind.MIXED, questions=4), positions=4)

    assert [picked.kind for picked in asked] == [CardKind.THEORY] * 4


def test_the_interview_ends_when_the_cards_or_the_planned_questions_run_out():
    cards = (card("first"), card("second"))

    assert len(asked_in_order(cards, plan(questions=5), positions=5)) == 2
    assert len(asked_in_order((*cards, card("third")), plan(questions=2), positions=5)) == 2


def test_a_plan_no_card_fits_is_refused():
    with pytest.raises(NoCards, match="no ru cards"):
        Picker((card("english-only"),), plan(language="ru"), (), random.Random(1))
    with pytest.raises(NoCards, match="no topic named Rust"):
        Picker((card("go"),), plan(topics=("Rust",)), (), random.Random(1))


def test_topics_on_offer_are_counted_for_the_kind_and_language():
    cards = (
        card("go-1"),
        card("go-2"),
        card("kafka", topic="Kafka"),
        card("russian", topic="Kafka", language="ru"),
        card("story", kind=CardKind.BEHAVIOURAL, topic="Conflict"),
        card("disputed", topic="Kafka", verification=Verification.DISPUTED),
    )

    assert topics_on_offer(cards, plan(topics=("Kafka",))) == [("Go", 2), ("Kafka", 1)]

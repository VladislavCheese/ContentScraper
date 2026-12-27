from datetime import timedelta
from itertools import pairwise

import pytest
from fsrs import Rating
from test_study_support import MORNING, card

from content_scraper.cards import CardKind
from content_scraper.study.plan import build_plan
from content_scraper.study.state import LearnerState, TopicChoice


@pytest.fixture
def state(tmp_path) -> LearnerState:
    return LearnerState(tmp_path / "study")


def _all_topics(cards) -> tuple[TopicChoice, ...]:
    return tuple(TopicChoice(topic=topic, subtopics=None) for topic in sorted({member.topic for member in cards}))


def _new_ids(state, cards, choices=None) -> list[str]:
    state.sync(cards)
    plan = build_plan(cards, state.all(), choices or _all_topics(cards), MORNING)
    return [member.id for group in plan.new for member in group.cards]


def test_due_reviews_failed_cards_and_new_cards_are_kept_apart(state):
    due, failed, later, fresh = card("q-due"), card("q-failed"), card("q-later"), card("q-new")
    cards = [due, failed, later, fresh]
    state.sync(cards)
    state.grade(due, Rating.Good, MORNING - timedelta(hours=1))
    state.grade(failed, Rating.Again, MORNING - timedelta(hours=1))
    state.grade(later, Rating.Good, MORNING)

    plan = build_plan(cards, state.all(), _all_topics(cards), MORNING)

    assert [member.id for member in plan.reviews] == ["q-due"]
    assert [member.id for group in plan.relearn for member in group.cards] == ["q-failed"]
    assert [member.id for group in plan.new for member in group.cards] == ["q-new"]
    assert plan.next_due == MORNING + timedelta(minutes=10)


def test_a_card_comes_after_the_card_that_teaches_its_term(state):
    uses = card("q-1", subtopic="sync.Map", question="How does sync.Map work inside?", terms=("mutex",), asked=5)
    teaches = card("q-2", subtopic="locks", question="What is a mutex and when do you need it?", asked=1)

    assert _new_ids(state, [uses, teaches]) == ["q-2", "q-1"]


def test_a_card_comes_after_the_subtopic_named_like_its_term(state):
    uses = card("q-1", subtopic="worker pool", question="How do you limit parallel work?", terms=("Channel",), asked=5)
    teaches = card("q-2", subtopic="channel", question="What happens on a send to a closed one?", asked=1)

    assert _new_ids(state, [uses, teaches]) == ["q-2", "q-1"]


def test_inside_a_subtopic_basics_go_first_too(state):
    uses = card("q-1", question="Why is iteration order random?", terms=("bucket",), asked=5)
    teaches = card("q-2", question="What is a bucket in a map?", asked=1)

    assert _new_ids(state, [uses, teaches]) == ["q-2", "q-1"]


def test_a_term_that_a_card_itself_is_about_does_not_order_it(state):
    first = card("q-1", question="What is a mutex?", terms=("mutex",), asked=3)
    second = card("q-2", question="How does a mutex differ from RWMutex?", terms=("mutex",), asked=1)

    assert _new_ids(state, [first, second]) == ["q-1", "q-2"]


def test_two_cards_that_build_on_each_other_still_get_an_order(state):
    first = card("q-1", subtopic="a", question="What is alpha?", terms=("beta",), asked=1)
    second = card("q-2", subtopic="b", question="What is beta?", terms=("alpha",), asked=2)

    assert _new_ids(state, [first, second]) == ["q-2", "q-1"]


def test_subtopics_that_lean_on_each_other_go_by_the_side_more_cards_lean_on(state):
    cards = [
        card("lock-1", subtopic="locks", question="What is a mutex?", terms=("channel",), asked=9),
        card("lock-2", subtopic="locks", question="When is a mutex better than atomic?", terms=("channel",), asked=9),
        card("chan-1", subtopic="channels", question="What is a channel?", asked=1),
        card("chan-2", subtopic="channels", question="Is a channel a queue?", terms=("mutex",), asked=1),
    ]

    assert _new_ids(state, cards)[:2] == ["chan-1", "chan-2"]


def test_a_circle_of_subtopics_is_entered_where_the_least_is_missing_and_then_followed(state):
    cards = [
        card("go-1", subtopic="goroutines", question="What is a goroutine?", terms=("context",), asked=1),
        card("ch-1", subtopic="channels", question="What is a channel?", terms=("goroutine",), asked=1),
        card("ch-2", subtopic="channels", question="Is a channel buffered?", terms=("goroutine",), asked=1),
        card("ctx-1", subtopic="contexts", question="What is a context?", terms=("channel",), asked=1),
        card("ctx-2", subtopic="contexts", question="Who cancels it?", terms=("channel",), asked=1),
        card("lock-1", subtopic="locks", question="What is a mutex?", terms=("channel", "context", "goroutine"), asked=30),
    ]

    assert _new_ids(state, cards) == ["go-1", "ch-1", "ch-2", "ctx-1", "ctx-2", "lock-1"]


def test_theory_comes_before_code_design_and_experience(state):
    cards = [
        card("q-experience", kind=CardKind.EXPERIENCE, asked=9),
        card("q-design", kind=CardKind.DESIGN, asked=9),
        card("q-code", kind=CardKind.CODE, asked=9),
        card("q-theory", kind=CardKind.THEORY, asked=1),
    ]

    assert _new_ids(state, cards) == ["q-theory", "q-code", "q-design", "q-experience"]


def test_a_subtopic_of_theory_comes_before_a_subtopic_of_design(state):
    design = card("q-1", subtopic="rate limiter", kind=CardKind.DESIGN, asked=9)
    theory = card("q-2", subtopic="slice", kind=CardKind.THEORY, asked=1)

    assert _new_ids(state, [design, theory]) == ["q-2", "q-1"]


def test_what_is_asked_more_often_comes_first(state):
    cards = [
        card("q-1", subtopic="slice", asked=1),
        card("q-2", subtopic="map", asked=2),
        card("q-3", subtopic="map", asked=4),
        card("q-4", subtopic="channel", asked=5),
    ]

    assert _new_ids(state, cards) == ["q-3", "q-2", "q-4", "q-1"]


def test_cards_of_one_subtopic_stay_together(state):
    cards = [
        card("q-1", subtopic="map", asked=9),
        card("q-2", subtopic="slice", asked=5),
        card("q-3", subtopic="map", asked=1),
    ]
    state.sync(cards)

    plan = build_plan(cards, state.all(), _all_topics(cards), MORNING)

    assert [(group.subtopic, [member.id for member in group.cards]) for group in plan.new] == [
        ("map", ["q-1", "q-3"]),
        ("slice", ["q-2"]),
    ]


def test_only_chosen_topics_and_subtopics_are_planned(state):
    cards = [
        card("q-1", topic="Go", subtopic="map"),
        card("q-2", topic="Go", subtopic="slice"),
        card("q-3", topic="Databases", subtopic="index"),
        card("q-4", topic="Kafka", subtopic="consumer groups"),
    ]
    choices = (TopicChoice(topic="Go", subtopics=("slice",)), TopicChoice(topic="Kafka", subtopics=None))

    assert sorted(_new_ids(state, cards, choices)) == ["q-2", "q-4"]


def test_reviews_are_interleaved_by_topic(state):
    cards = [
        *(card(f"go-{number}", topic="Go") for number in range(3)),
        *(card(f"db-{number}", topic="Databases") for number in range(2)),
        card("kafka-0", topic="Kafka"),
    ]
    state.sync(cards)
    for number, member in enumerate(cards):
        state.grade(member, Rating.Good, MORNING - timedelta(hours=2) + timedelta(minutes=number))

    plan = build_plan(cards, state.all(), _all_topics(cards), MORNING)
    topics = [member.topic for member in plan.reviews]

    assert len(topics) == 6
    assert all(first != second for first, second in pairwise(topics))
    assert [member.id for member in plan.reviews if member.topic == "Go"] == ["go-0", "go-1", "go-2"]


def test_reviews_of_a_single_topic_go_by_due_time(state):
    cards = [card("q-1"), card("q-2"), card("q-3")]
    state.sync(cards)
    state.grade(cards[1], Rating.Good, MORNING - timedelta(hours=3))
    state.grade(cards[2], Rating.Good, MORNING - timedelta(hours=2))
    state.grade(cards[0], Rating.Good, MORNING - timedelta(hours=1))

    plan = build_plan(cards, state.all(), _all_topics(cards), MORNING)

    assert [member.id for member in plan.reviews] == ["q-2", "q-3", "q-1"]


def test_cards_set_aside_for_the_session_are_left_out(state):
    cards = [card("q-1"), card("q-2")]
    state.sync(cards)

    plan = build_plan(cards, state.all(), _all_topics(cards), MORNING, set_aside={"q-1"})

    assert [member.id for group in plan.new for member in group.cards] == ["q-2"]

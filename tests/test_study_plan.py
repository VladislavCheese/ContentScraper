from datetime import timedelta
from itertools import pairwise

import pytest
from fsrs import Rating
from test_study_support import MORNING, card, outline_of

from content_scraper.cards import CardKind, Origin, TopicOutline
from content_scraper.study.plan import build_plan
from content_scraper.study.state import LearnerState, TopicChoice


@pytest.fixture
def state(tmp_path) -> LearnerState:
    return LearnerState(tmp_path / "study")


def _all_topics(cards) -> tuple[TopicChoice, ...]:
    return tuple(TopicChoice(topic=topic, subtopics=None) for topic in sorted({member.topic for member in cards}))


def _plan(state, cards, choices=None, outline=None, set_aside=()):
    return build_plan(cards, state.all(), choices or _all_topics(cards), MORNING, set_aside, outline=outline or outline_of(cards))


def _new_ids(state, cards, choices=None, outline=None) -> list[str]:
    state.sync(cards)
    return [member.id for group in _plan(state, cards, choices, outline).new for member in group.cards]


def test_due_reviews_failed_cards_and_new_cards_are_kept_apart(state):
    due, failed, later, fresh = card("q-due"), card("q-failed"), card("q-later"), card("q-new")
    cards = [due, failed, later, fresh]
    state.sync(cards)
    state.grade(due, Rating.Good, MORNING - timedelta(hours=1))
    state.grade(failed, Rating.Again, MORNING - timedelta(hours=1))
    state.grade(later, Rating.Good, MORNING)

    plan = _plan(state, cards)

    assert [member.id for member in plan.reviews] == ["q-due"]
    assert [member.id for group in plan.relearn for member in group.cards] == ["q-failed"]
    assert [member.id for group in plan.new for member in group.cards] == ["q-new"]
    assert plan.next_due == MORNING + timedelta(minutes=10)


def test_subtopics_follow_the_outline_whatever_is_asked_more_often_or_is_theory(state):
    cards = [
        card("q-1", subtopic="channel", asked=9),
        card("q-2", subtopic="slice", kind=CardKind.DESIGN, asked=1),
        card("q-3", subtopic="map", asked=5, terms=("channel",)),
        card("q-4", subtopic="slice", asked=1),
    ]
    outline = (TopicOutline(topic="Go", subtopics=("slice", "map", "channel", "context")),)

    assert _new_ids(state, cards, outline=outline) == ["q-4", "q-2", "q-3", "q-1"]


def test_topics_go_in_the_order_the_owner_chose_them(state):
    cards = [card("go-1", topic="Go"), card("db-1", topic="Databases", subtopic="index"), card("java-1", topic="Java", subtopic="jvm")]
    choices = tuple(TopicChoice(topic=topic, subtopics=None) for topic in ("Java", "Go", "Databases"))

    assert _new_ids(state, cards, choices) == ["java-1", "go-1", "db-1"]


def test_interview_cards_of_a_subtopic_come_before_the_owner_notes_on_it(state):
    cards = [
        card("note-1", subtopic="slice", note="go"),
        card("q-1", subtopic="map"),
        card("note-2", subtopic="map", note="go"),
        card("q-2", subtopic="slice"),
    ]
    outline = (TopicOutline(topic="Go", subtopics=("slice", "map")),)
    state.sync(cards)

    groups = _plan(state, cards, outline=outline).new

    assert [(group.subtopic, group.origin, [member.id for member in group.cards]) for group in groups] == [
        ("slice", Origin.INTERVIEW, ["q-2"]),
        ("slice", Origin.OWNER_NOTE, ["note-1"]),
        ("map", Origin.INTERVIEW, ["q-1"]),
        ("map", Origin.OWNER_NOTE, ["note-2"]),
    ]


def test_a_topic_that_has_only_notes_is_planned_like_any_other(state):
    cards = [card("note-1", topic="Java", subtopic="jvm", note="java"), card("note-2", topic="Java", subtopic="gc", note="java")]
    outline = (TopicOutline(topic="Java", subtopics=("gc", "jvm")),)

    assert _new_ids(state, cards, outline=outline) == ["note-2", "note-1"]


def test_a_card_whose_subtopic_the_outline_does_not_list_is_an_error(state):
    cards = [card("q-1", subtopic="map")]
    state.sync(cards)

    with pytest.raises(ValueError, match="not in the outline"):
        _plan(state, cards, outline=(TopicOutline(topic="Go", subtopics=("slice",)),))


def test_inside_a_subtopic_basics_go_first_too(state):
    uses = card("q-1", question="Why is iteration order random?", terms=("bucket",), asked=5)
    teaches = card("q-2", question="What is a bucket in a map?", asked=1)

    assert _new_ids(state, [uses, teaches]) == ["q-2", "q-1"]


def test_a_term_that_a_card_itself_is_about_does_not_order_it(state):
    first = card("q-1", question="What is a mutex?", terms=("mutex",), asked=3)
    second = card("q-2", question="How does a mutex differ from RWMutex?", terms=("mutex",), asked=1)

    assert _new_ids(state, [first, second]) == ["q-1", "q-2"]


def test_two_cards_that_build_on_each_other_still_get_an_order(state):
    first = card("q-1", question="What is alpha?", terms=("beta",), asked=1)
    second = card("q-2", question="What is beta?", terms=("alpha",), asked=2)

    assert _new_ids(state, [first, second]) == ["q-2", "q-1"]


def test_a_circle_of_cards_is_entered_by_the_most_asked_one_and_then_followed(state):
    cards = [
        card("q-a", question="What is alpha?", terms=("beta",), asked=1),
        card("q-b", question="What is beta?", terms=("gamma",), asked=1),
        card("q-c", question="What is gamma?", terms=("alpha",), asked=9),
    ]

    assert _new_ids(state, cards) == ["q-c", "q-b", "q-a"]


def test_theory_comes_before_code_design_and_experience(state):
    cards = [
        card("q-experience", kind=CardKind.EXPERIENCE, asked=9),
        card("q-design", kind=CardKind.DESIGN, asked=9),
        card("q-code", kind=CardKind.CODE, asked=9),
        card("q-theory", kind=CardKind.THEORY, asked=1),
    ]

    assert _new_ids(state, cards) == ["q-theory", "q-code", "q-design", "q-experience"]


def test_inside_a_subtopic_what_is_asked_more_often_comes_first(state):
    cards = [card("q-1", asked=1), card("q-2", asked=2), card("q-3", asked=4)]

    assert _new_ids(state, cards) == ["q-3", "q-2", "q-1"]


def test_cards_of_one_subtopic_stay_together(state):
    cards = [
        card("q-1", subtopic="map", asked=9),
        card("q-2", subtopic="slice", asked=5),
        card("q-3", subtopic="map", asked=1),
    ]
    state.sync(cards)

    plan = _plan(state, cards)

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

    plan = _plan(state, cards)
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

    plan = _plan(state, cards)

    assert [member.id for member in plan.reviews] == ["q-2", "q-3", "q-1"]


def test_cards_set_aside_for_the_session_are_left_out(state):
    cards = [card("q-1"), card("q-2")]
    state.sync(cards)

    plan = _plan(state, cards, set_aside={"q-1"})

    assert [member.id for group in plan.new for member in group.cards] == ["q-2"]

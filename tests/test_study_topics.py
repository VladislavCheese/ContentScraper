import pytest
from test_study_support import card

from content_scraper.study.state import TopicChoice
from content_scraper.study.topics import BadTopicChoice, subtopic_names, topic_choices, topic_names

CARDS = [
    card("pg-1", topic="Databases / PostgreSQL", subtopic="isolation levels"),
    card("pg-2", topic="Databases / PostgreSQL", subtopic="indexes"),
    card("go-1", topic="Go", subtopic="map"),
    card("go-2", topic="Go", subtopic="slice"),
    card("go-3", topic="Go", subtopic=None),
    card("gc-1", topic="Go / runtime", subtopic="garbage collector"),
]


def test_topics_and_subtopics_are_listed_in_the_order_the_numbers_follow():
    assert topic_names(CARDS) == ("Databases / PostgreSQL", "Go", "Go / runtime")
    assert subtopic_names(CARDS, "Go") == ("map", "slice")


@pytest.mark.parametrize(
    ("wanted", "chosen"),
    [
        (["2"], (TopicChoice(topic="Go", subtopics=None),)),
        (["go"], (TopicChoice(topic="Go", subtopics=None),)),
        (["postgres"], (TopicChoice(topic="Databases / PostgreSQL", subtopics=None),)),
        (["runtime", " 1 "], (TopicChoice(topic="Go / runtime", subtopics=None), TopicChoice(topic="Databases / PostgreSQL", subtopics=None))),
        (["Go::map", "2::SLICE"], (TopicChoice(topic="Go", subtopics=("map", "slice")),)),
        (["1::isol"], (TopicChoice(topic="Databases / PostgreSQL", subtopics=("isolation levels",)),)),
        (["Go::map", "Go"], (TopicChoice(topic="Go", subtopics=None),)),
        (["Go", "Go::map"], (TopicChoice(topic="Go", subtopics=None),)),
        (["Go::map", "Go::map"], (TopicChoice(topic="Go", subtopics=("map",)),)),
    ],
)
def test_topics_are_named_by_number_by_name_or_by_a_part_of_the_name(wanted, chosen):
    assert topic_choices(CARDS, wanted) == chosen


def test_all_chooses_every_topic():
    assert topic_choices(CARDS, ["ALL"]) == (
        TopicChoice(topic="Databases / PostgreSQL", subtopics=None),
        TopicChoice(topic="Go", subtopics=None),
        TopicChoice(topic="Go / runtime", subtopics=None),
    )


@pytest.mark.parametrize(
    ("wanted", "message"),
    [
        ([], "Назови темы"),
        (["  "], "Назови темы"),
        (["Rust"], "Темы «Rust» нет. Есть: Databases / PostgreSQL; Go; Go / runtime."),
        (["0"], "Темы с номером 0 нет, всего тем 3."),
        (["4"], "Темы с номером 4 нет"),
        (["r"], "подходит несколько тем: Databases / PostgreSQL; Go / runtime."),
        (["Go::generics"], "В теме «Go» нет подтемы «generics». Есть: map; slice."),
        (["Go::"], "В теме «Go» нет подтемы «»"),
        (["1::i"], "подходит несколько подтем: indexes; isolation levels."),
        (["all", "Go"], "другие вместе с ним не называй"),
    ],
)
def test_a_choice_that_cannot_be_understood_says_what_is_on_offer(wanted, message):
    with pytest.raises(BadTopicChoice, match=message):
        topic_choices(CARDS, wanted)

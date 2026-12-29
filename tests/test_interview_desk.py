import random

import pytest
from test_interview_support import (
    MAP_ANSWER,
    STARTED_AT,
    ScriptedInterviewer,
    card,
    desk_over,
    everything_covered,
    following_up,
    map_card,
    moving_on,
    outline_of,
    texts,
    verdict_on,
)

from content_scraper.cards import CardKind, Origin, Retired, Verification, save_cards
from content_scraper.interview import card_results, database_path
from content_scraper.interview.desk import IDLE
from content_scraper.interview.engine import ModelBrokeContract, ModelFailed
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.records import AssessReply, Grade, Intent, Listening

EN = PHRASES["en"]
GOROUTINE = card("q-goroutine", question="What is a goroutine?")
TWO_CARDS = (map_card(asked_times=200), GOROUTINE)


def run(desk, *messages) -> list[str]:
    said = []
    for message in messages:
        said.extend(texts(desk.handle(message)))
    return said


def english_interview(desk, questions: int = 2) -> list[str]:
    return run(desk, "/language en", f"/length {questions}", "/begin")


def test_an_interview_runs_from_the_settings_to_the_debrief(tmp_path):
    model = ScriptedInterviewer(
        [following_up("And what about iteration?", prepared=0), moving_on(), moving_on(next_question=None)],
        AssessReply(
            items=(verdict_on(1, [True, False, False], remark="Say how it grows."), verdict_on(2, [True, True])), summary="Knows the basics.",
        ),
    )
    desk = desk_over(tmp_path, TWO_CARDS, model)

    opening = english_interview(desk)
    follow_up = run(desk, "It is a hash table.")
    second = run(desk, "The order is random.")
    ending = run(desk, "A lightweight thread.")

    assert opening[-2] == "Интервью: техническое по темам; темы: все; вопросов: 2; язык: en; голос: off. Подходящих карточек: 2."
    assert opening[-1] == f"{EN.opening} Tell me, How is a map implemented in Go?"
    assert follow_up == ["And what about iteration?"]
    assert second == [f"{EN.acknowledgements[0]} Here is the next question?"]
    assert ending[0] == EN.closing
    assert ending[2].startswith("Interview debrief\nVerdict: lean hire\nKnows the basics.")
    assert desk.listening() is None
    results = card_results(database_path(tmp_path))
    assert {card_id: [result.grade for result in history] for card_id, history in results.items()} == {
        "q-map": [Grade.FAILED],
        "q-goroutine": [Grade.PASSED],
    }


def test_only_the_interviewers_turns_are_spoken(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(),), model)
    run(desk, "/language en", "/length 1")

    opening = list(desk.handle("/begin"))
    ending = list(desk.handle("A hash table."))

    assert [out.spoken_in for out in opening] == [None, "en"]
    assert [out.spoken_in for out in ending] == ["en", None, None, None]


def test_the_reference_answer_and_the_last_report_are_closed_while_an_interview_runs(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(),), model)
    english_interview(desk, questions=1)
    run(desk, "A hash table.")
    assert MAP_ANSWER in run(desk, "/answer 1")[0]

    model.will_turn(moving_on(intent=Intent.ASKS_REVEAL))
    english_interview(desk, questions=1)
    during = run(desk, "/answer 1", "/report", "What is the right answer?")

    assert during == ["Идёт интервью. Сначала закончи его: /end.", "Идёт интервью. Сначала закончи его: /end.", EN.no_reveal]
    assert all(MAP_ANSWER not in said and "load factor" not in said for said in during)


def test_the_reference_answer_waits_for_a_debrief_and_a_valid_number(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(),), model)

    assert run(desk, "/answer 1") == ["Эталонные ответы показываются после разбора: /report."]

    english_interview(desk, questions=1)
    run(desk, "A hash table.")

    assert run(desk, "/answer") == ["Укажи номер вопроса из разбора, например /answer 2."]
    assert run(desk, "/answer 5") == ["В разборе вопросы с 1 по 1."]


def test_every_interview_reads_the_base_anew(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(),), model)
    english_interview(desk, questions=1)
    run(desk, "A hash table.")

    new = (card("q-new", question="What is a channel?"),)
    save_cards(tmp_path / "cards.json", new, (), outline_of(new), STARTED_AT)
    opening = english_interview(desk, questions=1)

    assert opening[-1] == f"{EN.opening} Tell me, What is a channel?"


def test_a_card_that_was_failed_is_marked_to_come_back(tmp_path):
    model = ScriptedInterviewer(
        [moving_on(next_question=None)],
        AssessReply(items=(verdict_on(1, [False, False, False]),), summary="Missed it."),
    )
    desk = desk_over(tmp_path, TWO_CARDS, model)
    english_interview(desk, questions=1)

    report = run(desk, "I do not remember.")[-2]

    assert "To study:\n- 1. How is a map implemented in Go? (q-map)" in report
    assert card_results(database_path(tmp_path))["q-map"][-1].grade is Grade.FAILED


class WeightsSeen(random.Random):
    def choices(self, population, weights=None, **options):
        self.seen = dict(zip((each.id for each in population), weights))
        return super().choices(population, weights=weights, **options)


def test_a_past_answer_to_a_retired_card_counts_and_is_reported_under_its_successor(tmp_path):
    model = ScriptedInterviewer(
        [moving_on(next_question=None)],
        AssessReply(items=(verdict_on(1, [False, False, False]),), summary="Missed it."),
    )
    desk = desk_over(tmp_path, (map_card(),), model)
    english_interview(desk, questions=1)
    run(desk, "I do not remember.")
    merged = card("q-maps", question="How do maps work in Go?", answer="Buckets of eight entries that grow by doubling.")
    cards = (merged, GOROUTINE)
    weights = WeightsSeen(5)

    after_the_merge = desk_over(
        tmp_path, cards, ScriptedInterviewer(), retired=(Retired(id="q-map", successor="q-maps"),), rng=weights
    )
    report = run(after_the_merge, "/report")
    reference = run(after_the_merge, "/answer 1")[0]
    english_interview(after_the_merge, questions=1)

    assert len(report) == 1
    assert "To study:\n- 1. How is a map implemented in Go? (q-maps)" in report[0]
    assert f"{EN.card_changed}\n{EN.reference_title}:\nBuckets of eight entries that grow by doubling." in reference
    assert weights.seen == {"q-maps": 9, "q-goroutine": 3}


def note_of(card_id: str, **fields):
    return card(card_id, origin=Origin.OWNER_NOTE, occurrences=(), note_url=f"https://example.test/notes/{card_id}", **fields)


def test_a_failed_answer_to_an_interview_card_brings_back_the_note_with_the_same_question_in_another_language(tmp_path):
    model = ScriptedInterviewer(
        [moving_on(next_question=None)],
        AssessReply(items=(verdict_on(1, [False, False, False]),), summary="Missed it."),
    )
    twin = note_of("note-map", language="ru", same_as="q-map")
    other = note_of("note-other", language="ru")
    cards = (map_card(), twin, other)
    desk = desk_over(tmp_path, cards, model)
    english_interview(desk, questions=1)
    run(desk, "I do not remember.")
    weights = WeightsSeen(5)

    later = desk_over(tmp_path, cards, ScriptedInterviewer(), rng=weights)
    run(later, "/language ru", "/length 1", "/begin")

    assert weights.seen == {"note-map": 3, "note-other": 1}


def test_a_retired_card_whose_successor_is_a_twin_note_counts_for_the_interview_card_too(tmp_path):
    model = ScriptedInterviewer(
        [moving_on(next_question=None)],
        AssessReply(items=(verdict_on(1, [False, False]),), summary="Missed it."),
    )
    old_note = note_of("note-old")
    desk = desk_over(tmp_path, (old_note,), model)
    english_interview(desk, questions=1)
    run(desk, "I do not remember.")
    cards = (map_card(), note_of("note-map", same_as="q-map"), GOROUTINE)
    weights = WeightsSeen(5)

    later = desk_over(tmp_path, cards, ScriptedInterviewer(), retired=(Retired(id="note-old", successor="note-map"),), rng=weights)
    english_interview(later, questions=1)

    assert weights.seen == {"q-map": 9, "note-map": 3, "q-goroutine": 3}


def test_a_note_of_the_owner_is_asked_in_a_technical_interview_on_its_topic(tmp_path):
    notes = tuple(
        card(f"note-{number}", origin=Origin.OWNER_NOTE, occurrences=(), note_url=f"https://example.test/notes/{number}", topic="Java", language="ru")
        for number in range(2)
    )
    model = ScriptedInterviewer([moving_on(), moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (*notes, map_card()), model)

    said = run(desk, "/language ru", "/topics java", "/length 2", "/begin", "Кольцевой буфер.", "Под мьютексом.")

    assert "Интервью: техническое по темам; темы: Java; вопросов: 2; язык: ru; голос: off. Подходящих карточек: 2." in said
    assert model.phrased[0].startswith("How does note-")
    assert {result.card_id for results in card_results(database_path(tmp_path)).values() for result in results} == {"note-0", "note-1"}
    assert said[-1] == "В план учёбы записано ответов: 2, из них вернутся к уроку: 0."


def test_skipping_and_ending_early_lead_to_a_debrief(tmp_path):
    model = ScriptedInterviewer()
    desk = desk_over(tmp_path, TWO_CARDS, model)
    english_interview(desk)

    skipped = run(desk, "/skip")
    ended = run(desk, "/end")

    assert skipped == [f"{EN.skipped} Tell me, What is a goroutine?"]
    assert ended[0] == EN.closing
    assert EN.nothing_answered in ended[2]
    assert run(desk, "/skip", "/end") == [IDLE, IDLE]


def test_a_running_interview_survives_a_restart(tmp_path):
    model = ScriptedInterviewer([moving_on(), moving_on(next_question=None)], everything_covered)
    english_interview(desk_over(tmp_path, TWO_CARDS, model))

    restarted = desk_over(tmp_path, TWO_CARDS, model)

    assert restarted.listening() == Listening("en", "Tell me, How is a map implemented in Go?")
    assert run(restarted, "A hash table.") == [f"{EN.acknowledgements[0]} Here is the next question?"]
    assert "Интервью идёт. Последний вопрос:\nHere is the next question?" in run(restarted, "/start")[0]


def test_a_running_interview_is_closed_when_its_card_changed_before_the_restart(tmp_path):
    model = ScriptedInterviewer()
    english_interview(desk_over(tmp_path, TWO_CARDS, model))

    restarted = desk_over(tmp_path, (map_card(answer="A Swiss table since Go 1.24."), GOROUTINE), model)

    assert restarted.listening() is None
    assert run(restarted, "/report") == ["База изменилась после этого интервью, разбор по нему уже не построить."]


def test_a_debrief_that_failed_can_be_asked_for_again(tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], ModelFailed("the Claude Code CLI did not finish in 900 seconds"))
    desk = desk_over(tmp_path, (map_card(),), model)
    english_interview(desk, questions=1)

    ending = run(desk, "A hash table.")
    model.will_assess(everything_covered)
    report = run(desk, "/report")

    assert ending[2].startswith("Разбор не получился: the Claude Code CLI did not finish in 900 seconds")
    assert report[1].startswith("Interview debrief\nVerdict: hire")
    assert run(desk, "/report")[0].startswith("Interview debrief\nVerdict: hire")
    assert len(model.assess_requests) == 2


def test_a_turn_the_model_failed_leaves_the_interview_where_it_was(tmp_path):
    model = ScriptedInterviewer([following_up("One more?", prepared=5)] * 2 + [moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(),), model)
    english_interview(desk, questions=1)

    with pytest.raises(ModelBrokeContract, match="prepared follow-up 5 is not on offer"):
        run(desk, "A hash table.")

    assert desk.listening() == Listening("en", "Tell me, How is a map implemented in Go?")
    assert run(desk, "A hash table.")[0] == EN.closing


def test_settings_are_chosen_by_command_and_checked_against_the_base(tmp_path):
    cards = (
        map_card(subtopic="map"),
        card("q-slice", subtopic="slice"),
        card("q-kafka", topic="Kafka"),
        card("q-story", kind=CardKind.BEHAVIOURAL, topic="Conflict"),
        card("q-disputed", topic="Redis", verification=Verification.DISPUTED),
    )
    desk = desk_over(tmp_path, cards, ScriptedInterviewer())
    run(desk, "/language en")

    offered = list(desk.handle("/topics"))[0]
    assert "Go — 2\nKafka — 1" in offered.text
    assert "Redis" not in offered.text and "Conflict" not in offered.text
    assert offered.choices == ("/topics all", "/topics Go", "/topics Kafka")

    assert run(desk, "/topics rust")[0].startswith("Не нашёл одну тему для этого вида и языка по словам: rust.\n\nТемы для этого вида и языка, с числом карточек:\nGo — ")
    assert run(desk, "/subtopic map") == ["Подтема уточняет одну тему: сначала выбери ровно одну через /topics."]
    assert run(desk, "/topics go", "/subtopic MAP", "/length 20m", "/voice on")[-1] == (
        "Настройки: техническое по темам; темы: Go; подтема: map; 20 мин; язык: en; голос: on"
    )
    assert desk.voice_on()
    assert run(desk, "/kind behavioural")[-1] == "Настройки: поведенческое; темы: все; 20 мин; язык: en; голос: on"
    assert [choice for choice in list(desk.handle("/kind"))[0].choices][:2] == ["/kind technical", "/kind design"]
    assert run(desk, "/length 0")[0].startswith("Длина — число вопросов")
    assert run(desk, "/language de") == ["Язык интервью: ru или en."]


def test_an_interview_no_card_fits_does_not_begin(tmp_path):
    desk = desk_over(tmp_path, (map_card(),), ScriptedInterviewer())

    refused = run(desk, "/language ru", "/begin")[-1]

    assert refused.startswith("В базе нет карточек под эти настройки")
    assert desk.listening() is None


def test_settings_stay_fixed_while_an_interview_runs_and_a_message_outside_one_is_explained(tmp_path):
    desk = desk_over(tmp_path, TWO_CARDS, ScriptedInterviewer())

    assert run(desk, "A hash table.") == [IDLE]
    assert run(desk, "/dance")[0].startswith("Такой команды нет: /dance")

    english_interview(desk)

    assert set(run(desk, "/kind design", "/topics Go", "/length 9", "/language ru", "/begin")) == {
        "Идёт интервью. Сначала закончи его: /end."
    }


def test_a_topic_is_found_by_its_whole_name_or_by_a_part_only_one_topic_has(tmp_path):
    cards = (card("q-go"), card("q-tooling", topic="Golang tooling"), card("q-kafka", topic="Kafka / брокеры / Event-driven"))
    desk = desk_over(tmp_path, cards, ScriptedInterviewer())
    run(desk, "/language en")

    assert run(desk, "/topics go")[-1].startswith("Настройки: техническое по темам; темы: Go;")
    assert run(desk, "/topics брокеры, tooling")[-1].startswith(
        "Настройки: техническое по темам; темы: Kafka / брокеры / Event-driven, Golang tooling;"
    )
    assert run(desk, "/topics o")[0].startswith("Не нашёл одну тему для этого вида и языка по словам: o.\n\nТемы для этого вида и языка, с числом карточек:\nGo — ")


def test_the_owner_is_told_what_is_coming_before_the_wait_for_the_model(tmp_path):
    shown_when_the_model_was_asked: dict[str, list[str]] = {}
    shown: list[str] = []

    def phrase(question: str) -> str:
        shown_when_the_model_was_asked["first question"] = list(shown)
        return f"Tell me, {question}"

    def assessment(request):
        shown_when_the_model_was_asked["debrief"] = list(shown)
        return everything_covered(request)

    model = ScriptedInterviewer([moving_on(next_question=None)], assessment, phrase=phrase)
    desk = desk_over(tmp_path, (map_card(),), model)
    run(desk, "/language en", "/length 1")

    for message in ("/begin", "A hash table."):
        for out in desk.handle(message):
            shown.append(out.text)

    assert shown_when_the_model_was_asked["first question"] == [
        "Интервью: техническое по темам; темы: все; вопросов: 1; язык: en; голос: off. Подходящих карточек: 1."
    ]
    assert shown_when_the_model_was_asked["debrief"][-2:] == [EN.closing, "Готовлю разбор, это около минуты."]


def test_a_debrief_that_twice_does_not_fit_the_cards_is_explained_and_the_answers_are_kept(tmp_path):
    wrong = AssessReply(items=(verdict_on(1, [True, True]),), summary="Short of a mark.")
    model = ScriptedInterviewer([moving_on(next_question=None)], wrong)
    desk = desk_over(tmp_path, (map_card(),), model)
    english_interview(desk, questions=1)

    ending = run(desk, "A hash table.")
    model.will_assess(everything_covered)
    report = run(desk, "/report")

    assert ending[2] == (
        "Разбор не получился: модель дважды вернула оценки, которые не сходятся с карточками. "
        "Ответы сохранены, повторить разбор: /report.\n\n"
        "Что не сошлось: question 1: 2 key point marks for 3 key points; asked again with this reason, "
        "and then: question 1: 2 key point marks for 3 key points"
    )
    assert len(model.assess_requests) == 3
    assert report[1].startswith("Interview debrief\nVerdict: hire")
    assert "Your answer as it was recognised:\nA hash table." in run(desk, "/answer 1")[0]

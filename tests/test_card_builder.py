from datetime import date

import pytest
from test_card_support import (
    CHANNEL,
    CONFLICT,
    CONFLICT_AGAIN,
    LATER,
    MAP_EN,
    MAP_RU,
    NIL_MAP,
    SAME,
    Base,
    FakeModel,
    note,
    soft,
)

from content_scraper.cards import CardKind, Outcome, Retired, Stage, Verification, load_cards
from content_scraper.models import Kind
from content_scraper.models import Stage as PostStage
from content_scraper.stages import card_prompts as prompts
from content_scraper.stages.cards import interview_outcome, language_of, title_outcome
from content_scraper.stages.extract import ExtractError
from content_scraper.store import Store


@pytest.fixture
def base(tmp_path) -> Base:
    return Base(Store(tmp_path / "data"))


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


def test_one_note_becomes_a_card_that_keeps_its_question_and_answer(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP, answer="It panics."),))

    run = base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert (card.id, card.question, card.answer) == ("q-0001", NIL_MAP, "It panics.")
    assert (card.kind, card.topic, card.subtopic, card.language) == (CardKind.THEORY, "Go", "Map", "en")
    assert card.key_points == ("first point", "second point", "third point")
    assert card.bonus_points == ("a detail for a strong answer",)
    assert card.terms[0].name == "bucket"
    assert (card.verification, card.sources, card.common_mistake) == (Verification.UNCHECKED, (), None)
    assert [occurrence.post_id for occurrence in card.occurrences] == ["alpha"]
    assert (run.cards, run.new_ids, run.file_rewritten) == (1, ("q-0001",), True)


def test_the_same_question_in_two_languages_is_one_card_with_every_occurrence(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU), note(NIL_MAP)))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN, topic="Алгоритмы и структуры данных"),))

    base.build(model)

    cards = base.cards()
    assert set(cards) == {"Merged question in en?", NIL_MAP}
    merged = cards["Merged question in en?"]
    assert merged.answer == "One answer for all the notes."
    assert [occurrence.post_id for occurrence in merged.occurrences] == ["alpha", "beta"]
    assert merged.topic == "Go"


def test_the_card_speaks_the_language_of_most_of_its_interviews(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU),))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))
    base.interview("gamma", "2026-05-10", notes=(note("Как устроена map в Go внутри?"),))
    model.same["Как устроена map в Go внутри?"] = "map"

    base.build(model)

    assert set(base.cards()) == {"Merged question in ru?"}


def test_a_second_run_keeps_every_id_and_does_not_ask_the_model_again(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU), note(NIL_MAP)), soft=(soft(CONFLICT),))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))
    base.build(model)
    first = base.store.cards_path.read_bytes()
    asked = len(model.calls)

    run = base.build(model, now=LATER)

    assert len(model.calls) == asked
    assert base.store.cards_path.read_bytes() == first
    assert (run.new_ids, run.retired_ids, run.file_rewritten) == ((), (), False)


def test_a_new_interview_keeps_the_existing_ids_and_asks_only_about_what_is_new(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU), note(NIL_MAP)))
    base.build(model)
    before = {card.id: card for card in load_cards(base.store.cards_path).cards}
    model.calls.clear()

    base.interview("beta", "2026-04-10", notes=(note(MAP_EN), note(CHANNEL)))
    run = base.build(model)

    after = {card.id: card for card in load_cards(base.store.cards_path).cards}
    assert run.new_ids == ("q-0003",)
    assert after["q-0002"] == before["q-0002"]
    assert [occurrence.post_id for occurrence in after["q-0001"].occurrences] == ["alpha", "beta"]
    assert after["q-0003"].question == CHANNEL
    (facts_request,) = model.asked("facts")
    assert "Interview beta" in facts_request and "Interview alpha" not in facts_request
    (single_request,) = model.asked("single")
    assert NIL_MAP not in single_request


def test_cards_that_turn_out_to_be_one_question_keep_the_older_id(base, model):
    model.same = {}
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(MAP_RU), note("How does a hash map work in Go?")))
    base.build(model)
    assert {card.id for card in load_cards(base.store.cards_path).cards} == {"q-0001", "q-0002", "q-0003"}

    model.same = {**SAME, "How does a hash map work in Go?": "map"}
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))
    run = base.build(model)

    cards = {card.id: card for card in load_cards(base.store.cards_path).cards}
    assert set(cards) == {"q-0001", "q-0002"}
    assert [occurrence.post_id for occurrence in cards["q-0002"].occurrences] == ["alpha", "beta"]
    assert (run.new_ids, run.retired_ids) == ((), ("q-0003",))
    assert base.store.load_card_ledger().retired == {"q-0003": "q-0002"}
    assert base.store.load_card_ledger().next_number == 4


def test_regrouping_with_a_changed_instruction_keeps_the_id_with_the_first_note(base, model, monkeypatch):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU), note(NIL_MAP)))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))
    base.build(model)
    asked = len(model.calls)

    monkeypatch.setattr(prompts, "GROUPS_PROMPT", prompts.GROUPS_PROMPT + "\nBe stricter.")
    model.same = {}
    base.build(model)
    assert len(model.calls) == asked

    run = base.build(model, regroup=True)

    cards = {card.id: card for card in load_cards(base.store.cards_path).cards}
    assert {identifier: card.question for identifier, card in cards.items()} == {
        "q-0001": MAP_RU,
        "q-0002": NIL_MAP,
        "q-0003": MAP_EN,
    }
    assert (run.new_ids, run.retired_ids) == (("q-0003",), ())


def test_contradicting_notes_of_one_card_are_reported(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU, answer="DISAGREES"),))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))

    run = base.build(model)

    assert run.contradictions == {"q-0001": "The notes disagree on the bucket size."}


def test_the_company_and_the_outcome_of_an_interview_reach_every_occurrence(base, model):
    title = "Собес в Ехnеss (пройдено ✅)"
    model.facts[title] = {"company": "Exness", "stage": "technical", "outcome": "rejected"}
    base.interview("alpha", "2026-03-10", title=title, notes=(note(NIL_MAP),), stage=PostStage.SYSTEM_DESIGN)

    base.build(model)

    (occurrence,) = base.cards()[NIL_MAP].occurrences
    assert (occurrence.company, occurrence.stage, occurrence.outcome) == ("Exness", Stage.SYSTEM_DESIGN, Outcome.REJECTED)
    assert occurrence.asked_on == date(2026, 3, 10)
    assert occurrence.url == "https://example.test/posts/alpha"


@pytest.mark.parametrize(
    ("in_the_registry", "on_the_card"),
    [
        (PostStage.RECRUITER, Stage.HR_SCREENING),
        (PostStage.TECHNICAL, Stage.TECHNICAL),
        (PostStage.SYSTEM_DESIGN, Stage.SYSTEM_DESIGN),
        (PostStage.LIVE_CODING, Stage.TECHNICAL),
        (PostStage.BEHAVIOURAL, Stage.BEHAVIOURAL),
        (PostStage.HIRING_MANAGER, Stage.HIRING_MANAGER),
        (PostStage.FINAL, Stage.FINAL),
        (None, None),
    ],
)
def test_the_stage_of_an_interview_is_the_one_the_registry_holds(base, model, in_the_registry, on_the_card):
    model.facts["A call"] = {"company": "Acme", "stage": "mock", "outcome": "passed"}
    base.interview("alpha", "2026-03-10", title="A call", notes=(note(NIL_MAP),), stage=in_the_registry)

    base.build(model)

    (occurrence,) = base.cards()[NIL_MAP].occurrences
    assert (occurrence.company, occurrence.stage, occurrence.outcome) == ("Acme", on_the_card, Outcome.PASSED)


def test_a_practice_interview_is_a_mock_whatever_part_of_an_interview_it_rehearses(base, model):
    model.facts["A rehearsal"] = {"company": None, "stage": "system design", "outcome": "unknown"}
    base.interview(
        "alpha", "2026-03-10", title="A rehearsal", notes=(note(NIL_MAP),), kind=Kind.MOCK, stage=PostStage.SYSTEM_DESIGN
    )

    base.build(model)

    (occurrence,) = base.cards()[NIL_MAP].occurrences
    assert (occurrence.company, occurrence.stage, occurrence.outcome) == (None, Stage.MOCK, Outcome.UNKNOWN)


@pytest.mark.parametrize("kind", [Kind.RETROSPECTIVE, Kind.CLUB_CALL, Kind.ENGLISH_CLUB, Kind.LECTURE, Kind.OTHER])
def test_a_post_that_is_not_an_interview_names_no_company_no_stage_and_no_outcome(base, model, kind):
    title = "Созвон клуба про собес в Acme"
    model.facts[title] = {"company": "Acme", "stage": "technical", "outcome": "offer"}
    base.interview("alpha", "2026-03-10", title=title, notes=(note(NIL_MAP),), kind=kind, stage=None)

    base.build(model)

    (occurrence,) = base.cards()[NIL_MAP].occurrences
    assert (occurrence.company, occurrence.stage, occurrence.outcome) == (None, None, Outcome.UNKNOWN)
    assert (occurrence.title, occurrence.url) == (title, "https://example.test/posts/alpha")


def test_a_post_with_questions_and_no_kind_in_the_registry_stops_the_build(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),), kind=None, stage=None)

    with pytest.raises(ValueError, match="alpha.*no kind"):
        base.build(model)


def test_a_company_name_in_cyrillic_is_refused(base, model):
    model.facts["Interview alpha"] = {"company": "Яндекс"}
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),))

    with pytest.raises(ExtractError, match="Latin"):
        base.build(model)


def test_follow_ups_are_only_the_ones_asked_at_the_interviews(base, model):
    model.follow_ups[MAP_RU] = ["Почему порядок обхода случайный?"]
    model.follow_ups[MAP_EN] = ["Why is iteration order random?", "почему порядок обхода случайный"]
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU), note(NIL_MAP)))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))

    base.build(model)

    cards = base.cards()
    assert cards["Merged question in en?"].follow_ups == (
        "Почему порядок обхода случайный?",
        "Why is iteration order random?",
        "почему порядок обхода случайный",
    )
    assert cards[NIL_MAP].follow_ups == ()


def test_a_common_mistake_needs_a_correction_and_the_accepted_cards_are_not_asked_again(base, model):
    base.interview(
        "alpha",
        "2026-03-10",
        notes=(note(NIL_MAP, correction="Said that the write returns an error."), note(CHANNEL)),
    )
    model.mistake_without_correction = True

    with pytest.raises(ExtractError, match="without a correction"):
        base.build(model)

    model.mistake_without_correction = False
    model.calls.clear()
    base.build(model)

    (single_request,) = model.asked("single")
    assert NIL_MAP not in single_request
    cards = base.cards()
    assert cards[NIL_MAP].common_mistake == "A wrong belief."
    assert cards[CHANNEL].common_mistake is None


def test_a_batch_answered_in_part_keeps_what_was_answered(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(CHANNEL)))
    model.answers_one_card_of_a_batch = True

    with pytest.raises(ExtractError, match="no entry in the model reply"):
        base.build(model)

    model.answers_one_card_of_a_batch = False
    model.calls.clear()
    base.build(model)

    (single_request,) = model.asked("single")
    assert NIL_MAP not in single_request and CHANNEL in single_request
    assert len(load_cards(base.store.cards_path).cards) == 2


def test_an_interrupted_run_resumes_without_paying_twice(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU), note(NIL_MAP)))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))
    model.fail_on = "merged"

    with pytest.raises(ExtractError, match="the model is down"):
        base.build(model)
    finished = len(model.calls)

    model.fail_on = None
    base.build(model)

    assert [name for name, _ in model.calls[finished:]] == ["merged", "duplicates"]
    assert {card.id for card in load_cards(base.store.cards_path).cards} == {"q-0001", "q-0002"}


def test_a_behavioural_card_carries_the_retelling_of_one_candidate_unchanged(base, model):
    model.facts["Club call"] = {"candidate": "several"}
    model.said[CONFLICT] = ("Situation: a real case of the author.", "No figures in the result.")
    model.said[CONFLICT_AGAIN] = ("Situation: a longer case of another person.", None)
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    base.interview("club", "2026-04-10", title="Club call", soft=(soft(CONFLICT_AGAIN),))

    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.kind is CardKind.BEHAVIOURAL
    assert (card.topic, card.subtopic, card.language) == (prompts.BEHAVIOURAL_TOPIC, "Conflict and disagreement", "en")
    assert card.answer == "Situation: a real case of the author."
    assert (card.answer_post_id, card.answer_by_author) == ("alpha", True)
    assert card.common_mistake == "No result."
    assert card.terms == ()
    assert [occurrence.post_id for occurrence in card.occurrences] == ["alpha", "club"]
    (request,) = model.asked("behavioural")
    assert 'candidate="author" eligible="yes"' in request
    assert 'candidate="several" eligible="no"' in request
    assert "A recorded answer." not in request


def test_a_behavioural_question_nobody_answered_gets_no_invented_answer(base, model):
    model.said[CONFLICT] = (None, "The candidate avoided the question.")
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))

    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.answer == prompts.NO_ANSWER_GIVEN
    assert (card.answer_post_id, card.answer_by_author) == (None, None)
    assert card.key_points == ("names one real case", "says what they did", "gives the outcome")


def test_behavioural_and_technical_questions_never_share_a_card(base, model):
    model.same = {NIL_MAP: "one", CONFLICT: "one"}
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),), soft=(soft(CONFLICT),))

    base.build(model)

    assert len(load_cards(base.store.cards_path).cards) == 2
    assert model.asked("groups") == []


def test_a_card_separates_what_an_answer_must_contain_from_what_makes_it_strong(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),))
    model.fields[NIL_MAP] = {"key_points": ["one", "two", "three", "four", "five"], "bonus_points": []}

    with pytest.raises(ExtractError, match="5 key points"):
        base.build(model)

    model.fields[NIL_MAP] = {"key_points": ["it panics", "a read returns the zero value"], "bonus_points": ["It  Panics"]}
    with pytest.raises(ExtractError, match="listed twice"):
        base.build(model)

    model.fields[NIL_MAP] = {"key_points": ["it panics"], "bonus_points": []}
    with pytest.raises(ExtractError, match="1 key points"):
        base.build(model)

    model.fields[NIL_MAP] = {"key_points": ["it panics", "a read is fine"], "bonus_points": ["1", "2", "3", "4", "5"]}
    with pytest.raises(ExtractError, match="5 bonus points"):
        base.build(model)


@pytest.mark.parametrize(("candidate", "by_author"), [("author", True), ("other", False), ("several", False), ("unknown", None)])
def test_a_card_from_one_interview_says_whose_answer_it_rests_on(base, model, candidate, by_author):
    model.facts["Interview alpha"] = {"candidate": candidate}
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),))

    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert (card.answer_post_id, card.answer_by_author) == ("alpha", by_author)


def test_an_answer_written_from_several_interviews_names_no_single_post(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU),))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))

    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert (card.answer_post_id, card.answer_by_author) == (None, None)


def test_an_answer_written_from_several_notes_stays_as_short_as_one_note(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(MAP_RU),))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))
    wordy = " ".join(["word"] * (prompts.ANSWER_WORDS_LIMIT + 1))
    model.fields[MAP_RU] = {"answer": wordy}

    with pytest.raises(ExtractError, match="151 words"):
        base.build(model)

    model.fields[MAP_RU] = {"answer": f"Short.\n\n```go\n{wordy}\n```"}
    base.build(model)
    model.fields[MAP_RU] = {"answer": wordy, "kind": "code"}
    base.build(model)

    assert len(load_cards(base.store.cards_path).cards) == 1


def test_every_card_has_a_subtopic_and_a_topic_without_a_list_is_refused(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP, topic="Rust"),))

    with pytest.raises(ExtractError, match="'Rust' has no list of subtopics"):
        base.build(model)

    assert all(prompts.SUBTOPICS[topic] for topic in prompts.SUBTOPICS)


EVENT_SNAPSHOT = "The saved state of an entity at a position of its event stream."
VISIBLE_ROWS = "The set of transactions whose changes a query sees."
MVCC = "How does MVCC hide rows that are not committed yet?"


def test_a_word_that_names_two_things_keeps_an_explanation_for_each(base, model):
    model.fields[NIL_MAP] = {"terms": [{"name": "snapshot", "explanation": EVENT_SNAPSHOT}]}
    model.fields[CHANNEL] = {"terms": [{"name": "Snapshot", "explanation": VISIBLE_ROWS}]}
    model.fields[MVCC] = {"terms": [{"name": "snapshot", "explanation": "What a query may see under MVCC."}]}
    model.senses["snapshot"] = [[1], [2, 3]]
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(CHANNEL), note(MVCC)))

    base.build(model)

    cards = base.cards()
    assert [cards[question].terms[0].explanation for question in (NIL_MAP, CHANNEL, MVCC)] == [
        EVENT_SNAPSHOT,
        VISIBLE_ROWS,
        VISIBLE_ROWS,
    ]
    assert {cards[question].terms[0].name for question in (NIL_MAP, CHANNEL, MVCC)} == {"snapshot"}
    (request,) = model.asked("senses")
    assert f"1. {EVENT_SNAPSHOT}\n   Card: {NIL_MAP}" in request
    assert f"2. {VISIBLE_ROWS}\n   Card: {CHANNEL}" in request


def test_a_term_explained_the_same_way_everywhere_is_not_asked_about(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(CHANNEL)))

    base.build(model)

    assert model.asked("senses") == []


@pytest.mark.parametrize("senses", [[[1]], [[1], [1, 2]], [[1], [2], [3]]])
def test_senses_that_do_not_hold_every_explanation_once_are_refused(base, model, senses):
    model.fields[NIL_MAP] = {"terms": [{"name": "snapshot", "explanation": EVENT_SNAPSHOT}]}
    model.fields[CHANNEL] = {"terms": [{"name": "snapshot", "explanation": VISIBLE_ROWS}]}
    model.senses["snapshot"] = senses
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(CHANNEL)))

    with pytest.raises(ExtractError, match="snapshot"):
        base.build(model)


def test_one_term_has_one_explanation_on_every_card_of_a_language(base, model):
    model.fields[NIL_MAP] = {"terms": [{"name": "Bucket", "explanation": "Eight slots that share the low bits of the hash."}]}
    model.fields[CHANNEL] = {"terms": [{"name": "bucket", "explanation": "A group of slots."}]}
    model.fields[MAP_RU] = {"terms": [{"name": "bucket", "explanation": "Группа из восьми ячеек."}]}
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(CHANNEL), note(MAP_RU)))

    base.build(model)

    cards = base.cards()
    assert cards[NIL_MAP].terms == cards[CHANNEL].terms
    assert cards[CHANNEL].terms[0].explanation == "Eight slots that share the low bits of the hash."
    assert cards[MAP_RU].terms[0].explanation == "Группа из восьми ячеек."


def test_cards_of_one_subtopic_found_to_be_one_question_are_merged_under_the_older_id(base, model):
    model.same = {}
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(MAP_RU)))
    base.interview("beta", "2026-04-10", notes=(note(MAP_EN),))
    base.build(model)
    assert set(base.by_id()) == {"q-0001", "q-0002", "q-0003"}

    model.same_cards = {MAP_RU: "map", MAP_EN: "map"}
    base.interview("gamma", "2026-05-10", notes=(note(CHANNEL),))
    run = base.build(model)

    cards = base.by_id()
    assert set(cards) == {"q-0001", "q-0002", "q-0004"}
    assert [occurrence.post_id for occurrence in cards["q-0002"].occurrences] == ["alpha", "beta"]
    assert cards["q-0002"].question == "Merged question in en?"
    assert (run.new_ids, run.retired_ids) == (("q-0004",), ("q-0003",))
    assert load_cards(base.store.cards_path).retired == (Retired(id="q-0003", successor="q-0002"),)

    asked = len(model.calls)
    again = base.build(model, now=LATER)
    assert len(model.calls) == asked
    assert (again.retired_ids, again.file_rewritten) == ((), False)


def test_a_card_that_vanished_is_not_listed_as_retired_in_the_file(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note(CHANNEL)))
    base.build(model)

    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),))
    run = base.build(model)

    assert run.retired_ids == ("q-0002",)
    assert load_cards(base.store.cards_path).retired == ()
    assert base.store.load_card_ledger().retired == {"q-0002": None}


def test_a_file_of_the_previous_contract_is_written_anew(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),))
    base.store.cards_path.parent.mkdir(parents=True, exist_ok=True)
    base.store.cards_path.write_text('{"version": 1, "generated_at": "2026-12-27T00:00:00Z", "cards": []}', encoding="utf-8")

    run = base.build(model)

    assert run.file_rewritten
    assert len(load_cards(base.store.cards_path).cards) == 1


def test_the_file_carries_the_order_of_subtopics_from_the_configuration(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),))

    base.build(model)

    outline = {item.topic: item.subtopics for item in load_cards(base.store.cards_path).outline}
    assert outline == prompts.SUBTOPICS
    go = outline["Go"]
    assert go.index("Типы, структуры и интерфейсы") < go.index("Горутины и планировщик") < go.index("Каналы")
    assert go.index("Каналы") < go.index("Профилирование и производительность")
    databases = outline["Базы данных / PostgreSQL / NoSQL"]
    assert databases.index("Транзакции и блокировки") < databases.index("Шардирование и репликация")


def test_a_behavioural_answer_that_misses_a_must_have_says_so_in_the_common_mistake(base, model):
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    model.fields[CONFLICT] = {"unmet": [3]}

    with pytest.raises(ExtractError, match=r"misses key points \[3\]"):
        base.build(model)

    model.fields[CONFLICT] = {"unmet": [4], "common_mistake": "No outcome."}
    with pytest.raises(ExtractError, match="not among its 3"):
        base.build(model)

    model.fields[CONFLICT] = {"unmet": [3], "common_mistake": "The story has no outcome."}
    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.common_mistake == "The story has no outcome."
    assert card.bonus_points == ("gives a figure",)


def test_a_retelling_names_no_amount_of_money(base, model):
    told_with_sums = "Situation: they offered £1,000 for every day we finished early.\n\nResult: we finished in four days and saved 60 percent."
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    model.said[CONFLICT] = (told_with_sums, None)

    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.answer == (
        "Situation: they offered a fixed sum for every day we finished early.\n\n"
        "Result: we finished in four days and saved 60 percent."
    )
    assert told_with_sums in model.asked("no_sums")[0]


def test_a_retelling_without_sums_is_left_as_it_is(base, model):
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    model.said[CONFLICT] = ("Action: I raised the unrealistic deadline with my manager.", None)

    base.build(model)

    assert model.asked("no_sums") == []


def test_a_retelling_that_still_names_a_sum_is_refused(base, model):
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    model.said[CONFLICT] = ("Situation: they offered £1,000 for every day we finished early, and we took the bet.", None)
    model.sum_in_words = "$900"

    with pytest.raises(ExtractError, match="q-0001.*amount of money"):
        base.build(model)


def test_a_retelling_that_repeats_the_transcript_is_refused(base, model):
    spoken = "well i went to my manager and told him that the deadline was not realistic at all"
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),), speech=spoken)
    model.said[CONFLICT] = ("Action: I went to my manager and told him that the deadline was not realistic.", None)

    with pytest.raises(ExtractError, match="repeats 10 words of the transcript in a row"):
        base.build(model)

    model.said[CONFLICT] = ("Action: I raised the unrealistic deadline with my manager.", None)
    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.answer == "Action: I raised the unrealistic deadline with my manager."


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Что выведет код: `defer fmt.Println(a)`?", "ru"),
        ("What does `defer fmt.Println(a)` print?", "en"),
        ("123", "en"),
    ],
)
def test_the_language_of_a_question_follows_its_letters(text, language):
    assert language_of(text) == language


@pytest.mark.parametrize(
    ("title", "outcome"),
    [
        ("Тех. собес. Оффер получен ✅", Outcome.OFFER),
        ("Первый этап (пройдено ✅)", Outcome.PASSED),
        ("Собеседование на Golang Senior-а", None),
    ],
)
def test_the_title_mark_names_the_outcome(title, outcome):
    assert title_outcome(title) is outcome


@pytest.mark.parametrize(
    ("title", "told", "outcome"),
    [
        ("Собеседование", Outcome.REJECTED, Outcome.REJECTED),
        ("Собеседование", Outcome.UNKNOWN, Outcome.UNKNOWN),
        ("Пройдено ✅", Outcome.UNKNOWN, Outcome.PASSED),
        ("Пройдено ✅", Outcome.OFFER, Outcome.PASSED),
        ("Пройдено ✅", Outcome.REJECTED, Outcome.REJECTED),
        ("Оффер получен ✅", Outcome.WITHDREW, Outcome.WITHDREW),
    ],
)
def test_the_text_decides_the_outcome_where_the_title_is_silent_or_contradicted(title, told, outcome):
    assert interview_outcome(title, told) is outcome


def test_code_in_a_note_does_not_decide_its_language():
    code = "```java\npublic interface ClientRepository extends ReactiveMongoRepository<ClientDocument, String> {}\n```"
    note_text = f"Как выглядит доступ к Mongo? Обычно через `ReactiveMongoRepository` или `ReactiveMongoTemplate`.\n\n{code}\n\n{code}"

    assert language_of(note_text) == "ru"
    assert language_of(f"How does it look? Usually through `Репозиторий`.\n\n{code}") == "en"


def test_a_question_copied_from_the_text_of_the_post_is_asked_in_other_words(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),), text=f"0:00 - {NIL_MAP}", speech="so what about a nil map")

    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert (card.id, card.question) == ("q-0001", "What does such a write lead to?")
    assert f"Language: en\nQuestion: {NIL_MAP}" in model.asked("own_words")[0]

    base.build(model)

    assert len(model.asked("own_words")) == 1
    assert [card.id for card in load_cards(base.store.cards_path).cards] == ["q-0001"]


def test_a_question_asked_in_the_recording_in_the_same_words_as_in_the_post_is_kept(base, model):
    base.interview(
        "alpha", "2026-03-10", notes=(note(NIL_MAP),), text=f"0:00 - {NIL_MAP}", speech=f"okay {NIL_MAP.lower()} tell me"
    )

    base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.question == NIL_MAP
    assert model.asked("own_words") == []


@pytest.mark.parametrize(
    "reworded", ["So tell me, what happens when you write to a nil map in Go?", "Что будет при записи в nil map?"]
)
def test_other_words_that_still_copy_the_post_or_change_the_language_are_refused(base, model, reworded):
    model.own_words[NIL_MAP] = reworded
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),), text=f"0:00 - {NIL_MAP}")

    with pytest.raises(ExtractError, match="q-0001"):
        base.build(model)

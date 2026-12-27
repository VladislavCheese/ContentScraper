import pytest
from test_card_support import CONFLICT, LATER, Base, FakeModel, note, soft, told
from test_verification import Checks, FakeWeb, verify

from content_scraper.cards import CardKind, Origin, Retired, Verification, load_cards
from content_scraper.stages import card_prompts as prompts
from content_scraper.stages.extract import ExtractError
from content_scraper.store import Store

YOURSELF = "Tell me about yourself."
YOURSELF_AGAIN = "Could you introduce yourself?"
NOTICE = "What is your notice period?"
KAFKA = "How did you use Kafka at your current job?"
ON_CALL = "What does the on-call rotation look like?"
ROADMAP = "Who decides what goes into the roadmap?"
RELEASES = "How often do you release?"
RETROS = "Do you hold retrospectives?"


@pytest.fixture
def base(tmp_path) -> Base:
    return Base(Store(tmp_path / "data"))


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


def test_a_screening_question_becomes_a_card_of_advice_without_a_retold_answer(base, model):
    base.interview("alpha", "2026-03-10", told=(told(YOURSELF),))

    run = base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert (card.id, card.question, card.origin) == ("q-0001", YOURSELF, Origin.INTERVIEW)
    assert (card.kind, card.topic, card.subtopic) == (CardKind.BEHAVIOURAL, prompts.BEHAVIOURAL_TOPIC, "Ideal role and career path")
    assert card.answer.startswith("Open with the role")
    assert (card.answer_post_id, card.answer_by_author, card.terms) == (None, None, ())
    assert card.key_points == ("names the current role", "names the scale of the work")
    assert [occurrence.post_id for occurrence in card.occurrences] == ["alpha"]
    assert (run.advice_cards, run.company_cards, run.notes_joined) == (1, 0, 0)
    assert model.asked("details") == []
    (request,) = model.asked("advice")
    assert "The interviewer checks: The interviewer finds out the level" in request
    assert "- started with the years of experience" in request


def test_an_interview_where_no_such_question_was_asked_adds_nothing(base, model):
    base.interview("alpha", "2026-03-10", notes=(note("What is a map?"),))
    base.store.save_experience_notes("fake", "alpha", ())

    run = base.build(model)

    assert (run.cards, run.advice_cards, run.company_cards) == (1, 0, 0)


def test_a_question_about_work_with_a_technology_is_an_experience_card_of_its_topic(base, model):
    model.advice_fields[KAFKA] = {"topic": "Go", "subtopic": "Map"}
    base.interview("alpha", "2026-03-10", notes=(note("What is a map?"),), told=(told(KAFKA, "experience", "stack_experience"),))

    base.build(model)

    card = base.cards()[KAFKA]
    assert (card.kind, card.topic, card.subtopic) == (CardKind.EXPERIENCE, "Go", "Map")


def test_a_subtopic_of_another_topic_is_refused(base, model):
    model.advice_fields[YOURSELF] = {"subtopic": "Map"}
    base.interview("alpha", "2026-03-10", told=(told(YOURSELF),))

    with pytest.raises(ExtractError, match="unknown subtopic"):
        base.build(model)


def test_the_same_question_at_two_interviews_is_one_card_with_both_occurrences(base, model):
    model.same = {YOURSELF: "intro", YOURSELF_AGAIN: "intro"}
    base.interview("alpha", "2026-03-10", told=(told(YOURSELF),))
    base.interview("beta", "2026-04-10", told=(told(YOURSELF_AGAIN, language="ru"), told(NOTICE, theme="notice_period")))

    run = base.build(model)

    cards = base.by_id()
    assert sorted(cards) == ["q-0001", "q-0002"]
    assert [occurrence.post_id for occurrence in cards["q-0001"].occurrences] == ["alpha", "beta"]
    assert cards["q-0002"].question == NOTICE
    assert run.advice_cards == 2


def test_a_note_that_repeats_a_behavioural_card_joins_it_and_leaves_its_text_alone(base, model):
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    base.build(model)
    before = base.by_id()["q-0001"]
    model.repeats = {"How do you deal with conflicts at work?": CONFLICT}

    base.interview("beta", "2026-04-10", told=(told("How do you deal with conflicts at work?", "experience", "team_and_process"),))
    run = base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.model_dump(exclude={"occurrences"}) == before.model_dump(exclude={"occurrences"})
    assert [occurrence.post_id for occurrence in card.occurrences] == ["alpha", "beta"]
    assert (run.new_ids, run.retired_ids, run.advice_cards, run.notes_joined) == ((), (), 0, 1)
    assert model.asked("advice") == []


def test_a_joined_note_stays_joined_and_a_second_run_asks_nothing(base, model):
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    model.repeats = {"How do you deal with conflicts at work?": CONFLICT}
    base.interview("beta", "2026-04-10", told=(told("How do you deal with conflicts at work?", "experience", "team_and_process"),))
    base.build(model)
    first = base.store.cards_path.read_bytes()
    asked = len(model.calls)

    run = base.build(model, now=LATER)

    assert len(model.calls) == asked
    assert base.store.cards_path.read_bytes() == first
    assert (run.file_rewritten, run.notes_joined) == (False, 1)


def test_a_new_interview_with_a_known_question_rewrites_only_that_card(base, model):
    model.same = {YOURSELF: "intro", YOURSELF_AGAIN: "intro"}
    base.interview("alpha", "2026-03-10", told=(told(YOURSELF), told(NOTICE, theme="notice_period")))
    base.build(model)
    model.calls.clear()

    base.interview("beta", "2026-04-10", told=(told(YOURSELF_AGAIN),))
    run = base.build(model)

    assert (run.new_ids, run.retired_ids) == ((), ())
    assert [occurrence.post_id for occurrence in base.by_id()["q-0001"].occurrences] == ["alpha", "beta"]
    (request,) = model.asked("advice")
    assert YOURSELF_AGAIN in request and NOTICE not in request
    assert model.asked("repeats") == []


def test_the_question_asked_next_on_the_same_theme_is_offered_as_a_follow_up(base, model):
    base.interview(
        "alpha",
        "2026-03-10",
        told=(
            told(KAFKA, "experience", "stack_experience"),
            told("How many partitions did the topics have?", "experience", "stack_experience"),
            told(NOTICE, theme="notice_period"),
        ),
    )

    base.build(model)

    cards = base.cards()
    assert cards[KAFKA].follow_ups == ("How many partitions did the topics have?",)
    assert cards["How many partitions did the topics have?"].follow_ups == ()


def test_questions_to_the_company_make_one_card_per_theme_out_of_the_questions_asked(base, model):
    base.interview("alpha", "2026-03-10", told=(told(ON_CALL, "to_company", "team_and_process"),))
    base.interview(
        "beta",
        "2026-04-10",
        told=(told(RELEASES, "to_company", "team_and_process"), told(ROADMAP, "to_company", "company_and_product")),
    )
    base.interview("gamma", "2026-05-10", told=(told(RETROS, "to_company", "team_and_process"),))
    base.interview("delta", "2026-06-10", told=(told("Do you plan your sprints?", "to_company", "team_and_process"),))

    run = base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert card.question == "What would you ask the company about team_and_process?"
    assert (card.kind, card.topic, card.subtopic) == (CardKind.BEHAVIOURAL, prompts.BEHAVIOURAL_TOPIC, "Hiring and feedback")
    assert (card.key_points, card.bonus_points) == ((ON_CALL, RELEASES), (RETROS,))
    assert [occurrence.post_id for occurrence in card.occurrences] == ["alpha", "beta", "gamma"]
    assert (run.advice_cards, run.company_cards) == (0, 1)
    assert model.asked("groups") == []


def test_a_new_question_to_the_company_keeps_the_id_of_the_theme_card(base, model):
    base.interview("alpha", "2026-03-10", told=(told(ON_CALL, "to_company", "team_and_process"),))
    base.interview("beta", "2026-04-10", told=(told(RELEASES, "to_company", "team_and_process"),))
    base.build(model)

    base.interview("gamma", "2026-05-10", told=(told(RETROS, "to_company", "team_and_process"),))
    run = base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert (card.id, run.new_ids, run.retired_ids) == ("q-0001", (), ())
    assert card.bonus_points == (RETROS,)


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"answer": "Say that you expect 5000 EUR a month and name the scale."}, "names a sum of money"),
        ({"key_points": ["says why Exness is the right place", "names the scale"]}, "names the company Exness"),
        ({"answer": "Начните с роли, затем назовите масштаб работы и свой вклад."}, "not in the language of the card"),
    ],
)
def test_a_card_with_a_sum_an_employer_or_another_language_is_refused(base, model, fields, why):
    model.facts["Interview alpha"] = {"company": "Exness"}
    model.advice_fields[YOURSELF] = fields
    base.interview("alpha", "2026-03-10", told=(told(YOURSELF),))

    with pytest.raises(ExtractError, match=why):
        base.build(model)


def test_a_card_from_notes_found_to_repeat_a_behavioural_card_is_retired_into_it(base, model):
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    base.interview("beta", "2026-04-10", told=(told("How do you deal with conflicts at work?", "experience", "team_and_process"),))
    model.advice_fields["How do you deal with conflicts at work?"] = {"subtopic": "Conflict and disagreement"}
    base.build(model)
    assert sorted(base.by_id()) == ["q-0001", "q-0002"]

    model.same_cards = {CONFLICT: "conflict", "How do you deal with conflicts at work?": "conflict"}
    base.interview("gamma", "2026-05-10", soft=(soft("Describe a time you disagreed with your manager."),))
    run = base.build(model)

    stored = load_cards(base.store.cards_path)
    assert sorted(card.id for card in stored.cards) == ["q-0001", "q-0003"]
    assert stored.retired == (Retired(id="q-0002", successor="q-0001"),)
    assert [occurrence.post_id for occurrence in base.by_id()["q-0001"].occurrences] == ["alpha", "beta"]
    assert (run.retired_ids, run.notes_joined) == (("q-0002",), 1)


def test_a_card_merged_away_in_the_run_that_made_it_leaves_no_retired_id_behind(base, model):
    model.advice_fields["How do you deal with conflicts at work?"] = {"subtopic": "Conflict and disagreement"}
    model.same_cards = {CONFLICT: "conflict", "How do you deal with conflicts at work?": "conflict"}
    base.interview("alpha", "2026-03-10", soft=(soft(CONFLICT),))
    base.interview("beta", "2026-04-10", told=(told("How do you deal with conflicts at work?", "experience", "team_and_process"),))

    run = base.build(model)

    stored = load_cards(base.store.cards_path)
    assert [card.id for card in stored.cards] == ["q-0001"]
    assert (stored.retired, run.retired_ids, run.new_ids, run.notes_joined) == ((), (), ("q-0001",), 1)
    assert base.store.load_card_ledger().retired == {}


def test_advice_about_the_person_needs_no_check_and_work_with_a_technology_is_checked_against_sources(base, model):
    web = FakeWeb()
    checks = Checks(web)
    model.advice_fields[KAFKA] = {"topic": "Go", "subtopic": "Map"}
    base.interview(
        "alpha",
        "2026-03-10",
        notes=(note("What is a map?"),),
        told=(
            told(YOURSELF),
            told(KAFKA, "experience", "stack_experience"),
            told(ON_CALL, "to_company", "team_and_process"),
            told(RELEASES, "to_company", "team_and_process"),
        ),
    )

    run = verify(base, model, checks)

    cards = base.cards()
    assert sorted(question for call in web.calls for question in call) == [KAFKA, "What is a map?"]
    assert cards[KAFKA].verification is Verification.CONFIRMED
    assert cards[YOURSELF].verification is Verification.NOT_APPLICABLE
    assert cards["What would you ask the company about team_and_process?"].verification is Verification.NOT_APPLICABLE
    assert (run.refused, checks.recording.calls) == ({}, [])

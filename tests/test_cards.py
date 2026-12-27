from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from content_scraper.cards import (
    CARDS_VERSION,
    Card,
    CardKind,
    Occurrence,
    Origin,
    Outcome,
    Retired,
    Stage,
    Term,
    TopicOutline,
    Verification,
    fingerprint,
    load_cards,
    save_cards,
)

OUTLINE = (TopicOutline(topic="Go", subtopics=("slice", "map")),)
GENERATED_AT = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


def card(card_id: str = "q-0001", answer: str = "A hash table of buckets with eight slots each.") -> Card:
    return Card(
        id=card_id,
        origin=Origin.INTERVIEW,
        kind=CardKind.THEORY,
        topic="Go",
        subtopic="map",
        language="en",
        question="How is a map implemented in Go?",
        answer=answer,
        answer_post_id="post-1",
        answer_by_author=True,
        key_points=("hash table of buckets", "grows by doubling and evacuates gradually"),
        bonus_points=("names the load factor of 6.5",),
        follow_ups=("Why is iteration order random?",),
        common_mistake="Saying that a map is safe for concurrent writes.",
        terms=(Term(name="bucket", explanation="A fixed group of key and value slots sharing part of the hash."),),
        verification=Verification.CONFIRMED,
        verification_note=None,
        verified_on=date(2026, 12, 26),
        sources=("https://go.dev/blog/maps",),
        occurrences=(
            Occurrence(
                post_id="post-1",
                asked_on=date(2026, 5, 14),
                title="Example interview",
                url="https://example.test/posts/post-1",
                company="Example",
                stage=Stage.TECHNICAL,
                outcome=Outcome.PASSED,
            ),
        ),
        note_url=None,
        same_as=None,
    )


def test_cards_survive_a_round_trip_through_the_file(tmp_path):
    path = tmp_path / "cards.json"
    retired = (Retired(id="q-0003", successor="q-0001"),)

    save_cards(path, (card("q-0001"), card("q-0002")), retired, OUTLINE, GENERATED_AT)
    loaded = load_cards(path)

    assert loaded.generated_at == GENERATED_AT
    assert loaded.cards == (card("q-0001"), card("q-0002"))
    assert loaded.retired == retired
    assert loaded.outline == OUTLINE


def test_a_repeated_card_id_is_refused(tmp_path):
    with pytest.raises(ValidationError, match="q-0001"):
        save_cards(tmp_path / "cards.json", (card("q-0001"), card("q-0001")), (), OUTLINE, GENERATED_AT)


def test_a_file_of_another_version_is_refused(tmp_path):
    path = tmp_path / "cards.json"
    save_cards(path, (card(),), (), OUTLINE, GENERATED_AT)
    path.write_text(path.read_text(encoding="utf-8").replace('"version": 3', '"version": 2'), encoding="utf-8")

    with pytest.raises(ValidationError, match="version 2"):
        load_cards(path)


def test_an_unknown_field_is_refused(tmp_path):
    path = tmp_path / "cards.json"
    save_cards(path, (card(),), (), OUTLINE, GENERATED_AT)
    path.write_text(
        path.read_text(encoding="utf-8").replace('"kind": "theory"', '"kind": "theory", "difficulty": 3'),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="difficulty"):
        load_cards(path)


def test_a_retired_id_is_not_among_the_cards_and_its_successor_is(tmp_path):
    path = tmp_path / "cards.json"

    with pytest.raises(ValidationError, match="q-0001 is still among the cards"):
        save_cards(path, (card("q-0001"), card("q-0002")), (Retired(id="q-0001", successor="q-0002"),), OUTLINE, GENERATED_AT)
    with pytest.raises(ValidationError, match="successor q-0009"):
        save_cards(path, (card("q-0001"),), (Retired(id="q-0003", successor="q-0009"),), OUTLINE, GENERATED_AT)


def test_the_outline_orders_the_subtopics_of_every_topic_that_has_cards(tmp_path):
    path = tmp_path / "cards.json"
    elsewhere = card("q-0002").model_copy(update={"topic": "Kafka", "subtopic": "retention"})
    go = TopicOutline(topic="Go", subtopics=("map",))

    with pytest.raises(ValidationError, match="q-0002: 'Kafka', 'retention' is not in the outline"):
        save_cards(path, (card("q-0001"), elsewhere), (), OUTLINE, GENERATED_AT)
    with pytest.raises(ValidationError, match="q-0001: 'Go', 'map' is not in the outline"):
        save_cards(path, (card("q-0001"),), (), (TopicOutline(topic="Go", subtopics=("slice",)),), GENERATED_AT)
    with pytest.raises(ValidationError, match="lists a topic twice"):
        save_cards(path, (card("q-0001"),), (), (go, go), GENERATED_AT)
    with pytest.raises(ValidationError, match="lists a subtopic twice"):
        TopicOutline(topic="Go", subtopics=("map", "map"))
    with pytest.raises(ValidationError, match="subtopics"):
        TopicOutline(topic="Go", subtopics=())

    kafka = TopicOutline(topic="Kafka", subtopics=("partitions", "retention"))
    save_cards(path, (card("q-0001"), elsewhere), (), (*OUTLINE, kafka), GENERATED_AT)
    assert [(outline.topic, outline.subtopics) for outline in load_cards(path).outline] == [
        ("Go", ("slice", "map")),
        ("Kafka", ("partitions", "retention")),
    ]


@pytest.mark.parametrize("count", [0, 1, 5])
def test_a_card_needs_two_to_four_key_points(count):
    with pytest.raises(ValidationError, match="key_points"):
        Card(**{**card().model_dump(), "key_points": tuple(f"point {number}" for number in range(count))})


def test_a_card_holds_at_most_four_bonus_points():
    points = tuple(f"bonus {number}" for number in range(5))

    with pytest.raises(ValidationError, match="bonus_points"):
        Card(**{**card().model_dump(), "bonus_points": points})

    assert Card(**{**card().model_dump(), "bonus_points": ()}).bonus_points == ()
    assert Card(**{**card().model_dump(), "bonus_points": points[:4]}).bonus_points == points[:4]


@pytest.mark.parametrize("subtopic", [None, ""])
def test_every_card_has_a_subtopic(subtopic):
    with pytest.raises(ValidationError, match="subtopic"):
        Card(**{**card().model_dump(), "subtopic": subtopic})


def test_the_stage_is_one_of_the_nine_or_unknown():
    asked = card().occurrences[0].model_dump()

    assert [stage.value for stage in Stage] == [
        "hr screening",
        "technical screening",
        "technical",
        "system design",
        "take-home review",
        "behavioural",
        "hiring manager",
        "final",
        "mock",
    ]
    assert Occurrence(**{**asked, "stage": "system design"}).stage is Stage.SYSTEM_DESIGN
    assert Occurrence(**{**asked, "stage": None}).stage is None
    with pytest.raises(ValidationError, match="stage"):
        Occurrence(**{**asked, "stage": "coffee chat"})


def test_the_card_says_whose_answer_it_retells():
    written_from_several = Card(**{**card().model_dump(), "answer_post_id": None, "answer_by_author": None})

    assert (card().answer_post_id, card().answer_by_author) == ("post-1", True)
    assert (written_from_several.answer_post_id, written_from_several.answer_by_author) == (None, None)
    for field in ("answer_post_id", "answer_by_author"):
        without = card().model_dump()
        del without[field]
        with pytest.raises(ValidationError, match=field):
            Card(**without)


def test_a_card_from_interviews_lists_where_it_was_asked():
    with pytest.raises(ValidationError, match="where it was asked"):
        Card(**{**card().model_dump(), "occurrences": ()})


def test_a_card_from_the_owner_note_points_at_the_note():
    from_note = {**card().model_dump(), "origin": Origin.OWNER_NOTE, "occurrences": ()}

    with pytest.raises(ValidationError, match="note_url"):
        Card(**from_note)

    assert Card(**{**from_note, "note_url": "https://notion.test/page#block"}).occurrences == ()


@pytest.mark.parametrize(
    "change",
    [
        {"question": "How does a map work in Go?"},
        {"answer": "Another answer."},
        {"key_points": ("hash table of buckets", "grows by doubling")},
        {"bonus_points": ()},
        {"common_mistake": None},
        {"terms": (Term(name="bucket", explanation="Eight slots that share the low bits of the hash."),)},
    ],
)
def test_fingerprint_follows_everything_a_reader_learns_from(change):
    assert fingerprint(card().model_copy(update=change)) != fingerprint(card())


def test_fingerprint_ignores_where_the_card_was_asked_and_how_it_is_filed():
    moved = card().model_copy(
        update={
            "topic": "Языки программирования",
            "verification": Verification.DISPUTED,
            "follow_ups": (),
            "occurrences": (),
            "answer_post_id": None,
        }
    )

    assert fingerprint(moved) == fingerprint(card())


def note_card(card_id: str, same_as: str | None) -> Card:
    described = {"id": card_id, "origin": Origin.OWNER_NOTE, "occurrences": (), "note_url": "https://notion.test/page#block"}
    return Card(**{**card().model_dump(), **described, "same_as": same_as})


def test_the_file_is_of_version_three():
    assert (CARDS_VERSION, [verification.value for verification in Verification]) == (
        3,
        ["unchecked", "confirmed", "corrected", "disputed", "not_applicable"],
    )


@pytest.mark.parametrize("verification", [Verification.CORRECTED, Verification.DISPUTED])
@pytest.mark.parametrize("note", [None, "", "  "])
def test_a_corrected_or_disputed_card_says_in_one_line_what_was_wrong(verification, note):
    judged = {**card().model_dump(), "verification": verification}

    with pytest.raises(ValidationError, match="verification_note"):
        Card(**{**judged, "verification_note": note})

    assert Card(**{**judged, "verification_note": "A map is unordered."}).verification_note == "A map is unordered."


@pytest.mark.parametrize("verification", [Verification.CONFIRMED, Verification.CORRECTED, Verification.DISPUTED])
def test_a_card_checked_against_sources_names_the_day_of_the_check(verification):
    judged = {**card().model_dump(), "verification": verification, "verification_note": "A map is unordered."}

    with pytest.raises(ValidationError, match="verified_on"):
        Card(**{**judged, "verified_on": None})

    assert Card(**judged).verified_on == date(2026, 12, 26)


@pytest.mark.parametrize("verification", [Verification.UNCHECKED, Verification.NOT_APPLICABLE])
def test_a_card_that_was_not_checked_names_no_day(verification):
    waiting = {**card().model_dump(), "verification": verification, "verified_on": None}

    with pytest.raises(ValidationError, match="verified_on"):
        Card(**{**waiting, "verified_on": date(2026, 12, 26)})

    assert Card(**waiting).verified_on is None


def test_only_a_note_of_the_owner_points_at_the_same_question():
    with pytest.raises(ValidationError, match="same_as"):
        Card(**{**card().model_dump(), "same_as": "q-0002"})

    assert note_card("q-0002", "q-0001").same_as == "q-0001"
    assert note_card("q-0002", None).same_as is None


def test_the_same_question_is_an_interview_card_of_the_file(tmp_path):
    path = tmp_path / "cards.json"

    save_cards(path, (card(), note_card("q-0002", "q-0001")), (), OUTLINE, GENERATED_AT)

    assert load_cards(path).cards[1].same_as == "q-0001"
    with pytest.raises(ValidationError, match="same_as q-0009 is not a card from interviews"):
        save_cards(path, (card(), note_card("q-0002", "q-0009")), (), OUTLINE, GENERATED_AT)
    with pytest.raises(ValidationError, match="same_as q-0003 is not a card from interviews"):
        save_cards(path, (card(), note_card("q-0002", "q-0003"), note_card("q-0003", None)), (), OUTLINE, GENERATED_AT)

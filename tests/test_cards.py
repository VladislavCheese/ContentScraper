from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from content_scraper.cards import (
    Card,
    CardKind,
    Occurrence,
    Origin,
    Outcome,
    Term,
    Verification,
    fingerprint,
    load_cards,
    save_cards,
)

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
        key_points=("hash table of buckets", "grows by doubling and evacuates gradually"),
        follow_ups=("Why is iteration order random?",),
        common_mistake="Saying that a map is safe for concurrent writes.",
        terms=(Term(name="bucket", explanation="A fixed group of key and value slots sharing part of the hash."),),
        verification=Verification.CONFIRMED,
        sources=("https://go.dev/blog/maps",),
        occurrences=(
            Occurrence(
                post_id="post-1",
                asked_on=date(2026, 5, 14),
                title="Example interview",
                url="https://example.test/posts/post-1",
                company="Example",
                stage="technical",
                outcome=Outcome.PASSED,
            ),
        ),
        note_url=None,
    )


def test_cards_survive_a_round_trip_through_the_file(tmp_path):
    path = tmp_path / "cards.json"

    save_cards(path, (card("q-0001"), card("q-0002")), GENERATED_AT)
    loaded = load_cards(path)

    assert loaded.generated_at == GENERATED_AT
    assert loaded.cards == (card("q-0001"), card("q-0002"))


def test_a_repeated_card_id_is_refused(tmp_path):
    with pytest.raises(ValidationError, match="q-0001"):
        save_cards(tmp_path / "cards.json", (card("q-0001"), card("q-0001")), GENERATED_AT)


def test_a_file_of_another_version_is_refused(tmp_path):
    path = tmp_path / "cards.json"
    save_cards(path, (card(),), GENERATED_AT)
    path.write_text(path.read_text(encoding="utf-8").replace('"version": 1', '"version": 2'), encoding="utf-8")

    with pytest.raises(ValidationError, match="version 2"):
        load_cards(path)


def test_an_unknown_field_is_refused(tmp_path):
    path = tmp_path / "cards.json"
    save_cards(path, (card(),), GENERATED_AT)
    path.write_text(
        path.read_text(encoding="utf-8").replace('"kind": "theory"', '"kind": "theory", "difficulty": 3'),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="difficulty"):
        load_cards(path)


def test_a_card_without_key_points_is_refused():
    with pytest.raises(ValidationError, match="key_points"):
        Card(**{**card().model_dump(), "key_points": ()})


def test_a_card_from_interviews_lists_where_it_was_asked():
    with pytest.raises(ValidationError, match="where it was asked"):
        Card(**{**card().model_dump(), "occurrences": ()})


def test_a_card_from_the_owner_note_points_at_the_note():
    from_note = {**card().model_dump(), "origin": Origin.OWNER_NOTE, "occurrences": ()}

    with pytest.raises(ValidationError, match="note_url"):
        Card(**from_note)

    assert Card(**{**from_note, "note_url": "https://notion.test/page#block"}).occurrences == ()


def test_fingerprint_follows_the_wording_and_ignores_where_it_was_asked():
    reworded = card(answer="Another answer.")
    moved = card().model_copy(update={"topic": "Языки программирования", "verification": Verification.DISPUTED})

    assert fingerprint(reworded) != fingerprint(card())
    assert fingerprint(moved) == fingerprint(card())

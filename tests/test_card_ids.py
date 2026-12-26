import pytest

from content_scraper.stages.card_ids import EMPTY_LEDGER, Ledger, LedgerError, assigned


def test_new_groups_get_ids_in_order():
    ledger, ids = assigned(EMPTY_LEDGER, [["a"], ["b", "c"]])

    assert ids == ("q-0001", "q-0002")
    assert ledger == Ledger(next_number=3, members={"q-0001": ("a",), "q-0002": ("b", "c")}, retired={})


def test_a_rerun_with_the_same_groups_changes_nothing():
    ledger, ids = assigned(EMPTY_LEDGER, [["a"], ["b", "c"]])

    again, ids_again = assigned(ledger, [["b", "c"], ["a"]])

    assert ids_again == ("q-0002", "q-0001")
    assert again.next_number == ledger.next_number
    assert again.retired == {}


def test_a_new_interview_keeps_every_existing_id():
    ledger, _ = assigned(EMPTY_LEDGER, [["a"], ["b"]])

    grown, ids = assigned(ledger, [["new"], ["a", "joined"], ["b"]])

    assert ids == ("q-0003", "q-0001", "q-0002")
    assert grown.members["q-0001"] == ("a", "joined")
    assert grown.next_number == 4


def test_cards_that_merge_keep_the_older_id_and_the_ledger_remembers_the_retired_one():
    ledger, _ = assigned(EMPTY_LEDGER, [["a"], ["b"], ["c"]])

    merged, ids = assigned(ledger, [["c", "a"], ["b"]])

    assert ids == ("q-0001", "q-0002")
    assert merged.retired == {"q-0003": "q-0001"}
    assert merged.next_number == 4


def test_a_retired_id_follows_its_card_through_a_later_merge():
    ledger, _ = assigned(EMPTY_LEDGER, [["a"], ["b"], ["c"]])
    ledger, _ = assigned(ledger, [["a"], ["b", "c"]])

    merged, ids = assigned(ledger, [["a", "b", "c"]])

    assert ids == ("q-0001",)
    assert merged.retired == {"q-0003": "q-0001", "q-0002": "q-0001"}


def test_a_split_leaves_the_id_with_the_larger_part_and_never_reuses_a_number():
    ledger, _ = assigned(EMPTY_LEDGER, [["a", "b", "c"], ["d"]])

    split, ids = assigned(ledger, [["c"], ["a", "b"], ["d"]])

    assert ids == ("q-0003", "q-0001", "q-0002")


def test_an_even_split_leaves_the_id_with_the_part_that_holds_the_first_note():
    ledger, _ = assigned(EMPTY_LEDGER, [["a", "b"]])

    _, ids = assigned(ledger, [["b"], ["a"]])

    assert ids == ("q-0002", "q-0001")


def test_a_card_whose_notes_are_gone_is_retired_without_a_successor():
    ledger, _ = assigned(EMPTY_LEDGER, [["a"], ["b"]])

    shrunk, ids = assigned(ledger, [["b"]])
    back, ids_back = assigned(shrunk, [["a"], ["b"]])

    assert ids == ("q-0002",)
    assert shrunk.retired == {"q-0001": None}
    assert ids_back == ("q-0003", "q-0002")


def test_a_note_in_two_groups_is_refused():
    with pytest.raises(LedgerError):
        assigned(EMPTY_LEDGER, [["a"], ["a"]])

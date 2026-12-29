import pytest
from test_card_support import CHANNEL, CONFLICT, LATER, MAP_EN, NIL_MAP, Base, FakeModel, note, soft
from test_verification import BLOG, CHECKED_AT, RECHECKED_AT, SPEC, Checks, Desk, FakeWeb, asked, card, verify, wrong

from content_scraper.cards import Card, CardKind, Origin, Term, Verification
from content_scraper.pipeline import AUDITS, REVIEWS, note_fixes, stored_audits, stored_reviews
from content_scraper.stages.card_prompts import NO_ANSWER_GIVEN
from content_scraper.store import Store
from content_scraper.stages.verify import REVIEW_BATCH, Edit, EditedField, edited, waiting_for_audit

OWN = "owner?"
OWN_ANSWER = f"The answer to: {OWN}"
NOTE_IS_WRONG = {"finding": "wrong", "reason": "The note is out of date.", "correction": None}
CANNOT_SETTLE = {"finding": "disputed", "reason": "It depends on the version."}


def found_wrong(*edits: dict, reason: str = "The note says the old order.", **changed) -> dict:
    return {
        "finding": "wrong",
        "reason": reason,
        "source_says": "The spec says the order is not defined.",
        "depends_on_version": True,
        "sources": [BLOG],
        "edits": list(edits),
    } | changed


def change(field: str, old: str, new: str) -> dict:
    return {"field": field, "old": old, "new": new}


def own_note(card_id: str = "q-0001", question: str = OWN, **fields) -> Card:
    return card(card_id, question, origin=Origin.OWNER_NOTE, **fields)


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture
def desk(web) -> Desk:
    return Desk(web)


def test_a_note_both_checks_find_wrong_is_corrected_with_the_smallest_change(desk, web):
    web.replies[OWN] = NOTE_IS_WRONG
    desk.second.replies[OWN] = found_wrong(
        change("answer", "The answer to", "Since Go 1.21 the answer to"),
        change("key_points", "first point", "first point since Go 1.21"),
    )

    checked = desk.review(own_note())["q-0001"]

    assert (checked.verification, checked.verification_note) == (Verification.CORRECTED, "The note says the old order.")
    assert (checked.answer, checked.key_points) == (f"Since Go 1.21 the answer to: {OWN}", ("first point since Go 1.21", "second point"))
    assert (checked.bonus_points, checked.question) == (("a bonus point",), OWN)
    assert (checked.sources, checked.verified_on) == ((BLOG,), RECHECKED_AT.date())
    assert 'answer="own"' in desk.second.requests[0]
    assert "out of date" not in desk.second.requests[0]


def test_a_note_the_second_check_finds_right_is_confirmed(desk, web):
    web.replies[OWN] = NOTE_IS_WRONG

    checked = desk.review(own_note())["q-0001"]

    assert (checked.verification, checked.verification_note, checked.answer) == (Verification.CONFIRMED, None, OWN_ANSWER)
    assert (checked.sources, checked.verified_on) == ((SPEC,), RECHECKED_AT.date())


def test_sources_that_disagree_keep_the_card_disputed_and_the_note_names_them(desk, web):
    web.replies[OWN] = NOTE_IS_WRONG
    desk.second.replies[OWN] = {
        "finding": "disputed",
        "reason": "The Redis documentation and the AWS guide disagree on the jitter.",
        "source_says": "Redis says ten percent, AWS says a full window.",
        "sources": [SPEC, BLOG],
    }

    checked = desk.review(own_note())["q-0001"]

    assert checked.verification is Verification.DISPUTED
    assert checked.verification_note == "The Redis documentation and the AWS guide disagree on the jitter."
    assert (checked.answer, checked.sources) == (OWN_ANSWER, (SPEC, BLOG))


def test_a_card_the_first_check_could_not_settle_is_not_rewritten_by_the_second(desk, web):
    web.replies[OWN] = CANNOT_SETTLE
    desk.second.replies[OWN] = found_wrong(change("answer", "The answer to", "Another answer to"))

    checked = desk.review(own_note())["q-0001"]

    assert (checked.verification, checked.answer) == (Verification.DISPUTED, OWN_ANSWER)
    assert checked.verification_note == "The note says the old order."


def test_an_interview_card_left_in_doubt_is_confirmed_when_the_second_check_finds_it_right(desk, web):
    web.replies["asked?"] = CANNOT_SETTLE

    checked = desk.review(card("q-0001", "asked?"))["q-0001"]

    assert (checked.verification, checked.verification_note) == (Verification.CONFIRMED, None)
    assert 'answer="retold"' in desk.second.requests[0]


def test_a_wrong_explanation_of_a_term_is_fixed_and_the_note_is_judged_on_its_own_text(desk, web):
    bucket = Term(name="bucket", explanation="a slot of eight pairs")
    web.replies[OWN] = NOTE_IS_WRONG
    desk.second.replies[OWN] = {"edits": [change("terms", "a slot of eight pairs", "a group of eight slots")]}
    other = card("q-0002", "asked?", terms=(bucket,))

    checked = desk.review(own_note(terms=(bucket,)), other)

    fixed = (Term(name="bucket", explanation="a group of eight slots"),)
    assert (checked["q-0001"].verification, checked["q-0001"].answer) == (Verification.CONFIRMED, OWN_ANSWER)
    assert (checked["q-0001"].terms, checked["q-0002"].terms) == (fixed, fixed)


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (found_wrong(change("key_points", "first point", "another point")), "without an edit of its answer"),
        (found_wrong(), "without an edit of its answer"),
        ({"edits": [change("answer", "The answer to", "An answer to")]}, "found right"),
        (found_wrong(change("answer", "The answer to", "An answer to"), source_says=" "), "does not say what the source says"),
        (found_wrong(change("answer", "The answer to", "An answer to"), reason=""), "without a reason"),
        (found_wrong(change("answer", "No such words", "An answer to")), "found 0 times in answer"),
        (found_wrong(change("answer", "The", "An"), change("key_points", "point", "thing")), "found 2 times in key_points"),
        (found_wrong(change("answer", "The", "An"), change("key_points", "second point", "")), "1 key points"),
        (found_wrong(change("answer", "The", "An"), sources=[]), "without an opened source"),
        (found_wrong(change("answer", "The", "An"), sources=["https://stackoverflow.com/q/1"]), "not a primary source"),
    ],
)
def test_a_second_check_that_breaks_a_rule_is_refused_and_the_card_waits(desk, web, reply, why):
    web.replies[OWN] = NOTE_IS_WRONG
    desk.second.replies[OWN] = reply

    checked = desk.review(own_note())["q-0001"]

    assert why in desk.refused["q-0001"]
    assert (checked.verification, checked.verification_note, checked.answer) == (
        Verification.DISPUTED,
        "The note is out of date.",
        OWN_ANSWER,
    )


def test_an_interview_card_found_right_has_no_edits(desk, web):
    web.replies["asked?"] = CANNOT_SETTLE
    desk.second.replies["asked?"] = {"edits": [change("key_points", "first point", "another point")]}

    assert desk.review(card("q-0001", "asked?"))["q-0001"].verification is Verification.DISPUTED
    assert "found right" in desk.refused["q-0001"]


def test_the_second_check_is_asked_once_until_the_card_changes(desk, web):
    web.replies[OWN] = NOTE_IS_WRONG
    note = own_note()
    desk.review(note)
    desk.review(note)
    reworded = note.model_copy(update={"answer": "Another answer."})

    desk.review(reworded)

    assert desk.second.calls == [[OWN], [OWN]]
    assert desk.reviews["q-0001"].checked_at == RECHECKED_AT
    assert desk.verdicts["q-0001"].checked_at == CHECKED_AT


def test_cards_left_in_doubt_share_a_call_up_to_the_size_of_the_second_check(desk, web):
    questions = [f"owner {number}?" for number in range(1, REVIEW_BATCH + 2)]
    for question in questions:
        web.replies[question] = NOTE_IS_WRONG

    desk.review(*(own_note(f"q-000{number}", question) for number, question in enumerate(questions, start=1)))

    assert desk.second.calls == [questions[:REVIEW_BATCH], questions[REVIEW_BATCH:]]


def test_a_note_corrected_by_the_second_check_is_not_audited(desk, web):
    web.replies[OWN] = NOTE_IS_WRONG
    desk.second.replies[OWN] = found_wrong(change("answer", "The answer to", "An answer to"))
    note = own_note()
    desk.review(note)

    assert waiting_for_audit([note], desk.verdicts, desk.audits) == []


def test_an_edit_finds_its_place_whatever_the_line_breaks_and_a_removal_leaves_no_gap():
    note = own_note().model_copy(update={"answer": "Maps are\nordered.\n\nThey   are fast.\n\nThe end."})

    reworded = edited(note, [Edit(field=EditedField.ANSWER, old="Maps are ordered.", new="Maps are unordered.")])
    shortened = edited(note, [Edit(field=EditedField.ANSWER, old="They are fast.", new="")])

    assert reworded.answer == "Maps are unordered.\n\nThey   are fast.\n\nThe end."
    assert shortened.answer == "Maps are\nordered.\n\nThe end."
    assert (reworded.key_points, reworded.terms) == (note.key_points, note.terms)


ASKED = "asked?"
POST = "https://example.test/posts/p1"


def test_a_correction_the_page_supports_stays_and_names_the_pages_of_both_checks(desk, web):
    web.replies[ASKED] = wrong()
    desk.audit.replies[ASKED] = {"sources": [BLOG, SPEC]}

    checked = desk.audited(card("q-0001", ASKED))["q-0001"]

    assert (checked.verification, checked.answer) == (Verification.CORRECTED, "The corrected answer.")
    assert (checked.verification_note, checked.verified_on) == ("The spec says otherwise.", RECHECKED_AT.date())
    assert checked.sources == (SPEC, BLOG)
    assert "Answer:\nThe corrected answer." in desk.audit.requests[0]
    assert "Changed by the earlier check: The spec says otherwise." in desk.audit.requests[0]


def test_a_supported_correction_that_names_no_version_gets_it(desk, web):
    web.replies[ASKED] = wrong()
    desk.audit.replies[ASKED] = {
        "depends_on_version": True,
        "version": "Go 1.21",
        "edits": [change("answer", "The corrected answer.", "Since Go 1.21: the corrected answer.")],
    }

    checked = desk.audited(card("q-0001", ASKED))["q-0001"]

    assert (checked.verification, checked.answer) == (Verification.CORRECTED, "Since Go 1.21: the corrected answer.")
    assert (desk.audits["q-0001"].depends_on_version, desk.audits["q-0001"].version) == (True, "Go 1.21")


def test_a_correction_the_page_does_not_support_is_reverted_and_the_card_is_held_back(desk, web):
    web.replies[ASKED] = wrong()
    desk.audit.replies[ASKED] = {"supported": False, "reason": "The release notes say nothing of it.", "sources": [BLOG]}
    before = card("q-0001", ASKED)

    checked = desk.audited(before)["q-0001"]

    assert (checked.verification, checked.verification_note) == (Verification.DISPUTED, "The release notes say nothing of it.")
    assert (checked.answer, checked.key_points, checked.sources) == (before.answer, before.key_points, (BLOG,))


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        ({"supported": False, "reason": ""}, "without a reason"),
        (
            {"supported": False, "reason": "Not there.", "edits": [change("answer", "The corrected answer.", "Another.")]},
            "edits for a correction that is not supported",
        ),
        ({"depends_on_version": True, "version": ""}, "does not name"),
        ({"sources": []}, "without an opened source"),
        ({"edits": [change("answer", "No such words", "Another.")]}, "found 0 times in answer"),
    ],
)
def test_an_audit_that_breaks_a_rule_is_refused_and_the_correction_waits(desk, web, reply, why):
    web.replies[ASKED] = wrong()
    desk.audit.replies[ASKED] = reply

    checked = desk.audited(card("q-0001", ASKED))["q-0001"]

    assert why in desk.refused["q-0001"]
    assert (checked.verification, checked.answer, checked.verified_on) == (
        Verification.CORRECTED,
        "The corrected answer.",
        CHECKED_AT.date(),
    )


def test_a_correction_is_audited_once(desk, web):
    web.replies[ASKED] = wrong()
    asked_card = card("q-0001", ASKED)
    desk.audited(asked_card, card("q-0002", "right?"))

    desk.audited(asked_card, card("q-0002", "right?"))

    assert desk.audit.calls == [[ASKED]]


def told(card_id: str, question: str, *posts: str, answer_post_id: str | None = "p1") -> Card:
    occurrences = tuple(asked(post) for post in posts or ("p1",))
    retelling = card(card_id, question, kind=CardKind.BEHAVIOURAL, occurrences=occurrences)
    return retelling.model_copy(update={"answer_post_id": answer_post_id})


def test_an_answer_that_was_said_is_confirmed_with_the_post_as_its_source(desk):
    desk.spoken["p1"] = ["we had a conflict", "i talked to him"]

    checked = desk.retold(told("q-0001", "Tell me about a conflict."))["q-0001"]

    assert (checked.verification, checked.verification_note) == (Verification.CONFIRMED, None)
    assert (checked.sources, checked.verified_on) == ((POST,), RECHECKED_AT.date())
    assert '<transcript recording="1">\nwe had a conflict\ni talked to him\n</transcript>' in desk.recording.requests[0]


def test_what_was_not_said_is_taken_out_and_the_card_says_what(desk):
    question = "Tell me about a conflict."
    desk.recording.replies[question] = {
        "finding": "wrong",
        "reason": "Took out a deadline the candidate never named.",
        "edits": [change("answer", "The answer to:", "An answer to:")],
    }

    checked = desk.retold(told("q-0001", question))["q-0001"]

    assert (checked.verification, checked.answer) == (Verification.CORRECTED, f"An answer to: {question}")
    assert (checked.verification_note, checked.sources) == ("Took out a deadline the candidate never named.", (POST,))


def test_cards_of_one_recording_share_a_call_and_a_question_nobody_answered_gets_every_recording(desk):
    desk.spoken = {"p1": ["first recording"], "p2": ["second recording"]}
    cards = (
        told("q-0001", "First?"),
        told("q-0002", "Second?", "p1", "p2"),
        told("q-0003", "Third?", "p2", "p1", answer_post_id=None).model_copy(update={"answer": NO_ANSWER_GIVEN}),
    )

    checked = desk.retold(*cards)

    assert desk.recording.calls == [["First?", "Second?"], ["Third?"]]
    assert "second recording" not in desk.recording.requests[0]
    assert '<transcript recording="1">\nfirst recording\n</transcript>' in desk.recording.requests[1]
    assert '<transcript recording="2">\nsecond recording\n</transcript>' in desk.recording.requests[1]
    assert checked["q-0002"].sources == (POST,)
    assert checked["q-0003"].sources == ("https://example.test/posts/p2", POST)


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        ({"finding": "wrong", "reason": "Took out a number."}, "a wrong retelling with 0 edits"),
        ({"edits": [change("answer", "The answer to:", "An answer to:")]}, "a confirmed retelling with 1 edits"),
        ({"finding": "disputed", "reason": "Hard to hear."}, "faithful or it is not"),
        (
            {"finding": "wrong", "reason": "", "edits": [change("answer", "The answer to:", "An answer to:")]},
            "without a reason",
        ),
    ],
)
def test_a_check_against_the_recording_that_breaks_a_rule_is_refused(desk, reply, why):
    question = "Tell me about a conflict."
    desk.recording.replies[question] = reply

    checked = desk.retold(told("q-0001", question))["q-0001"]

    assert why in desk.refused["q-0001"]
    assert checked.verification is Verification.UNCHECKED


def test_a_recording_without_a_transcript_leaves_the_card_unchecked(desk):
    desk.spoken["p1"] = []

    checked = desk.retold(told("q-0001", "Tell me about a conflict."))["q-0001"]

    assert "recording p1 has no transcript" in desk.refused["q-0001"]
    assert (checked.verification, desk.recording.calls) == (Verification.UNCHECKED, [])


def test_advice_on_a_question_about_the_person_is_not_applicable_and_nobody_is_asked(desk, web):
    advice = told("q-0001", "Tell me about yourself.", answer_post_id=None)

    desk.review(advice)
    desk.audited(advice)
    checked = desk.retold(advice)["q-0001"]

    assert (checked.verification, checked.verified_on, checked.sources) == (Verification.NOT_APPLICABLE, None, ())
    assert (web.calls, desk.second.calls, desk.audit.calls, desk.recording.calls) == ([], [], [], [])


def test_the_owner_own_stories_are_not_applicable_and_nobody_is_asked(desk, web):
    story = own_note("q-0001", "My conflict?", kind=CardKind.BEHAVIOURAL)
    practice = own_note("q-0002", "How I review code?", kind=CardKind.EXPERIENCE)

    desk.review(story, practice)
    desk.audited(story, practice)
    checked = desk.retold(story, practice)

    assert [found.verification for found in checked.values()] == [Verification.NOT_APPLICABLE] * 2
    assert [(found.verified_on, found.sources) for found in checked.values()] == [(None, ())] * 2
    assert (web.calls, desk.second.calls, desk.audit.calls, desk.recording.calls) == ([], [], [], [])


@pytest.fixture
def base(tmp_path) -> Base:
    return Base(Store(tmp_path / "data"))


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def checks(web) -> Checks:
    return Checks(web)


def test_one_run_takes_every_card_through_the_checks_it_needs_and_a_second_run_asks_nobody(base, model, web, checks):
    base.interview(
        "p1", "2026-05-01", notes=(note(MAP_EN), note(NIL_MAP), note(CHANNEL)), soft=(soft(CONFLICT),), speech="we argued and agreed"
    )
    web.replies[MAP_EN] = wrong()
    web.replies[NIL_MAP] = CANNOT_SETTLE

    run = verify(base, model, checks)

    cards = base.cards()
    assert (run.waiting, run.checked, run.retold, run.reviewed, run.audited) == (3, 3, (1, 1), (1, 1), (1, 1))
    assert [cards[question].verification for question in (MAP_EN, NIL_MAP, CHANNEL, CONFLICT)] == [
        Verification.CORRECTED,
        Verification.CONFIRMED,
        Verification.CONFIRMED,
        Verification.CONFIRMED,
    ]
    assert (checks.review.calls, checks.audit.calls, checks.recording.calls) == ([[NIL_MAP]], [[MAP_EN]], [[CONFLICT]])
    assert "we argued and agreed" in checks.recording.requests[0]
    assert (sorted(stored_reviews(base.store)), sorted(stored_audits(base.store))) == (["q-0002"], ["q-0001"])
    assert (REVIEWS, AUDITS) == ("verification_review", "verification_audit")
    written = base.store.cards_path.read_bytes()
    asked_before = len(checks.second_calls)
    again = verify(base, model, checks, now=LATER)
    assert (again.retold, again.reviewed, again.audited, again.file_rewritten) == ((0, 0), (0, 0), (0, 0), False)
    assert (len(checks.second_calls), base.store.cards_path.read_bytes()) == (asked_before, written)
    assert base.build(model, now=LATER).file_rewritten is False


def test_a_limit_holds_for_every_check(base, model, web, checks):
    questions = (MAP_EN, NIL_MAP, CHANNEL)
    base.interview("p1", "2026-05-01", notes=tuple(note(question) for question in questions))
    for question in questions:
        web.replies[question] = wrong()

    run = verify(base, model, checks, limit=2)

    assert (run.waiting, run.checked, run.audited) == (3, 2, (2, 2))


def test_the_fixes_list_the_corrected_and_the_disputed_notes_of_the_owner_by_page(desk, web):
    web.replies[OWN] = NOTE_IS_WRONG
    web.replies["second?"] = NOTE_IS_WRONG
    web.replies["third?"] = NOTE_IS_WRONG
    desk.second.replies[OWN] = found_wrong(change("answer", "The answer to", "An answer to"))
    desk.second.replies["second?"] = {"finding": "disputed", "reason": "Two vendors disagree.", "source_says": "One says ten."}
    cards = desk.review(own_note(), own_note("q-0002", "second?"), own_note("q-0003", "third?"), card("q-0004", ASKED))

    written = {"page": (("b1", "The answer to the first."), ("b2", "Another line."))}
    fixes = note_fixes(tuple(cards.values()), desk.reviews, {"page": "Go"}, written)

    assert [(fix.card_id, fix.page_title, fix.corrected) for fix in fixes] == [("q-0001", "Go", True), ("q-0002", "Go", False)]
    assert (fixes[0].what_is_wrong, fixes[0].source_says) == ("The note says the old order.", "The spec says the order is not defined.")
    assert fixes[0].replacements == (("The answer to", "An answer to", "https://www.notion.so/page#b1"),)
    assert fixes[0].sources == (BLOG,)
    assert (fixes[0].note_url, fixes[0].question) == ("https://www.notion.so/page#q-0001", OWN)
    assert (fixes[1].what_is_wrong, fixes[1].source_says, fixes[1].replacements) == ("Two vendors disagree.", "One says ten.", ())
    with pytest.raises(ValueError, match="q-0001: no page of the owner is known under page"):
        note_fixes(tuple(cards.values()), desk.reviews, {}, written)


@pytest.mark.parametrize(
    "lines",
    [
        (("b1", "The answer to the first."), ("b2", "The answer to the second.")),
        (("b1", "The answer"), ("b2", "to the first.")),
    ],
)
def test_a_fragment_in_two_blocks_or_across_blocks_links_to_no_single_block(desk, web, lines):
    web.replies[OWN] = NOTE_IS_WRONG
    desk.second.replies[OWN] = found_wrong(change("answer", "The answer to", "An answer to"))
    cards = desk.review(own_note())

    (fixed,) = note_fixes(tuple(cards.values()), desk.reviews, {"page": "Go"}, {"page": lines})

    assert fixed.replacements == (("The answer to", "An answer to", None),)


def test_inline_code_marks_do_not_hide_the_block_of_a_fragment(desk, web):
    web.replies[OWN] = NOTE_IS_WRONG
    desk.second.replies[OWN] = found_wrong(change("answer", "The answer to", "An answer to"))
    cards = desk.review(own_note())

    (fixed,) = note_fixes(tuple(cards.values()), desk.reviews, {"page": "Go"}, {"page": (("b1", "The `answer`  to the first."),)})

    assert fixed.replacements == (("The answer to", "An answer to", "https://www.notion.so/page#b1"),)

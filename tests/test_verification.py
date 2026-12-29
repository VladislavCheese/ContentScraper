import json
import re
from datetime import UTC, date, datetime

import pytest
from test_card_support import CHANNEL, LATER, MAP_EN, MAP_RU, NIL_MAP, NOW, Base, FakeModel, note, soft

from content_scraper.cards import Card, CardKind, Occurrence, Origin, Outcome, Term, Verification, fingerprint, load_cards
from content_scraper.pipeline import (
    AUDITS,
    GOLD_VERDICTS,
    REVIEWS,
    VERDICTS,
    Checkers,
    stored_audits,
    stored_reviews,
    stored_verdicts,
    verify_again,
    verify_cards,
    verify_gold,
)
from content_scraper.stages.extract import ExtractError, web_run_output
from content_scraper.stages.recheck import CardReviewer, CorrectionAuditor, RetellingChecker
from content_scraper.stages.verify import (
    VERIFY_BATCH,
    Audit,
    CardVerifier,
    Finding,
    Review,
    Verdict,
    batches,
    gold_agreement,
    gold_card,
    gold_entries,
    pending,
    pending_retelling,
    repeat_sample,
    report_lines,
    verified,
    waiting_for_audit,
    waiting_for_review,
)
from content_scraper.store import Store

SPEC = "https://go.dev/ref/spec"
BLOG = "https://go.dev/blog/maps"
CHECKED_AT = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
RECHECKED_AT = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
IN_RUSSIAN = "Зависит от версии Go."
CARD = re.compile(r'<card number="(\d+)" kind="\w+" language="\w+" rewrite="(\w+)">\nQuestion: ([^\n]*)\n(.*?)</card>', re.DOTALL)
TERM = re.compile(r"^- ([^:\n]+): (.+)$", re.MULTILINE)
SAME_TERMS = "the terms of the card"


class FakeWeb:
    def __init__(self):
        self.replies: dict[str, dict] = {}
        self.opened: frozenset[str] | None = None
        self.failing: set[str] = set()
        self.dropped: set[str] = set()
        self.calls: list[list[str]] = []
        self.rewrite: dict[str, str] = {}

    def __call__(self, system_prompt: str, schema: dict, request: str, label: str) -> tuple[object, frozenset[str]]:
        listed = CARD.findall(request)
        questions = [question for _, _, question, _ in listed]
        self.calls.append(questions)
        self.rewrite.update({question: rewrite for _, rewrite, question, _ in listed})
        if self.failing & set(questions):
            raise ExtractError(f"{label}: the Claude Code CLI did not finish")
        entries = []
        for number, _, question, rest in listed:
            if question in self.dropped:
                continue
            entry = {"number": int(number), "finding": "confirmed", "reason": "", "sources": [SPEC], "correction": None}
            entry |= self.replies.get(question, {})
            if entry["correction"] is not None and entry["correction"]["terms"] == SAME_TERMS:
                listed_terms = TERM.findall(rest.split("Terms:\n", 1)[1]) if "Terms:\n" in rest else []
                entry["correction"] = entry["correction"] | {
                    "terms": [{"name": name, "explanation": explanation} for name, explanation in listed_terms]
                }
            entries.append(entry)
        cited = frozenset(source.rstrip("/") for entry in entries for source in entry["sources"])
        return {"cards": entries}, cited if self.opened is None else self.opened


LISTED = re.compile(r'<card number="(\d+)" [^>]*>\nQuestion: ([^\n]*)\n')
REVIEWED = {"finding": "confirmed", "reason": "", "source_says": "", "depends_on_version": False, "sources": [SPEC], "edits": []}
AUDITED = {"supported": True, "depends_on_version": False, "version": "", "reason": "", "sources": [SPEC], "edits": []}
RETOLD = {"finding": "confirmed", "reason": "", "edits": []}


class FakeSecond:
    def __init__(self, usual: dict, *, opens_pages: bool = True):
        self.usual = usual
        self.opens_pages = opens_pages
        self.replies: dict[str, dict] = {}
        self.calls: list[list[str]] = []
        self.requests: list[str] = []

    def __call__(self, system_prompt: str, schema: dict, request: str, label: str):
        listed = LISTED.findall(request)
        self.calls.append([question for _, question in listed])
        self.requests.append(request)
        entries = [{"number": int(number)} | self.usual | self.replies.get(question, {}) for number, question in listed]
        if not self.opens_pages:
            return {"cards": entries}
        return {"cards": entries}, frozenset(source.rstrip("/") for entry in entries for source in entry["sources"])


class Checks:
    def __init__(self, web: FakeWeb):
        self.web = web
        self.recording = FakeSecond(RETOLD, opens_pages=False)
        self.review = FakeSecond(REVIEWED)
        self.audit = FakeSecond(AUDITED)

    def checkers(self) -> Checkers:
        return Checkers(
            verifier=CardVerifier(self.web, workers=1, now=lambda: CHECKED_AT),
            retelling=RetellingChecker(self.recording, workers=1, now=lambda: RECHECKED_AT),
            reviewer=CardReviewer(self.review, workers=1, now=lambda: RECHECKED_AT),
            auditor=CorrectionAuditor(self.audit, workers=1, now=lambda: RECHECKED_AT),
        )

    @property
    def second_calls(self) -> list[list[str]]:
        return [*self.recording.calls, *self.review.calls, *self.audit.calls]


def asked(post: str = "p1", outcome: Outcome = Outcome.PASSED) -> Occurrence:
    return Occurrence(
        post_id=post,
        asked_on=date(2026, 5, 1),
        title=f"Interview {post}",
        url=f"https://example.test/posts/{post}",
        company=None,
        stage=None,
        outcome=outcome,
    )


def card(
    card_id: str,
    question: str,
    *,
    origin: Origin = Origin.INTERVIEW,
    kind: CardKind = CardKind.THEORY,
    subtopic: str = "Map",
    occurrences: tuple[Occurrence, ...] | None = None,
    terms: tuple[Term, ...] = (),
) -> Card:
    interview = origin is Origin.INTERVIEW
    return Card(
        id=card_id,
        origin=origin,
        kind=kind,
        topic="Go",
        subtopic=subtopic,
        language="en",
        question=question,
        answer=f"The answer to: {question}",
        answer_post_id=None,
        answer_by_author=None,
        key_points=("first point", "second point"),
        bonus_points=("a bonus point",),
        follow_ups=(),
        common_mistake=None,
        terms=terms,
        verification=Verification.UNCHECKED,
        verification_note=None,
        verified_on=None,
        sources=(),
        occurrences=(occurrences if occurrences is not None else (asked(),)) if interview else (),
        note_url=None if interview else f"https://www.notion.so/page#{card_id}",
        same_as=None,
    )


def correction(answer: str = "The corrected answer.", **changed) -> dict:
    return {
        "answer": answer,
        "key_points": ["first point", "the fixed point"],
        "bonus_points": ["a bonus point"],
        "common_mistake": None,
        "terms": SAME_TERMS,
    } | changed


def wrong(reason: str = "The spec says otherwise.", **changed) -> dict:
    return {"finding": "wrong", "reason": reason, "correction": correction(**changed)}


class Desk:
    def __init__(self, web: FakeWeb):
        self.web = web
        self.verifier = CardVerifier(web, workers=1, now=lambda: CHECKED_AT)
        self.verdicts: dict[str, Verdict] = {}
        self.reviews: dict[str, Review] = {}
        self.audits: dict[str, Audit] = {}
        self.refused: dict[str, str] = {}
        self.second = FakeSecond(REVIEWED)
        self.audit = FakeSecond(AUDITED)
        self.recording = FakeSecond(RETOLD, opens_pages=False)
        self.spoken: dict[str, list[str]] = {}

    def check(self, *cards: Card, flagged: tuple[str, ...] = ()) -> dict[str, Card]:
        checked = self.verifier.check(pending(cards, self.verdicts), flagged, self._keep)
        self.refused = checked.refused
        return self.cards(*cards)

    def review(self, *cards: Card) -> dict[str, Card]:
        self.check(*cards)
        reviewer = CardReviewer(self.second, workers=1, now=lambda: RECHECKED_AT)
        waiting = waiting_for_review(cards, self.verdicts, self.reviews)
        self.refused = reviewer.check(waiting, lambda review: self.reviews.update({review.card_id: review})).refused
        return self.cards(*cards)

    def audited(self, *cards: Card) -> dict[str, Card]:
        self.check(*cards)
        auditor = CorrectionAuditor(self.audit, workers=1, now=lambda: RECHECKED_AT)
        waiting = waiting_for_audit(cards, self.verdicts, self.audits)
        reasons = {found.id: self.verdicts[found.id].reason for found in waiting}
        self.refused = auditor.check(waiting, reasons, lambda audit: self.audits.update({audit.card_id: audit})).refused
        return self.cards(*cards)

    def retold(self, *cards: Card) -> dict[str, Card]:
        checker = RetellingChecker(self.recording, workers=1, now=lambda: RECHECKED_AT)
        waiting = pending_retelling(cards, self.verdicts)
        self.refused = checker.check(waiting, lambda post_id: self.spoken.get(post_id, ["what was said"]), self._keep).refused
        return self.cards(*cards)

    def cards(self, *cards: Card) -> dict[str, Card]:
        return {found.id: found for found in verified(cards, self.verdicts, self.reviews, self.audits)}

    def _keep(self, verdict: Verdict) -> None:
        self.verdicts[verdict.card_id] = verdict


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture
def desk(web) -> Desk:
    return Desk(web)


@pytest.fixture
def checks(web) -> Checks:
    return Checks(web)


@pytest.fixture
def base(tmp_path) -> Base:
    return Base(Store(tmp_path / "data"))


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


def test_a_confirmed_card_names_the_pages_that_were_opened(desk, web):
    web.replies[MAP_EN] = {"sources": [SPEC, BLOG]}

    checked = desk.check(card("q-0001", MAP_EN))["q-0001"]

    assert (checked.verification, checked.sources) == (Verification.CONFIRMED, (SPEC, BLOG))
    assert checked.answer == f"The answer to: {MAP_EN}"
    assert desk.verdicts["q-0001"].fingerprint == fingerprint(card("q-0001", MAP_EN))


def test_a_verdict_without_a_source_is_refused_and_the_rest_of_the_call_is_kept(desk, web):
    web.replies[MAP_EN] = {"sources": []}

    checked = desk.check(card("q-0001", MAP_EN), card("q-0002", NIL_MAP))

    assert checked["q-0001"].verification is Verification.UNCHECKED
    assert checked["q-0002"].verification is Verification.CONFIRMED
    assert list(desk.refused) == ["q-0001"]
    assert "without an opened source" in desk.refused["q-0001"]


def test_a_verdict_that_cites_a_page_it_did_not_open_is_refused(desk, web):
    web.replies[MAP_EN] = {"sources": [BLOG]}
    web.opened = frozenset({SPEC})

    checked = desk.check(card("q-0001", MAP_EN), card("q-0002", NIL_MAP))

    assert (checked["q-0001"].verification, checked["q-0002"].verification) == (Verification.UNCHECKED, Verification.CONFIRMED)
    assert "was not opened" in desk.refused["q-0001"]


def test_a_page_counts_as_opened_whatever_its_anchor_and_trailing_slash(desk, web):
    web.replies[MAP_EN] = {"sources": ["https://go.dev/ref/spec/#Map_types"]}
    web.opened = frozenset({SPEC})

    assert desk.check(card("q-0001", MAP_EN))["q-0001"].verification is Verification.CONFIRMED


def test_a_question_and_answer_site_is_not_a_source(desk, web):
    web.replies[MAP_EN] = {"sources": ["https://stackoverflow.com/questions/1"]}
    web.replies[NIL_MAP] = {"sources": ["https://ru.stackoverflow.com/questions/2"]}

    checked = desk.check(card("q-0001", MAP_EN), card("q-0002", NIL_MAP))

    assert {found.verification for found in checked.values()} == {Verification.UNCHECKED}
    assert all("not a primary source" in why for why in desk.refused.values())


def test_a_wrong_interview_card_is_rewritten_under_the_same_id(desk, web):
    web.replies[MAP_EN] = wrong(common_mistake="People say it is ordered.")
    before = card("q-0001", MAP_EN)

    checked = desk.check(before)["q-0001"]

    assert (checked.id, checked.verification, checked.sources) == ("q-0001", Verification.CORRECTED, (SPEC,))
    assert (checked.answer, checked.key_points) == ("The corrected answer.", ("first point", "the fixed point"))
    assert (checked.bonus_points, checked.common_mistake) == (("a bonus point",), "People say it is ordered.")
    assert fingerprint(checked) != fingerprint(before)
    assert (checked.question, checked.occurrences) == (before.question, before.occurrences)
    assert desk.verdicts["q-0001"].reason == "The spec says otherwise."
    assert (checked.verification_note, checked.verified_on) == ("The spec says otherwise.", CHECKED_AT.date())


def test_a_correction_may_carry_code_in_marks_and_fences(desk, web):
    fenced = "Create it with `make`:\n\n```go\nm := make(map[string]int)\n```"
    web.replies[MAP_EN] = wrong(answer=fenced, key_points=["call `make` first", "the fixed point"])

    checked = desk.check(card("q-0001", MAP_EN))["q-0001"]

    assert (checked.verification, checked.answer, desk.refused) == (Verification.CORRECTED, fenced, {})


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        ({"finding": "wrong", "reason": "It is not.", "correction": None}, "without a correction"),
        ({"finding": "wrong", "reason": "", "correction": correction()}, "without a reason"),
        (wrong(key_points=["one"]), "1 key points"),
        (wrong(key_points=["1", "2", "3", "4", "5"]), "5 key points"),
        (wrong(bonus_points=["1", "2", "3", "4", "5"]), "5 bonus points"),
        (wrong(key_points=["same", "Same"]), "repeated point"),
        (wrong(terms=[{"name": "bucket", "explanation": "a slot"}]), "changes the list of terms"),
        (wrong(answer="Use `make to create it."), "code mark without its pair"),
        (wrong(answer="Create it:\n\n```go\nm := make(map[string]int)\n"), "code mark without its pair"),
        (wrong(key_points=["first point", "call `make"]), "code mark without its pair"),
        (
            wrong(answer=f"The answer to: {MAP_EN}", key_points=["first point", "second point"]),
            "came back unchanged",
        ),
        ({"finding": "confirmed", "correction": correction()}, "not rewritten"),
        ({"finding": "disputed", "reason": "Depends on the version.", "correction": correction()}, "not rewritten"),
        ({"finding": "disputed", "reason": " "}, "without a reason"),
    ],
)
def test_a_verdict_that_breaks_a_rule_is_refused(desk, web, reply, why):
    web.replies[MAP_EN] = reply

    checked = desk.check(card("q-0001", MAP_EN))["q-0001"]

    assert checked == card("q-0001", MAP_EN)
    assert why in desk.refused["q-0001"]


def test_a_wrong_note_of_the_owner_is_never_rewritten_and_becomes_disputed_with_the_reason(desk, web):
    web.replies[MAP_EN] = {"finding": "wrong", "reason": "The spec says a map is unordered.", "correction": None}
    note_card = card("q-0001", MAP_EN, origin=Origin.OWNER_NOTE)

    checked = desk.check(note_card)["q-0001"]

    assert (checked.verification, checked.sources) == (Verification.DISPUTED, (SPEC,))
    assert (checked.verification_note, checked.verified_on) == ("The spec says a map is unordered.", CHECKED_AT.date())
    assert fingerprint(checked) == fingerprint(note_card)
    assert (desk.verdicts["q-0001"].finding, desk.verdicts["q-0001"].reason) == (
        Finding.WRONG,
        "The spec says a map is unordered.",
    )
    assert web.rewrite == {MAP_EN: "no"}


def test_a_confirmed_card_has_the_day_of_the_check_and_no_note(desk, web):
    checked = desk.check(card("q-0001", MAP_EN), card("q-0002", "Tell me about a conflict.", kind=CardKind.BEHAVIOURAL))

    assert (checked["q-0001"].verification_note, checked["q-0001"].verified_on) == (None, CHECKED_AT.date())
    assert (checked["q-0002"].verification_note, checked["q-0002"].verified_on) == (None, None)


def test_a_reason_in_another_language_than_the_card_is_refused(desk, web):
    russian = Card.model_validate(card("q-0001", MAP_EN).model_dump() | {"language": "ru"})
    web.replies[MAP_EN] = {"finding": "disputed", "reason": "It depends on the Go version."}

    assert desk.check(russian)["q-0001"] == russian
    assert "not in the language of the card" in desk.refused["q-0001"]

    web.replies[MAP_EN] = {"finding": "disputed", "reason": IN_RUSSIAN}

    assert desk.check(russian)["q-0001"].verification_note == IN_RUSSIAN


def test_a_rewritten_note_of_the_owner_is_refused(desk, web):
    web.replies[MAP_EN] = wrong()
    note_card = card("q-0001", MAP_EN, origin=Origin.OWNER_NOTE)

    assert desk.check(note_card)["q-0001"] == note_card
    assert "not rewritten" in desk.refused["q-0001"]


def test_a_disputed_card_keeps_its_text_and_says_why_in_one_line(desk, web):
    web.replies[MAP_EN] = {"finding": "disputed", "reason": "It  depends on\nthe Go version."}
    before = card("q-0001", MAP_EN)

    checked = desk.check(before)["q-0001"]

    assert (checked.verification, fingerprint(checked)) == (Verification.DISPUTED, fingerprint(before))
    assert desk.verdicts["q-0001"].reason == "It depends on the Go version."
    assert (checked.verification_note, checked.verified_on) == ("It depends on the Go version.", CHECKED_AT.date())
    assert web.rewrite == {MAP_EN: "yes"}


def test_a_behavioural_card_is_not_checked_against_sources_and_the_other_kinds_are(desk, web):
    told = card("q-0001", "Tell me about a conflict.", kind=CardKind.BEHAVIOURAL).model_copy(update={"answer_post_id": "p1"})
    preferred = card("q-0002", "Do you prefer an ORM?", kind=CardKind.EXPERIENCE)
    drawn = card("q-0003", "Design a URL shortener.", kind=CardKind.DESIGN)
    coded = card("q-0004", "Reverse a linked list.", kind=CardKind.CODE)

    checked = desk.check(told, preferred, drawn, coded)

    assert web.calls == [["Do you prefer an ORM?", "Design a URL shortener.", "Reverse a linked list."]]
    assert checked["q-0001"].verification is Verification.UNCHECKED
    assert [checked[name].verification for name in ("q-0002", "q-0003", "q-0004")] == [Verification.CONFIRMED] * 3


def test_cards_of_one_subtopic_share_a_call_up_to_the_batch_size(desk, web):
    maps = [card(f"q-{number:04}", f"Map question {number}?") for number in range(1, VERIFY_BATCH + 2)]
    channel = card("q-0100", CHANNEL, subtopic="Channels")

    desk.check(*maps, channel)

    assert [len(call) for call in web.calls] == [VERIFY_BATCH, 1, 1]
    assert web.calls[2] == [CHANNEL]


def test_a_card_is_checked_once_until_its_text_changes(desk, web):
    first = card("q-0001", MAP_EN)
    desk.check(first, card("q-0002", NIL_MAP))

    desk.check(first, card("q-0002", NIL_MAP))
    reworded = first.model_copy(update={"answer": "Another answer."})
    again = desk.check(reworded, card("q-0002", NIL_MAP))

    assert web.calls == [[MAP_EN, NIL_MAP], [MAP_EN]]
    assert again["q-0001"].verification is Verification.CONFIRMED
    assert verified([first.model_copy(update={"answer": "A third answer."})], desk.verdicts, {}, {})[0].verification is Verification.UNCHECKED


def test_a_failed_call_leaves_the_other_calls_and_the_next_run_asks_only_for_what_is_missing(desk, web):
    web.failing = {CHANNEL}
    cards = (card("q-0001", MAP_EN), card("q-0002", CHANNEL, subtopic="Channels"), card("q-0003", NIL_MAP))

    checked = desk.check(*cards)

    assert [checked[name].verification for name in ("q-0001", "q-0002", "q-0003")] == [
        Verification.CONFIRMED,
        Verification.UNCHECKED,
        Verification.CONFIRMED,
    ]
    assert list(desk.refused) == ["q-0002"]
    web.failing = set()
    web.calls.clear()
    assert desk.check(*cards)["q-0002"].verification is Verification.CONFIRMED
    assert (web.calls, desk.refused) == ([[CHANNEL]], {})


def test_a_reply_that_misses_a_card_is_refused_whole(desk, web):
    web.dropped = {NIL_MAP}

    checked = desk.check(card("q-0001", MAP_EN), card("q-0002", NIL_MAP))

    assert {found.verification for found in checked.values()} == {Verification.UNCHECKED}
    assert sorted(desk.refused) == ["q-0001", "q-0002"]


def test_the_order_is_lessons_first_then_failed_interviews_then_frequency_then_the_owner_notes():
    failed = Outcome.REJECTED
    cards = [
        card("q-0001", "owner note?", origin=Origin.OWNER_NOTE),
        card("q-0002", "asked once?"),
        card("q-0003", "asked three times?", occurrences=(asked("p1"), asked("p2"), asked("p3")), subtopic="Channels"),
        card("q-0004", "small failed interview?", occurrences=(asked("small", failed),), subtopic="Channels"),
        card("q-0005", "big failed interview one?", occurrences=(asked("big", failed),)),
        card("q-0006", "big failed interview two?", occurrences=(asked("big", failed),), subtopic="Slices"),
        card("q-0007", "failed and passed?", occurrences=(asked("big", failed), asked("p1")), subtopic="Slices"),
        card("q-0008", "a lesson disagrees?", subtopic="Runtime"),
    ]

    order = [[found.id for found in batch] for batch in batches(cards, {"q-0008"})]

    assert order == [["q-0008"], ["q-0005"], ["q-0006"], ["q-0004"], ["q-0003"], ["q-0007"], ["q-0002"], ["q-0001"]]


def test_a_corrected_explanation_of_a_term_reaches_the_other_cards_with_that_term(desk, web):
    bucket = Term(name="bucket", explanation="a slot of eight pairs")
    web.replies[MAP_EN] = wrong(terms=[{"name": "bucket", "explanation": "a group of slots"}])

    checked = desk.check(card("q-0001", MAP_EN, terms=(bucket,)), card("q-0002", NIL_MAP, terms=(bucket,)))

    assert checked["q-0001"].terms == checked["q-0002"].terms == (Term(name="bucket", explanation="a group of slots"),)
    assert checked["q-0002"].verification is Verification.CONFIRMED


def test_a_corrected_explanation_stays_out_of_cards_that_use_the_word_in_another_sense(desk, web):
    of_events = Term(name="snapshot", explanation="the state of an entity saved with its events")
    of_rows = Term(name="snapshot", explanation="the rows a query may see")
    web.replies[MAP_EN] = wrong(terms=[{"name": "snapshot", "explanation": "the state saved at a position of the event stream"}])

    checked = desk.check(
        card("q-0001", MAP_EN, terms=(of_events,)),
        card("q-0002", NIL_MAP, terms=(of_rows,)),
        card("q-0003", CHANNEL, terms=(of_events,)),
    )

    fixed = Term(name="snapshot", explanation="the state saved at a position of the event stream")
    assert (checked["q-0001"].terms, checked["q-0003"].terms) == ((fixed,), (fixed,))
    assert checked["q-0002"].terms == (of_rows,)


def verify(base: Base, model: FakeModel, checks: Checks, *, limit: int | None = None, now: datetime = NOW):
    built = base.build(model, now=now)
    return verify_cards(built, checks.checkers(), base.store, limit, now)


def test_the_verdicts_are_written_to_the_card_file_and_a_second_run_changes_nothing(base, model, web, checks):
    base.interview("p1", "2026-05-01", notes=(note(MAP_EN), note(NIL_MAP)), soft=(soft("How do you handle a conflict?"),))
    web.replies[NIL_MAP] = wrong()

    first = verify(base, model, checks)

    cards = base.cards()
    assert (first.waiting, first.checked, first.refused, first.file_rewritten) == (2, 2, {}, True)
    assert cards[MAP_EN].verification is Verification.CONFIRMED
    assert (cards[NIL_MAP].verification, cards[NIL_MAP].answer) == (Verification.CORRECTED, "The corrected answer.")
    told = cards["How do you handle a conflict?"]
    assert (told.verification, told.sources) == (Verification.CONFIRMED, ("https://example.test/posts/p1",))
    assert (first.retold, first.reviewed, first.audited) == ((1, 1), (0, 0), (1, 1))
    written = base.store.cards_path.read_bytes()
    web.calls.clear()
    asked_before = len(checks.second_calls)
    second = verify(base, model, checks, now=LATER)
    assert (second.waiting, second.checked, second.file_rewritten, web.calls) == (0, 0, False, [])
    assert (second.retold, second.reviewed, second.audited) == ((0, 0), (0, 0), (0, 0))
    assert len(checks.second_calls) == asked_before
    assert base.store.cards_path.read_bytes() == written


def test_rebuilding_the_cards_keeps_the_verdicts(base, model, web, checks):
    base.interview("p1", "2026-05-01", notes=(note(MAP_EN), note(NIL_MAP)))
    web.replies[NIL_MAP] = wrong()
    verify(base, model, checks)

    rebuilt = base.build(model, now=LATER)

    assert rebuilt.file_rewritten is False
    assert base.cards()[NIL_MAP].verification is Verification.CORRECTED
    assert [found.verification for found in rebuilt.unverified] == [Verification.UNCHECKED] * 2


def test_a_card_rewritten_by_a_new_interview_waits_for_a_check_again(base, model, web, checks):
    base.interview("p1", "2026-05-01", notes=(note(MAP_EN), note(NIL_MAP)))
    verify(base, model, checks)
    base.interview("p2", "2026-06-01", notes=(note(MAP_RU),))

    rebuilt = base.build(model, now=LATER)

    by_id = base.by_id()
    assert rebuilt.file_rewritten is True
    assert (by_id["q-0001"].verification, by_id["q-0001"].sources) == (Verification.UNCHECKED, ())
    assert by_id["q-0002"].verification is Verification.CONFIRMED
    web.calls.clear()
    assert verify(base, model, checks, now=LATER).checked == 1
    assert len(web.calls) == 1 and len(web.calls[0]) == 1
    assert base.by_id()["q-0001"].verification is Verification.CONFIRMED


def test_a_limit_checks_the_first_cards_in_order_and_leaves_the_rest_waiting(base, model, web, checks):
    base.interview("p1", "2026-05-01", notes=(note(MAP_EN), note(NIL_MAP), note(CHANNEL)))

    run = verify(base, model, checks, limit=2)

    assert (run.waiting, run.checked) == (3, 2)
    assert sum(found.verification is Verification.UNCHECKED for found in base.cards().values()) == 1


def test_cards_a_lesson_disagrees_with_are_read_from_the_lesson_files(base):
    lessons = base.store.cards_path.parent / "study" / "lessons"
    lessons.mkdir(parents=True)
    agreeing = {"covers": [{"card_id": "q-0001", "fingerprint": "f"}], "disagreements": []}
    disagreeing = {
        "covers": [{"card_id": "q-0002", "fingerprint": "f"}, {"card_id": "q-0003", "fingerprint": "f"}],
        "disagreements": ["The card names the wrong default."],
    }
    (lessons / "a.json").write_text(json.dumps(agreeing), encoding="utf-8")
    (lessons / "b.json").write_text(json.dumps(disagreeing), encoding="utf-8")

    assert base.store.cards_lessons_disagree_with() == frozenset({"q-0002", "q-0003"})


def test_without_lesson_files_no_card_is_put_first(base):
    assert base.store.cards_lessons_disagree_with() == frozenset()


def test_the_gold_set_has_forty_cards_and_ten_of_them_are_altered_to_be_wrong():
    entries = gold_entries()

    assert len(entries) == 40
    assert sum(entry.altered for entry in entries) == 10
    assert all(entry.expected is Verification.CORRECTED for entry in entries if entry.altered)
    assert {entry.expected for entry in entries} == {Verification.CONFIRMED, Verification.CORRECTED, Verification.DISPUTED}
    assert all(gold_card(entry).id == entry.id for entry in entries)


def test_the_gold_run_reports_how_many_verdicts_agree(base, web):
    entries = gold_entries()
    for entry in entries:
        if entry.expected is Verification.CORRECTED:
            web.replies[entry.question] = wrong(reason=IN_RUSSIAN)
        if entry.expected is Verification.DISPUTED:
            web.replies[entry.question] = {"finding": "disputed", "reason": IN_RUSSIAN}
    missed_wrong = next(entry for entry in entries if entry.altered)
    missed_right = next(entry for entry in entries if entry.expected is Verification.CONFIRMED)
    web.replies[missed_wrong.question] = {}
    web.replies[missed_right.question] = {"finding": "disputed", "reason": IN_RUSSIAN}
    verifier = CardVerifier(web, workers=1, now=lambda: CHECKED_AT)

    agreement, refused = verify_gold(verifier, base.store)

    assert (agreement.checked, agreement.agreed, refused) == (40, 38, {})
    assert (agreement.altered_caught, agreement.altered_checked) == (9, 10)
    assert set(agreement.misses) == {
        (missed_wrong.id, Verification.CORRECTED, Verification.CONFIRMED),
        (missed_right.id, Verification.CONFIRMED, Verification.DISPUTED),
    }
    calls = verifier.model_calls
    assert verify_gold(verifier, base.store)[0] == agreement
    assert verifier.model_calls == calls
    assert gold_agreement(entries, stored_verdicts(base.store, GOLD_VERDICTS)) == agreement


def test_the_repeat_run_checks_the_same_cards_again_and_counts_the_verdicts_that_differ(base, model, web, checks):
    questions = [f"Map question {number}?" for number in range(1, 9)]
    base.interview("p1", "2026-05-01", notes=tuple(note(question) for question in questions))
    verify(base, model, checks)
    built = base.build(model)
    sample = repeat_sample(built.unverified, stored_verdicts(base.store, VERDICTS), 4)
    web.replies[sample[0].question] = {"finding": "disputed", "reason": "It depends."}
    web.calls.clear()
    verifier = CardVerifier(web, workers=1, now=lambda: CHECKED_AT)

    repeated = verify_again(built, verifier, base.store, 4)

    assert sorted(question for call in web.calls for question in call) == sorted(found.question for found in sample)
    assert (repeated.compared, repeated.differing) == (4, ((sample[0].id, "confirmed", "disputed"),))
    assert stored_verdicts(base.store, VERDICTS)[sample[0].id].finding is Finding.CONFIRMED
    assert base.cards()[sample[0].question].verification is Verification.CONFIRMED
    assert verify_again(built, verifier, base.store, 4) == repeated
    assert verifier.model_calls == 1


def test_the_repeat_run_needs_enough_checked_cards(base, model, web, checks):
    base.interview("p1", "2026-05-01", notes=(note(MAP_EN),))
    verify(base, model, checks)

    with pytest.raises(ValueError, match="1 cards have a verdict"):
        verify_again(base.build(model), CardVerifier(web, workers=1, now=lambda: CHECKED_AT), base.store, 2)


def test_the_report_counts_verdicts_by_origin_and_topic_and_lists_what_was_wrong(desk, web):
    web.replies[MAP_EN] = wrong(reason="A map is unordered.")
    web.replies[NIL_MAP] = {"finding": "disputed", "reason": "It depends on the version."}
    web.replies["owner?"] = {"finding": "wrong", "reason": "The note is out of date.", "correction": None}
    checked = desk.check(
        card("q-0001", MAP_EN),
        card("q-0002", NIL_MAP),
        card("q-0003", CHANNEL),
        card("q-0004", "owner?", origin=Origin.OWNER_NOTE),
        card("q-0005", "Tell me about a conflict.", kind=CardKind.BEHAVIOURAL).model_copy(update={"answer_post_id": "p1"}),
    )

    lines = report_lines(tuple(checked.values()))

    assert lines == [
        "verification of 5 cards: unchecked 1, confirmed 1, corrected 1, disputed 2, not_applicable 0",
        "unchecked: 0 wait for a check against sources, 1 for a check against the recording",
        "interview: unchecked 1, confirmed 1, corrected 1, disputed 1, not_applicable 0",
        "  Go: unchecked 1, confirmed 1, corrected 1, disputed 1, not_applicable 0",
        "owner_note: unchecked 0, confirmed 0, corrected 0, disputed 1, not_applicable 0",
        "  Go: unchecked 0, confirmed 0, corrected 0, disputed 1, not_applicable 0",
        "corrected: 1",
        f"  q-0001 [Go] {MAP_EN} — A map is unordered.",
        "disputed: 2",
        f"  q-0002 [Go] {NIL_MAP} — It depends on the version.",
        "  q-0004 [Go] owner? — The note is out of date.",
    ]


def fetch(tool_id: str, url: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool_id, "name": "WebFetch", "input": {"url": url}}]}}


def fetched(tool_id: str, *, failed: bool = False) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "is_error": failed}]}}


def test_only_pages_that_were_fetched_without_an_error_count_as_opened():
    events = [
        {"type": "system", "subtype": "init"},
        fetch("t1", "https://go.dev/ref/spec#Map_types"),
        fetched("t1"),
        fetch("t2", "https://go.dev/blog/maps"),
        fetched("t2", failed=True),
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t3", "name": "WebSearch", "input": {"query": "go"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t3"}]}},
        {"type": "user", "message": {"content": "plain text"}},
        {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"cards": []}},
    ]

    assert web_run_output(events, "label") == ({"cards": []}, frozenset({"https://go.dev/ref/spec"}))


@pytest.mark.parametrize(
    ("last", "why"),
    [
        (None, "printed no result"),
        ({"type": "result", "subtype": "error_max_turns", "is_error": True, "result": "stopped"}, "run failed"),
        ({"type": "result", "subtype": "success", "is_error": False, "result": "text"}, "no structured output"),
    ],
)
def test_a_web_run_without_a_structured_result_is_an_error(last, why):
    with pytest.raises(ExtractError, match=why):
        web_run_output([event for event in (fetch("t1", SPEC), fetched("t1"), last) if event is not None], "label")

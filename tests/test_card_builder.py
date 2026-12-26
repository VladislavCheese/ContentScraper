import re
from datetime import UTC, date, datetime

import pytest

from content_scraper.cards import CardKind, Outcome, Verification, load_cards
from content_scraper.models import (
    CatalogEntry,
    FetchedPost,
    Note,
    RegistryRow,
    SoftAnswer,
    Status,
    Transcript,
    TranscriptSegment,
)
from content_scraper.pipeline import build_cards
from content_scraper.stages import card_prompts as prompts
from content_scraper.stages.cards import CardBuilder, interview_outcome, language_of, title_outcome
from content_scraper.stages.extract import ExtractError
from content_scraper.store import Store

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
SOURCE = "fake"
MAP_RU = "Как устроена map в Go?"
MAP_EN = "How is a map implemented in Go?"
NIL_MAP = "What happens when you write to a nil map?"
CONFLICT = "How do you handle a conflict?"
CONFLICT_AGAIN = "Tell me about a conflict with a colleague."
SAME = {MAP_RU: "map", MAP_EN: "map", CONFLICT: "conflict", CONFLICT_AGAIN: "conflict"}


class FakeModel:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.same = dict(SAME)
        self.facts: dict[str, dict] = {}
        self.follow_ups: dict[str, list[str]] = {}
        self.said: dict[str, tuple[str | None, str | None]] = {}
        self.mistake_without_correction = False
        self.answers_one_card_of_a_batch = False
        self.fail_on: str | None = None

    def asked(self, prompt: str) -> list[str]:
        return [request for name, request in self.calls if name == prompt]

    def __call__(self, system_prompt: str, schema: dict, request: str, label: str) -> object:
        name = {
            prompts.FACTS_PROMPT: "facts",
            prompts.DETAILS_PROMPT: "details",
            prompts.GROUPS_PROMPT: "groups",
            prompts.SINGLE_PROMPT: "single",
            prompts.MERGED_PROMPT: "merged",
            prompts.BEHAVIOURAL_PROMPT: "behavioural",
        }[system_prompt]
        if name == self.fail_on:
            raise ExtractError(f"{label}: the model is down")
        self.calls.append((name, request))
        return getattr(self, f"_{name}")(request)

    def _facts(self, request: str) -> dict:
        posts = []
        for number, title in re.findall(r'<post number="(\d+)">\nTitle: (.*)\n', request):
            told = {"company": None, "stage": "technical", "outcome": "unknown", "candidate": "author"}
            posts.append({"number": int(number), **told, **self.facts.get(title, {})})
        return {"posts": posts}

    def _details(self, request: str) -> dict:
        technical = re.search(r"<technical_questions>\n(.*?)\n?</technical_questions>", request, re.S).group(1)
        return {
            "technical": [
                {"number": int(number), "follow_ups": self.follow_ups.get(question, [])}
                for number, question in re.findall(r"^(\d+)\. (.*)$", technical, re.M)
            ],
            "behavioural": [
                {
                    "number": int(number),
                    "found": True,
                    "answer": self.said.get(question, (f"I said something about: {question}", None))[0],
                    "missing": self.said.get(question, (None, None))[1],
                    "follow_ups": self.follow_ups.get(question, []),
                }
                for number, question in re.findall(r'<question number="(\d+)">\nQuestion: (.*)\n', request)
            ],
        }

    def _groups(self, request: str) -> dict:
        numbers_by_meaning: dict[str, list[int]] = {}
        for number, question in re.findall(r"^(\d+)\. (?:\[.*?\] )?(.*)$", request, re.M):
            numbers_by_meaning.setdefault(self.same.get(question, question), []).append(int(number))
        return {"groups": [numbers for numbers in numbers_by_meaning.values() if len(numbers) > 1]}

    def _technical_fields(self, section: str) -> dict:
        offered = re.search(r"<follow_ups>\n(.*?)\n</follow_ups>", section, re.S)
        has_correction = "\nCorrection: " in section
        return {
            "kind": "theory",
            "subtopic": "Map" if "Topic: Go" in section else None,
            "key_points": ["first point", "second point", "third point"],
            "follow_ups": list(range(1, len(offered.group(1).splitlines()) + 1)) if offered else [],
            "common_mistake": "A wrong belief." if has_correction or self.mistake_without_correction else None,
            "terms": [{"name": "bucket", "explanation": "A group of slots."}],
        }

    def _single(self, request: str) -> dict:
        cards = [
            {"number": int(number), **self._technical_fields(section)}
            for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S)
        ]
        return {"cards": cards[:1] if self.answers_one_card_of_a_batch else cards}

    def _merged(self, request: str) -> dict:
        cards = []
        for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S):
            language = re.search(r"Language of the card: (\w+)", section).group(1)
            cards.append(
                {
                    "number": int(number),
                    "question": f"Merged question in {language}?",
                    "answer": "One answer for all the notes.",
                    "contradiction": "The notes disagree on the bucket size." if "DISAGREES" in section else None,
                    **self._technical_fields(section),
                }
            )
        return {"cards": cards}

    def _behavioural(self, request: str) -> dict:
        cards = []
        for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S):
            eligible = re.findall(r'<answer number="(\d+)" candidate="\w+" eligible="yes">', section)
            cards.append(
                {
                    "number": int(number),
                    "question": re.search(r"Question: (.*)", section).group(1),
                    "base": int(eligible[-1]) if eligible else None,
                    "subtopic": "Conflict and disagreement",
                    "key_points": ["names one real case", "says what they did", "gives the outcome"],
                    "follow_ups": [],
                    "common_mistake": "No result." if "\nMissing: " in section else None,
                }
            )
        return {"cards": cards}


class Base:
    def __init__(self, store: Store):
        self.store = store
        self.rows: list[RegistryRow] = []

    def interview(
        self,
        slug: str,
        day: str,
        *,
        title: str | None = None,
        notes: tuple[Note, ...] = (),
        soft: tuple[SoftAnswer, ...] = (),
        text: str = "A post.",
    ) -> None:
        entry = CatalogEntry(
            source=SOURCE,
            external_id=slug,
            title=title or f"Interview {slug}",
            published_on=date.fromisoformat(day),
            tags=("интервью",),
            url=f"https://example.test/posts/{slug}",
            access_level="member",
        )
        self.store.save_post(
            SOURCE,
            FetchedPost(
                external_id=slug,
                title=entry.title,
                has_access=True,
                text=text,
                media=(),
                signed_query="",
                skipped_block_types=(),
            ),
        )
        self.store.save_transcripts(
            SOURCE, slug, (Transcript(media_id="v", language="en", segments=(TranscriptSegment(0.0, 1.0, "speech"),)),)
        )
        if notes:
            self.store.save_notes(SOURCE, slug, notes)
        if soft:
            self.store.save_soft_answers(SOURCE, slug, soft)
        self.rows = [row for row in self.rows if row.entry.external_id != slug]
        self.rows.append(RegistryRow(entry=entry, status=Status.PUBLISHED, media_count=1, text_chars=len(text)))

    def build(self, model: FakeModel, *, regroup: bool = False, now: datetime = NOW):
        return build_cards(self.rows, CardBuilder(model, self.store, workers=1), self.store, regroup, now)

    def cards(self):
        return {card.question: card for card in load_cards(self.store.cards_path).cards}


def note(question: str, topic: str = "Go", answer: str = "The answer.", correction: str | None = None) -> Note:
    return Note(topic=topic, question=question, answer=answer, correction=correction)


def soft(question: str) -> SoftAnswer:
    return SoftAnswer(question=question, answer="A recorded answer.", advice=None)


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

    base.interview("beta", "2026-04-10", notes=(note(MAP_EN), note("What is a channel in Go?")))
    run = base.build(model)

    after = {card.id: card for card in load_cards(base.store.cards_path).cards}
    assert run.new_ids == ("q-0003",)
    assert after["q-0002"] == before["q-0002"]
    assert [occurrence.post_id for occurrence in after["q-0001"].occurrences] == ["alpha", "beta"]
    assert after["q-0003"].question == "What is a channel in Go?"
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


def test_the_interview_facts_reach_every_occurrence(base, model):
    title = "Собес в Ехnеss (пройдено ✅)"
    model.facts[title] = {"company": "Exness", "stage": "system design", "outcome": "rejected"}
    base.interview("alpha", "2026-03-10", title=title, notes=(note(NIL_MAP),))

    base.build(model)

    (occurrence,) = base.cards()[NIL_MAP].occurrences
    assert (occurrence.company, occurrence.stage, occurrence.outcome) == ("Exness", "system design", Outcome.REJECTED)
    assert occurrence.asked_on == date(2026, 3, 10)
    assert occurrence.url == "https://example.test/posts/alpha"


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
        notes=(note(NIL_MAP, correction="Said that the write returns an error."), note("What is a channel in Go?")),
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
    assert cards["What is a channel in Go?"].common_mistake is None


def test_a_batch_answered_in_part_keeps_what_was_answered(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP), note("What is a channel in Go?")))
    model.answers_one_card_of_a_batch = True

    with pytest.raises(ExtractError, match="no entry in the model reply"):
        base.build(model)

    model.answers_one_card_of_a_batch = False
    model.calls.clear()
    base.build(model)

    (single_request,) = model.asked("single")
    assert NIL_MAP not in single_request and "What is a channel in Go?" in single_request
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

    assert [name for name, _ in model.calls[finished:]] == ["merged"]
    assert {card.id for card in load_cards(base.store.cards_path).cards} == {"q-0001", "q-0002"}


def test_a_behavioural_card_carries_one_candidate_answer_word_for_word(base, model):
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
    assert card.key_points == ("names one real case", "says what they did", "gives the outcome")


def test_behavioural_and_technical_questions_never_share_a_card(base, model):
    model.same = {NIL_MAP: "one", CONFLICT: "one"}
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),), soft=(soft(CONFLICT),))

    base.build(model)

    assert len(load_cards(base.store.cards_path).cards) == 2
    assert model.asked("groups") == []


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

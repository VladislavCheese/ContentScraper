import itertools
import re

import httpx
import pytest
from test_card_support import LATER, NIL_MAP, Base, FakeModel, note
from test_verification import card as built_card

from content_scraper.cards import CardKind, Origin, Verification, load_cards
from content_scraper.pipeline import pointing_at_the_same_question
from content_scraper.stages import card_prompts as prompts
from content_scraper.stages.extract import ExtractError
from content_scraper.stages.owner_notes import (
    OwnerBlock,
    OwnerNotesReader,
    OwnerPage,
    note_url,
    rendered,
    sections,
)
from content_scraper.stages.publish_notion import SECTION_TITLE, NotionUnreachable
from content_scraper.stages.publish_fixes import PAGE_TITLE as GENERATED_FIXES_PAGE_TITLE
from content_scraper.stages.publish_soft import PAGE_TITLE as GENERATED_SOFT_PAGE_TITLE
from content_scraper.store import Store

TOKEN = "synthetic-integration-token"
ROOT = "root-page"
SOFT = "soft-page"
KOTLIN = "Kotlin"
KAFKA = "Kafka / брокеры / Event-driven"
GO = "Go"
COROUTINES = "Coroutines"
WHAT_IS_A_COROUTINE = "Что такое корутина?"
LAUNCH_OR_ASYNC = "Чем launch отличается от async?"

_numbers = itertools.count(1)


def block(kind: str, text: str = "", *, bold: bool = False, children: tuple[OwnerBlock, ...] = (), block_id: str | None = None):
    return OwnerBlock(
        id=block_id or f"block-{next(_numbers)}",
        kind=kind,
        text=text,
        bold=bold,
        code_language="kotlin" if kind == "code" else None,
        children=children,
    )


def asking(text: str, block_id: str | None = None) -> OwnerBlock:
    return block("paragraph", text, bold=True, block_id=block_id)


def page(title: str, *blocks: OwnerBlock, topic: str | None = None, page_id: str | None = None) -> OwnerPage:
    return OwnerPage(
        page_id=page_id or f"page-{title}",
        title=title,
        topic=topic or title,
        last_edited_time="2026-12-27T10:00:00.000Z",
        blocks=blocks,
    )


def kotlin_page(*blocks: OwnerBlock) -> OwnerPage:
    return page(KOTLIN, block("heading_2", COROUTINES), *blocks)


@pytest.fixture
def base(tmp_path) -> Base:
    return Base(Store(tmp_path / "data"))


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


def test_a_note_of_the_owner_becomes_a_card_that_keeps_the_owner_wording(base, model):
    base.pages = [
        kotlin_page(
            asking(WHAT_IS_A_COROUTINE, block_id="asked"),
            block("paragraph", "Это вычисление, которое можно приостановить."),
            block("bulleted_list_item", "не блокирует поток"),
            block("bulleted_list_item", "стоит дёшево"),
            block("code", "launch { delay(1) }"),
        )
    ]

    run = base.build(model)

    (card,) = load_cards(base.store.cards_path).cards
    assert (card.id, card.origin, card.kind) == ("q-0001", Origin.OWNER_NOTE, CardKind.THEORY)
    assert (card.topic, card.subtopic, card.language) == (KOTLIN, COROUTINES, "ru")
    assert card.question == WHAT_IS_A_COROUTINE
    assert card.answer == (
        "Это вычисление, которое можно приостановить.\n\n"
        "- не блокирует поток\n- стоит дёшево\n\n"
        "```kotlin\nlaunch { delay(1) }\n```"
    )
    assert card.key_points == ("first owner point", "second owner point")
    assert card.note_url == note_url("page-Kotlin", "asked") == "https://www.notion.so/pageKotlin#asked"
    assert (card.occurrences, card.verification, card.sources) == ((), Verification.UNCHECKED, ())
    assert (card.answer_post_id, card.answer_by_author, card.common_mistake, card.follow_ups) == (None, None, None, ())
    assert (run.owner_cards, run.skipped_blocks, run.pairs) == ({KOTLIN: 1}, {KOTLIN: 0}, ())


def test_free_text_that_is_not_a_question_with_an_answer_is_skipped_and_counted(base, model):
    base.pages = [
        kotlin_page(
            block("paragraph", "Перечитать перед собесом."),
            asking(WHAT_IS_A_COROUTINE),
            block("paragraph", "Приостанавливаемое вычисление."),
            asking("Вопрос без ответа"),
        ),
        page(KAFKA, block("paragraph", "Здесь пока пусто.")),
    ]

    run = base.build(model)

    assert [card.question for card in load_cards(base.store.cards_path).cards] == [WHAT_IS_A_COROUTINE]
    assert run.owner_cards == {KOTLIN: 1}
    assert run.skipped_blocks == {KOTLIN: 2, KAFKA: 1}


def test_an_answer_written_in_the_asking_block_itself_is_taken_from_there(base, model):
    nested = block(
        "bulleted_list_item",
        "Почему ищешь работу?",
        children=(block("bulleted_list_item", "Сказать про обстоятельства", children=(block("paragraph", "Ушёл продукт."),)),),
    )
    base.pages = [
        page(
            "Soft Skills",
            block("heading_3", "Однозначные ответы"),
            block("bulleted_list_item", "Как начал программировать? - Увлёкся в университете."),
            block("bulleted_list_item", "На какой грейд себя оцениваешь - Senior."),
            nested,
            topic=prompts.BEHAVIOURAL_TOPIC,
        )
    ]
    model.owner_fields["Почему ищешь работу?"] = {"kind": "behavioural"}
    model.owner_fields["На какой грейд себя оцениваешь"] = {"question": "На какой грейд себя оцениваешь?"}

    base.build(model)

    cards = base.cards()
    assert cards["Как начал программировать?"].answer == "Увлёкся в университете."
    assert cards["На какой грейд себя оцениваешь?"].answer == "Senior."
    assert cards["Почему ищешь работу?"].answer == "- Сказать про обстоятельства\n  - Ушёл продукт."
    assert cards["Почему ищешь работу?"].kind is CardKind.BEHAVIOURAL
    assert cards["Почему ищешь работу?"].topic == prompts.BEHAVIOURAL_TOPIC
    assert cards["Почему ищешь работу?"].subtopic == prompts.SUBTOPICS[prompts.BEHAVIOURAL_TOPIC][0]


def test_a_nested_page_belongs_to_the_topic_of_its_top_page(base, model):
    base.pages = [
        kotlin_page(asking(WHAT_IS_A_COROUTINE), block("paragraph", "Приостанавливаемое вычисление.")),
        page(
            "Coroutines: разбор",
            block("heading_2", "Structured concurrency"),
            asking(LAUNCH_OR_ASYNC),
            block("paragraph", "async возвращает Deferred."),
            topic=KOTLIN,
        ),
    ]

    run = base.build(model)

    assert {(card.topic, card.subtopic) for card in load_cards(base.store.cards_path).cards} == {(KOTLIN, COROUTINES)}
    outline = {item.topic: item.subtopics for item in load_cards(base.store.cards_path).outline}
    assert outline[KOTLIN] == (COROUTINES,)
    assert run.owner_cards == {KOTLIN: 1, "Coroutines: разбор": 1}


def test_a_note_and_an_interview_card_on_one_question_stay_two_cards_and_are_counted(base, model):
    base.interview("alpha", "2026-03-10", notes=(note(NIL_MAP),))
    base.pages = [
        page(GO, asking("Что будет при записи в nil map?"), block("paragraph", "Будет panic.")),
    ]
    model.same_cards = {NIL_MAP: "nil map", "Что будет при записи в nil map?": "nil map"}

    run = base.build(model)

    cards = base.by_id()
    assert {identifier: card.origin for identifier, card in cards.items()} == {
        "q-0001": Origin.INTERVIEW,
        "q-0002": Origin.OWNER_NOTE,
    }
    assert run.pairs == (("q-0002", "q-0001"),)
    assert (cards["q-0002"].same_as, cards["q-0001"].same_as) == ("q-0001", None)
    assert (run.retired_ids, load_cards(base.store.cards_path).retired) == ((), ())


def test_a_note_that_repeats_two_interview_cards_stops_the_build():
    cards = (
        built_card("q-0001", NIL_MAP),
        built_card("q-0002", "What does a read from a nil map give?"),
        built_card("q-0003", "Что будет при записи в nil map?", origin=Origin.OWNER_NOTE),
    )

    assert pointing_at_the_same_question(cards, (("q-0003", "q-0002"),))[2].same_as == "q-0002"
    with pytest.raises(ValueError, match="q-0003 repeats two interview cards: q-0001 and q-0002"):
        pointing_at_the_same_question(cards, (("q-0003", "q-0001"), ("q-0003", "q-0002")))


def test_notes_alone_are_not_compared_with_one_another(base, model):
    base.pages = [
        kotlin_page(
            asking(WHAT_IS_A_COROUTINE),
            block("paragraph", "Приостанавливаемое вычисление."),
            asking(LAUNCH_OR_ASYNC),
            block("paragraph", "async возвращает Deferred."),
        )
    ]

    base.build(model)

    assert model.asked("duplicates") == []


def test_a_note_keeps_its_id_when_its_block_is_made_anew_or_its_question_is_reworded(base, model):
    def notes(first_id: str, first_question: str, *more: OwnerBlock) -> list[OwnerPage]:
        return [
            kotlin_page(asking(first_question, block_id=first_id), block("paragraph", "Приостанавливаемое вычисление."), *more)
        ]

    second = (asking(LAUNCH_OR_ASYNC, block_id="second"), block("paragraph", "async возвращает Deferred."))
    base.pages = notes("first", WHAT_IS_A_COROUTINE, *second)
    base.build(model)
    assert {card.id: card.question for card in base.by_id().values()} == {
        "q-0001": WHAT_IS_A_COROUTINE,
        "q-0002": LAUNCH_OR_ASYNC,
    }

    base.pages = notes("made-anew", WHAT_IS_A_COROUTINE, *second)
    remade = base.build(model)
    assert (remade.new_ids, remade.retired_ids) == ((), ())
    assert base.by_id()["q-0001"].note_url.endswith("#madeanew")

    base.pages = notes("made-anew", "Что такое корутина в Kotlin?", *second)
    reworded = base.build(model)
    assert (reworded.new_ids, reworded.retired_ids) == ((), ())
    assert base.by_id()["q-0001"].question == "Что такое корутина в Kotlin?"

    base.pages = notes("made-anew", "Что такое корутина в Kotlin?")
    removed = base.build(model)
    assert (removed.new_ids, removed.retired_ids) == ((), ("q-0002",))
    assert load_cards(base.store.cards_path).retired == ()


def test_unchanged_notes_cost_no_model_calls_and_a_changed_section_is_asked_alone(base, model):
    go = page(GO, asking("Что такое горутина?"), block("paragraph", "Лёгкий поток под управлением runtime."))
    base.pages = [kotlin_page(asking(WHAT_IS_A_COROUTINE), block("paragraph", "Приостанавливаемое вычисление.")), go]
    base.build(model)
    first = base.store.cards_path.read_bytes()
    asked = len(model.calls)
    asked_about_notes = len(model.asked("owner"))

    again = base.build(model, now=LATER)
    assert len(model.calls) == asked
    assert (again.file_rewritten, base.store.cards_path.read_bytes()) == (False, first)

    base.pages = [kotlin_page(asking(WHAT_IS_A_COROUTINE), block("paragraph", "Вычисление, которое умеет ждать.")), go]
    base.build(model, now=LATER)
    (request,) = model.asked("owner")[asked_about_notes:]
    assert "умеет ждать" in request and "горутина" not in request
    assert base.cards()[WHAT_IS_A_COROUTINE].answer == "Вычисление, которое умеет ждать."


def test_long_sections_are_not_sent_in_one_request(base, model, monkeypatch):
    monkeypatch.setattr("content_scraper.stages.cards.OWNER_BATCH_CHARS", 400)
    base.pages = [
        page(
            KOTLIN,
            *(
                item
                for number in range(3)
                for item in (
                    block("heading_2", f"Раздел {number}"),
                    asking(f"Вопрос {number}?"),
                    block("paragraph", "Ответ. " * 30),
                )
            ),
        )
    ]

    base.build(model)

    assert len(model.asked("owner")) == 3
    assert len(load_cards(base.store.cards_path).cards) == 3


def test_notes_whose_blocks_overlap_are_refused(base, model):
    base.pages = [
        kotlin_page(
            asking(WHAT_IS_A_COROUTINE),
            block("paragraph", "Приостанавливаемое вычисление."),
            asking(LAUNCH_OR_ASYNC),
            block("paragraph", "async возвращает Deferred."),
        )
    ]
    model.owner_fields[WHAT_IS_A_COROUTINE] = {"answer_to": 4}

    with pytest.raises(ExtractError, match="do not follow the notes before it"):
        base.build(model)


def test_a_page_is_cut_into_sections_at_its_highest_headings():
    cut = sections(
        page(
            KOTLIN,
            block("paragraph", "Вступление."),
            block("heading_2", "Coroutines", block_id="h-coroutines"),
            block("heading_3", "Механика"),
            block("paragraph", "Про suspend."),
            block("heading_2", "Пустой раздел"),
            block("divider"),
            block("heading_2", "Flow", block_id="h-flow"),
            block("paragraph", "Про Flow."),
        )
    )

    assert [[item.text for item in section.blocks] for section in cut] == [
        ["Вступление."],
        ["Coroutines", "Механика", "Про suspend."],
        ["Flow", "Про Flow."],
    ]
    assert [section.key for section in cut][1:] == ["page-Kotlin:h-coroutines", "page-Kotlin:h-flow"]


def test_blocks_are_rendered_in_the_layout_of_a_card_answer():
    text = rendered(
        (
            block("paragraph", "Первый абзац."),
            block("numbered_list_item", "шаг один", children=(block("paragraph", "подробность"),)),
            block("numbered_list_item", "шаг два"),
            block("toggle", "Свёрнутое", children=(block("paragraph", "внутри"),)),
            block("divider"),
            block("code", "val a = 1\n"),
        )
    )

    assert text == "Первый абзац.\n\n- шаг один\n  - подробность\n- шаг два\n\nСвёрнутое\n\nвнутри\n\n```kotlin\nval a = 1\n```"


class FakeNotion:
    def __init__(self):
        self.edited: dict[str, str] = {}
        self.titles: dict[str, str] = {}
        self.children: dict[str, list[dict]] = {}
        self.requests: list[tuple[str, str]] = []
        self.page_size = 100

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._respond)

    def has_page(self, page_id: str, title: str, *blocks: dict, edited: str = "2026-12-27T10:00:00.000Z") -> dict:
        self.edited[page_id] = edited
        self.titles[page_id] = title
        self.children[page_id] = list(blocks)
        return {"id": page_id, "type": "child_page", "has_children": True, "child_page": {"title": title}}

    def has(self, kind: str, text: str = "", *children: dict, bold: bool = False, code: bool = False) -> dict:
        block_id = f"block-{next(_numbers)}"
        self.children[block_id] = list(children)
        styles = {"bold": bold, "code": code}
        body = {"rich_text": [{"plain_text": text, "annotations": styles}]} if kind != "divider" else {}
        if kind == "code":
            body["language"] = "kotlin"
        return {"id": block_id, "type": kind, "has_children": bool(children), kind: body}

    def fetched_children_of(self) -> list[str]:
        return [path.split("/")[3] for _, path in self.requests if path.endswith("/children")]

    def _respond(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["Notion-Version"] == "2026-12-01"
        self.requests.append((request.method, request.url.path))
        page = re.fullmatch(r"/v1/pages/([\w-]+)", request.url.path)
        if page:
            page_id = page.group(1)
            title = {"type": "title", "title": [{"plain_text": self.titles[page_id]}]}
            return httpx.Response(
                200, json={"id": page_id, "last_edited_time": self.edited[page_id], "properties": {"title": title}}
            )
        listed = self.children[re.fullmatch(r"/v1/blocks/([\w-]+)/children", request.url.path).group(1)]
        start = int(request.url.params.get("start_cursor", "0"))
        stop = start + self.page_size
        more = stop < len(listed)
        return httpx.Response(
            200, json={"results": listed[start:stop], "has_more": more, "next_cursor": str(stop) if more else None}
        )


class Snapshots:
    def __init__(self):
        self.saved: dict[str, dict] = {}

    def load_owner_page(self, page_id: str) -> dict | None:
        return self.saved.get(page_id)

    def save_owner_page(self, page_id: str, snapshot: dict) -> None:
        self.saved[page_id] = snapshot


@pytest.fixture
def notion() -> FakeNotion:
    fake = FakeNotion()
    deep_dive = fake.has_page("deep-dive", "Coroutines: разбор", fake.has("paragraph", "Долгий разбор."))
    kotlin = fake.has_page(
        "kotlin",
        KOTLIN,
        fake.has("heading_2", COROUTINES),
        fake.has("paragraph", WHAT_IS_A_COROUTINE, bold=True),
        fake.has("paragraph", "suspend", code=True),
        fake.has("bulleted_list_item", "не блокирует поток", fake.has("paragraph", "подробность")),
        deep_dive,
        fake.has("heading_2", SECTION_TITLE),
        fake.has("toggle", "Вопрос с собеседования", fake.has("paragraph", "Ответ с собеседования")),
    )
    generated = fake.has_page("generated", GENERATED_SOFT_PAGE_TITLE, fake.has("toggle", "Tell me about yourself"))
    story = fake.has_page("story", "Главный вопрос", fake.has("paragraph", "Всем привет."))
    fake.has_page(SOFT, "Soft Skills", fake.has("bulleted_list_item", "Расскажи о себе", story), generated)
    fixes = fake.has_page("fixes", GENERATED_FIXES_PAGE_TITLE, fake.has("heading_2", KOTLIN), fake.has("bulleted_list_item", "Что не так"))
    fake.has_page(ROOT, "Hard skills", fake.has("heading_2", "Оглавление"), kotlin, fixes)
    return fake


def reader(notion: FakeNotion, snapshots: Snapshots) -> OwnerNotesReader:
    http = httpx.Client(transport=notion.transport())
    return OwnerNotesReader(http, TOKEN, ROOT, SOFT, prompts.BEHAVIOURAL_TOPIC, snapshots, sleep=lambda seconds: None)


def test_the_reader_takes_the_handwritten_pages_and_leaves_the_generated_ones(notion):
    pages = reader(notion, Snapshots()).pages()

    assert [(found.page_id, found.title, found.topic) for found in pages] == [
        ("kotlin", KOTLIN, KOTLIN),
        (SOFT, "Soft Skills", prompts.BEHAVIOURAL_TOPIC),
        ("deep-dive", "Coroutines: разбор", KOTLIN),
        ("story", "Главный вопрос", prompts.BEHAVIOURAL_TOPIC),
    ]
    kotlin = pages[0]
    assert [(item.kind, item.text, item.bold) for item in kotlin.blocks] == [
        ("heading_2", COROUTINES, False),
        ("paragraph", WHAT_IS_A_COROUTINE, True),
        ("paragraph", "`suspend`", False),
        ("bulleted_list_item", "не блокирует поток", False),
        ("child_page", "", False),
    ]
    assert kotlin.blocks[3].children[0].text == "подробность"
    assert {method for method, _ in notion.requests} == {"GET"}
    generated_blocks = {item["id"] for item in notion.children["kotlin"][-1:]} | {"generated"}
    assert not generated_blocks & set(notion.fetched_children_of())


def test_the_reader_reads_anew_only_the_pages_edited_since_the_last_run(notion):
    snapshots = Snapshots()
    first = reader(notion, snapshots)
    before = first.pages()
    assert first.pages_read_anew == 5

    notion.requests.clear()
    second = reader(notion, snapshots)
    assert second.pages() == before
    assert (second.pages_read_anew, notion.fetched_children_of()) == (0, [])

    notion.edited["story"] = "2026-12-28T09:00:00.000Z"
    notion.children["story"] = [notion.has("paragraph", "Всем привет, я backend-разработчик.")]
    notion.requests.clear()
    third = reader(notion, snapshots)
    after = third.pages()
    assert (third.pages_read_anew, notion.fetched_children_of()) == (1, ["story"])
    assert after[3].blocks[0].text == "Всем привет, я backend-разработчик."
    assert after[:3] == before[:3]


def test_the_reader_follows_every_page_of_a_long_list(notion):
    notion.page_size = 2

    pages = reader(notion, Snapshots()).pages()

    assert len(pages[0].blocks) == 5


class DroppedReads:
    def __init__(self, notion: FakeNotion, drops: int):
        self._notion = notion
        self._left = drops

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._respond)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if self._left:
            self._left -= 1
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        return self._notion._respond(request)


def _reader_over(network: DroppedReads, pauses: list[float]) -> OwnerNotesReader:
    http = httpx.Client(transport=network.transport())
    return OwnerNotesReader(http, TOKEN, ROOT, SOFT, prompts.BEHAVIOURAL_TOPIC, Snapshots(), sleep=pauses.append)


def test_a_read_that_the_network_dropped_is_repeated(notion):
    pauses: list[float] = []

    pages = _reader_over(DroppedReads(notion, 2), pauses).pages()

    assert len(pages) == 4
    assert len(pauses) == 2


def test_a_network_that_stays_down_stops_the_read_after_the_last_attempt(notion):
    pauses: list[float] = []

    with pytest.raises(NotionUnreachable, match="Notion did not answer GET /pages/root-page in 5 attempts: ReadTimeout"):
        _reader_over(DroppedReads(notion, 99), pauses).pages()

    assert len(pauses) == 4

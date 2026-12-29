import json
import re
import uuid
from datetime import date
from itertools import groupby

import httpx
import pytest

from content_scraper.contract import Publisher
from content_scraper.models import CatalogEntry, Note
from content_scraper.stages.publish_notion import NotionError, NotionPublisher, UnexpectedLayout

TOKEN = "synthetic-integration-token"
OWNER = "a0000000-0000-4000-8000-000000000001"
BOT = "b0000000-0000-4000-8000-000000000002"
API_VERSION = "2026-12-01"

JAVA = "Java / JVM / многопоточность / reactive"
KOTLIN = "Kotlin"
KAFKA = "Kafka / брокеры / Event-driven"
SECTION = "heading_2: Вопросы с собеседований"

APPENDABLE_TYPES = {"paragraph", "bulleted_list_item", "toggle", "heading_1", "heading_2", "heading_3", "divider", "code"}
STYLES = {"bold", "italic", "strikethrough", "underline", "code"}
CHILDREN_PATH = re.compile(r"/v1/blocks/([0-9a-f-]+)/children")
BLOCK_PATH = re.compile(r"/v1/blocks/([0-9a-f-]+)")


class Rejected(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _stored_rich_text(items: list[dict]) -> list[dict]:
    if len(items) > 100:
        raise Rejected(400, "validation_error", "rich_text should contain at most 100 items")
    stored = []
    for item in items:
        if not set(item) <= {"type", "text", "annotations"} or not set(item.get("annotations", {})) <= STYLES:
            raise Rejected(400, "validation_error", "rich text item has unknown properties")
        content = item["text"]["content"]
        link = item["text"].get("link")
        if _utf16_units(content) > 2000:
            raise Rejected(400, "validation_error", "text.content should be at most 2000 characters")
        if link is not None and len(link["url"]) > 2000:
            raise Rejected(400, "validation_error", "link.url should be at most 2000 characters")
        stored.append(
            {
                "type": "text",
                "text": {"content": content, "link": link},
                "annotations": {style: item.get("annotations", {}).get(style, False) for style in sorted(STYLES)},
                "plain_text": content,
                "href": None if link is None else link["url"],
            }
        )
    return stored


def _count(children: list[dict]) -> int:
    return sum(1 + _count(child[child["type"]].get("children", [])) for child in children)


class FakeNotion:
    def __init__(self):
        self.records: dict[str, dict] = {}
        self.statuses: list[int] = []
        self.throttled: list[int] = []
        self._issued = 0
        self.root = self._store("child_page", {"title": "Hard skils:"}, None, None, OWNER)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._respond)

    def owner_adds(
        self, parent: str, kind: str, text: str = "", link: str | None = None, before: str | None = None
    ) -> str:
        if kind == "child_page":
            content = {"title": text}
        elif kind == "divider":
            content = {}
        else:
            link_part = {} if link is None else {"link": {"url": link}}
            content = {"rich_text": _stored_rich_text([{"text": {"content": text, **link_part}}])}
        index = None if before is None else self.records[parent]["children"].index(before)
        return self._store(kind, content, parent, index, OWNER)

    def spans(self, block_id: str) -> list[tuple[str, bool]]:
        items = self.records[block_id]["content"]["rich_text"]
        return [
            ("".join(item["plain_text"] for item in run), is_code)
            for is_code, run in groupby(items, key=lambda item: item["annotations"]["code"])
        ]

    def text(self, block_id: str) -> str:
        return "".join(f"`{text}`" if is_code else text for text, is_code in self.spans(block_id))

    def child(self, parent: str, text: str) -> str:
        (found,) = [block_id for block_id in self.records[parent]["children"] if self.text(block_id) == text]
        return found

    def lines(self, parent: str, depth: int = 0) -> list[str]:
        rendered = []
        for block_id in self.records[parent]["children"]:
            record = self.records[block_id]
            if record["type"] == "child_page":
                rendered.append("  " * depth + f"child_page: {record['content']['title']}")
                continue
            if "rich_text" not in record["content"]:
                rendered.append("  " * depth + record["type"])
                continue
            links = {item["href"] for item in record["content"]["rich_text"]} - {None}
            suffix = "".join(f" -> {link}" for link in sorted(links))
            rendered.append("  " * depth + f"{record['type']}: {self.text(block_id)}{suffix}")
            rendered.extend(self.lines(block_id, depth + 1))
        return rendered

    def page(self, title: str) -> str:
        (found,) = [
            block_id
            for block_id, record in self.records.items()
            if record["type"] == "child_page" and record["content"]["title"] == title and block_id != self.root
        ]
        return found

    def owner_content(self) -> dict:
        return {
            block_id: (
                record["type"],
                json.dumps(record["content"], ensure_ascii=False, sort_keys=True),
                record["parent"],
                [child for child in record["children"] if self.records[child]["author"] == OWNER],
            )
            for block_id, record in self.records.items()
            if record["author"] == OWNER
        }

    def _store(self, kind: str, content: dict, parent: str | None, index: int | None, author: str) -> str:
        self._issued += 1
        block_id = str(uuid.UUID(int=self._issued))
        self.records[block_id] = {"type": kind, "content": content, "parent": parent, "children": [], "author": author}
        if parent is not None:
            siblings = self.records[parent]["children"]
            siblings.insert(len(siblings) if index is None else index, block_id)
        return block_id

    def _view(self, block_id: str) -> dict:
        record = self.records[block_id]
        return {
            "object": "block",
            "id": block_id,
            "parent": {"type": "block_id", "block_id": record["parent"]},
            "type": record["type"],
            record["type"]: record["content"],
            "has_children": bool(record["children"]),
            "created_by": {"object": "user", "id": record["author"]},
            "in_trash": False,
        }

    def _respond(self, request: httpx.Request) -> httpx.Response:
        try:
            status, payload, headers = 200, self._route(request), {}
        except Rejected as rejected:
            status = rejected.status
            payload = {"object": "error", "status": status, "code": rejected.code, "message": str(rejected)}
            headers = {"Retry-After": rejected.args[0]} if status == 429 else {}
        self.statuses.append(status)
        return httpx.Response(status, json=payload, headers=headers)

    def _route(self, request: httpx.Request) -> dict:
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            raise Rejected(401, "unauthorized", "API token is invalid.")
        if request.headers.get("Notion-Version") != API_VERSION:
            raise Rejected(400, "missing_version", "Notion-Version header should be the current one")
        if request.url.host != "api.notion.com":
            raise Rejected(404, "object_not_found", "unknown host")
        if self.throttled:
            raise Rejected(429, "rate_limited", str(self.throttled.pop(0)))
        if len(request.content) > 500_000:
            raise Rejected(400, "validation_error", "payload should be at most 500KB")
        path = request.url.path
        children = CHILDREN_PATH.fullmatch(path)
        block = BLOCK_PATH.fullmatch(path)
        if request.method == "GET" and path == "/v1/users/me":
            return {"object": "user", "id": BOT, "type": "bot", "bot": {}}
        if request.method == "GET" and children:
            return self._list(self._known(children[1]), request.url.params)
        if request.method == "PATCH" and children:
            return self._append(self._known(children[1]), json.loads(request.content))
        if request.method == "DELETE" and block:
            return self._delete(self._known(block[1]))
        if request.method == "PATCH" and block:
            return self._change_text(self._known(block[1]), json.loads(request.content))
        if request.method == "POST" and path == "/v1/pages":
            return self._create_page(json.loads(request.content))
        raise Rejected(400, "invalid_request_url", f"{request.method} {path}")

    def _known(self, block_id: str) -> str:
        if block_id not in self.records:
            raise Rejected(404, "object_not_found", f"Could not find block with ID: {block_id}")
        return block_id

    def _list(self, parent: str, params: httpx.QueryParams) -> dict:
        page_size = int(params.get("page_size", "100"))
        if not 1 <= page_size <= 100:
            raise Rejected(400, "validation_error", "page_size should be between 1 and 100")
        siblings = self.records[parent]["children"]
        start = siblings.index(params["start_cursor"]) if "start_cursor" in params else 0
        stop = start + page_size
        has_more = stop < len(siblings)
        return {
            "object": "list",
            "type": "block",
            "block": {},
            "results": [self._view(block_id) for block_id in siblings[start:stop]],
            "has_more": has_more,
            "next_cursor": siblings[stop] if has_more else None,
        }

    def _index(self, parent: str, position: dict | None, start: str, end: str) -> int | None:
        if position is None or position == {"type": end}:
            return None
        if position == {"type": start}:
            return 0
        if set(position) == {"type", "after_block"} and position["type"] == "after_block":
            siblings = self.records[parent]["children"]
            if position["after_block"]["id"] not in siblings:
                raise Rejected(400, "validation_error", "after_block should be a child of the parent")
            return siblings.index(position["after_block"]["id"]) + 1
        raise Rejected(400, "validation_error", "position is not one of the documented shapes")

    def _insert(self, parent: str, index: int | None, children: list[dict], level: int) -> list[str]:
        if len(children) > 100:
            raise Rejected(400, "validation_error", "children should contain at most 100 items")
        created = []
        for offset, child in enumerate(children):
            kind = child["type"]
            if child["object"] != "block" or kind not in APPENDABLE_TYPES:
                raise Rejected(400, "validation_error", f"{kind} cannot be appended")
            content = dict(child[kind])
            nested = content.pop("children", [])
            if nested and level == 3:
                raise Rejected(400, "validation_error", "children are nested deeper than two levels")
            if "rich_text" in content:
                content["rich_text"] = _stored_rich_text(content["rich_text"])
            block_id = self._store(kind, content, parent, None if index is None else index + offset, BOT)
            self._insert(block_id, None, nested, level + 1)
            created.append(block_id)
        return created

    def _append(self, parent: str, body: dict) -> dict:
        if not set(body) <= {"children", "position"}:
            raise Rejected(400, "validation_error", f"unknown body parameters: {sorted(body)}")
        if _count(body["children"]) > 1000:
            raise Rejected(400, "validation_error", "payload should contain at most 1000 blocks")
        index = self._index(parent, body.get("position"), "start", "end")
        snapshot = (json.dumps(self.records), self._issued)
        try:
            created = self._insert(parent, index, body["children"], 1)
        except Rejected:
            self.records = json.loads(snapshot[0])
            self._issued = snapshot[1]
            raise
        return {
            "object": "list",
            "type": "block",
            "block": {},
            "results": [self._view(block_id) for block_id in self._created_and_what_follows(parent, created)],
            "has_more": False,
            "next_cursor": None,
        }

    def _created_and_what_follows(self, parent: str, created: list[str]) -> list[str]:
        siblings = self.records[parent]["children"]
        return siblings[siblings.index(created[0]) :]

    def _delete(self, block_id: str) -> dict:
        view = {**self._view(block_id), "in_trash": True}
        self.records[self.records[block_id]["parent"]]["children"].remove(block_id)
        self._forget(block_id)
        return view

    def _change_text(self, block_id: str, body: dict) -> dict:
        record = self.records[block_id]
        kind = record["type"]
        if set(body) != {kind} or set(body[kind]) != {"rich_text"} or "rich_text" not in record["content"]:
            raise Rejected(400, "validation_error", "a block update takes the rich text of the block's own type")
        record["content"] = {**record["content"], "rich_text": _stored_rich_text(body[kind]["rich_text"])}
        return self._view(block_id)

    def _forget(self, block_id: str) -> None:
        for child in self.records.pop(block_id)["children"]:
            self._forget(child)

    def _create_page(self, body: dict) -> dict:
        if not set(body) <= {"parent", "properties", "position"}:
            raise Rejected(400, "validation_error", f"unknown body parameters: {sorted(body)}")
        if body["parent"]["type"] != "page_id" or set(body["properties"]) != {"title"}:
            raise Rejected(400, "validation_error", "a child page takes a page_id parent and a title")
        parent = self._known(body["parent"]["page_id"])
        title = "".join(item["plain_text"] for item in _stored_rich_text(body["properties"]["title"]["title"]))
        index = self._index(parent, body.get("position"), "page_start", "page_end")
        page_id = self._store("child_page", {"title": title}, parent, index, BOT)
        return {"object": "page", "id": page_id, "parent": body["parent"], "in_trash": False}


def knowledge_base() -> FakeNotion:
    notion = FakeNotion()
    notion.owner_adds(notion.root, "heading_1", "Оглавление")
    notion.owner_adds(notion.root, "heading_2", "Языки / JVM")
    java = notion.owner_adds(notion.root, "child_page", JAVA)
    kotlin = notion.owner_adds(notion.root, "child_page", KOTLIN)
    notion.owner_adds(notion.root, "heading_2", "Kafka / Event-driven")
    kafka = notion.owner_adds(notion.root, "child_page", KAFKA)
    notion.owner_adds(notion.root, "divider")
    notion.owner_adds(notion.root, "heading_2", "Как дальше улучшать")
    notion.owner_adds(notion.root, "paragraph", "Добавлять примеры")
    notion.owner_adds(java, "paragraph", "Чем отличается wait от sleep?")
    notion.owner_adds(java, "bulleted_list_item", "wait отпускает монитор")
    notion.owner_adds(kotlin, "paragraph", "Что такое suspend?")
    notion.owner_adds(kafka, "heading_3", "Гарантии доставки")
    notion.owner_adds(kafka, "paragraph", "Что значит at-least-once?")
    return notion


def publisher(notion: FakeNotion, pauses: list[float] | None = None) -> NotionPublisher:
    waited = [] if pauses is None else pauses
    return NotionPublisher(httpx.Client(transport=notion.transport()), TOKEN, notion.root, sleep=waited.append)


def interview(day: str, slug: str) -> CatalogEntry:
    return CatalogEntry(
        source="krasavchik",
        external_id=slug,
        title=f"Собеседование {slug}",
        published_on=date.fromisoformat(day),
        tags=(),
        url=f"https://boosty.example/posts/{slug}",
        access_level="paid",
    )


def note(topic: str, question: str, answer: str = "Ответ.", correction: str | None = None) -> Note:
    return Note(topic=topic, question=question, answer=answer, correction=correction)


def heading(day: str, slug: str) -> str:
    return f"heading_3: {day} · Собеседование {slug} -> https://boosty.example/posts/{slug}"


def section_of(notion: FakeNotion, title: str) -> list[str]:
    rendered = notion.lines(notion.page(title))
    return rendered[rendered.index(SECTION) :]


def test_the_publisher_satisfies_the_contract():
    stage: Publisher = publisher(knowledge_base())

    assert stage.topics() == (JAVA, KOTLIN, KAFKA)


def test_topics_include_pages_nested_in_other_blocks():
    notion = knowledge_base()
    archive = notion.owner_adds(notion.root, "toggle", "Архив")
    notion.owner_adds(archive, "child_page", "Redis / кеширование")

    assert publisher(notion).topics() == (JAVA, KOTLIN, KAFKA, "Redis / кеширование")


def test_notes_become_toggles_under_a_dated_linked_heading_at_the_end_of_the_topic_page():
    notion = knowledge_base()
    before = notion.owner_content()

    publisher(notion).publish(
        interview("2026-03-10", "alpha"),
        (
            note(
                JAVA,
                "Что гарантирует `volatile`?",
                "Видимость записи для других потоков.\nАтомарности составных операций нет.\n\n"
                "- запись публикуется сразу\n- чтение видит последнюю запись\n\n"
                "Для счётчиков нужен `AtomicInteger` или `LongAdder`.",
                "На собеседовании `volatile` назвали заменой `synchronized`.",
            ),
            note(KAFKA, "Зачем нужен consumer group?"),
            note(JAVA, "Что такое safepoint?", "Точка, где поток можно остановить."),
        ),
    )

    assert notion.lines(notion.page(JAVA)) == [
        "paragraph: Чем отличается wait от sleep?",
        "bulleted_list_item: wait отпускает монитор",
        SECTION,
        heading("2026-03-10", "alpha"),
        "toggle: Что гарантирует `volatile`?",
        "  paragraph: Видимость записи для других потоков.\nАтомарности составных операций нет.",
        "  bulleted_list_item: запись публикуется сразу",
        "  bulleted_list_item: чтение видит последнюю запись",
        "  paragraph: Для счётчиков нужен `AtomicInteger` или `LongAdder`.",
        "  paragraph: Поправка: На собеседовании `volatile` назвали заменой `synchronized`.",
        "toggle: Что такое safepoint?",
        "  paragraph: Точка, где поток можно остановить.",
    ]
    assert section_of(notion, KAFKA) == [
        SECTION,
        heading("2026-03-10", "alpha"),
        "toggle: Зачем нужен consumer group?",
        "  paragraph: Ответ.",
    ]
    assert notion.lines(notion.page(KOTLIN)) == ["paragraph: Что такое suspend?"]
    assert notion.owner_content() == before
    toggle = notion.child(notion.page(JAVA), "Что гарантирует `volatile`?")
    assert notion.spans(toggle) == [("Что гарантирует ", False), ("volatile", True), ("?", False)]
    assert notion.spans(notion.records[toggle]["children"][3]) == [
        ("Для счётчиков нужен ", False),
        ("AtomicInteger", True),
        (" или ", False),
        ("LongAdder", True),
        (".", False),
    ]


def test_the_correction_label_follows_the_language_of_the_note():
    notion = knowledge_base()

    publisher(notion).publish(
        interview("2026-03-10", "alpha"),
        (
            note(
                KAFKA,
                "What does `acks=all` wait for?",
                "For every in-sync replica.",
                "The candidate said: all brokers.",
            ),
            note(KAFKA, "Что такое ISR?", "Реплики, не отставшие от лидера.", "Кандидат назвал ISR всеми репликами."),
            note(KAFKA, "What is a `LEO`?", "The offset after the last record.\n\n* not a list item"),
        ),
    )

    assert section_of(notion, KAFKA)[2:] == [
        "toggle: What does `acks=all` wait for?",
        "  paragraph: For every in-sync replica.",
        "  paragraph: Correction: The candidate said: all brokers.",
        "toggle: Что такое ISR?",
        "  paragraph: Реплики, не отставшие от лидера.",
        "  paragraph: Поправка: Кандидат назвал ISR всеми репликами.",
        "toggle: What is a `LEO`?",
        "  paragraph: The offset after the last record.",
        "  paragraph: * not a list item",
    ]


def test_a_fenced_fragment_becomes_a_code_block_that_keeps_its_lines_as_written():
    notion = knowledge_base()

    publisher(notion).publish(
        interview("2026-03-10", "alpha"),
        (
            note(
                KOTLIN,
                "How do you take the last slot atomically?",
                "With a script.\n\n```lua\nlocal left = get(`key`)\n\n- 1\n  return left\n```\n\nIt runs alone.",
            ),
        ),
    )

    toggle = notion.child(notion.page(KOTLIN), "How do you take the last slot atomically?")
    assert notion.lines(toggle) == [
        "paragraph: With a script.",
        "code: local left = get(`key`)\n\n- 1\n  return left",
        "paragraph: It runs alone.",
    ]
    code = notion.records[notion.records[toggle]["children"][1]]
    assert code["content"]["language"] == "lua"
    assert notion.spans(notion.records[toggle]["children"][1]) == [("local left = get(`key`)\n\n- 1\n  return left", False)]


def test_a_fence_without_a_language_is_plain_text():
    notion = knowledge_base()

    publisher(notion).publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Q?", "```\nGET key\n```"),))

    toggle = notion.child(notion.page(KOTLIN), "Q?")
    assert notion.records[notion.records[toggle]["children"][0]]["content"]["language"] == "plain text"


@pytest.mark.parametrize("answer", ["```klingon\nx\n```", "```sql\nSELECT 1"])
def test_a_fence_notion_cannot_show_stops_the_publish_before_anything_is_sent(answer):
    notion = knowledge_base()
    stage = publisher(notion)
    stage.publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?"),))
    before = notion.lines(notion.page(KOTLIN))
    sent = len(notion.statuses)

    with pytest.raises(ValueError):
        stage.publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?", answer),))

    assert notion.lines(notion.page(KOTLIN)) == before
    assert len(notion.statuses) == sent


def test_a_backtick_without_its_pair_stops_the_publish_before_anything_is_sent():
    notion = knowledge_base()
    stage = publisher(notion)
    stage.publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?"),))
    before = notion.lines(notion.page(KOTLIN))
    sent = len(notion.statuses)

    with pytest.raises(ValueError):
        stage.publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?", "Нужен `suspend, а не поток."),))

    assert notion.lines(notion.page(KOTLIN)) == before
    assert len(notion.statuses) == sent


def test_interviews_stay_newest_first_whatever_the_publishing_order():
    notion = knowledge_base()
    stage = publisher(notion)

    for day, slug in (
        ("2026-03-10", "march"),
        ("2026-01-05", "january"),
        ("2026-05-20", "may"),
        ("2026-03-10", "ides"),
    ):
        stage.publish(interview(day, slug), (note(JAVA, f"Вопрос {slug}?"),))

    assert section_of(notion, JAVA) == [
        SECTION,
        heading("2026-05-20", "may"),
        "toggle: Вопрос may?",
        "  paragraph: Ответ.",
        heading("2026-03-10", "ides"),
        "toggle: Вопрос ides?",
        "  paragraph: Ответ.",
        heading("2026-03-10", "march"),
        "toggle: Вопрос march?",
        "  paragraph: Ответ.",
        heading("2026-01-05", "january"),
        "toggle: Вопрос january?",
        "  paragraph: Ответ.",
    ]


def test_republishing_replaces_only_what_the_interview_published_before():
    notion = knowledge_base()
    stage = publisher(notion)
    stage.publish(interview("2026-05-20", "may"), (note(JAVA, "Вопрос may?"),))
    stage.publish(
        interview("2026-03-10", "march"),
        (note(JAVA, "Старый вопрос?"), note(JAVA, "Ещё один старый?"), note(KAFKA, "Вопрос про Kafka?")),
    )
    stage.publish(interview("2026-01-05", "january"), (note(JAVA, "Вопрос january?"),))
    java = notion.page(JAVA)
    notion.owner_adds(java, "paragraph", "Заметка владельца после раздела")
    notion.owner_adds(
        java, "toggle", "Заметка владельца внутри собеседования", before=notion.child(java, "Ещё один старый?")
    )
    before = notion.owner_content()

    stage.publish(interview("2026-03-10", "march"), (note(JAVA, "Новый вопрос?", "Новый ответ."),))

    assert section_of(notion, JAVA) == [
        SECTION,
        heading("2026-05-20", "may"),
        "toggle: Вопрос may?",
        "  paragraph: Ответ.",
        heading("2026-03-10", "march"),
        "toggle: Новый вопрос?",
        "  paragraph: Новый ответ.",
        "toggle: Заметка владельца внутри собеседования",
        heading("2026-01-05", "january"),
        "toggle: Вопрос january?",
        "  paragraph: Ответ.",
        "paragraph: Заметка владельца после раздела",
    ]
    assert section_of(notion, KAFKA) == [SECTION]
    assert notion.owner_content() == before


def test_republishing_with_another_date_moves_the_interview_to_its_new_place():
    notion = knowledge_base()
    stage = publisher(notion)
    for day, slug in (("2026-05-20", "may"), ("2026-03-10", "march"), ("2026-01-05", "january")):
        stage.publish(interview(day, slug), (note(JAVA, f"Вопрос {slug}?"),))

    stage.publish(interview("2025-12-01", "march"), (note(JAVA, "Вопрос march?"),))

    assert section_of(notion, JAVA) == [
        SECTION,
        heading("2026-05-20", "may"),
        "toggle: Вопрос may?",
        "  paragraph: Ответ.",
        heading("2026-01-05", "january"),
        "toggle: Вопрос january?",
        "  paragraph: Ответ.",
        heading("2025-12-01", "march"),
        "toggle: Вопрос march?",
        "  paragraph: Ответ.",
    ]


def test_a_new_topic_gets_a_page_under_a_group_heading_before_the_divider():
    notion = knowledge_base()
    stage = publisher(notion)
    before = notion.owner_content()

    stage.publish(interview("2026-03-10", "alpha"), (note("Сети", "Что такое TCP handshake?"), note(JAVA, "Вопрос?")))
    stage.publish(
        interview("2026-04-01", "beta"), (note("Безопасность", "Что такое CSRF?"), note("Сети", "Что такое MTU?"))
    )

    assert notion.lines(notion.root) == [
        "heading_1: Оглавление",
        "heading_2: Языки / JVM",
        f"child_page: {JAVA}",
        f"child_page: {KOTLIN}",
        "heading_2: Kafka / Event-driven",
        f"child_page: {KAFKA}",
        "heading_2: Новые темы",
        "child_page: Сети",
        "child_page: Безопасность",
        "divider",
        "heading_2: Как дальше улучшать",
        "paragraph: Добавлять примеры",
    ]
    assert notion.lines(notion.page("Сети")) == [
        SECTION,
        heading("2026-04-01", "beta"),
        "toggle: Что такое MTU?",
        "  paragraph: Ответ.",
        heading("2026-03-10", "alpha"),
        "toggle: Что такое TCP handshake?",
        "  paragraph: Ответ.",
    ]
    assert stage.topics() == (JAVA, KOTLIN, KAFKA, "Сети", "Безопасность")
    assert notion.owner_content() == before


def test_long_notes_are_split_to_fit_the_limits_of_one_request():
    notion = knowledge_base()
    paragraphs = [f"{index:03d} " + "я" * 4500 for index in range(150)]
    astral = "🙂" * 1500
    long_question = "Почему " + "очень " * 500 + "так?"
    many = tuple(note(JAVA, f"Вопрос {index:03d}?") for index in range(120))

    publisher(notion).publish(
        interview("2026-03-10", "alpha"),
        (note(JAVA, long_question, "\n\n".join([*paragraphs, f"- {astral}"])), *many),
    )

    assert set(notion.statuses) == {200}
    java = notion.page(JAVA)
    toggles = [
        block_id for block_id in notion.records[java]["children"] if notion.records[block_id]["type"] == "toggle"
    ]
    assert [notion.text(toggle) for toggle in toggles] == [
        long_question,
        *(f"Вопрос {index:03d}?" for index in range(120)),
    ]
    assert len(notion.records[toggles[0]]["content"]["rich_text"]) == 2
    assert notion.lines(toggles[0]) == [*(f"paragraph: {text}" for text in paragraphs), f"bulleted_list_item: {astral}"]
    assert notion.lines(toggles[-1]) == ["paragraph: Ответ."]


def test_many_notes_with_many_paragraphs_stay_under_the_block_count_of_one_request():
    notion = knowledge_base()
    answer = "\n\n".join(f"Абзац {index}." for index in range(12))
    notes = tuple(note(KOTLIN, f"Вопрос {index:03d}?", answer) for index in range(120))

    publisher(notion).publish(interview("2026-03-10", "alpha"), notes)

    assert set(notion.statuses) == {200}
    kotlin = notion.page(KOTLIN)
    toggles = notion.records[kotlin]["children"][3:]
    assert [notion.text(toggle) for toggle in toggles] == [f"Вопрос {index:03d}?" for index in range(120)]
    assert {len(notion.records[toggle]["children"]) for toggle in toggles} == {12}


def test_the_fake_refuses_what_the_documented_limits_forbid():
    notion = knowledge_base()
    client = httpx.Client(
        transport=notion.transport(),
        base_url="https://api.notion.com/v1",
        headers={"Authorization": f"Bearer {TOKEN}", "Notion-Version": API_VERSION},
    )
    paragraph = {"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"text": {"content": "x"}}]}}
    too_long = {"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"text": {"content": "x" * 2001}}]}}
    too_deep = {
        "object": "block",
        "type": "toggle",
        "toggle": {
            "rich_text": [],
            "children": [
                {
                    **paragraph,
                    "paragraph": {
                        "rich_text": [],
                        "children": [{**paragraph, "paragraph": {"rich_text": [], "children": [paragraph]}}],
                    },
                }
            ],
        },
    }
    path = f"/blocks/{notion.page(KOTLIN)}/children"

    crowded = {"object": "block", "type": "toggle", "toggle": {"rich_text": [], "children": [paragraph] * 12}}

    refused = [
        client.patch(path, json={"children": [paragraph] * 101}),
        client.patch(path, json={"children": [crowded] * 80}),
        client.patch(path, json={"children": [too_long]}),
        client.patch(path, json={"children": [too_deep]}),
        client.patch(path, json={"children": [paragraph], "after": notion.root}),
        client.patch(
            path,
            json={
                "children": [{**paragraph, "paragraph": {"rich_text": [{"text": {"content": "x" * 1999}}] * 90}}] * 3
            },
        ),
    ]

    assert [response.status_code for response in refused] == [400] * 6
    assert notion.lines(notion.page(KOTLIN)) == ["paragraph: Что такое suspend?"]


def test_a_rate_limited_request_is_repeated_after_the_pause_notion_asks_for():
    notion = knowledge_base()
    pauses: list[float] = []
    stage = publisher(notion, pauses)
    notion.throttled = [3, 7]

    stage.publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?"),))

    assert pauses == [3, 7]
    assert notion.statuses[:3] == [429, 429, 200]
    assert section_of(notion, KOTLIN) == [
        SECTION,
        heading("2026-03-10", "alpha"),
        "toggle: Вопрос?",
        "  paragraph: Ответ.",
    ]


def test_rate_limiting_that_does_not_end_is_an_error_without_the_token_in_it():
    notion = knowledge_base()
    pauses: list[float] = []
    notion.throttled = [1] * 5

    with pytest.raises(NotionError) as failure:
        publisher(notion, pauses).topics()

    assert pauses == [1] * 4
    assert "429" in str(failure.value)
    assert TOKEN not in str(failure.value)


def test_an_interview_heading_made_by_someone_else_stops_the_republish():
    notion = knowledge_base()
    kotlin = notion.page(KOTLIN)
    notion.owner_adds(kotlin, "heading_2", "Вопросы с собеседований")
    notion.owner_adds(kotlin, "heading_3", "2026-03-10 · Собеседование alpha", "https://boosty.example/posts/alpha")
    before = notion.lines(kotlin)

    with pytest.raises(UnexpectedLayout):
        publisher(notion).publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?"),))

    assert notion.lines(kotlin) == before


def test_a_root_page_without_the_divider_refuses_a_new_topic():
    notion = FakeNotion()
    notion.owner_adds(notion.root, "heading_2", "Языки / JVM")
    notion.owner_adds(notion.root, "child_page", JAVA)

    with pytest.raises(UnexpectedLayout):
        publisher(notion).publish(interview("2026-03-10", "alpha"), (note("Сети", "Вопрос?"),))

    assert notion.lines(notion.root) == ["heading_2: Языки / JVM", f"child_page: {JAVA}"]


class DroppedRequests:
    def __init__(self, notion: FakeNotion, method: str, drops: int):
        self._notion = notion
        self._method = method
        self._left = drops
        self.seen: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._respond)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request.method)
        if request.method == self._method and self._left:
            self._left -= 1
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        return self._notion._respond(request)


def test_a_read_that_the_network_dropped_is_repeated_and_the_publication_goes_on():
    notion = knowledge_base()
    network = DroppedRequests(notion, "GET", 2)
    pauses: list[float] = []
    stage = NotionPublisher(httpx.Client(transport=network.transport()), TOKEN, notion.root, sleep=pauses.append)

    stage.publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?"),))

    assert len(pauses) == 2


def test_a_write_that_the_network_dropped_is_not_sent_again_until_the_page_is_read_anew():
    notion = knowledge_base()
    network = DroppedRequests(notion, "PATCH", 1)
    pauses: list[float] = []
    stage = NotionPublisher(httpx.Client(transport=network.transport()), TOKEN, notion.root, sleep=pauses.append)

    stage.publish(interview("2026-03-10", "alpha"), (note(KOTLIN, "Вопрос?"),))

    dropped = network.seen.index("PATCH")
    assert network.seen[dropped + 1] == "GET"
    assert len(pauses) == 1
    assert section_of(notion, KOTLIN) == [SECTION, heading("2026-03-10", "alpha"), "toggle: Вопрос?", "  paragraph: Ответ."]

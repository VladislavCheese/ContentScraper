import json
import re
import uuid
from datetime import UTC, date, datetime

import httpx
import pytest
from test_publish_notion import API_VERSION, BOT, OWNER, TOKEN, FakeNotion, Rejected, _stored_rich_text, knowledge_base
from test_verification import asked, card

from content_scraper.cards import Card, CardKind, Origin, Outcome, Retired, Stage, Term, TopicOutline, Verification
from content_scraper.pipeline import publish_card_base
from content_scraper.stages.publish_cards import (
    CARD_ID,
    COMPANIES,
    DATABASE_TITLE,
    KIND,
    LANGUAGE,
    LAST_ASKED,
    OUTCOMES,
    PRINT,
    QUESTION,
    RETIRED,
    SCHEMA,
    STAGES,
    SUBTOPIC,
    SUCCESSOR,
    TIMES_ASKED,
    TOPIC,
    TOPIC_VIEW,
    VERIFICATION,
    VERIFICATION_VIEW,
    CardBasePublisher,
)
from content_scraper.stages.publish_notion import UnexpectedLayout
from content_scraper.stages.publish_soft import PAGE_TITLE as SOFT_PAGE_TITLE
from content_scraper.store import Store

SPEC = "https://go.dev/ref/spec"
MAP = "How is a map implemented in Go?"
CHANNEL = "What is a channel in Go?"
CONFLICT = "Tell me about a conflict."
DATABASE_PATH = re.compile(r"/v1/databases/([0-9a-f-]+)")
SOURCE_PATH = re.compile(r"/v1/data_sources/([0-9a-f-]+)")
QUERY_PATH = re.compile(r"/v1/data_sources/([0-9a-f-]+)/query")
PAGE_PATH = re.compile(r"/v1/pages/([0-9a-f-]+)")
VIEW_PATH = re.compile(r"/v1/views/([0-9a-f-]+)")
EMPTY = {"title": [], "rich_text": [], "select": None, "multi_select": [], "number": None, "date": None, "checkbox": False}


class FakeCardNotion(FakeNotion):
    def __init__(self):
        super().__init__()
        self.sources: dict[str, dict] = {}
        self.views: dict[str, dict] = {}
        self.writes: list[str] = []

    @property
    def source(self) -> str:
        (source_id,) = self.sources
        return source_id

    def rows(self) -> dict[str, str]:
        found = {}
        for page_id in self.sources[self.source]["rows"]:
            found[self.value(page_id, CARD_ID)] = page_id
        return found

    def value(self, page_id: str, name: str):
        kind = self.sources[self.source]["properties"][name]["type"]
        stored = self.records[page_id]["content"]["properties"].get(name, EMPTY[kind])
        if kind in ("title", "rich_text"):
            return "".join(item["plain_text"] for item in stored)
        if kind == "select":
            return None if stored is None else stored["name"]
        if kind == "multi_select":
            return [chosen["name"] for chosen in stored]
        if kind == "date":
            return None if stored is None else stored["start"]
        return stored

    def link(self, page_id: str, name: str) -> str | None:
        (item,) = self.records[page_id]["content"]["properties"][name]
        return item["href"]

    def url(self, page_id: str) -> str:
        return f"https://www.notion.so/{page_id.replace('-', '')}"

    def owner_adds_property(self, name: str, kind: str) -> None:
        self.sources[self.source]["properties"][name] = {"id": f"owner-{name}", "type": kind, kind: {}}

    def owner_sets(self, page_id: str, name: str, value) -> None:
        self.records[page_id]["content"]["properties"][name] = value

    def owner_renames_property(self, old: str, new: str) -> None:
        properties = self.sources[self.source]["properties"]
        properties[new] = properties.pop(old)

    def owner_adds_row(self, title: str) -> str:
        page_id = self._store("page", {"properties": {QUESTION: _stored_rich_text([{"text": {"content": title}}])}}, None, None, OWNER)
        self.sources[self.source]["rows"].append(page_id)
        return page_id

    def owner_makes_database(self, title: str) -> None:
        self._store("child_database", {"title": title}, self.root, None, OWNER)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET" and not QUERY_PATH.fullmatch(request.url.path):
            self.writes.append(f"{request.method} {request.url.path}")
        return super()._respond(request)

    def _route(self, request: httpx.Request) -> dict:
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else {}
        route = None
        if method == "POST" and path == "/v1/databases":
            route = lambda: self._create_database(body)
        elif method == "GET" and DATABASE_PATH.fullmatch(path):
            route = lambda: self._database(DATABASE_PATH.fullmatch(path)[1])
        elif method == "POST" and QUERY_PATH.fullmatch(path):
            route = lambda: self._query(QUERY_PATH.fullmatch(path)[1], body, request.url.params.get_list("filter_properties"))
        elif method == "GET" and SOURCE_PATH.fullmatch(path):
            route = lambda: self._source(SOURCE_PATH.fullmatch(path)[1])
        elif method == "POST" and path == "/v1/pages" and body["parent"]["type"] == "data_source_id":
            route = lambda: self._create_row(body)
        elif method == "PATCH" and PAGE_PATH.fullmatch(path):
            route = lambda: self._update_row(PAGE_PATH.fullmatch(path)[1], body)
        elif method == "GET" and path == "/v1/views":
            route = lambda: self._list_views(request.url.params)
        elif method == "GET" and VIEW_PATH.fullmatch(path):
            route = lambda: self._view_of(VIEW_PATH.fullmatch(path)[1])
        elif method == "POST" and path == "/v1/views":
            route = lambda: self._create_view(body)
        if route is None:
            return super()._route(request)
        if request.headers.get("Authorization") != f"Bearer {TOKEN}" or request.headers.get("Notion-Version") != API_VERSION:
            raise Rejected(401, "unauthorized", "API token or version is invalid.")
        if self.throttled:
            raise Rejected(429, "rate_limited", str(self.throttled.pop(0)))
        return route()

    def _new_id(self) -> str:
        self._issued += 1
        return str(uuid.UUID(int=self._issued))

    def _create_database(self, body: dict) -> dict:
        if set(body) != {"parent", "title", "is_inline", "initial_data_source"} or body["parent"]["type"] != "page_id":
            raise Rejected(400, "validation_error", f"unexpected database body: {sorted(body)}")
        title = "".join(item["plain_text"] for item in _stored_rich_text(body["title"]))
        database_id = self._store("child_database", {"title": title}, self._known(body["parent"]["page_id"]), None, BOT)
        source_id = self._new_id()
        properties = {}
        for number, (name, definition) in enumerate(body["initial_data_source"]["properties"].items()):
            ((kind, settings),) = definition.items()
            if kind not in EMPTY or any("," in chosen["name"] for chosen in settings.get("options", [])):
                raise Rejected(400, "validation_error", f"property {name} is not acceptable")
            properties[name] = {"id": f"p{number}", "type": kind, kind: settings}
        if sum(definition["type"] == "title" for definition in properties.values()) != 1:
            raise Rejected(400, "validation_error", "a data source needs exactly one title property")
        self.sources[source_id] = {"database": database_id, "properties": properties, "rows": []}
        self.views[self._new_id()] = {"name": "Default view", "type": "table", "database": database_id}
        return self._database(database_id)

    def _database(self, database_id: str) -> dict:
        record = self.records[self._known(database_id)]
        if record["type"] != "child_database":
            raise Rejected(404, "object_not_found", f"Could not find database with ID: {database_id}")
        sources = [{"id": source_id, "name": record["content"]["title"]} for source_id, source in self.sources.items() if source["database"] == database_id]
        return {"object": "database", "id": database_id, "data_sources": sources, "created_by": {"id": record["author"]}}

    def _source(self, source_id: str) -> dict:
        if source_id not in self.sources:
            raise Rejected(404, "object_not_found", f"Could not find data_source with ID: {source_id}")
        return {"object": "data_source", "id": source_id, "properties": self.sources[source_id]["properties"]}

    def _values(self, source_id: str, given: dict) -> dict:
        schema = self.sources[source_id]["properties"]
        stored = {}
        for name, value in given.items():
            if name not in schema:
                raise Rejected(400, "validation_error", f"{name} is not a property that exists")
            kind = schema[name]["type"]
            if set(value) - {"type"} != {kind}:
                raise Rejected(400, "validation_error", f"{name} is expected to be {kind}")
            content = value[kind]
            if kind in ("title", "rich_text"):
                content = _stored_rich_text(content)
            elif kind == "select":
                if set(content) != {"name"} or "," in content["name"] or not content["name"]:
                    raise Rejected(400, "validation_error", f"{name}: a select option needs a name without commas")
            elif kind == "multi_select":
                if any(set(chosen) != {"name"} or "," in chosen["name"] or not chosen["name"] for chosen in content):
                    raise Rejected(400, "validation_error", f"{name}: a select option needs a name without commas")
            elif kind == "number":
                if not isinstance(content, int | float) or isinstance(content, bool):
                    raise Rejected(400, "validation_error", f"{name} should be a number")
            elif kind == "date":
                date.fromisoformat(content["start"])
            elif not isinstance(content, bool):
                raise Rejected(400, "validation_error", f"{name} should be a checkbox")
            stored[name] = content
        return stored

    def _row(self, page_id: str) -> dict:
        record = self.records[page_id]
        source_id = next(source_id for source_id, source in self.sources.items() if page_id in source["rows"])
        schema = self.sources[source_id]["properties"]
        return {
            "object": "page",
            "id": page_id,
            "url": self.url(page_id),
            "in_trash": False,
            "parent": {"type": "data_source_id", "data_source_id": source_id},
            "created_by": {"object": "user", "id": record["author"]},
            "properties": {
                name: {"id": definition["id"], "type": definition["type"], definition["type"]: record["content"]["properties"].get(name, EMPTY[definition["type"]])}
                for name, definition in schema.items()
            },
        }

    def _create_row(self, body: dict) -> dict:
        if not set(body) <= {"parent", "properties", "children"}:
            raise Rejected(400, "validation_error", f"unknown body parameters: {sorted(body)}")
        source_id = body["parent"]["data_source_id"]
        if source_id not in self.sources:
            raise Rejected(404, "object_not_found", f"Could not find data_source with ID: {source_id}")
        values = self._values(source_id, body["properties"])
        page_id = self._store("page", {"properties": values}, None, None, BOT)
        self.sources[source_id]["rows"].append(page_id)
        self._insert(page_id, None, body.get("children", []), 1)
        return self._row(page_id)

    def _update_row(self, page_id: str, body: dict) -> dict:
        if set(body) != {"properties"} or self.records[self._known(page_id)]["type"] != "page":
            raise Rejected(400, "validation_error", "a row update takes properties")
        source_id = next(source_id for source_id, source in self.sources.items() if page_id in source["rows"])
        self.records[page_id]["content"]["properties"].update(self._values(source_id, body["properties"]))
        return self._row(page_id)

    def _query(self, source_id: str, body: dict, named: list[str]) -> dict:
        if not set(body) <= {"page_size", "start_cursor"} or not 1 <= body.get("page_size", 100) <= 100:
            raise Rejected(400, "validation_error", "unexpected query")
        rows = self.sources[source_id]["rows"]
        start = rows.index(body["start_cursor"]) if "start_cursor" in body else 0
        stop = start + body.get("page_size", 100)
        return {
            "object": "list",
            "results": [self._listed_row(source_id, page_id, named) for page_id in rows[start:stop]],
            "has_more": stop < len(rows),
            "next_cursor": rows[stop] if stop < len(rows) else None,
        }

    def _listed_row(self, source_id: str, page_id: str, named: list[str]) -> dict:
        schema = self.sources[source_id]["properties"]
        unknown = [name for name in named if name not in schema]
        if unknown:
            raise Rejected(400, "validation_error", f"filter_properties names unknown properties: {unknown}")
        row = self._row(page_id)
        shown = named or [name for name, definition in schema.items() if definition["type"] == "title"]
        return {**row, "properties": {name: row["properties"][name] for name in shown}}

    def _list_views(self, params: httpx.QueryParams) -> dict:
        self._database(params["database_id"])
        found = [{"object": "view", "id": view_id} for view_id, view in self.views.items() if view["database"] == params["database_id"]]
        return {"object": "list", "results": found, "has_more": False, "next_cursor": None}

    def _view_of(self, view_id: str) -> dict:
        if view_id not in self.views:
            raise Rejected(404, "object_not_found", f"Could not find view with ID: {view_id}")
        return {"object": "view", "id": view_id, **self.views[view_id]}

    def _create_view(self, body: dict) -> dict:
        allowed = {"database_id", "data_source_id", "name", "type", "configuration", "filter", "sorts"}
        if not {"database_id", "data_source_id", "name", "type"} <= set(body) <= allowed:
            raise Rejected(400, "validation_error", f"unexpected view body: {sorted(body)}")
        schema = self.sources[body["data_source_id"]]["properties"]
        configuration = body["configuration"]
        group = configuration.get("group_by")
        if configuration["type"] != body["type"] or (body["type"] == "board" and group is None):
            raise Rejected(400, "validation_error", "the configuration does not fit the view type")
        if group is not None:
            grouped = [definition for definition in schema.values() if definition["id"] == group["property_id"]]
            if not grouped or grouped[0]["type"] != group["type"] or group["sort"]["type"] not in ("manual", "ascending", "descending"):
                raise Rejected(400, "validation_error", "group_by does not name a property of its type")
        named = [body["filter"]["property"], *(sort["property"] for sort in body.get("sorts", []))]
        if any(name not in schema for name in named):
            raise Rejected(400, "validation_error", "a filter or a sort names an unknown property")
        view_id = self._new_id()
        self.views[view_id] = {"name": body["name"], "type": body["type"], "database": body["database_id"], "configuration": configuration, "filter": body["filter"]}
        return self._view_of(view_id)


@pytest.fixture
def notion() -> FakeCardNotion:
    return FakeCardNotion()


def publish(notion: FakeCardNotion, cards, retired=()):
    publisher = CardBasePublisher(httpx.Client(transport=notion.transport()), TOKEN, notion.root, sleep=lambda seconds: None)
    notion.writes.clear()
    return publisher.publish(cards, retired)


def checked(found, verification: Verification = Verification.CONFIRMED, note: str | None = None):
    verdict = {"verification": verification, "verification_note": note, "verified_on": date(2026, 12, 27), "sources": (SPEC,)}
    return Card.model_validate(found.model_dump() | verdict)


def test_the_first_publish_makes_a_database_under_the_root_with_a_row_for_each_interview_card(notion):
    exness = asked("p1", Outcome.REJECTED).model_copy(
        update={"company": "Exness", "stage": Stage.TECHNICAL, "asked_on": date(2026, 5, 1)}
    )
    voodoo = asked("p2", Outcome.OFFER).model_copy(update={"company": "Voodoo", "stage": Stage.FINAL, "asked_on": date(2026, 7, 9)})
    cards = [
        checked(card("q-0001", MAP, occurrences=(exness, voodoo, exness)).model_copy(update={"subtopic": "Slice, array, string"})),
        card("q-0002", CONFLICT, kind=CardKind.BEHAVIOURAL),
        card("q-0003", "owner note?", origin=Origin.OWNER_NOTE),
    ]

    published = publish(notion, cards)

    rows = notion.rows()
    assert notion.lines(notion.root) == ["child_database"]
    assert (published.database_created, published.rows, published.created) == (True, 2, ("q-0001", "q-0002"))
    assert sorted(rows) == ["q-0001", "q-0002"]
    values = {name: notion.value(rows["q-0001"], name) for name in SCHEMA}
    assert values == {
        QUESTION: MAP,
        TOPIC: "Go",
        SUBTOPIC: "Slice; array; string",
        KIND: "Теория",
        LANGUAGE: "en",
        TIMES_ASKED: 3,
        COMPANIES: ["Exness", "Voodoo"],
        STAGES: ["Техническое интервью", "Финал"],
        OUTCOMES: ["Отказ", "Оффер"],
        LAST_ASKED: "2026-07-09",
        VERIFICATION: "Подтверждено",
        CARD_ID: "q-0001",
        RETIRED: False,
        SUCCESSOR: "",
        PRINT: values[PRINT],
    }
    assert (notion.value(rows["q-0002"], KIND), notion.value(rows["q-0002"], VERIFICATION)) == ("Поведенческий", "Ждёт проверки")
    assert notion.writes == ["POST /v1/databases", "POST /v1/views", "POST /v1/views", "POST /v1/pages", "POST /v1/pages"]


def test_a_card_that_waits_for_a_check_says_so(notion):
    publish(notion, [card("q-0001", MAP)])

    assert notion.value(notion.rows()["q-0001"], VERIFICATION) == "Ждёт проверки"


def test_a_behavioural_row_says_it_was_checked_against_the_recording(notion):
    post = "https://example.test/posts/p1"
    story = card("q-0001", CONFLICT, kind=CardKind.BEHAVIOURAL)
    faithful = checked(story).model_copy(update={"sources": (post,)})
    trimmed = checked(story.model_copy(update={"id": "q-0002"}), Verification.CORRECTED, "A figure was not said.").model_copy(
        update={"sources": (post,)}
    )

    publish(notion, [faithful, trimmed])

    said = {name: [line for line in notion.lines(row) if line.startswith("paragraph: ")][-1] for name, row in notion.rows().items()}
    assert said == {
        "q-0001": "paragraph: Сверено с записью собеседования.",
        "q-0002": "paragraph: Исправлено по записи собеседования: A figure was not said.",
    }


def test_the_body_of_a_row_holds_the_whole_card(notion):
    first = asked("p1", Outcome.REJECTED).model_copy(update={"company": "Exness", "stage": Stage.TECHNICAL})
    second = asked("p2").model_copy(update={"asked_on": date(2026, 9, 3)})
    whole = card("q-0001", MAP, occurrences=(first, second), terms=(Term(name="bucket", explanation="a group of slots"),)).model_copy(
        update={
            "answer": "A hash table.\n\n- buckets of `eight` slots\n\n```go\nm := map[string]int{}\n```",
            "common_mistake": "People say it is ordered.",
            "follow_ups": ("What about growth?",),
            "verification": Verification.CORRECTED,
            "verification_note": "The spec says a map is unordered.",
            "verified_on": date(2026, 12, 27),
            "sources": (SPEC, "https://go.dev/blog/maps"),
        }
    )

    publish(notion, [whole])

    assert notion.lines(notion.rows()["q-0001"]) == [
        "heading_3: Ответ",
        "paragraph: A hash table.",
        "bulleted_list_item: buckets of `eight` slots",
        "code: m := map[string]int{}",
        "heading_3: Обязательно сказать",
        "bulleted_list_item: first point",
        "bulleted_list_item: second point",
        "heading_3: Плюсом",
        "bulleted_list_item: a bonus point",
        "heading_3: Типичная ошибка",
        "paragraph: People say it is ordered.",
        "heading_3: Что спрашивают следом",
        "bulleted_list_item: What about growth?",
        "heading_3: Термины",
        "bulleted_list_item: bucket — a group of slots",
        "heading_3: Проверка",
        "paragraph: Исправлено по источникам: The spec says a map is unordered.",
        f"bulleted_list_item: {SPEC} -> {SPEC}",
        "bulleted_list_item: https://go.dev/blog/maps -> https://go.dev/blog/maps",
        "heading_3: Где спрашивали",
        "bulleted_list_item: 2026-09-03 · Пройдено — Interview p2 -> https://example.test/posts/p2",
        "bulleted_list_item: 2026-05-01 · Exness · Техническое интервью · Отказ — Interview p1 -> https://example.test/posts/p1",
    ]


def test_a_card_with_nothing_to_check_says_so_and_has_no_section_about_the_check(notion):
    story = card("q-0001", CONFLICT, kind=CardKind.BEHAVIOURAL).model_copy(update={"verification": Verification.NOT_APPLICABLE})

    publish(notion, [story])

    row = notion.rows()["q-0001"]
    assert notion.value(row, VERIFICATION) == "Не проверяется"
    assert "heading_3: Проверка" not in notion.lines(row)


def test_a_second_run_without_changes_writes_nothing(notion):
    cards = [checked(card("q-0001", MAP)), card("q-0002", CONFLICT, kind=CardKind.BEHAVIOURAL)]
    publish(notion, cards)
    before = json.dumps(notion.records, sort_keys=True)

    again = publish(notion, cards)

    assert notion.writes == []
    assert (again.write_requests, again.created, again.updated, again.views_created, again.database_created) == (0, (), (), (), False)
    assert again.read_requests > 0
    assert json.dumps(notion.records, sort_keys=True) == before


def test_a_changed_card_is_updated_in_its_row_and_what_the_owner_added_stays(notion):
    cards = [card("q-0001", MAP), card("q-0002", CHANNEL)]
    publish(notion, cards)
    row = notion.rows()["q-0001"]
    notion.owner_adds_property("Мой статус", "select")
    notion.owner_sets(row, "Мой статус", {"name": "учу"})
    answer = notion.child(row, f"The answer to: {MAP}")
    owner_note = notion.owner_adds(row, "paragraph", "Моя пометка", before=notion.child(row, "Обязательно сказать"))
    key_point = notion.child(row, "first point")
    untouched = json.dumps(notion.records[notion.rows()["q-0002"]], sort_keys=True)

    changed = checked(cards[0].model_copy(update={"answer": "A better answer."}))
    published = publish(notion, [changed, cards[1]])

    assert (published.created, published.updated) == ((), ("q-0001",))
    assert notion.rows()["q-0001"] == row
    assert notion.value(row, "Мой статус") == "учу"
    assert notion.lines(row) == [
        "heading_3: Ответ",
        "paragraph: A better answer.",
        "paragraph: Моя пометка",
        "heading_3: Обязательно сказать",
        "bulleted_list_item: first point",
        "bulleted_list_item: second point",
        "heading_3: Плюсом",
        "bulleted_list_item: a bonus point",
        "heading_3: Проверка",
        "paragraph: Подтверждено по источникам.",
        f"bulleted_list_item: {SPEC} -> {SPEC}",
        "heading_3: Где спрашивали",
        "bulleted_list_item: 2026-05-01 · Пройдено — Interview p1 -> https://example.test/posts/p1",
    ]
    assert answer not in notion.records
    assert (owner_note in notion.records, key_point in notion.records) == (True, True)
    assert notion.value(row, VERIFICATION) == "Подтверждено"
    assert json.dumps(notion.records[notion.rows()["q-0002"]], sort_keys=True) == untouched
    assert all(not write.startswith("POST /v1/pages") for write in notion.writes)
    assert publish(notion, [changed, cards[1]]).write_requests == 0


def test_a_property_the_owner_edited_survives_a_change_of_the_body_only(notion):
    first = card("q-0001", MAP)
    publish(notion, [first])
    row = notion.rows()["q-0001"]
    notion.owner_sets(row, TOPIC, {"name": "Go (моё)"})

    publish(notion, [first])
    publish(notion, [first.model_copy(update={"answer": "A better answer."})])

    assert notion.value(row, TOPIC) == "Go (моё)"
    assert "paragraph: A better answer." in notion.lines(row)


def test_a_section_that_the_card_lost_is_removed_and_the_rest_keeps_its_blocks(notion):
    first = card("q-0001", MAP).model_copy(update={"common_mistake": "People say it is ordered."})
    publish(notion, [first])
    row = notion.rows()["q-0001"]
    kept = notion.child(row, "first point")

    publish(notion, [first.model_copy(update={"common_mistake": None, "bonus_points": ()})])

    assert notion.lines(row) == [
        "heading_3: Ответ",
        f"paragraph: The answer to: {MAP}",
        "heading_3: Обязательно сказать",
        "bulleted_list_item: first point",
        "bulleted_list_item: second point",
        "heading_3: Где спрашивали",
        "bulleted_list_item: 2026-05-01 · Пройдено — Interview p1 -> https://example.test/posts/p1",
    ]
    assert kept in notion.records


def test_a_new_card_gets_a_row_and_the_other_rows_are_not_touched(notion):
    first = card("q-0001", MAP)
    publish(notion, [first])

    published = publish(notion, [first, card("q-0002", CHANNEL)])

    assert (published.created, published.updated, notion.writes) == (("q-0002",), (), ["POST /v1/pages"])


def test_a_retired_card_keeps_its_row_marked_and_pointing_at_the_successor(notion):
    kept, merged = card("q-0001", MAP), card("q-0002", "How does a Go map work?")
    publish(notion, [kept, merged])
    rows = notion.rows()
    body = notion.lines(rows["q-0002"])

    published = publish(notion, [kept], retired=(Retired(id="q-0002", successor="q-0001"), Retired(id="q-0009", successor="q-0001")))

    assert (published.retired, published.rows, notion.writes) == (("q-0002",), 2, [f"PATCH /v1/pages/{rows['q-0002']}"])
    assert notion.rows() == rows
    assert (notion.value(rows["q-0002"], RETIRED), notion.value(rows["q-0002"], SUCCESSOR)) == (True, "q-0001")
    assert notion.link(rows["q-0002"], SUCCESSOR) == notion.url(rows["q-0001"])
    assert notion.lines(rows["q-0002"]) == body
    assert notion.value(rows["q-0001"], RETIRED) is False
    again = publish(notion, [kept], retired=(Retired(id="q-0002", successor="q-0001"),))
    assert (again.write_requests, again.retired) == (0, ())


def test_views_by_topic_and_by_verification_are_made_once(notion):
    publish(notion, [card("q-0001", MAP)])

    views = {view["name"]: view for view in notion.views.values()}
    properties = notion.sources[notion.source]["properties"]
    assert sorted(views) == ["Default view", TOPIC_VIEW, VERIFICATION_VIEW]
    assert (views[TOPIC_VIEW]["type"], views[TOPIC_VIEW]["configuration"]["group_by"]["property_id"]) == ("table", properties[TOPIC]["id"])
    assert (views[VERIFICATION_VIEW]["type"], views[VERIFICATION_VIEW]["configuration"]["group_by"]["property_id"]) == (
        "board",
        properties[VERIFICATION]["id"],
    )
    assert views[VERIFICATION_VIEW]["filter"] == {"property": RETIRED, "checkbox": {"equals": False}}
    assert publish(notion, [card("q-0001", MAP)]).views_created == ()
    removed = next(view_id for view_id, view in notion.views.items() if view["name"] == TOPIC_VIEW)
    del notion.views[removed]
    assert publish(notion, [card("q-0001", MAP)]).views_created == (TOPIC_VIEW,)


def test_the_old_sections_the_behavioural_page_and_the_owner_blocks_are_left_alone():
    base = knowledge_base()
    notion = FakeCardNotion()
    notion.records, notion.root, notion._issued = base.records, base.root, base._issued
    java = notion.page("Java / JVM / многопоточность / reactive")
    notion._insert(java, None, [{"object": "block", "type": "heading_2", "heading_2": {"rich_text": [{"text": {"content": "Вопросы с собеседований"}}]}}], 1)
    notion._store("child_page", {"title": SOFT_PAGE_TITLE}, notion.root, None, BOT)
    owner_before = notion.owner_content()
    lines_before = notion.lines(notion.root)

    publish(notion, [card("q-0001", MAP), card("q-0002", CONFLICT, kind=CardKind.BEHAVIOURAL)])

    assert notion.owner_content() == owner_before
    assert notion.lines(notion.root) == [*lines_before, "child_database"]
    assert notion.lines(java)[-1] == "heading_2: Вопросы с собеседований"
    assert all(not write.startswith("DELETE") for write in notion.writes)


def test_a_database_with_that_title_made_by_someone_else_stops_the_publish(notion):
    notion.owner_makes_database(DATABASE_TITLE)

    with pytest.raises(UnexpectedLayout, match="this integration did not create it"):
        publish(notion, [card("q-0001", MAP)])

    assert notion.writes == []


def test_a_row_the_owner_added_by_hand_is_ignored(notion):
    publish(notion, [card("q-0001", MAP)])
    notion.owner_adds_row("Мой вопрос")

    published = publish(notion, [card("q-0001", MAP)])

    assert (published.write_requests, published.rows) == (0, 1)


def test_a_row_of_an_unknown_card_stops_the_publish(notion):
    publish(notion, [card("q-0001", MAP), card("q-0002", CHANNEL)])

    with pytest.raises(UnexpectedLayout, match="neither in the base nor retired: q-0002"):
        publish(notion, [card("q-0001", MAP)])

    assert notion.writes == []


def test_a_renamed_property_stops_the_publish_with_its_name(notion):
    publish(notion, [card("q-0001", MAP)])
    notion.owner_renames_property(CARD_ID, "Номер")

    with pytest.raises(UnexpectedLayout, match="no rich_text property 'ID карточки'"):
        publish(notion, [card("q-0001", MAP)])

    assert notion.writes == []


def test_a_long_body_is_sent_in_parts_and_the_print_is_written_last(notion):
    long = card("q-0001", MAP).model_copy(update={"answer": "\n".join(f"- item {number}" for number in range(1, 151))})

    publish(notion, [long])

    row = notion.rows()["q-0001"]
    lines = notion.lines(row)
    assert lines[:3] == ["heading_3: Ответ", "bulleted_list_item: item 1", "bulleted_list_item: item 2"]
    assert (lines[150], lines[151], lines[-2]) == ("bulleted_list_item: item 150", "heading_3: Обязательно сказать", "heading_3: Где спрашивали")
    assert notion.writes[-3:] == ["POST /v1/pages", f"PATCH /v1/blocks/{row}/children", f"PATCH /v1/pages/{row}"]
    assert publish(notion, [long]).write_requests == 0


def test_the_stored_base_is_published_with_the_notes_of_its_cards(notion, tmp_path):
    (tmp_path / "data").mkdir()
    store = Store(tmp_path / "data")
    disputed = checked(card("q-0001", MAP), Verification.DISPUTED, "It depends on the Go version.")
    outline = (TopicOutline(topic="Go", subtopics=("Map",)),)
    store.save_cards((disputed, card("q-0002", CHANNEL)), (), outline, datetime(2026, 12, 27, tzinfo=UTC))
    publisher = CardBasePublisher(httpx.Client(transport=notion.transport()), TOKEN, notion.root, sleep=lambda seconds: None)

    published = publish_card_base(publisher, store)

    assert published.created == ("q-0001", "q-0002")
    assert "paragraph: Спорно: It depends on the Go version." in notion.lines(notion.rows()["q-0001"])

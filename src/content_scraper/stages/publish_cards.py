import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from content_scraper.cards import Card, CardKind, Occurrence, Origin, Outcome, Retired, Stage, Verification
from content_scraper.stages.publish_notion import (
    DROPPED_WRITE_PAUSE_SECONDS,
    MAX_ARRAY_ITEMS,
    NotionPublisher,
    UnexpectedLayout,
    _block,
    _body_blocks,
    _items,
    _text_blocks,
    _title,
    _whole,
    reads_only,
)

DATABASE_TITLE = "Карточки с собеседований"
QUESTION = "Вопрос"
TOPIC = "Тема"
SUBTOPIC = "Подтема"
KIND = "Вид"
LANGUAGE = "Язык"
TIMES_ASKED = "Сколько раз спрашивали"
COMPANIES = "Компании"
STAGES = "Этапы"
OUTCOMES = "Исходы"
LAST_ASKED = "Последний раз"
VERIFICATION = "Проверка"
CARD_ID = "ID карточки"
RETIRED = "Снята"
SUCCESSOR = "Заменена на"
PRINT = "Отпечаток"

NOT_FACT_CHECKED = "Не проверяется"
WAITS_FOR_CHECK = "Ждёт проверки"
VERIFICATION_LABELS = {
    Verification.CONFIRMED: "Подтверждено",
    Verification.CORRECTED: "Исправлено",
    Verification.DISPUTED: "Спорно",
    Verification.NOT_APPLICABLE: NOT_FACT_CHECKED,
}
VERIFICATION_OPTIONS = (
    (WAITS_FOR_CHECK, "gray"),
    (VERIFICATION_LABELS[Verification.CONFIRMED], "green"),
    (VERIFICATION_LABELS[Verification.CORRECTED], "blue"),
    (VERIFICATION_LABELS[Verification.DISPUTED], "red"),
    (NOT_FACT_CHECKED, "default"),
)
KIND_LABELS = {
    CardKind.THEORY: "Теория",
    CardKind.CODE: "Код",
    CardKind.DESIGN: "Проектирование",
    CardKind.EXPERIENCE: "Опыт",
    CardKind.BEHAVIOURAL: "Поведенческий",
}
OUTCOME_LABELS = {
    Outcome.PASSED: "Пройдено",
    Outcome.OFFER: "Оффер",
    Outcome.REJECTED: "Отказ",
    Outcome.WITHDREW: "Кандидат отказался",
    Outcome.UNKNOWN: "Неизвестно",
}
STAGE_LABELS = {
    Stage.HR_SCREENING: "HR-скрининг",
    Stage.TECHNICAL_SCREENING: "Технический скрининг",
    Stage.TECHNICAL: "Техническое интервью",
    Stage.SYSTEM_DESIGN: "System design",
    Stage.TAKE_HOME_REVIEW: "Разбор тестового",
    Stage.BEHAVIOURAL: "Поведенческое интервью",
    Stage.HIRING_MANAGER: "С руководителем",
    Stage.FINAL: "Финал",
    Stage.MOCK: "Мок-интервью",
}
SCHEMA: dict[str, dict] = {
    QUESTION: {"title": {}},
    TOPIC: {"select": {}},
    SUBTOPIC: {"select": {}},
    KIND: {"select": {"options": [{"name": label} for label in KIND_LABELS.values()]}},
    LANGUAGE: {"select": {}},
    TIMES_ASKED: {"number": {}},
    COMPANIES: {"multi_select": {}},
    STAGES: {"multi_select": {}},
    OUTCOMES: {"multi_select": {}},
    LAST_ASKED: {"date": {}},
    VERIFICATION: {"select": {"options": [{"name": name, "color": color} for name, color in VERIFICATION_OPTIONS]}},
    CARD_ID: {"rich_text": {}},
    RETIRED: {"checkbox": {}},
    SUCCESSOR: {"rich_text": {}},
    PRINT: {"rich_text": {}},
}

SECTION_HEADING = "heading_3"
PROPERTIES_PRINT = "props"
ANSWER = "answer"
SECTION_TITLES = {
    ANSWER: "Ответ",
    "key": "Обязательно сказать",
    "bonus": "Плюсом",
    "mistake": "Типичная ошибка",
    "follow": "Что спрашивают следом",
    "terms": "Термины",
    "check": "Проверка",
    "asked": "Где спрашивали",
}
CHECK_LINES = {
    Verification.CONFIRMED: "Подтверждено по источникам.",
    Verification.CORRECTED: "Исправлено по источникам:",
    Verification.DISPUTED: "Спорно:",
}
RECORDING_CHECK_LINES = CHECK_LINES | {
    Verification.CONFIRMED: "Сверено с записью собеседования.",
    Verification.CORRECTED: "Исправлено по записи собеседования:",
}
TOPIC_VIEW = "По темам"
VERIFICATION_VIEW = "Проверка"
PART_SEPARATOR = " · "
TITLE_SEPARATOR = " — "
PRINT_CHARS = 10


@dataclass(frozen=True)
class Published:
    rows: int
    created: tuple[str, ...]
    updated: tuple[str, ...]
    retired: tuple[str, ...]
    views_created: tuple[str, ...]
    database_created: bool
    write_requests: int
    read_requests: int


@dataclass(frozen=True)
class _Row:
    page_id: str
    url: str
    prints: dict[str, str]
    retired: bool
    successor: str


def option(name: str) -> str:
    return name.replace(",", ";")


def verification_label(card: Card) -> str:
    if card.verification is Verification.UNCHECKED:
        return WAITS_FOR_CHECK
    return VERIFICATION_LABELS[card.verification]


def row_properties(card: Card) -> dict:
    def chosen(names: Sequence[str]) -> dict:
        return {"multi_select": [{"name": option(name)} for name in dict.fromkeys(names)]}

    asked = card.occurrences
    return {
        QUESTION: {"title": _title(card.question)},
        TOPIC: {"select": {"name": option(card.topic)}},
        SUBTOPIC: {"select": {"name": option(card.subtopic)}},
        KIND: {"select": {"name": KIND_LABELS[card.kind]}},
        LANGUAGE: {"select": {"name": card.language}},
        TIMES_ASKED: {"number": len(asked)},
        COMPANIES: chosen([occurrence.company for occurrence in asked if occurrence.company is not None]),
        STAGES: chosen([STAGE_LABELS[occurrence.stage] for occurrence in asked if occurrence.stage is not None]),
        OUTCOMES: chosen([OUTCOME_LABELS[occurrence.outcome] for occurrence in asked]),
        LAST_ASKED: {"date": {"start": max(occurrence.asked_on for occurrence in asked).isoformat()}},
        VERIFICATION: {"select": {"name": verification_label(card)}},
        CARD_ID: {"rich_text": _title(card.id)},
    }


def row_sections(card: Card) -> dict[str, list[dict]]:
    def listed(lines: Sequence[str]) -> list[dict]:
        return [block for line in lines for block in _text_blocks("bulleted_list_item", line)]

    sections = {ANSWER: _body_blocks(card.answer), "key": listed(card.key_points)}
    if card.bonus_points:
        sections["bonus"] = listed(card.bonus_points)
    if card.common_mistake is not None:
        sections["mistake"] = _text_blocks("paragraph", card.common_mistake)
    if card.follow_ups:
        sections["follow"] = listed(card.follow_ups)
    if card.terms:
        sections["terms"] = listed([f"{term.name}{TITLE_SEPARATOR}{term.explanation}" for term in card.terms])
    if card.verification in CHECK_LINES:
        line = (RECORDING_CHECK_LINES if card.kind is CardKind.BEHAVIOURAL else CHECK_LINES)[card.verification]
        if card.verification_note is not None:
            line = f"{line} {card.verification_note}"
        sections["check"] = [
            _block("paragraph", _whole(_items(line))),
            *(_block("bulleted_list_item", _title(source, source)) for source in card.sources),
        ]
    newest_first = sorted(card.occurrences, key=lambda occurrence: (occurrence.asked_on, occurrence.post_id), reverse=True)
    sections["asked"] = [_block("bulleted_list_item", _asked_line(occurrence)) for occurrence in newest_first]
    return sections


def _asked_line(occurrence: Occurrence) -> list[dict]:
    parts = [occurrence.asked_on.isoformat()]
    if occurrence.company is not None:
        parts.append(occurrence.company)
    if occurrence.stage is not None:
        parts.append(STAGE_LABELS[occurrence.stage])
    parts.append(OUTCOME_LABELS[occurrence.outcome])
    return _whole([*_items(f"{PART_SEPARATOR.join(parts)}{TITLE_SEPARATOR}"), *_items(occurrence.title, occurrence.url)])


def _print(content: object) -> str:
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:PRINT_CHARS]


def _written_prints(prints: Mapping[str, str]) -> str:
    return " ".join(f"{name}={value}" for name, value in prints.items())


def _read_prints(text: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in text.split())


def _heading(key: str) -> dict:
    return _block(SECTION_HEADING, _title(SECTION_TITLES[key]))


def _plain(rich_text: list[dict]) -> str:
    return "".join(item["plain_text"] for item in rich_text)


@dataclass
class _Begun:
    created: set[str] = field(default_factory=set)
    updated: set[str] = field(default_factory=set)
    retired: set[str] = field(default_factory=set)
    views: set[str] = field(default_factory=set)
    database: bool = False


class CardBasePublisher(NotionPublisher):
    write_requests = 0
    read_requests = 0

    def publish(self, cards: Sequence[Card], retired: Sequence[Retired]) -> Published:
        asked = sorted((card for card in cards if card.origin is Origin.INTERVIEW), key=lambda card: card.id)
        wanted = {card.id: (row_properties(card), row_sections(card)) for card in asked}
        successors = {entry.id: entry.successor for entry in retired}
        begun = _Begun()
        rows = self._from_what_notion_holds(lambda: self._written(wanted, successors, begun))
        return Published(
            rows=rows,
            created=tuple(card_id for card_id in wanted if card_id in begun.created),
            updated=tuple(card_id for card_id in wanted if card_id in begun.updated - begun.created),
            retired=tuple(card_id for card_id in successors if card_id in begun.retired),
            views_created=tuple(name for name in (TOPIC_VIEW, VERIFICATION_VIEW) if name in begun.views),
            database_created=begun.database,
            write_requests=self.write_requests,
            read_requests=self.read_requests,
        )

    def _written(self, wanted: Mapping[str, tuple[dict, dict[str, list[dict]]]], successors: Mapping[str, str], begun: _Begun) -> int:
        database_id, source_id = self._database(begun)
        properties = self._schema(source_id)
        self._views(database_id, source_id, properties, begun)
        rows = self._rows(source_id)
        unknown = sorted(set(rows) - set(wanted) - set(successors))
        if unknown:
            raise UnexpectedLayout(f"rows of cards that are neither in the base nor retired: {', '.join(unknown)}")
        for card_id, (values, sections) in wanted.items():
            prints = {PROPERTIES_PRINT: _print(values)} | {key: _print(blocks) for key, blocks in sections.items()}
            row = rows.get(card_id)
            if row is None and card_id in begun.created:
                row = self._listed_late(source_id, card_id)
                if row is not None:
                    rows[card_id] = row
            if row is None:
                begun.created.add(card_id)
                rows[card_id] = self._create(source_id, values, sections, prints)
            elif row.prints != prints or row.retired:
                begun.updated.add(card_id)
                self._update(row, values, sections, prints)
        for card_id, successor in successors.items():
            row = rows.get(card_id)
            if row is not None and card_id not in wanted and not (row.retired and row.successor == successor):
                begun.retired.add(card_id)
                self._retire(row, successor, rows.get(successor))
        return len(rows)

    def _call(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
        if reads_only(method, path):
            self.read_requests += 1
        else:
            self.write_requests += 1
        return super()._call(method, path, body, params)

    def _database(self, begun: _Begun) -> tuple[str, str]:
        found = [
            block
            for block in self._children(self._root_page_id)
            if block["type"] == "child_database" and block["child_database"]["title"] == DATABASE_TITLE
        ]
        if len(found) > 1:
            raise UnexpectedLayout(f"{len(found)} databases are titled {DATABASE_TITLE!r}")
        if found:
            (block,) = found
            if not self._is_own(block):
                raise UnexpectedLayout(f"database {DATABASE_TITLE!r} exists but this integration did not create it")
            database = self._call("GET", f"/databases/{block['id']}")
        else:
            begun.database = True
            database = self._call(
                "POST",
                "/databases",
                {
                    "parent": {"type": "page_id", "page_id": self._root_page_id},
                    "title": _title(DATABASE_TITLE),
                    "is_inline": False,
                    "initial_data_source": {"properties": SCHEMA},
                },
            )
        sources = database["data_sources"]
        if len(sources) != 1:
            raise UnexpectedLayout(f"database {DATABASE_TITLE!r} has {len(sources)} data sources, expected one")
        return database["id"], sources[0]["id"]

    def _schema(self, source_id: str) -> dict[str, dict]:
        properties = self._call("GET", f"/data_sources/{source_id}")["properties"]
        for name, definition in SCHEMA.items():
            (kind,) = definition
            if name not in properties or properties[name]["type"] != kind:
                raise UnexpectedLayout(f"database {DATABASE_TITLE!r} has no {kind} property {name!r}")
        return properties

    def _views(self, database_id: str, source_id: str, properties: dict[str, dict], begun: _Begun) -> None:
        names = set()
        params = {"database_id": database_id, "page_size": str(MAX_ARRAY_ITEMS)}
        while True:
            listed = self._call("GET", "/views", params=params)
            names.update(self._call("GET", f"/views/{view['id']}")["name"] for view in listed["results"])
            if not listed["has_more"]:
                break
            params = {**params, "start_cursor": listed["next_cursor"]}

        def grouped(name: str) -> dict:
            return {"type": "select", "property_id": properties[name]["id"], "sort": {"type": "manual"}}

        wanted = {
            TOPIC_VIEW: {
                "type": "table",
                "configuration": {"type": "table", "group_by": grouped(TOPIC)},
                "sorts": [{"property": TIMES_ASKED, "direction": "descending"}],
            },
            VERIFICATION_VIEW: {"type": "board", "configuration": {"type": "board", "group_by": grouped(VERIFICATION)}},
        }
        for name, view in wanted.items():
            if name not in names:
                begun.views.add(name)
                self._call(
                    "POST",
                    "/views",
                    {
                        "database_id": database_id,
                        "data_source_id": source_id,
                        "name": name,
                        "filter": {"property": RETIRED, "checkbox": {"equals": False}},
                        **view,
                    },
                )

    def _rows(self, source_id: str) -> dict[str, _Row]:
        rows: dict[str, _Row] = {}
        body: dict = {"page_size": MAX_ARRAY_ITEMS}
        while True:
            listed = self._call(
                "POST", f"/data_sources/{source_id}/query", body, {"filter_properties": [CARD_ID, PRINT, RETIRED, SUCCESSOR]}
            )
            for page in listed["results"]:
                if not self._is_own(page):
                    continue
                values = page["properties"]
                card_id = _plain(values[CARD_ID]["rich_text"])
                if not card_id or card_id in rows:
                    raise UnexpectedLayout(f"row {page['id']} of this integration has the card id {card_id!r}: empty or repeated")
                rows[card_id] = _Row(
                    page_id=page["id"],
                    url=page["url"],
                    prints=_read_prints(_plain(values[PRINT]["rich_text"])),
                    retired=values[RETIRED]["checkbox"],
                    successor=_plain(values[SUCCESSOR]["rich_text"]),
                )
            if not listed["has_more"]:
                return rows
            body = {**body, "start_cursor": listed["next_cursor"]}

    def _listed_late(self, source_id: str, card_id: str) -> _Row | None:
        self._sleep(DROPPED_WRITE_PAUSE_SECONDS)
        return self._rows(source_id).get(card_id)

    def _create(self, source_id: str, values: dict, sections: dict[str, list[dict]], prints: dict[str, str]) -> _Row:
        blocks = [block for key, content in sections.items() for block in (_heading(key), *content)]
        written = {PRINT: {"rich_text": _title(_written_prints(prints))}}
        fits = len(blocks) <= MAX_ARRAY_ITEMS
        page = self._call(
            "POST",
            "/pages",
            {
                "parent": {"type": "data_source_id", "data_source_id": source_id},
                "properties": {**values, RETIRED: {"checkbox": False}, **(written if fits else {})},
                "children": blocks[:MAX_ARRAY_ITEMS],
            },
        )
        if not fits:
            for start in range(MAX_ARRAY_ITEMS, len(blocks), MAX_ARRAY_ITEMS):
                self._append(page["id"], blocks[start : start + MAX_ARRAY_ITEMS], None)
            self._call("PATCH", f"/pages/{page['id']}", {"properties": written})
        return _Row(page_id=page["id"], url=page["url"], prints=prints, retired=False, successor="")

    def _update(self, row: _Row, values: dict, sections: dict[str, list[dict]], prints: dict[str, str]) -> None:
        body_before = {key: value for key, value in row.prints.items() if key != PROPERTIES_PRINT}
        body_after = {key: value for key, value in prints.items() if key != PROPERTIES_PRINT}
        if body_before != body_after:
            self._rewrite(row.page_id, row.prints, sections, prints)
        changed: dict = {PRINT: {"rich_text": _title(_written_prints(prints))}}
        if row.prints.get(PROPERTIES_PRINT) != prints[PROPERTIES_PRINT]:
            changed |= values
        if row.retired:
            changed |= {RETIRED: {"checkbox": False}, SUCCESSOR: {"rich_text": []}}
        self._call("PATCH", f"/pages/{row.page_id}", {"properties": changed})

    def _rewrite(self, page_id: str, before: Mapping[str, str], sections: dict[str, list[dict]], prints: Mapping[str, str]) -> None:
        keys = {title: key for key, title in SECTION_TITLES.items()}
        headings: dict[str, str] = {}
        contents: dict[str, list[str]] = {}
        current: str | None = None
        for block in self._children(page_id):
            if not self._is_own(block):
                continue
            title = _plain(block[SECTION_HEADING]["rich_text"]) if block["type"] == SECTION_HEADING else None
            if title in keys and keys[title] not in headings:
                current = keys[title]
                headings[current] = block["id"]
                contents[current] = []
            elif current is not None:
                contents[current].append(block["id"])
        for key in headings:
            if key not in sections:
                for block_id in (*reversed(contents[key]), headings[key]):
                    self._call("DELETE", f"/blocks/{block_id}")
        anchor: str | None = None
        for key, blocks in sections.items():
            if key not in headings:
                anchor = self._inserted(page_id, [_heading(key), *blocks], anchor)
            elif before.get(key) == prints[key]:
                anchor = contents[key][-1] if contents[key] else headings[key]
            else:
                for block_id in reversed(contents[key]):
                    self._call("DELETE", f"/blocks/{block_id}")
                anchor = self._inserted(page_id, blocks, headings[key])

    def _inserted(self, page_id: str, blocks: list[dict], after: str | None) -> str | None:
        anchor = after
        for start in range(0, len(blocks), MAX_ARRAY_ITEMS):
            anchor = self._append(page_id, blocks[start : start + MAX_ARRAY_ITEMS], anchor)[-1]["id"]
        return anchor

    def _retire(self, row: _Row, successor: str, successor_row: _Row | None) -> None:
        link = None if successor_row is None else successor_row.url
        self._call(
            "PATCH",
            f"/pages/{row.page_id}",
            {"properties": {RETIRED: {"checkbox": True}, SUCCESSOR: {"rich_text": _title(successor, link)}}},
        )

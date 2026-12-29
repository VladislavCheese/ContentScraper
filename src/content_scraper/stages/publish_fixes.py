import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from content_scraper.stages.publish_notion import (
    MAX_ARRAY_ITEMS,
    NotionPublisher,
    UnexpectedLayout,
    _block,
    _items,
    _title,
    _whole,
    reads_only,
)

PAGE_TITLE = "Правки к моим заметкам"
PAGE_HEADING = "heading_2"
INTRODUCTION = (
    "Страница собирается из проверки карточек и переписывается при каждом обновлении базы, руками её править не нужно. "
    "Исправьте заметку по ссылке: после следующей проверки пункт отсюда исчезнет."
)
NOTHING_TO_FIX = "Сейчас правок нет."
PRINT_LABEL = "Отпечаток: "
PRINT_CHARS = 10
WRITTEN_PRINT = re.compile(re.escape(PRINT_LABEL) + r"([0-9a-f]+)$")
CORRECTED_IN_CARD = "в карточке {card_id} исправлено"
HELD_BACK = "спорно, карточка {card_id} придержана"
STATE_SEPARATOR = " — "
WHAT_IS_WRONG = "Что не так: "
SOURCE_SAYS = "По источнику: "
IN_THE_NOTE = "В заметке"
REPLACED = ": «{old}» → верно: «{new}»"
REMOVE_FROM_THE_NOTE = "В заметке лишнее"
REMOVED = ": «{old}»"
SOURCE = "Источник: "
ITEMS_PER_REQUEST = 40


@dataclass(frozen=True)
class NoteFix:
    card_id: str
    page_title: str
    question: str
    note_url: str
    corrected: bool
    what_is_wrong: str
    source_says: str | None
    replacements: tuple[tuple[str, str, str | None], ...]
    sources: tuple[str, ...]


@dataclass(frozen=True)
class FixesPublished:
    items: int
    page_created: bool
    rewritten: bool
    write_requests: int
    read_requests: int


def fix_blocks(fixes: Sequence[NoteFix]) -> list[dict]:
    blocks: list[dict] = []
    if not fixes:
        blocks.append(_block("paragraph", _title(NOTHING_TO_FIX)))
    by_page: dict[str, list[NoteFix]] = {}
    for fix in fixes:
        by_page.setdefault(fix.page_title, []).append(fix)
    for page_title, listed in by_page.items():
        blocks.append(_block(PAGE_HEADING, _title(page_title)))
        blocks.extend(_item(fix) for fix in listed)
    return blocks


def _item(fix: NoteFix) -> dict:
    state = (CORRECTED_IN_CARD if fix.corrected else HELD_BACK).format(card_id=fix.card_id)
    lines = [_block("bulleted_list_item", _title(f"{WHAT_IS_WRONG}{fix.what_is_wrong}"))]
    if fix.source_says is not None:
        lines.append(_block("bulleted_list_item", _title(f"{SOURCE_SAYS}{fix.source_says}")))
    for old, new, line_url in fix.replacements:
        where = IN_THE_NOTE if new else REMOVE_FROM_THE_NOTE
        change = REPLACED.format(old=_one_line(old), new=_one_line(new)) if new else REMOVED.format(old=_one_line(old))
        lines.append(_block("bulleted_list_item", _whole([*_items(where, line_url), *_items(change)])))
    lines.extend(_block("bulleted_list_item", _whole([*_items(SOURCE), *_items(source, source)])) for source in fix.sources)
    heading = _whole([*_items(_one_line(fix.question), fix.note_url), *_items(f"{STATE_SEPARATOR}{state}")])
    return _block("bulleted_list_item", heading, lines)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _print(blocks: list[dict]) -> str:
    return hashlib.sha256(json.dumps(blocks, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:PRINT_CHARS]


@dataclass
class _Begun:
    page: bool = False
    rewrite: bool = False


class NoteFixesPublisher(NotionPublisher):
    write_requests = 0
    read_requests = 0

    def publish(self, fixes: Sequence[NoteFix]) -> FixesPublished:
        begun = _Begun()
        self._from_what_notion_holds(lambda: self._written(fix_blocks(fixes), begun))
        return FixesPublished(
            items=len(fixes),
            page_created=begun.page,
            rewritten=begun.rewrite,
            write_requests=self.write_requests,
            read_requests=self.read_requests,
        )

    def _written(self, blocks: list[dict], begun: _Begun) -> None:
        wanted = _print(blocks)
        page_id = self._page(begun)
        own = [block for block in self._children(page_id) if self._is_own(block)]
        if self._written_print(own) == wanted:
            return
        begun.rewrite = True
        for block in reversed(own):
            self._call("DELETE", f"/blocks/{block['id']}")
        introduction = self._append_single(page_id, _block("paragraph", _title(INTRODUCTION)), None)
        for start in range(0, len(blocks), ITEMS_PER_REQUEST):
            self._append(page_id, blocks[start : start + ITEMS_PER_REQUEST], None)
        finished = {"paragraph": {"rich_text": _title(f"{INTRODUCTION} {PRINT_LABEL}{wanted}")}}
        self._call("PATCH", f"/blocks/{introduction}", finished)

    def _call(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
        if reads_only(method, path):
            self.read_requests += 1
        else:
            self.write_requests += 1
        return super()._call(method, path, body, params)

    def _written_print(self, own: list[dict]) -> str | None:
        if not own or own[0]["type"] != "paragraph":
            return None
        found = WRITTEN_PRINT.search("".join(item["plain_text"] for item in own[0]["paragraph"]["rich_text"]))
        return None if found is None else found.group(1)

    def _page(self, begun: _Begun) -> str:
        pages = [
            block
            for block in self._children(self._root_page_id)
            if block["type"] == "child_page" and block["child_page"]["title"] == PAGE_TITLE
        ]
        if len(pages) > 1:
            raise UnexpectedLayout(f"{len(pages)} pages are titled {PAGE_TITLE!r}")
        if pages:
            (page,) = pages
            if not self._is_own(page):
                raise UnexpectedLayout(f"page {PAGE_TITLE!r} exists but this integration did not create it")
            return page["id"]
        begun.page = True
        created = self._call(
            "POST",
            "/pages",
            {
                "parent": {"type": "page_id", "page_id": self._root_page_id},
                "properties": {"title": {"title": _title(PAGE_TITLE)}},
            },
        )
        return created["id"]


assert ITEMS_PER_REQUEST <= MAX_ARRAY_ITEMS

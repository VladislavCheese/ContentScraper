import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from content_scraper.stages.publish_notion import (
    API_ROOT,
    API_VERSION,
    CODE_FENCE,
    CODE_MARK,
    HEADING_TYPES,
    MAX_ARRAY_ITEMS,
    MAX_ATTEMPTS,
    NESTED_PAGE_TYPES,
    RETRIED_STATUSES,
    UNLABELLED_CODE_LANGUAGE,
    NotionError,
    _section,
    answered,
)
from content_scraper.stages.publish_fixes import PAGE_TITLE as GENERATED_FIXES_PAGE_TITLE
from content_scraper.stages.publish_soft import PAGE_TITLE as GENERATED_SOFT_PAGE_TITLE

BULLET = "bulleted_list_item"
NUMBERED = "numbered_list_item"
CODE = "code"
PARAGRAPH = "paragraph"
CHILD_PAGE = "child_page"
TABLE_ROW = "table_row"
CELL_SEPARATOR = " | "
NESTING_INDENT = "  "
NOTE_URL_ROOT = "https://www.notion.so"
SNAPSHOT_VERSION = 1


@dataclass(frozen=True)
class OwnerBlock:
    id: str
    kind: str
    text: str
    bold: bool
    code_language: str | None
    children: tuple["OwnerBlock", ...]


@dataclass(frozen=True)
class OwnerPage:
    page_id: str
    title: str
    topic: str
    last_edited_time: str
    blocks: tuple[OwnerBlock, ...]


@dataclass(frozen=True)
class OwnerSection:
    key: str
    page_id: str
    page_title: str
    topic: str
    blocks: tuple[OwnerBlock, ...]


class PageSnapshots(Protocol):
    def load_owner_page(self, page_id: str) -> dict | None: ...

    def save_owner_page(self, page_id: str, snapshot: dict) -> None: ...


def note_url(page_id: str, block_id: str) -> str:
    return f"{NOTE_URL_ROOT}/{page_id.replace('-', '')}#{block_id.replace('-', '')}"


def headings(page: OwnerPage) -> tuple[str, ...]:
    levels = [block.kind for block in page.blocks if block.kind in HEADING_TYPES]
    if not levels:
        return ()
    top = min(levels)
    return tuple(dict.fromkeys(block.text for block in page.blocks if block.kind == top and block.text))


def sections(page: OwnerPage) -> tuple[OwnerSection, ...]:
    levels = [block.kind for block in page.blocks if block.kind in HEADING_TYPES]
    top = min(levels) if levels else None
    parts: list[list[OwnerBlock]] = [[]]
    for block in page.blocks:
        if block.kind == top:
            parts.append([])
        parts[-1].append(block)
    return tuple(
        OwnerSection(
            key=f"{page.page_id}:{part[0].id}",
            page_id=page.page_id,
            page_title=page.title,
            topic=page.topic,
            blocks=tuple(part),
        )
        for part in parts
        if any(_has_text(block) for block in part if block.kind not in HEADING_TYPES)
    )


def has_content(block: OwnerBlock) -> bool:
    return block.kind not in HEADING_TYPES and _has_text(block)


def rendered(blocks: Sequence[OwnerBlock]) -> str:
    pieces: list[str] = []
    previous_was_item = False
    for block in blocks:
        for piece, is_item in _pieces(block, depth=0):
            separator = "\n" if pieces and is_item and previous_was_item else "\n\n" if pieces else ""
            pieces.append(separator + piece)
            previous_was_item = is_item
    return "".join(pieces).strip()


def _has_text(block: OwnerBlock) -> bool:
    return bool(block.text.strip()) or any(_has_text(child) for child in block.children)


def _pieces(block: OwnerBlock, depth: int) -> Iterator[tuple[str, bool]]:
    text = block.text.strip()
    if block.kind == CODE:
        if text:
            label = "" if block.code_language in (None, UNLABELLED_CODE_LANGUAGE) else block.code_language
            yield f"{CODE_FENCE}{label}\n{block.text.strip(chr(10))}\n{CODE_FENCE}", False
    elif block.kind in (BULLET, NUMBERED) or (depth > 0 and text):
        if text:
            yield f"{NESTING_INDENT * depth}- {_one_line(text)}", True
    elif text:
        yield text, False
    for child in block.children:
        yield from _pieces(child, depth + 1 if block.kind in (BULLET, NUMBERED) or depth > 0 else depth)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _plain(items: list[dict]) -> str:
    return "".join(
        f"{CODE_MARK}{item['plain_text']}{CODE_MARK}"
        if item["annotations"]["code"] and item["plain_text"].strip() and CODE_MARK not in item["plain_text"]
        else item["plain_text"]
        for item in items
    )


def _is_bold(items: list[dict]) -> bool:
    worded = [item for item in items if item["plain_text"].strip()]
    return bool(worded) and all(item["annotations"]["bold"] for item in worded)


def _owner_block(raw: dict, children: tuple[OwnerBlock, ...]) -> OwnerBlock:
    kind = raw["type"]
    body = raw[kind]
    if kind == TABLE_ROW:
        text = CELL_SEPARATOR.join(_plain(cell) for cell in body["cells"])
        return OwnerBlock(id=raw["id"], kind=kind, text=text, bold=False, code_language=None, children=children)
    if kind == CHILD_PAGE:
        return OwnerBlock(id=raw["id"], kind=kind, text="", bold=False, code_language=None, children=())
    items = body["rich_text"] if isinstance(body, dict) and "rich_text" in body else []
    return OwnerBlock(
        id=raw["id"],
        kind=kind,
        text=_plain(items),
        bold=kind == PARAGRAPH and _is_bold(items),
        code_language=body["language"] if kind == CODE else None,
        children=children,
    )


def _from_snapshot(raw: dict) -> OwnerBlock:
    return OwnerBlock(
        id=raw["id"],
        kind=raw["kind"],
        text=raw["text"],
        bold=raw["bold"],
        code_language=raw["code_language"],
        children=tuple(_from_snapshot(child) for child in raw["children"]),
    )


def _to_snapshot(block: OwnerBlock) -> dict:
    return {
        "id": block.id,
        "kind": block.kind,
        "text": block.text,
        "bold": block.bold,
        "code_language": block.code_language,
        "children": [_to_snapshot(child) for child in block.children],
    }


class OwnerNotesReader:
    def __init__(
        self,
        http: httpx.Client,
        token: str,
        root_page_id: str,
        soft_page_id: str,
        soft_topic: str,
        snapshots: PageSnapshots,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._http = http
        self._headers = {"Authorization": f"Bearer {token}", "Notion-Version": API_VERSION}
        self._root_page_id = root_page_id
        self._soft_page_id = soft_page_id
        self._soft_topic = soft_topic
        self._snapshots = snapshots
        self._sleep = sleep
        self.requests = 0
        self.pages_read_anew = 0

    def pages(self) -> tuple[OwnerPage, ...]:
        found: list[OwnerPage] = []
        _, topic_pages = self._page(self._root_page_id, title="", topic="")
        waiting = [(page_id, title, title) for page_id, title in topic_pages if title != GENERATED_FIXES_PAGE_TITLE]
        soft_title = self._title(self._get(f"/pages/{self._soft_page_id}"))
        waiting.append((self._soft_page_id, soft_title, self._soft_topic))
        seen: set[str] = set()
        while waiting:
            page_id, title, topic = waiting.pop(0)
            if page_id in seen:
                continue
            seen.add(page_id)
            page, nested = self._page(page_id, title=title, topic=topic)
            found.append(page)
            waiting.extend(
                (nested_id, nested_title, topic)
                for nested_id, nested_title in nested
                if nested_title != GENERATED_SOFT_PAGE_TITLE
            )
        return tuple(found)

    def _page(self, page_id: str, title: str, topic: str) -> tuple[OwnerPage, tuple[tuple[str, str], ...]]:
        edited = self._get(f"/pages/{page_id}")["last_edited_time"]
        snapshot = self._snapshots.load_owner_page(page_id)
        if snapshot is None or snapshot["version"] != SNAPSHOT_VERSION or snapshot["last_edited_time"] != edited:
            nested: list[tuple[str, str]] = []
            blocks = self._blocks(page_id, nested, top_level=True)
            snapshot = {
                "version": SNAPSHOT_VERSION,
                "last_edited_time": edited,
                "blocks": [_to_snapshot(block) for block in blocks],
                "pages": [list(pair) for pair in nested],
            }
            self._snapshots.save_owner_page(page_id, snapshot)
            self.pages_read_anew += 1
        page = OwnerPage(
            page_id=page_id,
            title=title,
            topic=topic,
            last_edited_time=edited,
            blocks=tuple(_from_snapshot(block) for block in snapshot["blocks"]),
        )
        return page, tuple((nested_id, nested_title) for nested_id, nested_title in snapshot["pages"])

    def _blocks(self, parent_id: str, nested: list[tuple[str, str]], top_level: bool) -> tuple[OwnerBlock, ...]:
        raw = self._children(parent_id)
        generated = _section(raw) if top_level else None
        blocks = []
        for index, block in enumerate(raw):
            if generated is not None and index in generated:
                continue
            if block["type"] == CHILD_PAGE:
                nested.append((block["id"], block[CHILD_PAGE]["title"]))
            descend = block["has_children"] and block["type"] not in NESTED_PAGE_TYPES
            blocks.append(_owner_block(block, self._blocks(block["id"], nested, top_level=False) if descend else ()))
        return tuple(blocks)

    def _children(self, block_id: str) -> list[dict]:
        blocks: list[dict] = []
        params = {"page_size": str(MAX_ARRAY_ITEMS)}
        while True:
            page = self._get(f"/blocks/{block_id}/children", params)
            blocks.extend(page["results"])
            if not page["has_more"]:
                return blocks
            params = {**params, "start_cursor": page["next_cursor"]}

    def _title(self, page: dict) -> str:
        titles = [value for value in page["properties"].values() if value["type"] == "title"]
        if len(titles) != 1:
            raise NotionError(f"page {page['id']} has {len(titles)} title properties")
        return "".join(item["plain_text"] for item in titles[0]["title"])

    def _get(self, path: str, params: dict | None = None) -> dict:
        attempt = 1
        while True:
            self.requests += 1
            response = answered(
                lambda: self._http.get(f"{API_ROOT}{path}", headers=self._headers, params=params), f"GET {path}", True, self._sleep
            )
            if response.status_code == 200:
                return response.json()
            if response.status_code not in RETRIED_STATUSES or attempt == MAX_ATTEMPTS:
                raise NotionError(f"GET {path} -> {response.status_code}: {response.text}")
            self._sleep(int(response.headers["Retry-After"]))
            attempt += 1

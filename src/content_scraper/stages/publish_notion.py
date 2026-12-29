import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from itertools import count

import httpx

from content_scraper.models import CatalogEntry, Note

API_ROOT = "https://api.notion.com/v1"
API_VERSION = "2026-12-01"
MAX_TEXT_UNITS = 2000
MAX_ARRAY_ITEMS = 100
MAX_PAYLOAD_BLOCKS = 1000
MAX_PAYLOAD_BYTES = 500_000
MAX_ATTEMPTS = 5
RETRIED_STATUSES = frozenset({429, 529})
DROPPED_READ_PAUSE_SECONDS = 5
DROPPED_WRITE_PAUSE_SECONDS = 10
MAX_FRUITLESS_PASSES = 5
MAX_PASSES = 40
QUERY_PATH_END = "/query"

log = logging.getLogger(__name__)


class NotionUnreachable(Exception):
    pass


class OutcomeUnknown(Exception):
    pass


def answered(send: Callable[[], httpx.Response], is_a_read: bool, sleep: Callable[[float], None]) -> httpx.Response:
    attempt = 1
    while True:
        try:
            return send()
        except httpx.TransportError:
            if not is_a_read or attempt == MAX_ATTEMPTS:
                raise
            sleep(DROPPED_READ_PAUSE_SECONDS)
            attempt += 1


def reads_only(method: str, path: str) -> bool:
    return method == "GET" or path.endswith(QUERY_PATH_END)

SECTION_TITLE = "Вопросы с собеседований"
NEW_TOPICS_TITLE = "Новые темы"
RUSSIAN_CORRECTION_LABEL = "Поправка:"
ENGLISH_CORRECTION_LABEL = "Correction:"
CYRILLIC_LETTER = re.compile("[а-яё]", re.IGNORECASE)
DATE_SEPARATOR = " · "
BULLET_MARKER = "- "
CODE_MARK = "`"
CODE_FENCE = "```"
UNLABELLED_CODE_LANGUAGE = "plain text"
CODE_LANGUAGES = frozenset(
    {
        "bash",
        "c++",
        "docker",
        "go",
        "graphql",
        "groovy",
        "java",
        "javascript",
        "json",
        "kotlin",
        "lua",
        "plain text",
        "protobuf",
        "python",
        "rust",
        "scala",
        "shell",
        "sql",
        "typescript",
        "xml",
        "yaml",
    }
)

HEADING_TYPES = ("heading_1", "heading_2", "heading_3")
SECTION_HEADING = "heading_2"
SECTION_END_TYPES = ("heading_1", "heading_2")
INTERVIEW_HEADING = "heading_3"
NESTED_PAGE_TYPES = ("child_page", "child_database")
PLACEHOLDER_BLOCK_ID = str(uuid.UUID(int=0))


class NotionError(Exception):
    pass


class UnexpectedLayout(Exception):
    pass


@dataclass(frozen=True)
class _Batch:
    blocks: list[dict]
    overflow: list[list[dict]]


def _encode(body: dict) -> bytes:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


def _chunks(text: str) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    units = 0
    for character in text:
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > MAX_TEXT_UNITS:
            chunks.append("".join(current))
            current = []
            units = 0
        current.append(character)
        units += width
    if current:
        chunks.append("".join(current))
    return chunks


def _items(text: str, url: str | None = None, code: bool = False) -> list[dict]:
    link = {} if url is None else {"link": {"url": url}}
    style = {"annotations": {"code": True}} if code else {}
    return [{"type": "text", "text": {"content": chunk, **link}, **style} for chunk in _chunks(text)]


def _inline(text: str) -> list[dict]:
    parts = text.split(CODE_MARK)
    if len(parts) % 2 == 0:
        raise ValueError(f"a backtick without its pair in {text[:80]!r}")
    return [item for index, part in enumerate(parts) for item in _items(part, code=index % 2 == 1)]


def _whole(items: list[dict]) -> list[dict]:
    if len(items) > MAX_ARRAY_ITEMS:
        raise ValueError(f"a title of {len(items)} text items does not fit into one Notion block")
    return items


def _title(text: str, url: str | None = None) -> list[dict]:
    return _whole(_items(text, url))


def _block(kind: str, rich_text: list[dict], children: list[dict] | None = None) -> dict:
    content: dict = {"rich_text": rich_text}
    if children:
        content["children"] = children
    return {"object": "block", "type": kind, kind: content}


def _text_blocks(kind: str, text: str) -> list[dict]:
    items = _inline(text)
    return [_block(kind, items[start : start + MAX_ARRAY_ITEMS]) for start in range(0, len(items), MAX_ARRAY_ITEMS)]


def _code_blocks(label: str, lines: list[str]) -> list[dict]:
    language = label or UNLABELLED_CODE_LANGUAGE
    if language not in CODE_LANGUAGES:
        raise ValueError(f"a code fragment in {language!r}, which is not a language this stage publishes")
    items = _items("\n".join(lines))
    return [
        {"object": "block", "type": "code", "code": {"rich_text": items[start : start + MAX_ARRAY_ITEMS], "language": language}}
        for start in range(0, len(items), MAX_ARRAY_ITEMS)
    ]


def _body_blocks(body: str) -> list[dict]:
    blocks: list[dict] = []
    paragraph: list[str] = []
    code: list[str] = []
    fence_label: str | None = None
    for line in [*body.splitlines(), ""]:
        stripped = line.strip()
        if fence_label is not None:
            if stripped == CODE_FENCE:
                blocks.extend(_code_blocks(fence_label, code))
                code = []
                fence_label = None
            else:
                code.append(line)
            continue
        opens_fence = stripped.startswith(CODE_FENCE)
        is_bullet = stripped.startswith(BULLET_MARKER)
        if paragraph and (is_bullet or opens_fence or not stripped):
            blocks.extend(_text_blocks("paragraph", "\n".join(paragraph)))
            paragraph = []
        if opens_fence:
            fence_label = stripped.removeprefix(CODE_FENCE).strip().lower()
        elif is_bullet:
            blocks.extend(_text_blocks("bulleted_list_item", stripped.removeprefix(BULLET_MARKER).strip()))
        elif stripped:
            paragraph.append(stripped)
    if fence_label is not None:
        raise ValueError(f"a code fragment that is never closed in {body[:80]!r}")
    return blocks


def _correction_label(note: Note) -> str:
    in_russian = CYRILLIC_LETTER.search(f"{note.question}{note.answer}{note.correction}")
    return RUSSIAN_CORRECTION_LABEL if in_russian else ENGLISH_CORRECTION_LABEL


def _toggle(note: Note) -> dict:
    children = _body_blocks(note.answer)
    if note.correction is not None:
        children.extend(_body_blocks(f"{_correction_label(note)} {note.correction}"))
    return _block("toggle", _whole(_inline(note.question)), children)


def _interview_heading(entry: CatalogEntry) -> dict:
    text = f"{entry.published_on.isoformat()}{DATE_SEPARATOR}{entry.title}"
    return _block(INTERVIEW_HEADING, _title(text, entry.url))


def _append_body(blocks: list[dict], after: str | None) -> dict:
    body: dict = {"children": blocks}
    if after is not None:
        body["position"] = {"type": "after_block", "after_block": {"id": after}}
    return body


def _fits(blocks: list[dict]) -> bool:
    nested = sum(len(block[block["type"]].get("children", [])) for block in blocks)
    return (
        len(blocks) <= MAX_ARRAY_ITEMS
        and len(blocks) + nested <= MAX_PAYLOAD_BLOCKS
        and len(_encode(_append_body(blocks, PLACEHOLDER_BLOCK_ID))) <= MAX_PAYLOAD_BYTES
    )


def _groups(blocks: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    current: list[dict] = []
    for block in blocks:
        if current and not _fits([*current, block]):
            groups.append(current)
            current = []
        current.append(block)
    if current:
        groups.append(current)
    return groups


def _with_children(toggle: dict, children: list[dict]) -> dict:
    return _block("toggle", toggle["toggle"]["rich_text"], children)


def _fitting_prefix(toggle: dict, children: list[dict]) -> int:
    for kept in range(min(len(children), MAX_ARRAY_ITEMS), -1, -1):
        if _fits([_with_children(toggle, children[:kept])]):
            return kept
    raise ValueError("a question does not fit into one Notion request")


def _batches(toggles: list[dict]) -> list[_Batch]:
    batches: list[_Batch] = []
    current: list[dict] = []
    for toggle in toggles:
        children = toggle["toggle"].get("children", [])
        kept = _fitting_prefix(toggle, children)
        whole = kept == len(children)
        if whole and _fits([*current, toggle]):
            current.append(toggle)
            continue
        if current:
            batches.append(_Batch(current, []))
            current = []
        if whole:
            current = [toggle]
        else:
            batches.append(_Batch([_with_children(toggle, children[:kept])], _groups(children[kept:])))
    if current:
        batches.append(_Batch(current, []))
    return batches


def _plain(block: dict) -> str:
    return "".join(item["plain_text"] for item in block[block["type"]]["rich_text"])


def _link(block: dict) -> str | None:
    rich_text = block[block["type"]]["rich_text"]
    return rich_text[0]["href"] if rich_text else None


def _rank(published_on: date, url: str) -> tuple[int, str]:
    return (-published_on.toordinal(), url)


def _heading_rank(block: dict) -> tuple[int, str]:
    day, separator, _ = _plain(block).partition(DATE_SEPARATOR)
    url = _link(block)
    if not separator or url is None:
        raise UnexpectedLayout(f"interview heading {block['id']} has lost its date or its link")
    return _rank(date.fromisoformat(day), url)


def _section(blocks: list[dict]) -> range | None:
    starts = [
        index
        for index, block in enumerate(blocks)
        if block["type"] == SECTION_HEADING and _plain(block) == SECTION_TITLE
    ]
    if not starts:
        return None
    if len(starts) > 1:
        raise UnexpectedLayout(f"{len(starts)} headings {SECTION_TITLE!r} on one page")
    start = starts[0]
    stop = next(
        (index for index in range(start + 1, len(blocks)) if blocks[index]["type"] in SECTION_END_TYPES),
        len(blocks),
    )
    return range(start, stop)


class NotionPublisher:
    def __init__(
        self,
        http: httpx.Client,
        token: str,
        root_page_id: str,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._http = http
        self._headers = {"Authorization": f"Bearer {token}", "Notion-Version": API_VERSION}
        self._root_page_id = root_page_id
        self._sleep = sleep
        self._writes_answered = 0

    def topics(self) -> tuple[str, ...]:
        return tuple(self._topic_pages(self._children(self._root_page_id)))

    def publish(self, entry: CatalogEntry, notes: tuple[Note, ...]) -> None:
        by_topic: dict[str, list[dict]] = {}
        for note in notes:
            by_topic.setdefault(note.topic, []).append(_toggle(note))
        self._from_what_notion_holds(lambda: self._publish(entry, by_topic))

    def _from_what_notion_holds[Result](self, one_pass: Callable[[], Result]) -> Result:
        fruitless = 0
        for started in count(1):
            answered_before = self._writes_answered
            try:
                return one_pass()
            except OutcomeUnknown as dropped:
                fruitless = 0 if self._writes_answered > answered_before else fruitless + 1
                if fruitless == MAX_FRUITLESS_PASSES:
                    raise NotionUnreachable(
                        f"Notion did not answer {dropped} and {MAX_FRUITLESS_PASSES} passes in a row wrote nothing"
                    ) from dropped
                if started == MAX_PASSES:
                    raise NotionUnreachable(
                        f"Notion did not answer {dropped} and the publication was not finished in {MAX_PASSES} passes"
                    ) from dropped
                log.warning("Notion did not answer %s: reading again what it holds before writing on", dropped)
                self._sleep(DROPPED_WRITE_PAUSE_SECONDS)

    def _publish(self, entry: CatalogEntry, by_topic: dict[str, list[dict]]) -> None:
        root = self._children(self._root_page_id)
        pages = self._topic_pages(root)
        for title, page_id in pages.items():
            self._replace(page_id, self._children(page_id), entry, by_topic.get(title, []))
        new_titles = [title for title in by_topic if title not in pages]
        if new_titles:
            anchor = self._new_topics_anchor(root)
            for title in new_titles:
                anchor = self._create_topic_page(title, anchor)
                self._replace(anchor, [], entry, by_topic[title])

    @cached_property
    def _bot_id(self) -> str:
        return self._call("GET", "/users/me")["id"]

    def _is_own(self, block: dict) -> bool:
        return block["created_by"]["id"] == self._bot_id

    def _call(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
        content = None if body is None else _encode(body)
        headers = self._headers if body is None else {**self._headers, "Content-Type": "application/json"}
        read = reads_only(method, path)
        attempt = 1
        while True:
            try:
                response = answered(
                    lambda: self._http.request(method, f"{API_ROOT}{path}", headers=headers, content=content, params=params),
                    read,
                    self._sleep,
                )
            except httpx.TransportError as dropped:
                if read:
                    raise NotionUnreachable(
                        f"Notion did not answer {method} {path} in {MAX_ATTEMPTS} attempts: {type(dropped).__name__}"
                    ) from dropped
                raise OutcomeUnknown(f"{method} {path}") from dropped
            if response.status_code == 200:
                if not read:
                    self._writes_answered += 1
                return response.json()
            if response.status_code not in RETRIED_STATUSES or attempt == MAX_ATTEMPTS:
                raise NotionError(f"{method} {path} -> {response.status_code}: {response.text}")
            self._sleep(int(response.headers["Retry-After"]))
            attempt += 1

    def _children(self, block_id: str) -> list[dict]:
        blocks: list[dict] = []
        params = {"page_size": str(MAX_ARRAY_ITEMS)}
        while True:
            page = self._call("GET", f"/blocks/{block_id}/children", params=params)
            blocks.extend(page["results"])
            if not page["has_more"]:
                return blocks
            params = {**params, "start_cursor": page["next_cursor"]}

    def _append(self, parent_id: str, blocks: list[dict], after: str | None) -> list[dict]:
        listed = self._call("PATCH", f"/blocks/{parent_id}/children", _append_body(blocks, after))["results"]
        return listed[: len(blocks)]

    def _append_single(self, parent_id: str, block: dict, after: str | None) -> str:
        (created,) = self._append(parent_id, [block], after)
        return created["id"]

    def _walk(self, blocks: list[dict]) -> Iterator[dict]:
        for block in blocks:
            yield block
            if block["has_children"] and block["type"] not in NESTED_PAGE_TYPES:
                yield from self._walk(self._children(block["id"]))

    def _topic_pages(self, root: list[dict]) -> dict[str, str]:
        pages: dict[str, str] = {}
        for block in self._walk(root):
            if block["type"] != "child_page":
                continue
            title = block["child_page"]["title"]
            if title in pages:
                raise UnexpectedLayout(f"two topic pages are titled {title!r}")
            pages[title] = block["id"]
        return pages

    def _new_topics_anchor(self, root: list[dict]) -> str:
        dividers = [index for index, block in enumerate(root) if block["type"] == "divider"]
        if len(dividers) != 1:
            raise UnexpectedLayout(f"the root page has {len(dividers)} dividers, expected one after the topics")
        before_divider = root[: dividers[0]]
        headings = [index for index, block in enumerate(before_divider) if block["type"] in HEADING_TYPES]
        if not headings:
            raise UnexpectedLayout("the root page has no group heading before the divider")
        for index in headings:
            if _plain(before_divider[index]) != NEW_TOPICS_TITLE:
                continue
            anchor = before_divider[index]["id"]
            for follower in before_divider[index + 1 :]:
                if follower["type"] != "child_page":
                    break
                anchor = follower["id"]
            return anchor
        group_heading = before_divider[headings[-1]]["type"]
        return self._append_single(
            self._root_page_id, _block(group_heading, _title(NEW_TOPICS_TITLE)), before_divider[-1]["id"]
        )

    def _create_topic_page(self, title: str, after: str) -> str:
        page = self._call(
            "POST",
            "/pages",
            {
                "parent": {"type": "page_id", "page_id": self._root_page_id},
                "properties": {"title": {"title": _title(title)}},
                "position": {"type": "after_block", "after_block": {"id": after}},
            },
        )
        return page["id"]

    def _published(self, section: list[dict], url: str) -> list[str]:
        published: list[str] = []
        inside = False
        for block in section[1:]:
            if block["type"] == INTERVIEW_HEADING:
                inside = _link(block) == url
                if inside and not self._is_own(block):
                    raise UnexpectedLayout(
                        f"heading {block['id']} links to {url} but this integration did not create it"
                    )
                if inside:
                    published.append(block["id"])
            elif inside and block["type"] == "toggle" and self._is_own(block):
                published.append(block["id"])
        return published

    def _replace(self, page_id: str, blocks: list[dict], entry: CatalogEntry, toggles: list[dict]) -> None:
        span = _section(blocks)
        section = [] if span is None else blocks[span.start : span.stop]
        published = self._published(section, entry.url)
        for block_id in reversed(published):
            self._call("DELETE", f"/blocks/{block_id}")
        if not toggles:
            return
        if span is None:
            anchor = self._append_single(page_id, _block(SECTION_HEADING, _title(SECTION_TITLE)), None)
        else:
            anchor = self._anchor(section, entry, published)
        heading = self._append_single(page_id, _interview_heading(entry), anchor)
        for batch in reversed(_batches(toggles)):
            created = self._append(page_id, batch.blocks, heading)
            for children in batch.overflow:
                (toggle,) = created
                self._append(toggle["id"], children, None)

    def _anchor(self, section: list[dict], entry: CatalogEntry, withdrawn: list[str]) -> str:
        rank = _rank(entry.published_on, entry.url)
        anchor = section[0]["id"]
        for block in section[1:]:
            if block["type"] == INTERVIEW_HEADING and self._is_own(block) and _heading_rank(block) >= rank:
                break
            if block["id"] not in withdrawn:
                anchor = block["id"]
        return anchor

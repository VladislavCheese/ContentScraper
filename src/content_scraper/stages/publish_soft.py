from content_scraper.models import CatalogEntry, SoftQuestion
from content_scraper.stages.publish_notion import (
    MAX_ARRAY_ITEMS,
    NotionPublisher,
    UnexpectedLayout,
    _batches,
    _block,
    _body_blocks,
    _inline,
    _items,
    _text_blocks,
    _title,
    _whole,
)

PAGE_TITLE = "Behavioral questions (English)"
THEME_HEADING = "heading_2"
GUIDE_TITLE = "How to answer"
GUIDE_LINES = (
    "Situation: where and when it happened, in one or two sentences.",
    "Task: what you were responsible for and what was at stake.",
    "Action: what you did yourself, step by step. Say I, not we.",
    "Result: how it ended, with a number if you have one, and what you took from it.",
)
ADVICE_LABEL = "Tip:"
ASKED_LABEL = "Asked at: "
ASKED_SEPARATOR = ", "


def _asked_at(interviews: list[CatalogEntry]) -> dict:
    newest_first = sorted(interviews, key=lambda entry: entry.published_on, reverse=True)
    items = _items(ASKED_LABEL)
    for position, entry in enumerate(newest_first):
        if position > 0:
            items.extend(_items(ASKED_SEPARATOR))
        items.extend(_items(entry.published_on.isoformat(), entry.url))
    if len(items) > MAX_ARRAY_ITEMS:
        raise ValueError(f"a question asked at {len(interviews)} interviews does not fit into one Notion block")
    return _block("paragraph", items)


def _question_toggle(question: SoftQuestion, interviews: dict[str, CatalogEntry]) -> dict:
    children = _body_blocks(question.answer)
    if question.advice is not None:
        children.extend(_text_blocks("paragraph", f"{ADVICE_LABEL} {question.advice}"))
    children.append(_asked_at([interviews[external_id] for external_id in question.asked_at]))
    return _block("toggle", _whole(_inline(question.question)), children)


def _guide() -> list[dict]:
    return [
        _block(THEME_HEADING, _title(GUIDE_TITLE)),
        *(_block("bulleted_list_item", _title(line)) for line in GUIDE_LINES),
    ]


class SoftSkillsPublisher(NotionPublisher):
    def publish_questions(self, questions: tuple[SoftQuestion, ...], interviews: dict[str, CatalogEntry]) -> None:
        by_theme: dict[str, list[dict]] = {}
        for question in questions:
            by_theme.setdefault(question.theme, []).append(_question_toggle(question, interviews))
        self._from_what_notion_holds(lambda: self._written(by_theme))

    def _written(self, by_theme: dict[str, list[dict]]) -> None:
        page_id = self._page()
        for block in reversed(self._children(page_id)):
            if self._is_own(block):
                self._call("DELETE", f"/blocks/{block['id']}")
        self._append(page_id, _guide(), None)
        for theme, toggles in by_theme.items():
            self._append(page_id, [_block(THEME_HEADING, _title(theme))], None)
            for batch in _batches(toggles):
                created = self._append(page_id, batch.blocks, None)
                for children in batch.overflow:
                    (toggle,) = created
                    self._append(toggle["id"], children, None)

    def _page(self) -> str:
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
        created = self._call(
            "POST",
            "/pages",
            {
                "parent": {"type": "page_id", "page_id": self._root_page_id},
                "properties": {"title": {"title": _title(PAGE_TITLE)}},
            },
        )
        return created["id"]

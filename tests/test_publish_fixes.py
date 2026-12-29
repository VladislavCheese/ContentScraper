import httpx
import pytest
from test_publish_notion import OWNER, TOKEN, FakeNotion

from content_scraper.stages.publish_fixes import INTRODUCTION, PAGE_TITLE, NoteFix, NoteFixesPublisher
from content_scraper.stages.publish_notion import UnexpectedLayout

NOTE = "https://www.notion.so/page1#block1"
SPEC = "https://go.dev/ref/spec"


class Recorded(FakeNotion):
    def __init__(self):
        super().__init__()
        self.writes: list[str] = []

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            self.writes.append(request.method)
        return super()._respond(request)


def fix(card_id: str = "q-0544", page_title: str = "Java", **changed) -> NoteFix:
    described = {
        "card_id": card_id,
        "page_title": page_title,
        "question": "How does the collector free memory?",
        "note_url": NOTE,
        "corrected": True,
        "what_is_wrong": "The note moves unreachable objects.",
        "source_says": "Live objects are moved.",
        "replacements": (("move the unreachable", "free the unreachable", None),),
        "sources": (SPEC,),
    }
    return NoteFix(**(described | changed))


@pytest.fixture
def notion() -> Recorded:
    return Recorded()


def publish(notion: Recorded, fixes):
    notion.writes.clear()
    publisher = NoteFixesPublisher(httpx.Client(transport=notion.transport()), TOKEN, notion.root, sleep=lambda seconds: None)
    return publisher.publish(fixes)


def test_the_page_lists_the_fixes_under_the_pages_of_the_owner(notion):
    held = fix("q-0760", "Redis", corrected=False, source_says="Two vendors disagree.", replacements=())

    published = publish(notion, [fix(), held])

    lines = notion.lines(notion.page(PAGE_TITLE))
    assert (published.items, published.page_created, published.rewritten) == (2, True, True)
    assert lines[0].startswith(f"paragraph: {INTRODUCTION} Отпечаток: ")
    assert lines[1:] == [
        "heading_2: Java",
        f"bulleted_list_item: How does the collector free memory? — в карточке q-0544 исправлено -> {NOTE}",
        "  bulleted_list_item: Что не так: The note moves unreachable objects.",
        "  bulleted_list_item: По источнику: Live objects are moved.",
        "  bulleted_list_item: В заметке: «move the unreachable» → верно: «free the unreachable»",
        f"  bulleted_list_item: Источник: {SPEC} -> {SPEC}",
        "heading_2: Redis",
        f"bulleted_list_item: How does the collector free memory? — спорно, карточка q-0760 придержана -> {NOTE}",
        "  bulleted_list_item: Что не так: The note moves unreachable objects.",
        "  bulleted_list_item: По источнику: Two vendors disagree.",
        f"  bulleted_list_item: Источник: {SPEC} -> {SPEC}",
    ]


def test_a_second_run_without_changes_writes_nothing(notion):
    publish(notion, [fix()])

    again = publish(notion, [fix()])

    assert (again.rewritten, again.page_created, notion.writes) == (False, False, [])


def test_a_fixed_note_leaves_the_page_and_only_the_blocks_of_the_integration_are_replaced(notion):
    publish(notion, [fix(), fix("q-0552")])
    page = notion.page(PAGE_TITLE)
    notion.owner_adds(page, "paragraph", "my own remark")

    published = publish(notion, [fix("q-0552")])

    lines = notion.lines(page)
    assert published.rewritten is True
    assert "paragraph: my own remark" in lines
    assert sum("в карточке" in line for line in lines) == 1
    assert sum(line.startswith("paragraph: Страница собирается") for line in lines) == 1


def test_a_page_without_fixes_says_so(notion):
    publish(notion, [fix()])

    publish(notion, [])

    assert notion.lines(notion.page(PAGE_TITLE))[1:] == ["paragraph: Сейчас правок нет."]


def test_a_removed_fragment_and_a_fix_without_a_second_check_are_worded_plainly(notion):
    publish(notion, [fix(replacements=(("an extra\nclaim", "", None),), source_says=None)])

    lines = notion.lines(notion.page(PAGE_TITLE))
    assert "  bulleted_list_item: В заметке лишнее: «an extra claim»" in lines
    assert not any("По источнику" in line for line in lines)


def test_a_page_with_that_title_made_by_the_owner_stops_the_publish(notion):
    notion.owner_adds(notion.root, "child_page", PAGE_TITLE)

    with pytest.raises(UnexpectedLayout, match="this integration did not create it"):
        publish(notion, [fix()])

    assert (notion.writes, OWNER) == ([], OWNER)


def test_a_fragment_found_in_one_block_of_the_note_links_to_that_block(notion):
    line = "https://www.notion.so/page1#block7"
    publish(notion, [fix(replacements=(("move the unreachable", "free the unreachable", line), ("an extra claim", "", line)))])

    lines = notion.lines(notion.page(PAGE_TITLE))
    assert f"  bulleted_list_item: В заметке: «move the unreachable» → верно: «free the unreachable» -> {line}" in lines
    assert f"  bulleted_list_item: В заметке лишнее: «an extra claim» -> {line}" in lines

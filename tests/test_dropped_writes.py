import json
import logging
import re
from collections.abc import Callable
from itertools import groupby

import httpx
import pytest
from test_publish_cards import CHANNEL, CONFLICT, MAP, FakeCardNotion, checked
from test_publish_fixes import fix
from test_publish_notion import JAVA, KOTLIN, TOKEN, FakeNotion, interview, knowledge_base, note
from test_soft import soft_page
from test_verification import asked, card

from content_scraper import cli
from content_scraper.cards import CardKind, Outcome, Retired
from content_scraper.models import SoftQuestion
from content_scraper.stages.publish_cards import CardBasePublisher
from content_scraper.stages.publish_fixes import NoteFixesPublisher
from content_scraper.stages.publish_notion import MAX_FRUITLESS_PASSES, NotionPublisher, NotionUnreachable
from content_scraper.stages.publish_soft import SoftSkillsPublisher

BLOCK_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
DATABASE = "POST /v1/databases"
VIEW = "POST /v1/views"
PAGE = "POST /v1/pages"
PROPERTIES = "PATCH /v1/pages/*"
APPEND = "PATCH /v1/blocks/*/children"
BLOCK_TEXT = "PATCH /v1/blocks/*"
DELETE = "DELETE /v1/blocks/*"
ANSWERS = None
LANDS = True
DOES_NOT_LAND = False

Fate = Callable[[int], bool | None]


class Network:
    def __init__(self, notion: FakeNotion, fate: Fate):
        self._notion = notion
        self._fate = fate
        self.writes: list[str] = []
        self.pauses: list[float] = []

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._respond))

    def _respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" or path.endswith("/query"):
            return self._notion._respond(request)
        fate = self._fate(len(self.writes))
        self.writes.append(f"{request.method} {BLOCK_ID.sub('*', path)}")
        if fate is ANSWERS:
            return self._notion._respond(request)
        if fate is LANDS:
            self._notion._respond(request)
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)


def calm(notion: FakeNotion) -> Network:
    return Network(notion, lambda position: ANSWERS)


def held(notion: FakeNotion) -> str:
    def tree(block_id: str) -> list:
        record = notion.records[block_id]
        return [record["type"], record["author"], record["content"], [tree(child) for child in record["children"]]]

    state: dict = {"pages": tree(notion.root)}
    names: dict[str, str] = {}
    if isinstance(notion, FakeCardNotion):
        rows = [page_id for source in notion.sources.values() for page_id in source["rows"]]
        state["databases"] = len(notion.sources)
        state["views"] = sorted(view["name"] for view in notion.views.values())
        state["rows"] = sorted(json.dumps(tree(page_id), ensure_ascii=False, sort_keys=True) for page_id in rows)
        names = {page_id: card_id for card_id, page_id in notion.rows().items()} if rows else {}
    text = json.dumps(state, ensure_ascii=False, sort_keys=True)
    for page_id, card_id in names.items():
        text = text.replace(page_id.replace("-", ""), card_id)
    return text


def ends_and_middles_of_runs(writes: list[str]) -> list[int]:
    chosen: list[int] = []
    for kind, run in groupby(enumerate(writes), key=lambda numbered: numbered[1]):
        positions = [position for position, _ in run]
        chosen.extend(sorted({positions[0], positions[len(positions) // 2], positions[-1]}))
    return chosen


def kinds_of_write_dropped_one_by_one(prepare: Callable[[], FakeNotion], publish: Callable[[FakeNotion, Network], object]) -> set[str]:
    undisturbed = prepare()
    quiet = calm(undisturbed)
    publish(undisturbed, quiet)
    expected = held(undisturbed)
    assert quiet.writes
    for position in ends_and_middles_of_runs(quiet.writes):
        write = quiet.writes[position]
        for fate in (LANDS, DOES_NOT_LAND):
            notion = prepare()
            network = Network(notion, lambda at, position=position, fate=fate: fate if at == position else ANSWERS)
            publish(notion, network)
            assert held(notion) == expected, f"write {position} ({write}) {'landed' if fate else 'did not land'}"
            assert len(network.pauses) in (1, 2)
    return set(quiet.writes)


def long(card_id: str, items: int):
    return card(card_id, f"Question {card_id}?").model_copy(
        update={"answer": "\n".join(f"- item {number}" for number in range(1, items + 1))}
    )


def publish_cards(cards, retired=()) -> Callable[[FakeNotion, Network], object]:
    def publish(notion: FakeNotion, network: Network):
        return CardBasePublisher(network.client(), TOKEN, notion.root, sleep=network.pauses.append).publish(cards, retired)

    return publish


FIRST_CARDS = (
    card("q-0001", MAP).model_copy(update={"common_mistake": "People say it is ordered."}),
    card("q-0002", CHANNEL),
    long("q-0003", 130),
    card("q-0004", "How does a Go map work?"),
    card("q-0005", CONFLICT, kind=CardKind.BEHAVIOURAL),
)
CHANGED_CARDS = (
    checked(FIRST_CARDS[0].model_copy(update={"answer": "A better answer.", "common_mistake": None, "follow_ups": ("And a slice?",)})),
    FIRST_CARDS[1].model_copy(update={"subtopic": "Channel", "occurrences": (asked("p1"), asked("p2", Outcome.OFFER))}),
    long("q-0003", 120),
    FIRST_CARDS[4].model_copy(update={"answer": "I talked to the colleague first."}),
    card("q-0006", "What is a slice in Go?"),
)


def published_base() -> FakeCardNotion:
    notion = FakeCardNotion()
    publish_cards(FIRST_CARDS)(notion, calm(notion))
    publish_cards(FIRST_CARDS[:4], (Retired(id="q-0005", successor="q-0001"),))(notion, calm(notion))
    row = notion.rows()["q-0001"]
    notion.owner_adds(row, "paragraph", "Моя пометка", before=notion.child(row, "Обязательно сказать"))
    return notion


def test_the_first_publication_of_the_base_ends_the_same_whichever_write_is_dropped():
    retired = (Retired(id="q-0009", successor="q-0001"),)

    kinds = kinds_of_write_dropped_one_by_one(FakeCardNotion, publish_cards(FIRST_CARDS, retired))

    assert kinds == {DATABASE, VIEW, PAGE, APPEND, PROPERTIES}


def test_a_changed_base_ends_the_same_whichever_write_is_dropped():
    retired = (Retired(id="q-0004", successor="q-0001"),)

    kinds = kinds_of_write_dropped_one_by_one(published_base, publish_cards(CHANGED_CARDS, retired))

    assert kinds == {PAGE, APPEND, PROPERTIES, DELETE}


def test_the_counts_of_a_disturbed_publication_are_those_of_an_undisturbed_one():
    retired = (Retired(id="q-0004", successor="q-0001"),)
    undisturbed = published_base()
    expected = publish_cards(CHANGED_CARDS, retired)(undisturbed, calm(undisturbed))
    notion = published_base()

    published = publish_cards(CHANGED_CARDS, retired)(notion, Network(notion, lambda at: LANDS if at % 17 == 0 else ANSWERS))

    assert (published.created, published.updated, published.retired) == (expected.created, expected.updated, expected.retired)
    assert (published.created, published.retired) == (("q-0006",), ("q-0004",))
    assert held(notion) == held(undisturbed)


class LateRows(FakeCardNotion):
    def __init__(self):
        super().__init__()
        self.not_listed_yet: set[str] = set()

    def _create_row(self, body: dict) -> dict:
        row = super()._create_row(body)
        self.not_listed_yet.add(row["id"])
        return row

    def _query(self, source_id: str, body: dict, named: list[str]) -> dict:
        listed = super()._query(source_id, body, named)
        hidden, self.not_listed_yet = self.not_listed_yet, set()
        return {**listed, "results": [row for row in listed["results"] if row["id"] not in hidden]}


def test_a_row_whose_creation_was_not_answered_is_looked_for_once_more_before_it_is_created_again():
    cards = (card("q-0001", MAP), card("q-0002", CHANNEL))
    undisturbed = LateRows()
    quiet = calm(undisturbed)
    publish_cards(cards)(undisturbed, quiet)
    first_row = quiet.writes.index(PAGE)
    notion = LateRows()
    network = Network(notion, lambda at: LANDS if at == first_row else ANSWERS)

    published = publish_cards(cards)(notion, network)

    assert held(notion) == held(undisturbed)
    assert (published.rows, published.created) == (2, ("q-0001", "q-0002"))
    assert (network.writes.count(PAGE), len(network.pauses)) == (2, 2)


def publish_fixes(fixes) -> Callable[[FakeNotion, Network], object]:
    def publish(notion: FakeNotion, network: Network):
        return NoteFixesPublisher(network.client(), TOKEN, notion.root, sleep=network.pauses.append).publish(fixes)

    return publish


def fixes(start: int, stop: int) -> list:
    return [fix(f"q-{number:04d}", f"Page {number % 3}") for number in range(start, stop)]


def page_of_fixes() -> FakeNotion:
    notion = FakeNotion()
    publish_fixes(fixes(1, 60))(notion, calm(notion))
    (page,) = notion.records[notion.root]["children"]
    notion.owner_adds(page, "paragraph", "my own remark")
    return notion


def test_the_first_page_of_fixes_ends_the_same_whichever_write_is_dropped():
    kinds = kinds_of_write_dropped_one_by_one(FakeNotion, publish_fixes(fixes(1, 60)))

    assert kinds == {PAGE, APPEND, BLOCK_TEXT}


def test_a_rewritten_page_of_fixes_ends_the_same_whichever_write_is_dropped():
    kinds = kinds_of_write_dropped_one_by_one(page_of_fixes, publish_fixes(fixes(20, 70)))

    assert kinds == {DELETE, APPEND, BLOCK_TEXT}


def test_a_page_of_fixes_left_half_written_is_written_anew():
    notion = FakeNotion()
    stopped = Network(notion, lambda at: ANSWERS if at < 3 else DOES_NOT_LAND)
    with pytest.raises(NotionUnreachable):
        publish_fixes(fixes(1, 60))(notion, stopped)
    undisturbed = FakeNotion()
    publish_fixes(fixes(1, 60))(undisturbed, calm(undisturbed))

    again = publish_fixes(fixes(1, 60))(notion, calm(notion))

    assert again.rewritten is True
    assert held(notion) == held(undisturbed)


ALPHA = interview("2026-03-10", "alpha")
LONG_ANSWER = "\n\n".join(f"Абзац {number}." for number in range(120))
NEW_NOTES = (
    note(JAVA, "Что такое монитор?"),
    note(KOTLIN, "Длинный вопрос?", LONG_ANSWER),
    *(note(KOTLIN, f"Вопрос {number:03d}?") for number in range(120)),
    note("Сети", "Что такое TCP?"),
    note("Безопасность", "Что такое CSRF?"),
)


def publish_notes(entry, notes) -> Callable[[FakeNotion, Network], object]:
    def publish(notion: FakeNotion, network: Network):
        return NotionPublisher(network.client(), TOKEN, notion.root, sleep=network.pauses.append).publish(entry, notes)

    return publish


def topic_pages_with_older_notes() -> FakeNotion:
    notion = knowledge_base()
    publish_notes(interview("2026-02-01", "older"), (note(KOTLIN, "Старый вопрос?"),))(notion, calm(notion))
    publish_notes(interview("2026-04-01", "newer"), (note(KOTLIN, "Новый вопрос?"),))(notion, calm(notion))
    publish_notes(ALPHA, (note(KOTLIN, "Прежний вопрос?"), note(KOTLIN, "Ещё один прежний?")))(notion, calm(notion))
    return notion


def test_the_notes_of_an_interview_end_the_same_in_the_topic_sections_whichever_write_is_dropped():
    kinds = kinds_of_write_dropped_one_by_one(topic_pages_with_older_notes, publish_notes(ALPHA, NEW_NOTES))

    assert kinds == {DELETE, APPEND, PAGE}


INTERVIEWS = {"alpha": ALPHA}
QUESTIONS = (
    SoftQuestion("Conflict", "Tell me about a conflict.", LONG_ANSWER.replace("Абзац", "Paragraph"), "Name the result.", ("alpha",)),
    SoftQuestion("Feedback", "How do you give feedback?", "Privately.", None, ("alpha",)),
)


def publish_soft(questions) -> Callable[[FakeNotion, Network], object]:
    def publish(notion: FakeNotion, network: Network):
        stage = SoftSkillsPublisher(network.client(), TOKEN, notion.root, sleep=network.pauses.append)
        return stage.publish_questions(questions, INTERVIEWS)

    return publish


def behavioural_page_with_older_questions() -> FakeNotion:
    notion = soft_page()
    publish_soft((SoftQuestion("Conflict", "Old question?", "Old.", None, ("alpha",)),))(notion, calm(notion))
    (page,) = [child for child in notion.records[notion.root]["children"] if notion.records[child]["type"] == "child_page"]
    notion.owner_adds(page, "paragraph", "Моя заметка")
    return notion


def test_the_first_behavioural_page_ends_the_same_whichever_write_is_dropped():
    kinds = kinds_of_write_dropped_one_by_one(soft_page, publish_soft(QUESTIONS))

    assert kinds == {PAGE, APPEND}


def test_a_replaced_behavioural_page_ends_the_same_whichever_write_is_dropped():
    kinds = kinds_of_write_dropped_one_by_one(behavioural_page_with_older_questions, publish_soft(QUESTIONS))

    assert kinds == {DELETE, APPEND}


def test_a_publication_goes_on_while_some_write_lands_between_the_drops(caplog):
    undisturbed = published_base()
    publish = publish_cards(CHANGED_CARDS, (Retired(id="q-0004", successor="q-0001"),))
    publish(undisturbed, calm(undisturbed))
    notion = published_base()
    network = Network(notion, lambda at: ANSWERS if at % 19 else bool(at % 2))

    with caplog.at_level(logging.WARNING):
        publish(notion, network)

    assert held(notion) == held(undisturbed)
    assert len(network.pauses) > MAX_FRUITLESS_PASSES
    assert len([record for record in caplog.records if "reading again" in record.getMessage()]) == len(network.pauses)


def test_writes_that_never_land_stop_the_publication_after_the_last_pass():
    notion = published_base()
    before = held(notion)
    network = Network(notion, lambda at: DOES_NOT_LAND)

    with pytest.raises(NotionUnreachable, match="Notion did not answer"):
        publish_cards(CHANGED_CARDS, (Retired(id="q-0004", successor="q-0001"),))(notion, network)

    assert held(notion) == before
    assert len(network.writes) == MAX_FRUITLESS_PASSES
    assert len(network.pauses) == MAX_FRUITLESS_PASSES - 1


class DroppedQueries:
    def __init__(self, notion: FakeNotion, drops: int):
        self._notion = notion
        self._left = drops
        self.pauses: list[float] = []

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._respond))

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/query") and self._left:
            self._left -= 1
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        return self._notion._respond(request)


def test_a_dropped_query_of_the_rows_is_repeated_as_a_read():
    notion = published_base()
    before = held(notion)
    network = DroppedQueries(notion, 2)

    published = publish_cards(FIRST_CARDS[:4], (Retired(id="q-0005", successor="q-0001"),))(notion, network)

    assert (published.write_requests, len(network.pauses), held(notion)) == (0, 2, before)


def test_a_query_that_is_never_answered_stops_the_publication():
    notion = published_base()

    with pytest.raises(NotionUnreachable, match="Notion did not answer"):
        publish_cards(FIRST_CARDS)(notion, DroppedQueries(notion, 99))


@pytest.mark.parametrize("command", ["database", "base", "cards", "verify"])
def test_a_command_that_cannot_reach_notion_ends_with_one_line_and_could_not_run(command, monkeypatch, tmp_path, capsys):
    def unreachable(*args, **kwargs):
        raise NotionUnreachable("Notion did not answer GET /users/me in 5 attempts: ConnectError")

    for name in ("publish_database", "bring_base_up_to_date", "build_card_base", "verify_card_base"):
        monkeypatch.setattr(cli, name, unreachable)

    code = cli.main(["--data-dir", str(tmp_path), command])

    assert code == 2
    assert capsys.readouterr().err == "Notion did not answer GET /users/me in 5 attempts: ConnectError\n"


def test_the_behavioural_page_that_cannot_reach_notion_ends_the_same_way(monkeypatch, tmp_path, capsys):
    def unreachable(*args, **kwargs):
        raise NotionUnreachable("Notion did not answer DELETE /blocks/x and 5 passes in a row wrote nothing")

    monkeypatch.setattr(cli, "publish_soft_skills", unreachable)

    code = cli.main(["--data-dir", str(tmp_path), "soft"])

    assert code == 2
    assert capsys.readouterr().err == "Notion did not answer DELETE /blocks/x and 5 passes in a row wrote nothing\n"

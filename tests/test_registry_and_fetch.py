from datetime import date, datetime

import httpx
import pytest

from content_scraper.cli import MissingToken, boosty_token, fetch_posts, sync_catalog
from content_scraper.models import CatalogEntry, FetchedPost, Note, Status, Step, StepState, Transcript, TranscriptSegment
from content_scraper.registry import Registry
from content_scraper.sources.boosty import TokenRejected
from content_scraper.sources.krasavchik import Krasavchik, UnknownPost, post_id_from_url
from content_scraper.store import Store

NOW = datetime(2026, 12, 25, 12, 0, 0)
OPEN_ID = "11111111-1111-4111-8111-111111111111"
CLOSED_ID = "22222222-2222-4222-8222-222222222222"
OLD_ID = "33333333-3333-4333-8333-333333333333"


def _entry(external_id: str, published_on: date, tags: tuple[str, ...] = ("интервью",), title: str = "t") -> CatalogEntry:
    return CatalogEntry(
        source="fake",
        external_id=external_id,
        title=title,
        published_on=published_on,
        tags=tags,
        url=f"https://example/{external_id}",
        access_level="Красавчик",
    )


class FakeSource:
    name = "fake"

    def __init__(self, entries: list[CatalogEntry], open_ids: set[str]):
        self._entries = entries
        self._open_ids = open_ids
        self.fetched: list[str] = []

    def catalog(self) -> list[CatalogEntry]:
        return self._entries

    def fetch(self, entry: CatalogEntry) -> FetchedPost:
        self.fetched.append(entry.external_id)
        has_access = entry.external_id in self._open_ids
        return FetchedPost(
            external_id=entry.external_id,
            title=entry.title,
            has_access=has_access,
            text="question and answer" if has_access else "",
            media=({"type": "ok_video", "id": "v1"},) if has_access else (),
            signed_query="?sig=1",
            skipped_block_types=(),
        )


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "data")


@pytest.fixture
def registry(store) -> Registry:
    opened = Registry(store.registry_path)
    yield opened
    opened.close()


ENTRIES = [
    _entry(OPEN_ID, date(2026, 7, 10)),
    _entry(CLOSED_ID, date(2026, 5, 1), tags=("интервью", "system design")),
    _entry(OLD_ID, date(2024, 1, 15), tags=("созвон клуба",)),
]


def test_catalog_sync_adds_each_entry_once_and_refreshes_its_description(registry):
    source = FakeSource(ENTRIES, set())

    assert sync_catalog(source, registry, NOW) == (3, 3)

    renamed = [_entry(OPEN_ID, date(2026, 7, 10), title="renamed")] + ENTRIES[1:]
    assert sync_catalog(FakeSource(renamed, set()), registry, NOW) == (0, 3)
    assert registry.select()[0].entry.title == "renamed"


def test_selection_is_newest_first_and_filters_by_date_tag_and_status(registry):
    registry.add_catalog(ENTRIES, NOW)
    registry.record_no_access(ENTRIES[1], NOW)

    assert [row.entry.external_id for row in registry.select()] == [OPEN_ID, CLOSED_ID, OLD_ID]
    assert [row.entry.external_id for row in registry.select(since=date(2025, 1, 1))] == [OPEN_ID, CLOSED_ID]
    assert [row.entry.external_id for row in registry.select(tag="system design")] == [CLOSED_ID]
    assert [row.entry.external_id for row in registry.select(statuses=(Status.DISCOVERED,))] == [OPEN_ID, OLD_ID]


def test_fetch_stores_only_posts_with_access_and_never_repeats_them(registry, store):
    source = FakeSource(ENTRIES, {OPEN_ID})
    sync_catalog(source, registry, NOW)

    outcome = fetch_posts(source, registry, store, since=date(2025, 1, 1), tag="интервью", limit=None, retry_no_access=False, pause_seconds=0)

    assert outcome == {Status.FETCHED: 1, Status.NO_ACCESS: 1, Status.DISCOVERED: 0}
    assert store.load_post("fake", OPEN_ID).text == "question and answer"
    with pytest.raises(FileNotFoundError):
        store.load_post("fake", CLOSED_ID)
    assert registry.counts_by_status() == {Status.FETCHED: 1, Status.NO_ACCESS: 1, Status.DISCOVERED: 1}
    fetched_row = registry.select(statuses=(Status.FETCHED,))[0]
    assert (fetched_row.media_count, fetched_row.text_chars) == (1, len("question and answer"))

    source.fetched.clear()
    fetch_posts(source, registry, store, since=date(2025, 1, 1), tag="интервью", limit=None, retry_no_access=False, pause_seconds=0)
    assert source.fetched == []


def test_a_dead_token_stops_the_fetch_and_marks_no_post_as_closed(registry, store):
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/user/current":
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(200, json={"id": OPEN_ID, "title": "t", "hasAccess": False, "signedQuery": "", "data": []})

    registry.add_catalog(ENTRIES, NOW)
    source = Krasavchik(httpx.Client(transport=httpx.MockTransport(respond)), "dead-token")

    with pytest.raises(TokenRejected):
        fetch_posts(source, registry, store, since=None, tag=None, limit=None, retry_no_access=False, pause_seconds=0)

    assert registry.counts_by_status() == {Status.DISCOVERED: 3}
    assert all(row.steps == () for row in registry.select())


def test_a_post_that_cannot_be_fetched_is_recorded_and_the_next_one_is_fetched(registry, store):
    class Flaky(FakeSource):
        def fetch(self, entry: CatalogEntry) -> FetchedPost:
            if entry.external_id == OPEN_ID:
                raise httpx.ConnectError("connection refused")
            return super().fetch(entry)

    source = Flaky(ENTRIES, {OPEN_ID, CLOSED_ID, OLD_ID})
    sync_catalog(source, registry, NOW)

    outcome = fetch_posts(source, registry, store, since=None, tag=None, limit=None, retry_no_access=False, pause_seconds=0)

    assert outcome == {Status.FETCHED: 2, Status.NO_ACCESS: 0, Status.DISCOVERED: 1}
    failed = registry.find("fake", OPEN_ID)
    assert failed.status == Status.DISCOVERED
    assert (failed.steps[0].step, failed.steps[0].state) == (Step.FETCH, StepState.FAILED)
    assert failed.steps[0].reason == "ConnectError: the network request did not go through"


def test_posts_without_access_are_asked_again_only_on_request(registry, store):
    source = FakeSource(ENTRIES, set())
    sync_catalog(source, registry, NOW)
    fetch_posts(source, registry, store, since=None, tag="system design", limit=None, retry_no_access=False, pause_seconds=0)
    source.fetched.clear()

    fetch_posts(source, registry, store, since=None, tag="system design", limit=None, retry_no_access=True, pause_seconds=0)

    assert source.fetched == [CLOSED_ID]


def test_limit_takes_the_newest_entries(registry, store):
    source = FakeSource(ENTRIES, {OPEN_ID, CLOSED_ID, OLD_ID})
    sync_catalog(source, registry, NOW)

    fetch_posts(source, registry, store, since=None, tag=None, limit=1, retry_no_access=False, pause_seconds=0)

    assert source.fetched == [OPEN_ID]


def test_transcripts_and_notes_survive_a_round_trip(store):
    transcripts = (Transcript(media_id="v1", language="ru", segments=(TranscriptSegment(0.0, 2.5, "вопрос"),)),)
    notes = (Note(topic="Kafka", question="q", answer="a", correction=None),)

    store.save_transcripts("fake", OPEN_ID, transcripts)
    store.save_notes("fake", OPEN_ID, notes)

    assert store.load_transcripts("fake", OPEN_ID) == transcripts
    assert store.load_notes("fake", OPEN_ID) == notes


def test_post_id_is_read_from_a_post_link():
    assert post_id_from_url(f"https://boosty.to/itkrasavchik/posts/{OPEN_ID}?share=post_link") == OPEN_ID


@pytest.mark.parametrize(
    "url",
    [f"https://boosty.to/someoneelse/posts/{OPEN_ID}", "https://boosty.to/itkrasavchik", f"https://evil.example/itkrasavchik/posts/{OPEN_ID}"],
)
def test_foreign_links_are_refused(url):
    with pytest.raises(UnknownPost):
        post_id_from_url(url)


def test_token_is_taken_as_given_or_from_the_browser_cookie():
    cookie = "%7B%22accessToken%22%3A%22from-cookie%22%2C%22refreshToken%22%3A%22r%22%2C%22expiresAt%22%3A1%7D"

    assert boosty_token({"BOOSTY_ACCESS_TOKEN": "plain"}) == "plain"
    assert boosty_token({"BOOSTY_AUTH_COOKIE": cookie}) == "from-cookie"


@pytest.mark.parametrize("environment", [{}, {"BOOSTY_ACCESS_TOKEN": "a", "BOOSTY_AUTH_COOKIE": "b"}])
def test_no_token_or_two_tokens_is_an_error(environment):
    with pytest.raises(MissingToken):
        boosty_token(environment)

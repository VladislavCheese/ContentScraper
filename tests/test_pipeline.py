from datetime import date

import pytest

from interview_harvest.models import CatalogEntry, FetchedPost, Note, Status, Transcript, TranscriptSegment
from interview_harvest.pipeline import NoAccess, Stages, process
from interview_harvest.registry import Registry
from interview_harvest.store import Store

POST_ID = "11111111-1111-4111-8111-111111111111"
ENTRY = CatalogEntry(
    source="fake",
    external_id=POST_ID,
    title="Screening",
    published_on=date(2026, 7, 10),
    tags=("интервью",),
    url=f"https://example/{POST_ID}",
    access_level="Красавчик",
)
NOTE = Note(topic="Kafka", question="What is zero-copy?", answer="Short answer.", correction=None)


class Recorder:
    name = "fake"

    def __init__(self, has_access: bool = True, publish_fails: bool = False):
        self.calls: list[str] = []
        self._has_access = has_access
        self.publish_fails = publish_fails
        self.published: list[tuple[CatalogEntry, tuple[Note, ...]]] = []
        self.topics_given: tuple[str, ...] = ()

    def fetch(self, entry: CatalogEntry) -> FetchedPost:
        self.calls.append("fetch")
        return FetchedPost(
            external_id=entry.external_id,
            title=entry.title,
            has_access=self._has_access,
            text="post body" if self._has_access else "",
            media=({"type": "ok_video", "id": "v1"},) if self._has_access else (),
            signed_query="?sig=1",
            skipped_block_types=(),
        )

    def transcribe(self, post: FetchedPost) -> tuple[Transcript, ...]:
        self.calls.append("transcribe")
        return (Transcript(media_id="v1", language="ru", segments=(TranscriptSegment(0.0, 1.0, "speech"),)),)

    def extract(self, entry, post, transcripts, topics) -> tuple[Note, ...]:
        self.calls.append("extract")
        self.topics_given = topics
        assert post.text == "post body"
        assert transcripts[0].segments[0].text == "speech"
        return (NOTE,)

    def topics(self) -> tuple[str, ...]:
        return ("Kafka", "Kotlin")

    def publish(self, entry: CatalogEntry, notes: tuple[Note, ...]) -> None:
        self.calls.append("publish")
        if self.publish_fails:
            raise RuntimeError("notion is down")
        self.published.append((entry, notes))


def _stages(recorder: Recorder) -> Stages:
    return Stages(source=recorder, transcriber=recorder, extractor=recorder, publisher=recorder)


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "data")


@pytest.fixture
def registry(store) -> Registry:
    opened = Registry(store.registry_path)
    yield opened
    opened.close()


def test_a_post_goes_through_every_step_once(registry, store):
    recorder = Recorder()

    assert process(ENTRY, _stages(recorder), registry, store, again=False) == 1

    assert recorder.calls == ["fetch", "transcribe", "extract", "publish"]
    assert recorder.topics_given == ("Kafka", "Kotlin")
    assert recorder.published == [(ENTRY, (NOTE,))]
    assert registry.find("fake", POST_ID).status == Status.PUBLISHED

    recorder.calls.clear()
    assert process(ENTRY, _stages(recorder), registry, store, again=False) == 1
    assert recorder.calls == []


def test_a_failed_step_is_the_only_one_repeated(registry, store):
    recorder = Recorder(publish_fails=True)
    with pytest.raises(RuntimeError):
        process(ENTRY, _stages(recorder), registry, store, again=False)
    assert registry.find("fake", POST_ID).status == Status.EXTRACTED

    recorder.calls.clear()
    recorder.publish_fails = False
    process(ENTRY, _stages(recorder), registry, store, again=False)

    assert recorder.calls == ["publish"]
    assert registry.find("fake", POST_ID).status == Status.PUBLISHED


def test_a_post_the_subscription_does_not_open_stops_at_fetch(registry, store):
    recorder = Recorder(has_access=False)

    with pytest.raises(NoAccess):
        process(ENTRY, _stages(recorder), registry, store, again=False)

    assert recorder.calls == ["fetch"]
    assert registry.find("fake", POST_ID).status == Status.NO_ACCESS


def test_again_repeats_every_step_for_a_published_post(registry, store):
    recorder = Recorder()
    process(ENTRY, _stages(recorder), registry, store, again=False)
    recorder.calls.clear()

    process(ENTRY, _stages(recorder), registry, store, again=True)

    assert recorder.calls == ["fetch", "transcribe", "extract", "publish"]

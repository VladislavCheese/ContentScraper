from datetime import date

import pytest

from content_scraper.ingest import StepFailed
from content_scraper.models import (
    CatalogEntry,
    Classification,
    ClassifiedBy,
    FetchedPost,
    Kind,
    Maker,
    Note,
    Stage,
    Status,
    Step,
    Transcript,
    TranscriptSegment,
)
from content_scraper.pipeline import NoAccess, Stages, process
from content_scraper.registry import Registry
from content_scraper.store import Store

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
ALL_STEPS = ["fetch", "classify", "assets", "transcribe", "extract", "publish", "soft", "experience"]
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

    maker = Maker(model="fake-model", prompt="fake-prompt")
    kind = Classification(Kind.INTERVIEW, Stage.TECHNICAL, "a fake", ClassifiedBy.MODEL)
    links_are_current = True

    def current(self, post: FetchedPost, now) -> bool:
        return self.links_are_current

    def classify(self, posts):
        self.calls.append("classify")
        return {entry.external_id: self.kind for entry, _ in posts}

    def collect(self, post: FetchedPost) -> dict:
        self.calls.append("assets")
        return {"version": 1, "post_id": post.external_id, "images": [], "attachments": []}

    def answers(self, entry, transcripts):
        self.calls.append("soft")
        return ()

    def experience_notes(self, entry, stage, transcripts, recorded_questions):
        self.calls.append("experience")
        return ()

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
    class Experience:
        maker = recorder.maker
        extract = staticmethod(recorder.experience_notes)

    return Stages(
        source=recorder,
        classifier=recorder,
        collector=recorder,
        transcriber=recorder,
        extractor=recorder,
        publisher=recorder,
        soft=recorder,
        experience=Experience(),
    )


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

    assert process(ENTRY, _stages(recorder), registry, store, None).classification == recorder.kind

    assert recorder.calls == ALL_STEPS
    assert recorder.topics_given == ("Kafka", "Kotlin")
    assert recorder.published == [(ENTRY, (NOTE,))]
    assert registry.find("fake", POST_ID).status == Status.PUBLISHED

    recorder.calls.clear()
    assert process(ENTRY, _stages(recorder), registry, store, None).steps == ()
    assert recorder.calls == []


def test_a_failed_step_is_the_only_one_repeated(registry, store):
    recorder = Recorder(publish_fails=True)
    with pytest.raises(StepFailed):
        process(ENTRY, _stages(recorder), registry, store, None)
    assert registry.find("fake", POST_ID).status == Status.EXTRACTED

    recorder.calls.clear()
    recorder.publish_fails = False
    process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls == ["publish", "soft", "experience"]
    assert registry.find("fake", POST_ID).status == Status.PUBLISHED


def test_a_post_the_subscription_does_not_open_stops_at_fetch(registry, store):
    recorder = Recorder(has_access=False)

    with pytest.raises(NoAccess):
        process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls == ["fetch"]
    assert registry.find("fake", POST_ID).status == Status.NO_ACCESS


def test_again_repeats_every_step_for_a_published_post(registry, store):
    recorder = Recorder()
    process(ENTRY, _stages(recorder), registry, store, None)
    recorder.calls.clear()

    process(ENTRY, _stages(recorder), registry, store, Step.FETCH)

    assert recorder.calls == [step for step in ALL_STEPS if step != "classify"]

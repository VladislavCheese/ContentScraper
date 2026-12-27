from datetime import date

import pytest

from content_scraper.ingest import NotOnRoute, Progress, StepFailed, process_all, progress, take_experience_notes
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
    StepState,
    Transcript,
    TranscriptSegment,
)
from content_scraper.pipeline import NoAccess, Stages, process
from content_scraper.registry import Registry
from content_scraper.stages.transcribe import DownloadFailed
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
        self.links_are_current = True
        return FetchedPost(
            external_id=entry.external_id,
            title=entry.title,
            has_access=self._has_access,
            text="post body" if self._has_access else "",
            media=self.media if self._has_access else (),
            signed_query="?sig=1",
            skipped_block_types=(),
            external_videos=self.external_videos,
        )

    media: tuple[dict, ...] = ({"type": "ok_video", "id": "v1"},)
    external_videos: tuple[str, ...] = ()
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


def _kind(kind: Kind, stage: Stage | None = None) -> Classification:
    return Classification(kind, stage, "a fake", ClassifiedBy.MODEL)


def test_a_lecture_is_kept_and_never_reaches_the_interview_steps(registry, store):
    recorder = Recorder()
    recorder.kind = _kind(Kind.LECTURE)

    process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls == ["fetch", "classify", "assets"]
    assert not store.has_transcripts("fake", POST_ID)
    assert not store.has_notes("fake", POST_ID)
    state, told = progress(registry.find("fake", POST_ID))
    assert state is Progress.DONE
    assert told == "kept as is: no questions are taken from a post of kind lecture"


def test_a_recruiter_screening_skips_the_hard_skills_steps_and_reads_as_finished(registry, store):
    recorder = Recorder()
    recorder.kind = _kind(Kind.INTERVIEW, Stage.RECRUITER)

    process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls == ["fetch", "classify", "assets", "transcribe", "soft", "experience"]
    row = registry.find("fake", POST_ID)
    assert row.status == Status.TRANSCRIBED
    assert progress(row)[0] is Progress.DONE


def test_a_stored_post_with_expired_links_is_fetched_again_before_the_download(registry, store):
    recorder = Recorder()
    process(ENTRY, _stages(recorder), registry, store, None)
    recorder.calls.clear()
    recorder.links_are_current = False

    process(ENTRY, _stages(recorder), registry, store, Step.TRANSCRIBE)

    assert recorder.calls[:2] == ["fetch", "transcribe"]


def test_a_download_refused_as_expired_is_repeated_once_with_a_fresh_copy(registry, store):
    recorder = Recorder()
    refusals = [DownloadFailed("v1", 403)]
    transcribe = recorder.transcribe

    def refuse_once(post):
        if refusals:
            raise refusals.pop()
        return transcribe(post)

    recorder.transcribe = refuse_once

    process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls.count("fetch") == 2
    assert registry.find("fake", POST_ID).status == Status.PUBLISHED


def test_a_download_refused_for_another_reason_is_a_failed_step_with_its_reason(registry, store):
    recorder = Recorder()

    def refuse(post):
        raise DownloadFailed("v1", 500)

    recorder.transcribe = refuse

    with pytest.raises(StepFailed):
        process(ENTRY, _stages(recorder), registry, store, None)

    row = registry.find("fake", POST_ID)
    assert recorder.calls.count("fetch") == 1
    assert (row.steps[-1].step, row.steps[-1].state, row.steps[-1].reason) == (Step.TRANSCRIBE, StepState.FAILED, "media v1: HTTP 500")
    assert progress(row)[0] is Progress.FAILED


def test_notes_are_taken_again_without_a_download_or_a_transcription(registry, store):
    recorder = Recorder()
    process(ENTRY, _stages(recorder), registry, store, None)
    recorder.calls.clear()

    process(ENTRY, _stages(recorder), registry, store, Step.NOTES)

    assert recorder.calls == ["extract", "publish", "soft", "experience"]
    assert store.load_makers("fake", POST_ID)[Step.NOTES] == recorder.maker


def test_a_step_that_is_not_on_the_route_of_the_kind_is_refused(registry, store):
    recorder = Recorder()
    recorder.kind = _kind(Kind.LECTURE)
    process(ENTRY, _stages(recorder), registry, store, None)

    with pytest.raises(NotOnRoute):
        process(ENTRY, _stages(recorder), registry, store, Step.NOTES)


def test_an_interview_whose_recording_is_on_another_site_waits_for_the_owner(registry, store):
    recorder = Recorder()
    recorder.media = ()
    recorder.external_videos = ("https://video.example/watch?v=1",)

    process(ENTRY, _stages(recorder), registry, store, None)
    process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls == ["fetch", "classify", "assets"]
    state, told = progress(registry.find("fake", POST_ID))
    assert state is Progress.WAITING
    assert "video.example" in told


def test_a_batch_goes_on_after_a_failed_post_and_reports_both(registry, store):
    recorder = Recorder(publish_fails=True)
    other = CatalogEntry("fake", "22222222-2222-4222-8222-222222222222", "Talk", date(2026, 7, 11), (), "https://example/2", "member")
    kinds = {POST_ID: _kind(Kind.INTERVIEW, Stage.TECHNICAL), other.external_id: _kind(Kind.LECTURE)}
    recorder.classify = lambda posts: {entry.external_id: kinds[entry.external_id] for entry, _ in posts}

    batch = process_all([ENTRY, other], _stages(recorder), registry, store, None)

    assert [(failure.entry, failure.step) for failure in batch.failed] == [(ENTRY, Step.PUBLISH)]
    assert [item.entry for item in batch.processed] == [other]
    assert progress(registry.find("fake", other.external_id))[0] is Progress.DONE


def test_answers_and_notes_kept_from_an_earlier_run_are_not_asked_for_again(registry, store):
    recorder = Recorder()
    recorder.kind = _kind(Kind.INTERVIEW, Stage.RECRUITER)
    store.save_soft_answers("fake", POST_ID, ())
    store.save_experience_notes("fake", POST_ID, ())

    process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls == ["fetch", "classify", "assets", "transcribe"]
    assert progress(registry.find("fake", POST_ID))[0] is Progress.DONE


def test_a_run_can_stop_after_a_named_step_and_go_on_later(registry, store):
    recorder = Recorder()

    process(ENTRY, _stages(recorder), registry, store, None, through=Step.ASSETS)
    assert recorder.calls == ["fetch", "classify", "assets"]
    assert progress(registry.find("fake", POST_ID)) == (Progress.PENDING, "next step: transcribe")

    process(ENTRY, _stages(recorder), registry, store, None)
    assert recorder.calls == ALL_STEPS


def test_experience_notes_are_taken_for_transcribed_interviews_that_lack_them(registry, store):
    recorder = Recorder()
    stages = _stages(recorder)
    process(ENTRY, stages, registry, store, None, through=Step.TRANSCRIBE)
    talk = CatalogEntry("fake", "22222222-2222-4222-8222-222222222222", "Talk", date(2026, 7, 11), (), "https://example/2", "member")
    recorder.kind = _kind(Kind.LECTURE)
    process(talk, stages, registry, store, None)
    recorder.calls.clear()

    assert take_experience_notes(registry.select(), stages.experience, registry, store, 2) == (1, {})
    assert take_experience_notes(registry.select(), stages.experience, registry, store, 2) == (0, {})

    assert recorder.calls == ["experience"]
    assert store.load_experience_notes("fake", POST_ID) == ()
    assert not store.has_experience_notes("fake", talk.external_id)


def test_an_interview_with_no_recording_asks_the_model_nothing_about_speech(registry, store):
    recorder = Recorder()
    recorder.kind = _kind(Kind.INTERVIEW, Stage.BEHAVIOURAL)
    recorder.media = ()
    recorder.transcribe = lambda post: ()

    process(ENTRY, _stages(recorder), registry, store, None)

    assert recorder.calls == ["fetch", "classify", "assets"]
    assert progress(registry.find("fake", POST_ID))[0] is Progress.DONE

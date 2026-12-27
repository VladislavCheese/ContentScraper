from datetime import date

import pytest

from content_scraper.models import CatalogEntry, Classification, ClassifiedBy, FetchedPost, Kind, Stage
from content_scraper.stages.classify import CLASSIFY_PROMPT, ClassifyError, PostClassifier, by_rule


def _entry(external_id: str, title: str, tags: tuple[str, ...]) -> CatalogEntry:
    return CatalogEntry("fake", external_id, title, date(2026, 7, 10), tags, f"https://example/{external_id}", "member")


def _post(external_id: str, text: str = "", media: tuple[dict, ...] = (), external_videos: tuple[str, ...] = ()) -> FetchedPost:
    return FetchedPost(external_id, "t", True, text, media, "?sign=1", (), (), external_videos)


class FakeModel:
    def __init__(self, *replies: object):
        self._replies = list(replies)
        self.requests: list[str] = []

    def __call__(self, system_prompt: str, schema: dict, request: str, label: str) -> object:
        assert system_prompt == CLASSIFY_PROMPT
        self.requests.append(request)
        return self._replies.pop(0)


class Kept:
    def __init__(self):
        self.replies: dict[str, object] = {}

    def classifier(self, model: FakeModel, batch_size: int = 25) -> PostClassifier:
        return PostClassifier(model, self.replies.get, self.replies.__setitem__, batch_size=batch_size)


def _sorted(number: int, kind: str, stage: str | None = None, reason: str = "the title names it") -> dict:
    return {"number": number, "kind": kind, "stage": stage, "reason": reason}


SCREENING = (_entry("a", "Screening with a recruiter", ("интервью",)), _post("a", "They asked about my notice period."))
TALK = (_entry("b", "A talk about queues", ("созвон клуба",)), _post("b", media=({"type": "ok_video", "id": "v", "duration": 3600},)))


def test_an_unambiguous_tag_needs_no_model():
    club = _entry("c", "Session 12", ("english club",))
    work = _entry("d", "Planning", ("рабочие созвоны",))

    found = Kept().classifier(FakeModel()).classify([(club, _post("c")), (work, _post("d"))])

    assert found == {
        "c": Classification(Kind.ENGLISH_CLUB, None, "tag «english club»", ClassifiedBy.RULE),
        "d": Classification(Kind.OTHER, None, "tag «рабочие созвоны»", ClassifiedBy.RULE),
    }


def test_a_mock_interview_held_in_the_english_club_is_left_to_the_model():
    assert by_rule(_entry("c", "Мок-собес на английском", ("english club",))) is None


def test_the_model_sorts_a_batch_and_sees_title_tags_attachments_and_the_start_of_the_text():
    model = FakeModel({"posts": [_sorted(2, "lecture"), _sorted(1, "interview", "recruiter")]})

    found = Kept().classifier(model).classify([SCREENING, TALK])

    assert found == {
        "a": Classification(Kind.INTERVIEW, Stage.RECRUITER, "the title names it", ClassifiedBy.MODEL),
        "b": Classification(Kind.LECTURE, None, "the title names it", ClassifiedBy.MODEL),
    }
    request = model.requests[0]
    assert "Title: Screening with a recruiter" in request
    assert "Tags: интервью" in request
    assert "They asked about my notice period." in request
    assert "1 own recordings, 60 minutes in all" in request


def test_posts_go_to_the_model_in_batches():
    model = FakeModel({"posts": [_sorted(1, "interview", "recruiter")]}, {"posts": [_sorted(1, "lecture")]})

    found = Kept().classifier(model, batch_size=1).classify([SCREENING, TALK])

    assert len(model.requests) == 2
    assert [found["a"].kind, found["b"].kind] == [Kind.INTERVIEW, Kind.LECTURE]


def test_a_batch_already_sorted_is_not_sent_again():
    kept = Kept()
    kept.classifier(FakeModel({"posts": [_sorted(1, "interview", "recruiter"), _sorted(2, "lecture")]})).classify([SCREENING, TALK])
    second = kept.classifier(FakeModel())

    found = second.classify([SCREENING, TALK])

    assert second.model_calls == 0
    assert found["b"].kind == Kind.LECTURE


@pytest.mark.parametrize(
    "posts",
    [
        [_sorted(1, "interview", "recruiter")],
        [_sorted(1, "interview", "recruiter"), _sorted(1, "lecture")],
        [_sorted(1, "interview"), _sorted(2, "lecture")],
        [_sorted(1, "interview", "recruiter"), _sorted(2, "lecture", "technical")],
        [_sorted(1, "podcast"), _sorted(2, "lecture")],
    ],
)
def test_a_reply_that_loses_a_post_or_breaks_the_kinds_is_an_error_and_is_not_kept(posts):
    kept = Kept()

    with pytest.raises(ClassifyError):
        kept.classifier(FakeModel({"posts": posts})).classify([SCREENING, TALK])

    assert kept.replies == {}

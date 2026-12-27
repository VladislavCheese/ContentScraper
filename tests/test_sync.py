import logging
from datetime import date

import pytest
from test_pipeline import Recorder, _stages

from content_scraper import cli
from content_scraper.models import CatalogEntry, Classification, ClassifiedBy, FetchedPost, Kind, Stage, Status
from content_scraper.registry import Registry
from content_scraper.store import Store

CLIP = CatalogEntry("fake", "11111111-1111-4111-8111-111111111111", "Clip", date(2026, 7, 10), ("интервью",), "https://example/1", "member")
TALK = CatalogEntry("fake", "22222222-2222-4222-8222-222222222222", "Talk", date(2026, 7, 11), (), "https://example/2", "member")
ELSEWHERE = CatalogEntry("fake", "33333333-3333-4333-8333-333333333333", "Screening", date(2026, 7, 12), ("интервью",), "https://example/3", "member")
CLOSED = CatalogEntry("fake", "44444444-4444-4444-8444-444444444444", "Insider", date(2026, 7, 13), (), "https://example/4", "insider")
KINDS = {
    CLIP.external_id: Classification(Kind.INTERVIEW, Stage.HIRING_MANAGER, "a fake", ClassifiedBy.MODEL),
    TALK.external_id: Classification(Kind.LECTURE, None, "a fake", ClassifiedBy.MODEL),
    ELSEWHERE.external_id: Classification(Kind.INTERVIEW, Stage.RECRUITER, "a fake", ClassifiedBy.MODEL),
}


class Club(Recorder):
    def catalog(self) -> list[CatalogEntry]:
        return [CLIP, TALK, ELSEWHERE, CLOSED]

    def fetch(self, entry: CatalogEntry) -> FetchedPost:
        self.calls.append(f"fetch {entry.title}")
        self.links_are_current = True
        if entry == CLOSED:
            return FetchedPost(entry.external_id, entry.title, False, "", (), "", ())
        if entry == ELSEWHERE:
            return FetchedPost(entry.external_id, entry.title, True, "", (), "?sig=1", (), (), ("https://video.example/watch?v=1",))
        return FetchedPost(entry.external_id, entry.title, True, "post body", ({"type": "ok_video", "id": "v1"},), "?sig=1", ())

    def classify(self, posts):
        self.calls.append("classify")
        return {entry.external_id: KINDS[entry.external_id] for entry, _ in posts}


@pytest.fixture
def club(tmp_path, monkeypatch) -> Club:
    club = Club()
    monkeypatch.setattr(cli, "ingest_stages", lambda http, store, whisper_model: _stages(club))
    monkeypatch.setattr(cli, "PAUSE_BETWEEN_POSTS_SECONDS", 0)
    return club


def test_sync_takes_new_posts_through_the_steps_of_their_kind_and_says_what_is_left_to_the_owner(tmp_path, club, capsys):
    assert cli.main(["--data-dir", str(tmp_path), "sync"]) == 0

    printed = capsys.readouterr().out
    assert "catalog: 4 entries, 4 new" in printed
    assert "fetched: 3, closed by subscription level: 1, could not be fetched: 0" in printed
    assert "new posts by kind: interview/hiring_manager 1, interview/recruiter 1, lecture 1" in printed
    assert "kept without taking questions (no route for the kind): lecture 1" in printed
    assert "video on another site (not transcribed): interview/recruiter\tScreening\thttps://video.example/watch?v=1" in printed
    assert "closed by the subscription level «insider»: 1 posts\n    new: Insider" in printed
    assert printed.rstrip().endswith("next step: content-scraper base")
    assert club.calls.count("classify") == 1
    assert [call for call in club.calls if call in ("transcribe", "extract", "publish", "soft", "experience")] == [
        "transcribe",
        "extract",
        "publish",
        "soft",
        "experience",
    ]
    registry = Registry(Store(tmp_path).registry_path)
    assert registry.find("fake", CLIP.external_id).status == Status.PUBLISHED
    assert registry.find("fake", TALK.external_id).status == Status.FETCHED
    registry.close()


def test_a_second_sync_in_a_row_does_no_work(tmp_path, club, capsys):
    cli.main(["--data-dir", str(tmp_path), "sync"])
    club.calls.clear()
    capsys.readouterr()

    assert cli.main(["--data-dir", str(tmp_path), "sync"]) == 0

    printed = capsys.readouterr().out
    assert club.calls == []
    assert "catalog: 4 entries, 0 new" in printed
    assert "processed: 0" in printed
    assert "video on another site (not transcribed)" in printed


def test_request_addresses_stay_out_of_the_log_even_when_a_library_turns_them_on(caplog):
    cli.keep_request_addresses_out_of_the_log()
    requests = logging.getLogger("httpx")
    requests.setLevel(logging.INFO)

    with caplog.at_level(logging.INFO):
        requests.info("HTTP Request: GET https://media.example/video?sign=secret")
        requests.warning("a warning")

    assert [record.getMessage() for record in caplog.records] == ["a warning"]

import json
from datetime import datetime

import pytest

from content_scraper.models import Maker, Step
from content_scraper.store import Store

FIRST_FORMAT_POST = {
    "external_id": "p1",
    "title": "Old",
    "has_access": True,
    "text": "body",
    "media": [],
    "signed_query": "?sig=1",
    "skipped_block_types": ["image"],
}


def _old_post(tmp_path) -> None:
    folder = tmp_path / "posts" / "fake"
    folder.mkdir(parents=True)
    (folder / "p1.json").write_text(json.dumps(FIRST_FORMAT_POST), encoding="utf-8")


def test_stored_posts_of_the_first_format_are_converted_once_and_kept_as_they_were(tmp_path):
    _old_post(tmp_path)
    store = Store(tmp_path)

    assert store.bring_posts_to_second_format() == 1
    assert store.bring_posts_to_second_format() == 0

    post = store.load_post("fake", "p1")
    assert (post.text, post.images, post.external_videos) == ("body", (), ())
    assert json.loads((tmp_path / "backup" / "posts.v1" / "fake" / "p1.json").read_text(encoding="utf-8")) == FIRST_FORMAT_POST


def test_a_backup_that_is_already_there_stops_the_conversion(tmp_path):
    _old_post(tmp_path)
    backup = tmp_path / "backup" / "posts.v1" / "fake"
    backup.mkdir(parents=True)
    (backup / "p1.json").write_text("{}", encoding="utf-8")

    with pytest.raises(FileExistsError):
        Store(tmp_path).bring_posts_to_second_format()

    assert json.loads((tmp_path / "posts" / "fake" / "p1.json").read_text(encoding="utf-8")) == FIRST_FORMAT_POST


def test_a_post_of_the_first_format_is_not_read_before_the_conversion(tmp_path):
    _old_post(tmp_path)

    with pytest.raises(KeyError):
        Store(tmp_path).load_post("fake", "p1")


def test_the_maker_of_a_step_is_kept_per_post(tmp_path):
    store = Store(tmp_path)
    old, current = Maker("model-a", "prompt-1"), Maker("model-a", "prompt-2")
    store.save_maker("fake", "p1", Step.NOTES, old, datetime(2026, 7, 1))
    store.save_maker("fake", "p2", Step.NOTES, current, datetime(2026, 7, 1))

    assert store.load_makers("fake", "p1") == {Step.NOTES: old}
    assert store.load_makers("fake", "p2") == {Step.NOTES: current}
    assert store.load_makers("fake", "p3") == {}

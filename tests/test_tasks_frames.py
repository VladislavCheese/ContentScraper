import shutil
import subprocess
from types import SimpleNamespace

import pytest

from content_scraper.tasks.frames import (
    GRAB_ATTEMPTS,
    SIGNATURE_BYTES,
    BoostyStills,
    Frame,
    FramesError,
    Sample,
    chosen_seconds,
    distance,
    frames_at,
    rendition_address,
    samples_of,
)
from test_tasks_support import PaintedStills, two_screen_video

SIGNED_ADDRESS = "https://media.example/stream?signature=secret"

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


def screen(level: int) -> bytes:
    return bytes([level]) * SIGNATURE_BYTES


def samples(levels: list[int], step: int = 5) -> list[Sample]:
    return [Sample(position * step, screen(level)) for position, level in enumerate(levels)]


def test_a_still_screen_gives_its_first_frame_only():
    assert chosen_seconds(samples([10] * 12), []) == [0]


def test_a_new_screen_is_taken_once_it_has_settled_and_the_old_one_before_it_goes():
    levels = [10] * 6 + [11] * 2 + [200] * 8

    picked = chosen_seconds(samples(levels), [])

    assert picked == [0, 35, 40]


def test_slow_typing_is_sampled_no_more_often_than_the_gap():
    levels = [10 + position for position in range(40)]

    picked = chosen_seconds(samples(levels), [], min_gap_seconds=30)

    assert picked[0] == 0
    assert all(later - earlier >= 30 for earlier, later in zip(picked, picked[1:]))
    assert len(picked) >= 5


def test_a_moment_named_in_speech_adds_the_frame_just_after_it():
    picked = chosen_seconds(samples([10] * 20), [42])

    assert picked == [0, 45]


def test_a_restless_screen_is_thinned_to_the_limit():
    levels = [(position * 37) % 255 for position in range(400)]

    picked = chosen_seconds(samples(levels), [], max_frames=10)

    assert 1 <= len(picked) <= 10


def test_more_moments_than_the_limit_still_ends():
    picked = chosen_seconds(samples([10] * 30), list(range(0, 150, 5)), max_frames=3)

    assert len(picked) > 3


def test_no_samples_no_frames():
    assert chosen_seconds([], [10]) == []


def test_distance_is_the_mean_difference_of_two_signatures():
    assert distance(screen(10), screen(14)) == 4


@needs_ffmpeg
def test_samples_are_read_from_the_span_of_a_recording(tmp_path):
    video = two_screen_video(tmp_path, seconds_each=20)

    taken = samples_of(video, 10, 30)

    assert [sample.seconds for sample in taken] == [10, 15, 20, 25]
    assert distance(taken[0].signature, taken[1].signature) < 1
    assert distance(taken[1].signature, taken[2].signature) > 100


@needs_ffmpeg
def test_a_recording_that_cannot_be_read_is_an_error(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")

    with pytest.raises(FramesError, match="could not sample broken.mp4"):
        samples_of(broken, 0, 10)


def test_frames_already_on_disk_are_not_fetched_again(tmp_path):
    stills = PaintedStills()

    first = frames_at(stills, tmp_path, "post", "media", [5, 125])
    second = frames_at(stills, tmp_path, "post", "media", [5, 125, 300])

    assert first == [Frame("t00005.jpg", 5), Frame("t00125.jpg", 125)]
    assert [frame.name for frame in second] == ["t00005.jpg", "t00125.jpg", "t00300.jpg"]
    assert stills.taken == [5, 125, 300]


def test_the_sharpest_offered_rendition_is_used():
    media = [
        {"id": "other", "playerUrls": [{"type": "full_hd", "url": "https://example.test/other"}]},
        {"id": "wanted", "playerUrls": [{"type": "medium", "url": "https://example.test/m"}, {"type": "high", "url": "https://example.test/h"}, {"type": "full_hd", "url": ""}]},
    ]

    assert rendition_address(media, "wanted") == "https://example.test/h"


def test_a_recording_with_only_tiny_renditions_is_refused():
    media = [{"id": "wanted", "playerUrls": [{"type": "tiny", "url": "https://example.test/t"}]}]

    with pytest.raises(FramesError, match="none of the renditions"):
        rendition_address(media, "wanted")


def test_a_recording_absent_from_the_post_is_refused():
    with pytest.raises(FramesError, match="no recording wanted"):
        rendition_address([], "wanted")


class OpenBlog:
    def __init__(self) -> None:
        self.asked = 0

    def post(self, post_id: str):
        self.asked += 1
        return SimpleNamespace(has_access=True, media=[{"id": "media-1", "type": "ok_video", "playerUrls": [{"type": "full_hd", "url": SIGNED_ADDRESS}]}])


def test_a_grab_that_hangs_is_a_failed_attempt_and_its_address_stays_out_of_the_error(tmp_path, monkeypatch):
    blog = OpenBlog()
    hung: list[list[str]] = []

    def hangs(command, **options):
        hung.append(command)
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr("content_scraper.tasks.frames.subprocess.run", hangs)
    monkeypatch.setattr("content_scraper.tasks.frames.time.sleep", lambda seconds: None)

    with pytest.raises(FramesError) as refused:
        BoostyStills(blog).still("post-1", "media-1", 30, tmp_path / "t00030.jpg")

    assert len(hung) == GRAB_ATTEMPTS and blog.asked == GRAB_ATTEMPTS
    assert "no frame at 30 s" in str(refused.value) and SIGNED_ADDRESS not in str(refused.value)

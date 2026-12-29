import logging
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from content_scraper.sources.boosty import BoostyBlog

logger = logging.getLogger(__name__)

FFMPEG = "ffmpeg"
SAMPLE_STEP_SECONDS = 5
SIGNATURE_WIDTH = 64
SIGNATURE_HEIGHT = 36
SIGNATURE_BYTES = SIGNATURE_WIDTH * SIGNATURE_HEIGHT
CUT_DISTANCE = 12.0
CHANGE_DISTANCE = 2.0
FINAL_STATE_DISTANCE = 0.6
MIN_GAP_SECONDS = 20
NEW_SCREEN_GAP_DIVISOR = 4
MAX_FRAMES = 40
MOMENT_DELAY_SECONDS = 5
PREFERRED_RENDITIONS = ("full_hd", "high", "medium")
GRAB_ATTEMPTS = 3
GRAB_PAUSE_SECONDS = 2.0
GRAB_TIMEOUT_SECONDS = 120


class FramesError(Exception):
    pass


@dataclass(frozen=True)
class Sample:
    seconds: int
    signature: bytes


@dataclass(frozen=True)
class Frame:
    name: str
    seconds: int


def distance(first: bytes, second: bytes) -> float:
    return sum(abs(a - b) for a, b in zip(first, second, strict=True)) / len(first)


def chosen_seconds(samples: Sequence[Sample], moments: Sequence[int], min_gap_seconds: int = MIN_GAP_SECONDS, max_frames: int = MAX_FRAMES) -> list[int]:
    if not samples:
        return []
    gap = min_gap_seconds
    whole = samples[-1].seconds - samples[0].seconds
    while True:
        picked = _picked(samples, moments, gap)
        if len(picked) <= max_frames or gap > whole:
            return picked
        gap *= 2


def _picked(samples: Sequence[Sample], moments: Sequence[int], gap: int) -> list[int]:
    picked = [samples[0]]
    for position, sample in enumerate(samples[1:], start=1):
        following = samples[position + 1] if position + 1 < len(samples) else None
        last = picked[-1]
        change = distance(sample.signature, last.signature)
        leaves_screen = following is None or distance(sample.signature, following.signature) >= CUT_DISTANCE
        settled = following is not None and not leaves_screen
        new_screen = settled and distance(samples[position - 1].signature, sample.signature) >= CUT_DISTANCE
        if sample.seconds - last.seconds < (gap // NEW_SCREEN_GAP_DIVISOR if new_screen else gap):
            continue
        if leaves_screen and change >= FINAL_STATE_DISTANCE:
            picked.append(sample)
        elif settled and change >= CHANGE_DISTANCE:
            picked.append(sample)
    seconds = {sample.seconds for sample in picked}
    for moment in moments:
        seconds.add(min(samples, key=lambda sample: abs(sample.seconds - moment - MOMENT_DELAY_SECONDS)).seconds)
    return sorted(seconds)


def samples_of(video: Path, start_seconds: int, end_seconds: int, step_seconds: int = SAMPLE_STEP_SECONDS) -> list[Sample]:
    finished = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-ss",
            str(start_seconds),
            "-t",
            str(end_seconds - start_seconds),
            "-i",
            str(video),
            "-vf",
            f"fps=1/{step_seconds},scale={SIGNATURE_WIDTH}:{SIGNATURE_HEIGHT},format=gray",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    if finished.returncode != 0:
        raise FramesError(f"ffmpeg could not sample {video.name}: exit code {finished.returncode}")
    raw = finished.stdout
    return [
        Sample(start_seconds + index * step_seconds, raw[offset : offset + SIGNATURE_BYTES])
        for index, offset in enumerate(range(0, len(raw) - SIGNATURE_BYTES + 1, SIGNATURE_BYTES))
    ]


class Stills(Protocol):
    def still(self, post_id: str, media_id: str, seconds: int, target: Path) -> None: ...


class BoostyStills:
    def __init__(self, blog: BoostyBlog):
        self._blog = blog
        self._addresses: dict[tuple[str, str], str] = {}
        self._lock = threading.Lock()

    def still(self, post_id: str, media_id: str, seconds: int, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.stem}.part{target.suffix}")
        for attempt in range(1, GRAB_ATTEMPTS + 1):
            try:
                finished = subprocess.run(
                    [FFMPEG, "-v", "error", "-y", "-ss", str(seconds), "-i", self._address(post_id, media_id), "-frames:v", "1", "-q:v", "2", str(partial)],
                    capture_output=True,
                    check=False,
                    timeout=GRAB_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired:
                logger.warning("frame at %d s of %s: no answer in %d s on attempt %d", seconds, media_id[:8], GRAB_TIMEOUT_SECONDS, attempt)
            else:
                if finished.returncode == 0 and partial.exists():
                    partial.replace(target)
                    return
                logger.warning("frame at %d s of %s: ffmpeg exit code %d on attempt %d", seconds, media_id[:8], finished.returncode, attempt)
            with self._lock:
                self._addresses.pop((post_id, media_id), None)
            time.sleep(GRAB_PAUSE_SECONDS)
        raise FramesError(f"no frame at {seconds} s of {post_id}/{media_id} after {GRAB_ATTEMPTS} attempts")

    def _address(self, post_id: str, media_id: str) -> str:
        with self._lock:
            known = self._addresses.get((post_id, media_id))
            if known is not None:
                return known
            post = self._blog.post(post_id)
            if not post.has_access:
                raise FramesError(f"post {post_id} is not open to the subscription")
            address = rendition_address(post.media, media_id)
            self._addresses[(post_id, media_id)] = address
            return address


def rendition_address(media: Sequence[dict], media_id: str) -> str:
    for block in media:
        if block["id"] != media_id:
            continue
        addresses = {player["type"]: player["url"] for player in block["playerUrls"] if player["url"]}
        for rendition in PREFERRED_RENDITIONS:
            if rendition in addresses:
                return addresses[rendition]
        raise FramesError(f"recording {media_id} has none of the renditions {', '.join(PREFERRED_RENDITIONS)}")
    raise FramesError(f"the post has no recording {media_id}")


def frame_name(seconds: int) -> str:
    return f"t{seconds:05d}.jpg"


def frames_at(stills: Stills, directory: Path, post_id: str, media_id: str, seconds: Sequence[int]) -> list[Frame]:
    frames = []
    for moment in seconds:
        name = frame_name(moment)
        if not (directory / name).exists():
            stills.still(post_id, media_id, moment, directory / name)
        frames.append(Frame(name, moment))
    return frames

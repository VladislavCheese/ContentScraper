import json
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from content_scraper.models import Transcript
from content_scraper.store import Store

SOURCE = "krasavchik"
CATALOG_FILE = "catalog.json"
VIDEO_SUFFIX = ".mp4"


class NoCatalog(Exception):
    pass


@dataclass(frozen=True)
class CatalogFact:
    post_id: str
    title: str
    published_on: date
    url: str


@dataclass(frozen=True)
class Recording:
    fact: CatalogFact
    post_text: str
    transcript: Transcript
    video: Path | None

    @property
    def post_id(self) -> str:
        return self.fact.post_id

    @property
    def media_id(self) -> str:
        return self.transcript.media_id

    @property
    def duration_seconds(self) -> int:
        return int(self.transcript.segments[-1].end_seconds)


def snapshot_catalog(registry: Path, target: Path) -> int:
    with sqlite3.connect(f"file:{registry}?mode=ro", uri=True) as database:
        rows = database.execute("SELECT external_id, title, published_on, url FROM entries WHERE source = ? ORDER BY external_id", (SOURCE,)).fetchall()
    target.parent.mkdir(parents=True, exist_ok=True)
    facts = [{"post_id": post_id, "title": title, "published_on": published_on, "url": url} for post_id, title, published_on, url in rows]
    target.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(facts)


def load_catalog(path: Path) -> dict[str, CatalogFact]:
    if not path.exists():
        raise NoCatalog(f"there is no {path}: run the catalog command first")
    return {
        raw["post_id"]: CatalogFact(raw["post_id"], raw["title"], date.fromisoformat(raw["published_on"]), raw["url"])
        for raw in json.loads(path.read_text(encoding="utf-8"))
    }


def transcribed_posts(data: Path) -> list[str]:
    return sorted(path.stem for path in (data / "transcripts" / SOURCE).glob("*.json"))


def recordings_of(data: Path, catalog: dict[str, CatalogFact], post_id: str) -> list[Recording]:
    store = Store(data)
    post = store.load_post(SOURCE, post_id)
    found = []
    for transcript in store.load_transcripts(SOURCE, post_id):
        if not transcript.segments:
            continue
        video = store.media_dir(SOURCE, post_id) / f"{transcript.media_id}{VIDEO_SUFFIX}"
        found.append(Recording(catalog[post_id], post.text, transcript, video if video.exists() else None))
    return found


def spoken(transcript: Transcript, start_seconds: float, end_seconds: float) -> str:
    return "\n".join(
        f"[{int(segment.start_seconds)}] {segment.text}"
        for segment in transcript.segments
        if segment.end_seconds >= start_seconds and segment.start_seconds <= end_seconds
    )

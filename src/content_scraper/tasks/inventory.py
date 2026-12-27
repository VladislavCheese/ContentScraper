import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from content_scraper.tasks.locate import Located, Span, locate
from content_scraper.tasks.model import Model, ModelError
from content_scraper.tasks.recordings import CatalogFact, Recording, recordings_of, transcribed_posts

logger = logging.getLogger(__name__)

INVENTORY_FILE = "inventory.json"


@dataclass(frozen=True)
class Found:
    recording: Recording
    located: Located


@dataclass(frozen=True)
class Inventory:
    found: tuple[Found, ...]
    failed: tuple[str, ...]

    def spans(self) -> list[tuple[Recording, Located, Span]]:
        return [(item.recording, item.located, span) for item in self.found for span in item.located.tasks]


def take_inventory(model: Model, data: Path, catalog: dict[str, CatalogFact], posts: tuple[str, ...], workers: int) -> Inventory:
    wanted = posts or tuple(transcribed_posts(data))
    recordings = [recording for post_id in wanted for recording in recordings_of(data, catalog, post_id)]

    def located(recording: Recording) -> Found | str:
        try:
            return Found(recording, locate(model, recording))
        except ModelError as error:
            logger.error("%s", error)
            return f"{recording.post_id}/{recording.media_id}: {error}"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(located, recordings))
    found = tuple(sorted((item for item in results if isinstance(item, Found)), key=lambda item: (item.recording.fact.published_on, item.recording.post_id)))
    return Inventory(found, tuple(item for item in results if isinstance(item, str)))


def save_inventory(inventory: Inventory, path: Path) -> None:
    rows = [
        {
            "post_id": item.recording.post_id,
            "media_id": item.recording.media_id,
            "published_on": item.recording.fact.published_on.isoformat(),
            "title": item.recording.fact.title,
            "url": item.recording.fact.url,
            "duration_seconds": item.recording.duration_seconds,
            "has_video": item.recording.video is not None,
            "located": item.located.model_dump(mode="json"),
        }
        for item in inventory.found
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"recordings": rows, "failed": list(inventory.failed)}, ensure_ascii=False, indent=2), encoding="utf-8")


def inventory_lines(inventory: Inventory) -> list[str]:
    lines = []
    for item in inventory.found:
        if not item.located.tasks:
            continue
        fact = item.recording.fact
        lines.append(f"{fact.published_on} {fact.post_id[:8]} {item.located.company or '-'} [{item.located.stage or '-'}] {fact.title[:60]}")
        for span in item.located.tasks:
            detail = span.form or "design"
            screen = "screen" if span.on_screen else "speech only"
            lines.append(f"    {span.kind:6} {detail:9} {_clock(span.start_seconds)}-{_clock(span.end_seconds)} {screen:11} {span.label}")
    coding = sum(1 for _, _, span in inventory.spans() if span.kind == "coding")
    design = sum(1 for _, _, span in inventory.spans() if span.kind == "design")
    with_tasks = sum(1 for item in inventory.found if item.located.tasks)
    lines.append(f"recordings read: {len(inventory.found)}, with tasks: {with_tasks}, coding tasks: {coding}, design tasks: {design}, failed: {len(inventory.failed)}")
    return lines


def _clock(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02}:{seconds % 60:02}"

import json
from dataclasses import dataclass
from pathlib import Path

LEDGER_FILE = "ledger.json"
SAME_TASK_SECONDS = 20


@dataclass(frozen=True)
class Entry:
    id: str
    post_id: str
    media_id: str
    start_seconds: int


class Ledger:
    def __init__(self, path: Path):
        self._path = path
        self._entries: list[Entry] = []
        self._given: set[str] = set()
        if path.exists():
            self._entries = [Entry(**raw) for raw in json.loads(path.read_text(encoding="utf-8"))]

    def id_for(self, prefix: str, post_id: str, media_id: str, start_seconds: int) -> str:
        near = [
            entry
            for entry in self._entries
            if entry.id.startswith(prefix)
            and entry.id not in self._given
            and entry.post_id == post_id
            and entry.media_id == media_id
            and abs(entry.start_seconds - start_seconds) <= SAME_TASK_SECONDS
        ]
        if near:
            known = min(near, key=lambda entry: abs(entry.start_seconds - start_seconds)).id
            self._given.add(known)
            return known
        taken = [int(entry.id.removeprefix(prefix)) for entry in self._entries if entry.id.startswith(prefix)]
        entry = Entry(f"{prefix}{max(taken, default=0) + 1:04d}", post_id, media_id, start_seconds)
        self._entries.append(entry)
        self._given.add(entry.id)
        return entry.id

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"id": entry.id, "post_id": entry.post_id, "media_id": entry.media_id, "start_seconds": entry.start_seconds} for entry in self._entries]
        self._path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

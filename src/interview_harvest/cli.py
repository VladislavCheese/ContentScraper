import argparse
import json
import os
import shutil
import sys
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote

import httpx

from interview_harvest.contract import Source
from interview_harvest.models import Status
from interview_harvest.pipeline import NoAccess, Stages, process
from interview_harvest.registry import Registry
from interview_harvest.sources.krasavchik import Krasavchik, UnknownPost
from interview_harvest.stages.extract import DEFAULT_MODEL, ClaudeCodeExtractor
from interview_harvest.stages.publish_notion import NotionPublisher
from interview_harvest.stages.transcribe import MlxWhisper, WhisperTranscriber
from interview_harvest.store import Store

TOKEN_VARIABLE = "BOOSTY_ACCESS_TOKEN"
COOKIE_VARIABLE = "BOOSTY_AUTH_COOKIE"
NOTION_TOKEN_VARIABLE = "NOTION_TOKEN"
NOTION_ROOT_VARIABLE = "NOTION_ROOT_PAGE_ID"
CLAUDE_EXECUTABLE = "claude"
WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
USER_AGENT = "interview-harvest"
PAUSE_BETWEEN_POSTS_SECONDS = 1.0


class MissingToken(Exception):
    pass


def sync_catalog(source: Source, registry: Registry, now: datetime) -> tuple[int, int]:
    entries = source.catalog()
    return registry.add_catalog(entries, now), len(entries)


def fetch_posts(
    source: Source,
    registry: Registry,
    store: Store,
    since: date | None,
    tag: str | None,
    limit: int | None,
    retry_no_access: bool,
    pause_seconds: float,
) -> dict[Status, int]:
    wanted = (Status.DISCOVERED, Status.NO_ACCESS) if retry_no_access else (Status.DISCOVERED,)
    rows = registry.select(since=since, tag=tag, statuses=wanted)
    if limit is not None:
        rows = rows[:limit]
    outcome = {Status.FETCHED: 0, Status.NO_ACCESS: 0}
    for position, row in enumerate(rows):
        if position > 0:
            time.sleep(pause_seconds)
        post = source.fetch(row.entry)
        if post.has_access:
            store.save_post(source.name, post)
            registry.record_outcome(row.entry, Status.FETCHED, len(post.media), len(post.text), datetime.now())
            outcome[Status.FETCHED] += 1
        else:
            registry.record_outcome(row.entry, Status.NO_ACCESS, 0, 0, datetime.now())
            outcome[Status.NO_ACCESS] += 1
    return outcome


def boosty_token(environment: dict[str, str]) -> str:
    token = environment.get(TOKEN_VARIABLE)
    cookie = environment.get(COOKIE_VARIABLE)
    if token and cookie:
        raise MissingToken(f"set only one of {TOKEN_VARIABLE} and {COOKIE_VARIABLE}")
    if token:
        return token
    if cookie:
        return json.loads(unquote(cookie))["accessToken"]
    raise MissingToken(f"set {TOKEN_VARIABLE} or {COOKIE_VARIABLE}")


def required(environment: dict[str, str], variable: str) -> str:
    value = environment.get(variable)
    if not value:
        raise MissingToken(f"set {variable}")
    return value


def run_post(url: str, store: Store, registry: Registry, whisper_model: str, again: bool) -> int:
    environment = dict(os.environ)
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the extract step runs through it")
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as http:
        source = Krasavchik(http, boosty_token(environment))
        entry = source.entry_for_url(url)
        stages = Stages(
            source=source,
            transcriber=WhisperTranscriber(
                http,
                store.media_dir(source.name, entry.external_id).parent,
                MlxWhisper(language=None, initial_prompt=None),
                whisper_model,
            ),
            extractor=ClaudeCodeExtractor(claude, DEFAULT_MODEL),
            publisher=NotionPublisher(
                http,
                required(environment, NOTION_TOKEN_VARIABLE),
                required(environment, NOTION_ROOT_VARIABLE),
            ),
        )
        return process(entry, stages, registry, store, again)


def _token(anonymous: bool) -> str | None:
    if anonymous:
        return None
    return boosty_token(dict(os.environ))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harvest")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("catalog")

    listing = commands.add_parser("list")
    listing.add_argument("--since", type=date.fromisoformat)
    listing.add_argument("--tag")
    listing.add_argument("--status", type=Status, choices=list(Status))

    fetching = commands.add_parser("fetch")
    fetching.add_argument("--since", type=date.fromisoformat)
    fetching.add_argument("--tag")
    fetching.add_argument("--limit", type=int)
    fetching.add_argument("--anonymous", action="store_true")
    fetching.add_argument("--retry-no-access", action="store_true")

    commands.add_parser("stats")

    running = commands.add_parser("run")
    running.add_argument("url")
    running.add_argument("--again", action="store_true")
    running.add_argument("--whisper-model", default=WHISPER_MODEL)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    store = Store(args.data_dir)
    registry = Registry(store.registry_path)
    try:
        if args.command == "list":
            statuses = (args.status,) if args.status else ()
            for row in registry.select(since=args.since, tag=args.tag, statuses=statuses):
                entry = row.entry
                print(
                    entry.published_on.isoformat(),
                    row.status,
                    entry.access_level,
                    entry.external_id,
                    entry.title,
                    ", ".join(entry.tags),
                    sep="\t",
                )
            return 0
        if args.command == "run":
            notes = run_post(args.url, store, registry, args.whisper_model, args.again)
            print(f"published: {notes} notes")
            return 0
        if args.command == "stats":
            for status, total in sorted(registry.counts_by_status().items()):
                print(status, total, sep="\t")
            return 0
        with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as http:
            if args.command == "catalog":
                added, total = sync_catalog(Krasavchik(http, None), registry, datetime.now())
                print(f"catalog: {total} entries, {added} new")
                return 0
            source = Krasavchik(http, _token(args.anonymous))
            outcome = fetch_posts(
                source,
                registry,
                store,
                since=args.since,
                tag=args.tag,
                limit=args.limit,
                retry_no_access=args.retry_no_access,
                pause_seconds=PAUSE_BETWEEN_POSTS_SECONDS,
            )
            print(f"fetched: {outcome[Status.FETCHED]}, no access: {outcome[Status.NO_ACCESS]}")
            return 0
    except (MissingToken, UnknownPost, NoAccess) as problem:
        print(problem, file=sys.stderr)
        return 2
    finally:
        registry.close()


if __name__ == "__main__":
    sys.exit(main())

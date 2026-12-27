import argparse
import json
import logging
import os
import shutil
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import unquote

import httpx

from content_scraper.contract import Source
from content_scraper.models import Status
from content_scraper.pipeline import (
    VERDICTS,
    CardsRun,
    NoAccess,
    Stages,
    build_cards,
    process,
    publish_card_base,
    soft_questions,
    stored_verdicts,
    verify_again,
    verify_cards,
    verify_gold,
)
from content_scraper.registry import Registry
from content_scraper.sources.krasavchik import Krasavchik, UnknownPost
from content_scraper.stages.card_prompts import BEHAVIOURAL_TOPIC
from content_scraper.stages.cards import CardBuilder
from content_scraper.stages.extract import (
    DEFAULT_MODEL,
    ClaudeCodeExtractor,
    ExtractError,
    claude_code_output,
    claude_code_web_output,
)
from content_scraper.stages.owner_notes import OwnerNotesReader
from content_scraper.stages.publish_cards import CardBasePublisher, Published
from content_scraper.stages.publish_notion import NotionPublisher
from content_scraper.stages.publish_soft import SoftSkillsPublisher
from content_scraper.stages.soft import SoftSkills
from content_scraper.stages.transcribe import MlxWhisper, WhisperTranscriber
from content_scraper.stages.verify import CardVerifier, report_lines
from content_scraper.store import Store

TOKEN_VARIABLE = "BOOSTY_ACCESS_TOKEN"
COOKIE_VARIABLE = "BOOSTY_AUTH_COOKIE"
NOTION_TOKEN_VARIABLE = "NOTION_TOKEN"
NOTION_ROOT_VARIABLE = "NOTION_ROOT_PAGE_ID"
NOTION_SOFT_VARIABLE = "NOTION_SOFT_PAGE_ID"
SOFT_EFFORT = "high"
SOFT_TIMEOUT_SECONDS = 1800.0
CARDS_EFFORT = "high"
CARDS_TIMEOUT_SECONDS = 1800.0
CARDS_WORKERS = 4
VERIFY_EFFORT = "high"
VERIFY_TIMEOUT_SECONDS = 2700.0
VERIFY_WORKERS = 4
NOTION_CONNECT_RETRIES = 3
WITH_TRANSCRIPT = (Status.TRANSCRIBED, Status.EXTRACTED, Status.PUBLISHED)
CLAUDE_EXECUTABLE = "claude"
WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
USER_AGENT = "content-scraper"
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


def publish_soft_skills(store: Store, registry: Registry) -> int:
    environment = dict(os.environ)
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the soft skills step runs through it")
    token = required(environment, NOTION_TOKEN_VARIABLE)
    page_id = required(environment, NOTION_SOFT_VARIABLE)

    def ask(system_prompt: str, schema: dict, request: str, label: str) -> object:
        return claude_code_output(
            executable=claude,
            model=DEFAULT_MODEL,
            effort=SOFT_EFFORT,
            timeout_seconds=SOFT_TIMEOUT_SECONDS,
            system_prompt=system_prompt,
            schema=schema,
            request=request,
            label=label,
        )

    rows = registry.select(since=None, tag=None, statuses=WITH_TRANSCRIPT)
    questions, interviews = soft_questions(rows, SoftSkills(ask), store)
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as http:
        SoftSkillsPublisher(http, token, page_id).publish_questions(questions, interviews)
    return len(questions)


def build_card_base(store: Store, registry: Registry, regroup: bool, workers: int) -> tuple[CardsRun, int]:
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the cards step runs through it")

    def ask(system_prompt: str, schema: dict, request: str, label: str) -> object:
        return claude_code_output(
            executable=claude,
            model=DEFAULT_MODEL,
            effort=CARDS_EFFORT,
            timeout_seconds=CARDS_TIMEOUT_SECONDS,
            system_prompt=system_prompt,
            schema=schema,
            request=request,
            label=label,
        )

    environment = dict(os.environ)
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as http:
        reader = OwnerNotesReader(
            http,
            required(environment, NOTION_TOKEN_VARIABLE),
            required(environment, NOTION_ROOT_VARIABLE),
            required(environment, NOTION_SOFT_VARIABLE),
            BEHAVIOURAL_TOPIC,
            store,
        )
        owner_pages = reader.pages()
    logging.getLogger(__name__).info(
        "owner notes: %s pages, %s read anew, %s requests", len(owner_pages), reader.pages_read_anew, reader.requests
    )
    builder = CardBuilder(ask, store, workers=workers)
    rows = registry.select(since=None, tag=None, statuses=WITH_TRANSCRIPT)
    return build_cards(rows, builder, store, regroup, datetime.now(UTC), owner_pages), builder.model_calls


def card_verifier(workers: int) -> CardVerifier:
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the verification step runs through it")

    def ask(system_prompt: str, schema: dict, request: str, label: str) -> tuple[object, frozenset[str]]:
        return claude_code_web_output(
            executable=claude,
            model=DEFAULT_MODEL,
            effort=VERIFY_EFFORT,
            timeout_seconds=VERIFY_TIMEOUT_SECONDS,
            system_prompt=system_prompt,
            schema=schema,
            request=request,
            label=label,
        )

    return CardVerifier(ask, workers=workers, now=lambda: datetime.now(UTC))


def verify_card_base(store: Store, registry: Registry, args: argparse.Namespace) -> int:
    if args.report:
        stored = store.stored_card_file()
        if stored is None:
            raise MissingToken(f"{store.cards_path} is not there: run the cards command first")
        print("\n".join(report_lines(stored.cards, stored_verdicts(store, VERDICTS))))
        return 0
    verifier = card_verifier(args.workers)
    if args.gold:
        agreement, refused = verify_gold(verifier, store)
        print(
            f"gold set: {agreement.agreed} of {agreement.checked} verdicts agree, "
            f"{agreement.altered_caught} of {agreement.altered_checked} altered cards caught, model calls: {verifier.model_calls}"
        )
        for identifier, expected, got in agreement.misses:
            print(f"  {identifier}: expected {expected.value}, got {got.value}")
        return _refusals(refused)
    built, _ = build_card_base(store, registry, False, args.workers)
    if args.repeat is not None:
        repeated = verify_again(built, verifier, store, args.repeat)
        print(
            f"repeat run: {len(repeated.differing)} of {repeated.compared} verdicts differ, model calls: {verifier.model_calls}"
        )
        for identifier, before, after in repeated.differing:
            print(f"  {identifier}: {before} the first time, {after} the second")
        return _refusals(repeated.refused)
    run = verify_cards(built, verifier, store, args.limit, datetime.now(UTC))
    written = "rewritten" if run.file_rewritten else "unchanged"
    print(
        f"verification: {run.waiting} cards waited, {run.checked} checked, {len(run.refused)} refused, "
        f"model calls: {verifier.model_calls}, {store.cards_path} {written}"
    )
    return _refusals(run.refused)


def publish_database(store: Store) -> Published:
    environment = dict(os.environ)
    reconnecting = httpx.HTTPTransport(retries=NOTION_CONNECT_RETRIES, limits=httpx.Limits(max_keepalive_connections=0))
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, transport=reconnecting) as http:
        publisher = CardBasePublisher(
            http, required(environment, NOTION_TOKEN_VARIABLE), required(environment, NOTION_ROOT_VARIABLE)
        )
        return publish_card_base(publisher, store)


def print_database(published: Published) -> None:
    made = "created" if published.database_created else "found"
    print(
        f"database: {made}, rows: {published.rows}, created: {len(published.created)}, updated: {len(published.updated)}, "
        f"retired: {len(published.retired)}, views created: {len(published.views_created)}, "
        f"write requests: {published.write_requests}, read requests: {published.read_requests}"
    )


def bring_base_up_to_date(store: Store, registry: Registry, workers: int) -> int:
    built, model_calls = build_card_base(store, registry, False, workers)
    print(f"cards: {built.cards}, new ids: {len(built.new_ids)}, retired ids: {len(built.retired_ids)}, model calls: {model_calls}")
    verifier = card_verifier(workers)
    run = verify_cards(built, verifier, store, None, datetime.now(UTC))
    print(
        f"verification: {run.waiting} cards waited, {run.checked} checked, {len(run.refused)} refused, "
        f"model calls: {verifier.model_calls}"
    )
    print_database(publish_database(store))
    return _refusals(run.refused)


def _refusals(refused: dict[str, str]) -> int:
    for identifier, why in refused.items():
        print(f"refused {identifier}: {why}", file=sys.stderr)
    return 1 if refused else 0


def _token(anonymous: bool) -> str | None:
    if anonymous:
        return None
    return boosty_token(dict(os.environ))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="content-scraper")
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
    commands.add_parser("soft")

    cards = commands.add_parser("cards")
    cards.add_argument("--regroup", action="store_true")
    cards.add_argument("--workers", type=int, default=CARDS_WORKERS)

    verifying = commands.add_parser("verify")
    verifying.add_argument("--workers", type=int, default=VERIFY_WORKERS)
    verifying.add_argument("--limit", type=int)
    verifying.add_argument("--gold", action="store_true")
    verifying.add_argument("--repeat", type=int)
    verifying.add_argument("--report", action="store_true")

    commands.add_parser("database")

    whole = commands.add_parser("base")
    whole.add_argument("--workers", type=int, default=VERIFY_WORKERS)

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
        if args.command == "soft":
            print(f"published: {publish_soft_skills(store, registry)} questions")
            return 0
        if args.command == "cards":
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
            logging.getLogger("httpx").setLevel(logging.WARNING)
            try:
                run, model_calls = build_card_base(store, registry, args.regroup, args.workers)
            except ExtractError as problem:
                print(problem, file=sys.stderr)
                return 1
            written = "rewritten" if run.file_rewritten else "unchanged"
            print(
                f"cards: {run.cards}, new ids: {len(run.new_ids)}, retired ids: {len(run.retired_ids)}, "
                f"model calls: {model_calls}, {store.cards_path} {written}"
            )
            print(
                f"owner notes: {sum(run.owner_cards.values())} cards, {sum(run.skipped_blocks.values())} blocks skipped, "
                f"{len(run.pairs)} pairs with interview cards"
            )
            for title, skipped in run.skipped_blocks.items():
                print(f"  {title}: {run.owner_cards.get(title, 0)} cards, {skipped} blocks skipped")
            for identifier, contradiction in run.contradictions.items():
                print(f"contradiction in {identifier}: {contradiction}")
            return 0
        if args.command in ("verify", "base", "database"):
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
            logging.getLogger("httpx").setLevel(logging.WARNING)
            try:
                if args.command == "verify":
                    return verify_card_base(store, registry, args)
                if args.command == "base":
                    return bring_base_up_to_date(store, registry, args.workers)
                print_database(publish_database(store))
                return 0
            except ExtractError as problem:
                print(problem, file=sys.stderr)
                return 1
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

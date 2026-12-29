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
    CardsRun,
    Checkers,
    NoAccess,
    Stages,
    build_cards,
    process,
    publish_card_base,
    publish_note_fixes,
    soft_questions,
    verify_again,
    verify_cards,
    verify_gold,
    VerifyRun,
)
from content_scraper.registry import Registry
from content_scraper.sources.krasavchik import Krasavchik, UnknownPost
from content_scraper.stages.card_prompts import BEHAVIOURAL_TOPIC
from content_scraper.stages.cards import CardBuilder
from content_scraper.stages.extract import (
    DEFAULT_MODEL,
    ClaudeCodeExtractor,
    Effort,
    ExtractError,
    claude_code_output,
    claude_code_web_output,
)
from content_scraper.stages.owner_notes import OwnerNotesReader
from content_scraper.stages.publish_cards import CardBasePublisher, Published
from content_scraper.stages.publish_fixes import FixesPublished, NoteFixesPublisher
from content_scraper.stages.publish_notion import NotionPublisher, NotionUnreachable
from content_scraper.stages.publish_soft import SoftSkillsPublisher
from content_scraper.stages.soft import SoftSkills
from content_scraper.stages.recheck import CardReviewer, CorrectionAuditor, RetellingChecker
from content_scraper.stages.transcribe import MlxWhisper, WhisperTranscriber
from content_scraper.stages.verify import CardVerifier, report_lines
from content_scraper.store import Store
from content_scraper.ingest import (
    Batch,
    NotOnRoute,
    Progress,
    StepFailed,
    classify_unsorted,
    fetch,
    made_by_another,
    process_all,
    progress,
    take_experience_notes,
    unfinished,
)
from content_scraper.models import Classification, ClassifiedBy, Kind, Maker, Stage, Step
from content_scraper.sources.boosty import TokenRejected
from content_scraper.stages.assets import AssetCollector
from content_scraper.stages.classify import ClassifyError, PostClassifier
from content_scraper.stages.experience import ExperienceNotes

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
REVIEW_EFFORT = "xhigh"
VERIFY_TIMEOUT_SECONDS = 2700.0
VERIFY_WORKERS = 4
NOTION_CONNECT_RETRIES = 3
WITH_TRANSCRIPT = (Status.TRANSCRIBED, Status.EXTRACTED, Status.PUBLISHED)
CLAUDE_EXECUTABLE = "claude"
WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
USER_AGENT = "content-scraper"
PAUSE_BETWEEN_POSTS_SECONDS = 1.0
CLASSIFY_EFFORT = "medium"
INGEST_COMMANDS = ("list", "run", "sync", "classify", "experience", "soft", "stats", "catalog", "fetch")
EXPERIENCE_WORKERS = 4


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
    outcome = {Status.FETCHED: 0, Status.NO_ACCESS: 0, Status.DISCOVERED: 0}
    for position, row in enumerate(rows):
        if position > 0:
            time.sleep(pause_seconds)
        try:
            fetch(row.entry, source, registry, store)
        except NoAccess:
            outcome[Status.NO_ACCESS] += 1
        except StepFailed:
            outcome[Status.DISCOVERED] += 1
        else:
            outcome[Status.FETCHED] += 1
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


def model_asker(claude: str, effort: str, timeout_seconds: float):
    def ask(system_prompt: str, schema: dict, request: str, label: str) -> object:
        return claude_code_output(
            executable=claude,
            model=DEFAULT_MODEL,
            effort=effort,
            timeout_seconds=timeout_seconds,
            system_prompt=system_prompt,
            schema=schema,
            request=request,
            label=label,
        )

    return ask


def ingest_stages(http: httpx.Client, store: Store, whisper_model: str) -> Stages:
    environment = dict(os.environ)
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the extraction steps run through it")
    source = Krasavchik(http, boosty_token(environment))
    return Stages(
        source=source,
        classifier=PostClassifier(
            model_asker(claude, CLASSIFY_EFFORT, SOFT_TIMEOUT_SECONDS),
            store.classification_reply,
            store.save_classification_reply,
        ),
        collector=AssetCollector(
            http, store.media_dir(source.name, "x").parent, store.attachments_dir(source.name, "x").parent
        ),
        transcriber=WhisperTranscriber(
            http,
            store.media_dir(source.name, "x").parent,
            MlxWhisper(language=None, initial_prompt=None),
            whisper_model,
        ),
        extractor=ClaudeCodeExtractor(claude, DEFAULT_MODEL),
        publisher=NotionPublisher(
            http,
            required(environment, NOTION_TOKEN_VARIABLE),
            required(environment, NOTION_ROOT_VARIABLE),
        ),
        soft=SoftSkills(model_asker(claude, SOFT_EFFORT, SOFT_TIMEOUT_SECONDS), DEFAULT_MODEL),
        experience=ExperienceNotes(model_asker(claude, SOFT_EFFORT, SOFT_TIMEOUT_SECONDS), DEFAULT_MODEL),
    )


def kind_label(classification: Classification | None) -> str:
    if classification is None:
        return "-"
    if classification.stage is None:
        return classification.kind.value
    return f"{classification.kind.value}/{classification.stage.value}"


def print_listing(store: Store, registry: Registry, args: argparse.Namespace) -> int:
    rows = registry.select(
        since=args.since,
        tag=args.tag,
        statuses=(args.status,) if args.status else (),
        kinds=(args.kind,) if args.kind else (),
    )
    if args.made_by_another is not None:
        another, unknown = made_by_another(rows, store, args.made_by_another, current_makers()[args.made_by_another])
        rows = [*another, *unknown]
        print(f"{args.made_by_another.value}: {len(another)} made by another model or prompt, {len(unknown)} with no record of it")
    for row in rows:
        state, told = progress(row)
        if args.state is not None and state is not args.state:
            continue
        entry = row.entry
        print(
            entry.published_on.isoformat(),
            kind_label(row.classification),
            state.value,
            told,
            entry.access_level,
            entry.external_id,
            entry.title,
            ", ".join(entry.tags),
            sep="\t",
        )
    return 0


def current_makers() -> dict[Step, Maker]:
    return {
        Step.TRANSCRIBE: Maker(model=WHISPER_MODEL, prompt=None),
        Step.NOTES: ClaudeCodeExtractor(CLAUDE_EXECUTABLE, DEFAULT_MODEL).maker,
        Step.SOFT: SoftSkills(None, DEFAULT_MODEL).maker,
        Step.EXPERIENCE: ExperienceNotes(None, DEFAULT_MODEL).maker,
    }


def print_batch(batch: Batch) -> None:
    worked = [item for item in batch.processed if item.steps]
    print(f"processed: {len(worked)}")
    for item in worked:
        steps = ", ".join(
            f"{step.value} {outcome.state.value}" + (f" ({outcome.reason})" if outcome.reason else "")
            for step, outcome in item.steps
        )
        print(f"  {kind_label(item.classification)}\t{item.entry.title}\t{steps}")
    print(f"failed: {len(batch.failed)}")
    for failure in batch.failed:
        print(f"  {failure.entry.title}\t{failure.step.value}: {failure.reason}")
    for entry in batch.closed:
        print(f"closed by the level «{entry.access_level}»: {entry.title}")


def run_posts(store: Store, registry: Registry, args: argparse.Namespace) -> int:
    start = Step.FETCH if args.again else args.start
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as http:
        stages = ingest_stages(http, store, args.whisper_model)
        if args.pending:
            entries = [row.entry for row in registry.select() if unfinished(row)]
        else:
            entries = [stages.source.entry_for_url(url) for url in args.url]
        batch = process_all(entries, stages, registry, store, start, args.through)
    print_batch(batch)
    return 1 if batch.failed or batch.closed else 0


def classify_posts(store: Store, registry: Registry, args: argparse.Namespace) -> int:
    if args.post is not None:
        row = next((row for row in registry.select() if row.entry.external_id.startswith(args.post)), None)
        if row is None or args.kind is None:
            raise MissingToken("classify --post needs the id of a known post and --kind")
        registry.set_classification(row.entry, Classification(args.kind, args.stage, "set by the owner", ClassifiedBy.OWNER))
        print(f"{row.entry.title}: {kind_label(registry.find(row.entry.source, row.entry.external_id).classification)}")
        return 0
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the classification runs through it")
    classifier = PostClassifier(
        model_asker(claude, CLASSIFY_EFFORT, SOFT_TIMEOUT_SECONDS), store.classification_reply, store.save_classification_reply
    )
    found = classify_unsorted(registry.select(), classifier, registry, store)
    print(f"classified: {len(found)}, model calls: {classifier.model_calls}")
    print_kinds(registry)
    return 0


def print_kinds(registry: Registry) -> None:
    counts: dict[str, int] = {}
    for row in registry.select():
        if row.classification is not None:
            counts[kind_label(row.classification)] = counts.get(kind_label(row.classification), 0) + 1
    for label, total in sorted(counts.items()):
        print(f"  {label}\t{total}")


def sync(store: Store, registry: Registry, args: argparse.Namespace) -> int:
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as http:
        stages = ingest_stages(http, store, args.whisper_model)
        added, total = sync_catalog(stages.source, registry, datetime.now())
        new_ids = {row.entry.external_id for row in registry.select(statuses=(Status.DISCOVERED,))}
        fetched = fetch_posts(stages.source, registry, store, None, None, None, False, PAUSE_BETWEEN_POSTS_SECONDS)
        classify_unsorted(registry.select(), stages.classifier, registry, store)
        waiting = [
            row.entry
            for row in registry.select(statuses=(Status.FETCHED, *WITH_TRANSCRIPT))
            if unfinished(row)
        ]
        batch = process_all(waiting, stages, registry, store, None)
    rows = registry.select()
    print(f"catalog: {total} entries, {added} new")
    print(
        f"fetched: {fetched[Status.FETCHED]}, closed by subscription level: {fetched[Status.NO_ACCESS]}, "
        f"could not be fetched: {fetched[Status.DISCOVERED]}"
    )
    new_kinds: dict[str, int] = {}
    for row in rows:
        if row.entry.external_id in new_ids and row.classification is not None:
            new_kinds[kind_label(row.classification)] = new_kinds.get(kind_label(row.classification), 0) + 1
    print("new posts by kind: " + (", ".join(f"{label} {count}" for label, count in sorted(new_kinds.items())) or "none"))
    print_batch(batch)
    kept: dict[str, int] = {}
    for row in rows:
        if progress(row)[0] is Progress.DONE and row.classification.kind not in (Kind.INTERVIEW, Kind.MOCK):
            kept[row.classification.kind.value] = kept.get(row.classification.kind.value, 0) + 1
    print("kept without taking questions (no route for the kind): " + (", ".join(f"{k} {n}" for k, n in sorted(kept.items())) or "none"))
    still_failed = [row for row in rows if progress(row)[0] is Progress.FAILED]
    print(f"still failed: {len(still_failed)}")
    for row in still_failed:
        print(f"  {row.entry.title}\t{progress(row)[1]}")
    print("needs the owner's decision:")
    for row in rows:
        if row.status in (Status.FETCHED, *WITH_TRANSCRIPT):
            videos = store.load_post(row.entry.source, row.entry.external_id).external_videos
            if videos:
                state = "not transcribed" if progress(row)[0] is Progress.WAITING else "the rest of the post is processed"
                print(f"  video on another site ({state}): {kind_label(row.classification)}\t{row.entry.title}\t{', '.join(videos)}")
    closed: dict[str, list[str]] = {}
    for row in rows:
        if row.status is Status.NO_ACCESS:
            closed.setdefault(row.entry.access_level, []).append(row.entry.title)
    for level, titles in sorted(closed.items()):
        print(f"  closed by the subscription level «{level}»: {len(titles)} posts")
        for row in rows:
            if row.status is Status.NO_ACCESS and row.entry.access_level == level and row.entry.external_id in new_ids:
                print(f"    new: {row.entry.title}")
    print("next step: content-scraper base")
    return 1 if batch.failed else 0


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
    questions, interviews = soft_questions(rows, SoftSkills(ask, DEFAULT_MODEL), store)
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


def card_checkers(workers: int) -> Checkers:
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the verification step runs through it")

    def with_web(effort: Effort):
        def ask(system_prompt: str, schema: dict, request: str, label: str) -> tuple[object, frozenset[str]]:
            return claude_code_web_output(
                executable=claude,
                model=DEFAULT_MODEL,
                effort=effort,
                timeout_seconds=VERIFY_TIMEOUT_SECONDS,
                system_prompt=system_prompt,
                schema=schema,
                request=request,
                label=label,
            )

        return ask

    def from_recordings(system_prompt: str, schema: dict, request: str, label: str) -> object:
        return claude_code_output(
            executable=claude,
            model=DEFAULT_MODEL,
            effort=VERIFY_EFFORT,
            timeout_seconds=VERIFY_TIMEOUT_SECONDS,
            system_prompt=system_prompt,
            schema=schema,
            request=request,
            label=label,
        )

    def now() -> datetime:
        return datetime.now(UTC)

    return Checkers(
        verifier=CardVerifier(with_web(VERIFY_EFFORT), workers=workers, now=now),
        retelling=RetellingChecker(from_recordings, workers=workers, now=now),
        reviewer=CardReviewer(with_web(REVIEW_EFFORT), workers=workers, now=now),
        auditor=CorrectionAuditor(with_web(REVIEW_EFFORT), workers=workers, now=now),
    )


def print_verification(run: VerifyRun, checkers: Checkers) -> None:
    print(
        f"verification: {run.waiting} cards waited, {run.checked} checked; "
        f"against the recording: {run.retold[0]} waited, {run.retold[1]} checked; "
        f"second check of disputed cards: {run.reviewed[0]} waited, {run.reviewed[1]} checked; "
        f"audit of corrections: {run.audited[0]} waited, {run.audited[1]} checked; "
        f"{len(run.refused)} refused, model calls: {checkers.model_calls}"
    )


def verify_card_base(store: Store, registry: Registry, args: argparse.Namespace) -> int:
    if args.report:
        stored = store.stored_card_file()
        if stored is None:
            raise MissingToken(f"{store.cards_path} is not there: run the cards command first")
        print("\n".join(report_lines(stored.cards)))
        return 0
    checkers = card_checkers(args.workers)
    verifier = checkers.verifier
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
    run = verify_cards(built, checkers, store, args.limit, datetime.now(UTC))
    print_verification(run, checkers)
    print(f"{store.cards_path} {'rewritten' if run.file_rewritten else 'unchanged'}")
    return _refusals(run.refused)


def publish_database(store: Store) -> tuple[Published, FixesPublished]:
    environment = dict(os.environ)
    token = required(environment, NOTION_TOKEN_VARIABLE)
    root = required(environment, NOTION_ROOT_VARIABLE)
    reconnecting = httpx.HTTPTransport(retries=NOTION_CONNECT_RETRIES, limits=httpx.Limits(max_keepalive_connections=0))
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, transport=reconnecting) as http:
        published = publish_card_base(CardBasePublisher(http, token, root), store)
        return published, publish_note_fixes(NoteFixesPublisher(http, token, root), store)


def print_database(outcome: tuple[Published, FixesPublished]) -> None:
    published, fixes = outcome
    made = "created" if published.database_created else "found"
    print(
        f"database: {made}, rows: {published.rows}, created: {len(published.created)}, updated: {len(published.updated)}, "
        f"retired: {len(published.retired)}, views created: {len(published.views_created)}, "
        f"write requests: {published.write_requests}, read requests: {published.read_requests}"
    )
    page = "created" if fixes.page_created else "found"
    print(
        f"fixes to the owner's notes: page {page}, items: {fixes.items}, {'rewritten' if fixes.rewritten else 'unchanged'}, "
        f"write requests: {fixes.write_requests}, read requests: {fixes.read_requests}"
    )


def bring_base_up_to_date(store: Store, registry: Registry, workers: int) -> int:
    built, model_calls = build_card_base(store, registry, False, workers)
    print(f"cards: {built.cards}, new ids: {len(built.new_ids)}, retired ids: {len(built.retired_ids)}, model calls: {model_calls}")
    checkers = card_checkers(workers)
    run = verify_cards(built, checkers, store, None, datetime.now(UTC))
    print_verification(run, checkers)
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


def _is_a_warning(record: logging.LogRecord) -> bool:
    return record.levelno >= logging.WARNING


def keep_request_addresses_out_of_the_log() -> None:
    logging.getLogger("httpx").addFilter(_is_a_warning)


def ingest_command(store: Store, registry: Registry, args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    keep_request_addresses_out_of_the_log()
    try:
        store.bring_posts_to_second_format()
        if args.command == "list":
            return print_listing(store, registry, args)
        if args.command == "stats":
            for status, total in sorted(registry.counts_by_status().items()):
                print(status, total, sep="\t")
            print_kinds(registry)
            return 0
        if args.command == "run":
            if bool(args.url) == args.pending:
                raise MissingToken("run needs either links to posts or --pending")
            return run_posts(store, registry, args)
        if args.command == "sync":
            return sync(store, registry, args)
        if args.command == "classify":
            return classify_posts(store, registry, args)
        if args.command == "experience":
            claude = shutil.which(CLAUDE_EXECUTABLE)
            if claude is None:
                raise MissingToken(f"{CLAUDE_EXECUTABLE} is not installed: the experience notes are taken through it")
            extractor = ExperienceNotes(model_asker(claude, SOFT_EFFORT, SOFT_TIMEOUT_SECONDS), DEFAULT_MODEL)
            taken, failed = take_experience_notes(registry.select(), extractor, registry, store, args.workers)
            print(f"experience notes: taken for {taken} posts, failed for {len(failed)}")
            for post_id, reason in failed.items():
                print(f"  {post_id}: {reason}")
            return 1 if failed else 0
        if args.command == "soft":
            print(f"published: {publish_soft_skills(store, registry)} questions")
            return 0
        with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True) as http:
            if args.command == "catalog":
                added, total = sync_catalog(Krasavchik(http, None), registry, datetime.now())
                print(f"catalog: {total} entries, {added} new")
                return 0
            outcome = fetch_posts(
                Krasavchik(http, _token(args.anonymous)),
                registry,
                store,
                since=args.since,
                tag=args.tag,
                limit=args.limit,
                retry_no_access=args.retry_no_access,
                pause_seconds=PAUSE_BETWEEN_POSTS_SECONDS,
            )
            print(
                f"fetched: {outcome[Status.FETCHED]}, no access: {outcome[Status.NO_ACCESS]}, "
                f"could not be fetched: {outcome[Status.DISCOVERED]}"
            )
            return 0
    except (MissingToken, UnknownPost, TokenRejected, NotOnRoute, ExtractError, ClassifyError, NotionUnreachable) as problem:
        print(problem, file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="content-scraper")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("catalog")

    listing = commands.add_parser("list")
    listing.add_argument("--since", type=date.fromisoformat)
    listing.add_argument("--tag")
    listing.add_argument("--status", type=Status, choices=list(Status))
    listing.add_argument("--kind", type=Kind, choices=list(Kind))
    listing.add_argument("--state", type=Progress, choices=list(Progress))
    listing.add_argument("--made-by-another", type=Step, choices=list(current_makers()))

    fetching = commands.add_parser("fetch")
    fetching.add_argument("--since", type=date.fromisoformat)
    fetching.add_argument("--tag")
    fetching.add_argument("--limit", type=int)
    fetching.add_argument("--anonymous", action="store_true")
    fetching.add_argument("--retry-no-access", action="store_true")

    syncing = commands.add_parser("sync")
    syncing.add_argument("--whisper-model", default=WHISPER_MODEL)

    experience = commands.add_parser("experience")
    experience.add_argument("--workers", type=int, default=EXPERIENCE_WORKERS)

    classifying = commands.add_parser("classify")
    classifying.add_argument("--post")
    classifying.add_argument("--kind", type=Kind, choices=list(Kind))
    classifying.add_argument("--stage", type=Stage, choices=list(Stage))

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

    updating = commands.add_parser("update")
    updating.add_argument("--whisper-model", default=WHISPER_MODEL)
    updating.add_argument("--workers", type=int, default=VERIFY_WORKERS)

    running = commands.add_parser("run")
    running.add_argument("url", nargs="*")
    running.add_argument("--again", action="store_true")
    running.add_argument("--whisper-model", default=WHISPER_MODEL)
    running.add_argument("--from", dest="start", type=Step, choices=list(Step))
    running.add_argument("--pending", action="store_true")
    running.add_argument("--through", type=Step, choices=list(Step))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "update":
        from content_scraper.tasks.__main__ import main as tasks_command
        from content_scraper.update import bring_everything_up_to_date, update_steps

        return bring_everything_up_to_date(update_steps(args, main, tasks_command))
    store = Store(args.data_dir)
    registry = Registry(store.registry_path)
    try:
        if args.command in INGEST_COMMANDS:
            return ingest_command(store, registry, args)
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
            print(
                f"experience and screening questions: {run.advice_cards} cards, {run.notes_joined} notes joined cards that "
                f"were already there; questions to the company: {run.company_cards} cards"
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
    except (MissingToken, UnknownPost, NoAccess, NotionUnreachable) as problem:
        print(problem, file=sys.stderr)
        return 2
    finally:
        registry.close()


if __name__ == "__main__":
    sys.exit(main())

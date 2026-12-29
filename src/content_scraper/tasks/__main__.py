import argparse
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

from content_scraper.cards import CARDS_FILE
from content_scraper.cli import USER_AGENT, boosty_token
from content_scraper.sources.boosty import BoostyBlog
from content_scraper.stages.extract import DEFAULT_MODEL
from content_scraper.tasks.contract import TASKS_FILE, CodingForm, CodingTask, DesignTask, TaskFile, load_tasks
from content_scraper.tasks.files import SOLUTION_PAGE, STEERING_PAGE, TASK_PAGE, problems_of, store, task_directory
from content_scraper.tasks.frames import BoostyStills
from content_scraper.tasks.giveaways import giveaway_problems
from content_scraper.tasks.inventory import INVENTORY_FILE, inventory_lines, save_inventory, take_inventory
from content_scraper.tasks.ledger import LEDGER_FILE, Ledger
from content_scraper.tasks.links import CardIndex
from content_scraper.tasks.model import ClaudeCode, Model, Persistent, Remembered
from content_scraper.tasks.pipeline import Builder, planned
from content_scraper.tasks.recordings import CATALOG_FILE, load_catalog, snapshot_catalog
from content_scraper.tasks.render import clock

CLAUDE_EXECUTABLE = "claude"
MODEL_TIMEOUT_SECONDS = 1500.0
MODEL_ATTEMPTS = 3
MODEL_PAUSE_SECONDS = 20.0
DEFAULT_WORKERS = 4
TASKS_DIRECTORY = "tasks"
CACHE_DIRECTORY = "cache"
BLOG = "itkrasavchik"

Task = CodingTask | DesignTask


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m content_scraper.tasks")
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog")
    inventory = commands.add_parser("inventory")
    inventory.add_argument("posts", nargs="*")
    rebuild = commands.add_parser("rebuild")
    rebuild.add_argument("only", nargs="*", metavar="task-or-post")
    listing = commands.add_parser("list")
    listing.add_argument("--kind", choices=("coding", "design"))
    listing.add_argument("--form", choices=tuple(CodingForm))
    show = commands.add_parser("show")
    show.add_argument("task")
    show.add_argument("--steering", action="store_true")
    show.add_argument("--solution", action="store_true")
    validate = commands.add_parser("validate")
    validate.add_argument("--render", action="store_true")
    validate.add_argument("--hints", action="store_true")
    chosen = parser.parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    home = chosen.data / TASKS_DIRECTORY
    if chosen.command == "catalog":
        print(f"catalog entries: {snapshot_catalog(chosen.data / 'registry.sqlite', home / CATALOG_FILE)}")
        return 0
    if chosen.command == "list":
        print("\n".join(listed(load_tasks(home / TASKS_FILE), chosen.kind, chosen.form)))
        return 0
    if chosen.command == "show":
        return shown(home, load_tasks(home / TASKS_FILE), chosen.task, chosen.steering, chosen.solution)
    asked = Persistent(ClaudeCode(CLAUDE_EXECUTABLE, chosen.model, MODEL_TIMEOUT_SECONDS), MODEL_ATTEMPTS, MODEL_PAUSE_SECONDS)
    model = Remembered(asked, chosen.model, home / CACHE_DIRECTORY)
    if chosen.command == "validate":
        return validated(home, load_tasks(home / TASKS_FILE), chosen.render, model if chosen.hints else None)
    catalog = load_catalog(home / CATALOG_FILE)
    if chosen.command == "inventory":
        found = take_inventory(model, chosen.data, catalog, tuple(chosen.posts), chosen.workers)
        if not chosen.posts:
            save_inventory(found, home / INVENTORY_FILE)
        print("\n".join(inventory_lines(found)))
        return 1 if found.failed else 0
    found = take_inventory(model, chosen.data, catalog, (), chosen.workers)
    if found.failed:
        print("\n".join(found.failed))
        return 1
    save_inventory(found, home / INVENTORY_FILE)
    ledger = Ledger(home / LEDGER_FILE)
    work, duplicates = planned(found, ledger)
    ledger.save()
    wanted = [item for item in work if not chosen.only or item.task_id in chosen.only or item.recording.post_id in chosen.only]
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, follow_redirects=True) as http:
        stills = BoostyStills(BoostyBlog(http, BLOG, boosty_token(dict(os.environ))))
        built, failed = Builder(model, stills, home, CardIndex(chosen.data / CARDS_FILE)).build_all(wanted, chosen.workers)
    store(home, built, not chosen.only and not failed, datetime.now(UTC))
    print("\n".join(listed(load_tasks(home / TASKS_FILE))))
    print(f"built now: {len(built)}, failed: {len(failed)}, repeated recordings skipped: {len(duplicates)}")
    print("\n".join([*failed, *duplicates]))
    return 1 if failed else 0


def listed(stored: TaskFile, kind: str | None = None, form: str | None = None) -> list[str]:
    lines = []
    coding = [task for task in stored.coding if kind in (None, "coding") and form in (None, task.form)]
    design = [task for task in stored.design if kind in (None, "design") and form is None]
    for task in (*coding, *design):
        detail = f"{task.form} {task.programming_language}" if isinstance(task, CodingTask) else "design"
        source = task.source
        lines.append(
            f"{task.id}  {task.state:10}  {task.validation.sufficiency.verdict:27}  {detail:18}  {task.title}\n"
            f"         {source.published_on} {source.company or '-'} {clock(source.start_seconds)}-{clock(source.end_seconds)} {source.url}"
        )
    lines.append(f"coding tasks: {len(coding)}, design tasks: {len(design)}")
    return lines


def shown(home: Path, stored: TaskFile, task_id: str, steering: bool, solution: bool) -> int:
    task = next((item for item in (*stored.coding, *stored.design) if item.id == task_id), None)
    if task is None:
        print(f"there is no task {task_id}")
        return 1
    directory = task_directory(home, task)
    pages = [TASK_PAGE]
    if steering and isinstance(task, DesignTask):
        pages.append(STEERING_PAGE)
    if solution:
        pages.append(SOLUTION_PAGE)
    for page in pages:
        print((directory / page).read_text(encoding="utf-8"))
    print(f"files: {directory}")
    return 0


def validated(home: Path, stored: TaskFile, render: bool, hints: Model | None = None) -> int:
    broken = 0
    for task in (*stored.coding, *stored.design):
        problems = problems_of(home, task, render)
        if hints is not None:
            problems += giveaway_problems(hints, task)
        broken += bool(problems)
        print(f"{task.id}  {'ok' if not problems else 'problems'}  {task.state}  audit: {task.validation.audit.state}  enough to solve: {task.validation.sufficiency.verdict}")
        for problem in problems:
            print(f"    {problem}")
    print(f"tasks checked: {len(stored.coding) + len(stored.design)}, with problems: {broken}")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

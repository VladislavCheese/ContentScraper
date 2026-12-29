import argparse
import sys
from collections.abc import Callable, Sequence

COULD_NOT_RUN = 2

Entry = Callable[[list[str]], int]
UpdateStep = tuple[str, Callable[[], int]]


def update_steps(args: argparse.Namespace, ingest: Entry, tasks: Entry) -> list[UpdateStep]:
    data = str(args.data_dir)
    workers = str(args.workers)
    return [
        ("new posts (sync)", lambda: ingest(["--data-dir", data, "sync", "--whisper-model", args.whisper_model])),
        ("cards, verification and Notion (base)", lambda: ingest(["--data-dir", data, "base", "--workers", workers])),
        ("catalog for the tasks", lambda: tasks(["--data", data, "catalog"])),
        ("live coding and system design tasks (rebuild)", lambda: tasks(["--data", data, "rebuild"])),
    ]


def bring_everything_up_to_date(steps: Sequence[UpdateStep]) -> int:
    with_failures: list[str] = []
    for name, run in steps:
        print(f"== {name}", flush=True)
        code = run()
        if code >= COULD_NOT_RUN:
            print(f"stopped: {name} could not run, the steps after it were not started", file=sys.stderr)
            return code
        if code:
            with_failures.append(name)
    if with_failures:
        print(f"finished with failures in: {', '.join(with_failures)}; the lines of those steps above say what failed")
        return 1
    print("everything is up to date")
    return 0

from pathlib import Path

from content_scraper import cli
from content_scraper.update import bring_everything_up_to_date, update_steps


def _steps(codes: dict[str, int], started: list[str]):
    def step(name: str):
        def run() -> int:
            started.append(name)
            return codes[name]

        return name, run

    return [step(name) for name in codes]


def test_every_step_runs_in_order_and_the_command_succeeds(capsys):
    started: list[str] = []

    code = bring_everything_up_to_date(_steps({"posts": 0, "base": 0, "tasks": 0}, started))

    assert code == 0
    assert started == ["posts", "base", "tasks"]
    assert "everything is up to date" in capsys.readouterr().out


def test_a_step_with_failed_items_is_named_and_the_next_steps_still_run(capsys):
    started: list[str] = []

    code = bring_everything_up_to_date(_steps({"posts": 1, "base": 0, "tasks": 1}, started))

    assert code == 1
    assert started == ["posts", "base", "tasks"]
    assert "finished with failures in: posts, tasks" in capsys.readouterr().out


def test_a_step_that_could_not_run_stops_the_command(capsys):
    started: list[str] = []

    code = bring_everything_up_to_date(_steps({"posts": 2, "base": 0, "tasks": 0}, started))

    assert code == 2
    assert started == ["posts"]
    assert "posts could not run" in capsys.readouterr().err


def test_the_steps_are_sync_base_and_the_tasks_over_one_data_directory():
    asked: list[tuple[str, list[str]]] = []

    def ingest(arguments: list[str]) -> int:
        asked.append(("content-scraper", arguments))
        return 0

    def tasks(arguments: list[str]) -> int:
        asked.append(("tasks", arguments))
        return 0

    arguments = cli._parser().parse_args(["--data-dir", "somewhere", "update", "--workers", "3", "--whisper-model", "tiny"])
    for _, run in update_steps(arguments, ingest, tasks):
        run()

    assert arguments.data_dir == Path("somewhere")
    assert asked == [
        ("content-scraper", ["--data-dir", "somewhere", "sync", "--whisper-model", "tiny"]),
        ("content-scraper", ["--data-dir", "somewhere", "base", "--workers", "3"]),
        ("tasks", ["--data", "somewhere", "catalog"]),
        ("tasks", ["--data", "somewhere", "rebuild"]),
    ]


def test_update_is_a_command_of_its_own(monkeypatch):
    seen: list[str] = []

    def recorded(steps) -> int:
        seen.extend(name for name, _ in steps)
        return 0

    monkeypatch.setattr("content_scraper.update.bring_everything_up_to_date", recorded)

    assert cli.main(["update"]) == 0
    assert len(seen) == 4

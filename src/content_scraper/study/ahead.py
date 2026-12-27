import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from content_scraper.study.external import STUDY_DIRECTORY

PREPARE_COMMAND = "lessons"
PREPARE_LOG = "prepare.log"


@dataclass(frozen=True)
class BackgroundPreparation:
    pid: int
    log: Path


def _detached(command: Sequence[str], log: IO[str]) -> int:
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True).pid


def prepare_in_background(
    data_directory: Path,
    steps: int,
    *,
    launch: Callable[[Sequence[str], IO[str]], int] = _detached,
) -> BackgroundPreparation:
    if steps < 1:
        raise ValueError(f"at least one step is prepared ahead, got {steps}")
    study_directory = data_directory / STUDY_DIRECTORY
    study_directory.mkdir(parents=True, exist_ok=True)
    log = study_directory / PREPARE_LOG
    command = [sys.executable, "-m", "content_scraper.study", "--data-dir", str(data_directory), PREPARE_COMMAND, "--steps", str(steps)]
    with log.open("a", encoding="utf-8") as output:
        return BackgroundPreparation(pid=launch(command, output), log=log)

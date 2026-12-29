import contextlib
import io
import logging
import logging.handlers
import os
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

from content_scraper.interview import database_path

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
BOT_LOG = "bot.log"
LAUNCHD_OUTPUT = "bot.launchd.log"
LOG_BYTES = 2_000_000
LOG_BACKUPS = 3
LAUNCHD_OUTPUT_BYTES = 1_000_000
HIDDEN = "<hidden>"
STDERR_LOGGER = "stderr"


def bot_log(data_directory: Path) -> Path:
    return database_path(data_directory).parent / BOT_LOG


def launchd_output(data_directory: Path) -> Path:
    return database_path(data_directory).parent / LAUNCHD_OUTPUT


class WithoutSecrets(logging.Formatter):
    def __init__(self, layout: str, secrets: Sequence[str]):
        super().__init__(layout)
        self._secrets = tuple(secrets)

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for secret in self._secrets:
            text = text.replace(secret, HIDDEN)
        return text


class LinesToLog(io.TextIOBase):
    def __init__(self, log: logging.Logger):
        self._log = log
        self._unfinished = ""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        *finished, self._unfinished = (self._unfinished + text).split("\n")
        for line in finished:
            last_state = line.rsplit("\r", 1)[-1].strip()
            if last_state:
                self._log.info("%s", last_state)
        return len(text)


def emptied_once_grown(file: Path, limit: int) -> None:
    if file.exists() and file.stat().st_size > limit:
        os.truncate(file, 0)


@contextlib.contextmanager
def bot_log_kept(data_directory: Path, secrets: Sequence[str], on_a_terminal: bool, log_bytes: int = LOG_BYTES) -> Iterator[None]:
    log = bot_log(data_directory)
    log.parent.mkdir(parents=True, exist_ok=True)
    emptied_once_grown(launchd_output(data_directory), LAUNCHD_OUTPUT_BYTES)
    handlers: list[logging.Handler] = [logging.handlers.RotatingFileHandler(log, maxBytes=log_bytes, backupCount=LOG_BACKUPS, encoding="utf-8")]
    if on_a_terminal:
        handlers.append(logging.StreamHandler(sys.stderr))
    root = logging.getLogger()
    for handler in handlers:
        handler.setFormatter(WithoutSecrets(LOG_FORMAT, secrets))
        root.addHandler(handler)
    try:
        with contextlib.redirect_stderr(LinesToLog(logging.getLogger(STDERR_LOGGER))):
            yield
    finally:
        for handler in handlers:
            root.removeHandler(handler)
            handler.close()

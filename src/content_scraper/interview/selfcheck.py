import json
import shutil
import subprocess
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import ValidationError

from content_scraper.cards import CARDS_FILE, CARDS_VERSION, CardFile, load_cards
from content_scraper.interview.taskroom import TASKS_DIRECTORY
from content_scraper.interview.speech import FFMPEG, SAY, VOICES, WHISPER_MODEL
from content_scraper.interview.telegram import API_BASE, OWNER_VARIABLE, TOKEN_VARIABLE, TelegramApi, TelegramError
from content_scraper.study import STUDY_DIRECTORY
from content_scraper.study.claude_tutor import ClaudeCodeTutor
from content_scraper.study.engine import open_study
from content_scraper.tasks.contract import TASKS_FILE, TASKS_VERSION, load_tasks
from content_scraper.tasks.files import DRAWIO_APP

CLAUDE_EXECUTABLE = "claude"
GO = "go"
GOFMT = "gofmt"
WHISPER_CONFIG = "config.json"
WHISPER_WEIGHTS = ("weights.safetensors", "weights.npz")
TELEGRAM_TIMEOUT_SECONDS = 15.0
VOICES_TIMEOUT_SECONDS = 30.0
SHOWN_ISSUES = 3
ISSUE_CHARS = 200


class NotInCache(Exception):
    pass


@dataclass(frozen=True)
class Surroundings:
    environment: Mapping[str, str]
    which: Callable[[str], str | None]
    cached_model_files: Callable[[str], Collection[str]]
    system_voices: Callable[[], str]
    bot_accepted: Callable[[str], None]
    drawio_installed: Callable[[], bool]


def cached_model_files(model: str) -> Collection[str]:
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        snapshot = snapshot_download(repo_id=model, local_files_only=True)
    except LocalEntryNotFoundError as error:
        raise NotInCache(model) from error
    return {path.name for path in Path(snapshot).iterdir()}


def system_voices() -> str:
    listed = subprocess.run(
        [SAY, "-v", "?"], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=VOICES_TIMEOUT_SECONDS
    )
    if listed.returncode != 0:
        raise OSError(f"{SAY} exited with {listed.returncode}")
    return listed.stdout


def bot_accepted(token: str) -> None:
    with httpx.Client(timeout=TELEGRAM_TIMEOUT_SECONDS) as http:
        TelegramApi(http, API_BASE, token).me()


def real_surroundings(environment: Mapping[str, str]) -> Surroundings:
    return Surroundings(environment, shutil.which, cached_model_files, system_voices, bot_accepted, DRAWIO_APP.exists)


def _version_written(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("version")
    except (ValueError, AttributeError):
        return None


def _issues(error: ValidationError) -> str:
    issues = [f"{'.'.join(str(part) for part in issue['loc'])}: {issue['msg']}" for issue in error.errors(include_input=False)]
    more = f" и ещё {len(issues) - SHOWN_ISSUES}" if len(issues) > SHOWN_ISSUES else ""
    return "; ".join(issue[:ISSUE_CHARS] for issue in issues[:SHOWN_ISSUES]) + more


def _cards(path: Path, problems: list[str]) -> CardFile | None:
    if not path.is_file():
        problems.append(f"Нет файла карточек {path}: его собирает content-scraper cards.")
        return None
    try:
        return load_cards(path)
    except ValidationError as error:
        version = _version_written(path)
        if version != CARDS_VERSION:
            problems.append(f"Файл карточек {path} версии {version}, а интервьюер читает версию {CARDS_VERSION}.")
        else:
            problems.append(f"Файл карточек {path} версии {version} не читается: {_issues(error)}")
        return None


def _study(data_directory: Path, problems: list[str]) -> str:
    if not (data_directory / STUDY_DIRECTORY).is_dir():
        return "учёба ещё не начиналась"
    try:
        engine = open_study(
            data_directory,
            ClaudeCodeTutor(CLAUDE_EXECUTABLE),
            now=lambda: datetime.now(UTC),
            timer=time.monotonic,
            zone=UTC,
            notify=lambda notice: None,
        )
    except ValidationError as error:
        problems.append(f"Состояние учёбы в {data_directory / STUDY_DIRECTORY} не открывается: {_issues(error)}")
        return ""
    except Exception as error:
        problems.append(f"Состояние учёбы в {data_directory / STUDY_DIRECTORY} не открывается: {type(error).__name__}: {str(error)[:ISSUE_CHARS]}")
        return ""
    engine.close()
    return "состояние учёбы открывается"


def _programs(surroundings: Surroundings, problems: list[str]) -> None:
    if surroundings.which(CLAUDE_EXECUTABLE) is None:
        problems.append(f"Не установлена программа {CLAUDE_EXECUTABLE}: через неё работают интервьюер и уроки.")
    if surroundings.which(FFMPEG) is None:
        problems.append(f"Не установлена программа {FFMPEG}: без неё не разобрать и не записать голосовое сообщение.")
    if surroundings.which(SAY) is None:
        problems.append(f"Нет программы {SAY}: голосовых ответов интервьюера не будет.")
        return
    try:
        listed = surroundings.system_voices().splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        problems.append(f"Не получил список системных голосов: {type(error).__name__}.")
        return
    for language, voice in VOICES.items():
        if not any(line.startswith(f"{voice} ") for line in listed):
            problems.append(f"Нет системного голоса {voice} для языка {language}: его ставят в настройках macOS, раздел «Устная речь».")


def _whisper(surroundings: Surroundings, problems: list[str]) -> None:
    try:
        files = surroundings.cached_model_files(WHISPER_MODEL)
    except NotInCache:
        problems.append(f"Модели распознавания {WHISPER_MODEL} нет в кеше: бот работает без сети к Hugging Face и сам её не скачает.")
        return
    if WHISPER_CONFIG not in files or not any(weights in files for weights in WHISPER_WEIGHTS):
        problems.append(f"Модель распознавания {WHISPER_MODEL} лежит в кеше не целиком: нет {WHISPER_CONFIG} или весов.")


def _telegram(surroundings: Surroundings, problems: list[str]) -> str:
    unset = [variable for variable in (TOKEN_VARIABLE, OWNER_VARIABLE) if not surroundings.environment.get(variable)]
    if unset:
        problems.append(f"Для бота не заданы переменные: {', '.join(unset)}. Локальный режим работает и без них.")
        return ""
    owner = surroundings.environment[OWNER_VARIABLE]
    if not owner.isascii() or not owner.isdigit():
        problems.append(f"{OWNER_VARIABLE} должна быть числовым идентификатором пользователя Telegram.")
    try:
        surroundings.bot_accepted(surroundings.environment[TOKEN_VARIABLE])
    except TelegramError as error:
        problems.append(f"Telegram не принял токен из {TOKEN_VARIABLE}: {error}")
        return ""
    except httpx.TransportError as error:
        problems.append(f"До Telegram не достучался, токен не проверен: {type(error).__name__}.")
        return ""
    return "Telegram принял токен бота"


def check(data_directory: Path, surroundings: Surroundings) -> tuple[list[str], str]:
    problems: list[str] = []
    file = _cards(data_directory / CARDS_FILE, problems)
    study = "" if file is None else _study(data_directory, problems)
    _programs(surroundings, problems)
    _whisper(surroundings, problems)
    telegram = _telegram(surroundings, problems)
    cards = "" if file is None else f"карточки версии {file.version}, {len(file.cards)} шт."
    fine = [part for part in (cards, study, "программы, голоса и модель распознавания есть", telegram) if part]
    return problems, f"Всё на месте: {'; '.join(fine)}."


def check_tasks(data_directory: Path, surroundings: Surroundings) -> tuple[list[str], str]:
    problems: list[str] = []
    path = data_directory / TASKS_DIRECTORY / TASKS_FILE
    counted = ""
    if not path.is_file():
        problems.append(f"Нет банка задач {path}: режимы coding и sysdesign без него не начнутся, его собирает python -m content_scraper.tasks rebuild.")
    else:
        try:
            file = load_tasks(path)
            counted = f"задач с кодом {len(file.coding)}, по system design {len(file.design)}"
        except ValidationError as error:
            version = _version_written(path)
            if version != TASKS_VERSION:
                problems.append(f"Банк задач {path} версии {version}, а интервьюер читает версию {TASKS_VERSION}.")
            else:
                problems.append(f"Банк задач {path} не читается: {_issues(error)}")
    absent = [program for program in (GO, GOFMT) if surroundings.which(program) is None]
    if absent:
        problems.append(f"Не установлено: {', '.join(absent)}. Решение на Go в режиме coding не будет проверено сборкой.")
    if not surroundings.drawio_installed():
        problems.append(f"Нет Draw.io в {DRAWIO_APP.parents[2]}: в режиме sysdesign не будет картинок схем, останутся файлы .drawio и .mmd.")
    return problems, f"Для задач всё на месте: {counted}; go и Draw.io есть."

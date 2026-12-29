import argparse
import contextlib
import itertools
import logging
import os
import random
import shutil
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx

from content_scraper.interview import database_path
from content_scraper.interview.autostart import Autostart, AutostartError, described, real_launchctl, show_status, turn_off, turn_on
from content_scraper.interview.botlog import LOG_FORMAT, bot_log_kept
from content_scraper.interview.claude import ASSESS_EFFORT, ASSESS_MODEL, TURN_EFFORT, TURN_MODEL, ClaudeCodeInterviewer
from content_scraper.interview.desk import ANY, AS_RECORDED, TASK_KINDS, Desk
from content_scraper.interview.drawings import render_page
from content_scraper.interview.engine import ModelFailed
from content_scraper.interview.plan import LANGUAGES, InterviewKind
from content_scraper.interview.selfcheck import Surroundings, check, check_tasks, real_surroundings
from content_scraper.interview.speech import Ear, Loudspeaker, SpeechError, Voice
from content_scraper.interview.storage import SessionStore
from content_scraper.interview.taskstore import TaskStore
from content_scraper.interview.telegram import API_BASE, NOT_HEARD, OWNER_VARIABLE, TOKEN_VARIABLE, AnotherCopyPolls, Bot, TelegramApi
from content_scraper.stages.transcribe import MlxWhisper
from content_scraper.study.claude_tutor import ClaudeCodeTutor
from content_scraper.study.tutor import TutorError
from content_scraper.tasks.contract import CodingForm

CLAUDE_EXECUTABLE = "claude"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_PATH_CHARS = 1000
ANOTHER_COPY_EXIT_CODE = 3
HUB_OFFLINE_VARIABLE = "HF_HUB_OFFLINE"


class MissingVariable(Exception):
    pass


class MissingProgram(Exception):
    pass


def required(environment: dict[str, str], variable: str) -> str:
    value = environment.get(variable)
    if not value:
        raise MissingVariable(f"environment variable {variable} is not set")
    return value


def owner_id(environment: dict[str, str]) -> int:
    value = required(environment, OWNER_VARIABLE)
    if not value.isascii() or not value.isdigit():
        raise MissingVariable(f"environment variable {OWNER_VARIABLE} is not a numeric Telegram user id")
    return int(value)


def build_desk(args: argparse.Namespace) -> Desk:
    claude = shutil.which(CLAUDE_EXECUTABLE)
    if claude is None:
        raise MissingProgram(f"{CLAUDE_EXECUTABLE} is not installed: the interviewer and the tutor run through it")
    zone = datetime.now().astimezone().tzinfo
    if zone is None:
        raise RuntimeError("the local time zone is unknown")
    model = ClaudeCodeInterviewer(
        CLAUDE_EXECUTABLE,
        turn_model=args.turn_model,
        turn_effort=args.turn_effort,
        assess_model=args.assess_model,
        assess_effort=args.assess_effort,
    )
    return Desk(
        data_directory=args.data_dir,
        store=SessionStore(database_path(args.data_dir)),
        model=model,
        tutor=ClaudeCodeTutor(claude),
        clock=lambda: datetime.now(UTC),
        rng=random.Random(),
        new_session_id=lambda: uuid.uuid4().hex,
        zone=zone,
        task_store=TaskStore(database_path(args.data_dir)),
        render=render_page,
    )


LOCAL_LOG = "local.log"

logger = logging.getLogger(__name__)


def set_up_logging() -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    logging.getLogger("httpx").setLevel(logging.WARNING)


@contextlib.contextmanager
def log_kept_out_of_the_dialogue(data_directory: Path) -> Iterator[None]:
    log = database_path(data_directory).parent / LOCAL_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        with contextlib.redirect_stderr(handler.stream):
            yield
    finally:
        root.removeHandler(handler)
        handler.close()


def serve(args: argparse.Namespace, token: str, owner: int) -> None:
    ear = Ear(MlxWhisper)
    ear.warm_up("ru")
    with httpx.Client() as http:
        Bot(TelegramApi(http, API_BASE, token), owner, build_desk(args), ear, Voice()).run()


def run_bot(args: argparse.Namespace) -> int:
    environment = dict(os.environ)
    token = required(environment, TOKEN_VARIABLE)
    owner = owner_id(environment)
    with bot_log_kept(args.data_dir, (token,), on_a_terminal=sys.stderr.isatty()):
        try:
            serve(args, token, owner)
        except AnotherCopyPolls as error:
            logger.error("another copy of the bot polls Telegram with the same token, this copy stops: %s", error)
            return ANOTHER_COPY_EXIT_CODE
        except Exception:
            logger.exception("the bot stopped on an error")
            raise
    return 0


def task_commands(args: argparse.Namespace) -> list[str]:
    return [
        f"/task {ANY}",
        f"/kind {args.kind}",
        f"/task {args.task if args.task is not None else ANY}",
        f"/form {args.form if args.form is not None else ANY}",
        f"/code {args.code if args.code is not None else ANY}",
        f"/time {args.minutes if args.minutes is not None else AS_RECORDED}",
        f"/voice {'on' if args.voice else 'off'}",
    ]


def settings_commands(args: argparse.Namespace) -> list[str]:
    if args.kind in TASK_KINDS:
        return task_commands(args)
    commands = [f"/kind {args.kind}", f"/language {args.language}"]
    if args.topic:
        commands.append(f"/topics {', '.join(args.topic)}")
    if args.subtopic is not None:
        commands.append(f"/subtopic {args.subtopic}")
    commands.append(f"/length {args.minutes}m" if args.minutes is not None else f"/length {args.questions}")
    commands.append(f"/voice {'on' if args.voice else 'off'}")
    return commands


class Refused(Exception):
    pass


def recording_named(line: str) -> Path | None:
    if len(line) > MAX_PATH_CHARS:
        return None
    path = Path(line).expanduser()
    return path if path.is_file() else None


def study_commands(args: argparse.Namespace) -> list[str]:
    commands = [] if args.learn is None else [f"/learn {args.learn}"]
    if args.daily is not None:
        commands.append(f"/daily {args.daily}")
    return commands


def run_local(args: argparse.Namespace, lines: Iterable[str]) -> None:
    with log_kept_out_of_the_dialogue(args.data_dir):
        if args.mode == "study":
            converse(build_desk(args), Ear(MlxWhisper), Loudspeaker(), study_commands(args), "/study", lines, print)
        else:
            converse(build_desk(args), Ear(MlxWhisper), Loudspeaker(), settings_commands(args), "/begin", lines, print)


def set_up(desk: Desk, settings: Iterable[str], show: Callable[[str], None]) -> None:
    settings_changed = False
    for command in settings:
        for out in desk.handle(command):
            if out.refused:
                raise Refused(out.text)
            if out.text == desk.settings_text():
                settings_changed = True
            else:
                show(out.text)
    if settings_changed:
        show(desk.settings_text())


def converse(
    desk: Desk, ear: Ear, voice: Voice | Loudspeaker, settings: Iterable[str], first: str, lines: Iterable[str], show: Callable[[str], None]
) -> None:
    desk.notices_to(show)
    open_already = list(desk.continued())
    for out in open_already:
        show(out.text)
    if not open_already:
        set_up(desk, settings, show)
    with tempfile.TemporaryDirectory() as scratch:
        spoken_reply = Path(scratch) / "reply.ogg"
        for typed, line in enumerate(itertools.chain([] if open_already else [first], lines), start=1 if open_already else 0):
            line = line.strip()
            if not line:
                continue
            started = time.monotonic()
            heard = started
            spoke = 0.0
            try:
                said = line
                listening = desk.listening()
                recording = recording_named(line)
                aloud = listening is not None and recording is not None
                if aloud:
                    said = ear.hear(recording, listening.language, listening.hint)
                    if not said.strip():
                        show(NOT_HEARD)
                        continue
                heard = time.monotonic()
                for out in desk.handle(said, spoken=aloud):
                    if out.refused and typed == 0:
                        raise Refused(out.text)
                    show(out.text)
                    if out.spoken_in is not None and desk.voice_on():
                        speaking = time.monotonic()
                        voice.speak(out.text, out.spoken_in, spoken_reply)
                        spoke += time.monotonic() - speaking
            except (ModelFailed, SpeechError, TutorError) as error:
                show(f"Не получилось, ход не засчитан: {error}")
            finished = time.monotonic()
            logger.info("turn: recognition %.1f s, model %.1f s, voice reply %.1f s", heard - started, finished - heard - spoke, spoke)


def autostart_of_this_user() -> Autostart:
    return Autostart(Path.home(), os.getuid(), real_launchctl, time.sleep)


def run_autostart(args: argparse.Namespace, show: Callable[[str], None]) -> int:
    autostart = autostart_of_this_user()
    data_directory = args.data_dir.resolve()
    if args.action == "on":
        return turn_on(autostart, data_directory, Path.cwd().resolve(), real_surroundings(dict(os.environ)), show)
    if args.action == "off":
        return turn_off(autostart, show)
    return show_status(autostart, data_directory, show)


def run_check(data_directory: Path, surroundings: Surroundings, show: Callable[[str], None], autostart: Autostart) -> int:
    problems, all_fine = check(data_directory, surroundings)
    for problem in problems:
        show(problem)
    if not problems:
        show(all_fine)
    task_problems, tasks_fine = check_tasks(data_directory, surroundings)
    for problem in task_problems:
        show(problem)
    if not task_problems:
        show(tasks_fine)
    try:
        show(described(autostart, data_directory))
    except AutostartError as error:
        show(f"Автозапуск бота: состояние не прочитано: {error}")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m content_scraper.interview")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--turn-model", default=TURN_MODEL)
    parser.add_argument("--turn-effort", choices=EFFORTS, default=TURN_EFFORT)
    parser.add_argument("--assess-model", default=ASSESS_MODEL)
    parser.add_argument("--assess-effort", choices=EFFORTS, default=ASSESS_EFFORT)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("bot")
    modes.add_parser("check")
    modes.add_parser("autostart").add_argument("action", choices=["on", "off", "status"])
    local = modes.add_parser("local")
    local.add_argument("--kind", choices=[*(kind.value for kind in InterviewKind), *sorted(TASK_KINDS)], required=True)
    local.add_argument("--language", choices=LANGUAGES)
    local.add_argument("--task")
    local.add_argument("--form", choices=[form.value for form in CodingForm])
    local.add_argument("--code")
    local.add_argument("--topic", action="append")
    local.add_argument("--subtopic")
    length = local.add_mutually_exclusive_group()
    length.add_argument("--questions", type=int)
    length.add_argument("--minutes", type=int)
    local.add_argument("--voice", action="store_true")
    study = modes.add_parser("study")
    study.add_argument("--learn")
    study.add_argument("--daily", type=int)
    args = parser.parse_args(argv)
    if args.mode == "local" and args.kind not in TASK_KINDS and (args.language is None or (args.questions is None and args.minutes is None)):
        parser.error("an interview over cards needs --language and one of --questions and --minutes")
    if args.mode == "local" and args.kind in TASK_KINDS and args.questions is not None:
        parser.error("a task is as long as its recording or as --minutes says, --questions does not apply")
    if args.mode in ("check", "autostart"):
        set_up_logging()
    else:
        logging.getLogger().setLevel(logging.INFO)
        logging.getLogger("httpx").setLevel(logging.WARNING)
    os.environ.setdefault(HUB_OFFLINE_VARIABLE, "1")
    try:
        if args.mode == "check":
            return run_check(args.data_dir, real_surroundings(dict(os.environ)), print, autostart_of_this_user())
        if args.mode == "autostart":
            return run_autostart(args, print)
        if args.mode == "bot":
            return run_bot(args)
        run_local(args, sys.stdin)
    except (MissingVariable, MissingProgram, Refused, AutostartError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

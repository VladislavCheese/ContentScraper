import argparse
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from content_scraper.cards import CARDS_FILE
from content_scraper.study import report, texts
from content_scraper.study.claude_tutor import ClaudeCodeTutor
from content_scraper.study.ahead import PREPARE_COMMAND, BackgroundPreparation, prepare_in_background
from content_scraper.study.engine import NoTopicsChosen, PreparedStep, StudyEngine, open_study
from content_scraper.study.lessons import LessonForm
from content_scraper.study.progress import progress
from content_scraper.study.topics import ALL_TOPICS, BadTopicChoice, topic_choices
from content_scraper.study.tutor import Tutor, TutorError

CLAUDE_EXECUTABLE = "claude"
COMMAND_PREFIX = "/"
CHOOSE_FIRST = "Темы не выбраны. Посмотри список командой topics и выбери командой choose."


class StudyCommandError(Exception):
    pass


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    tutor: Tutor | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    in_background: Callable[[Path, int], BackgroundPreparation] = prepare_in_background,
) -> int:
    args = _parser().parse_args(argv)

    def say(text: str) -> None:
        print(text, file=stdout, flush=True)

    if not (args.data_dir / CARDS_FILE).exists():
        say(f"Нет файла {args.data_dir / CARDS_FILE}: базу карточек готовит сторона базы знаний.")
        return 1
    zone = datetime.now().astimezone().tzinfo
    if zone is None:
        raise StudyCommandError("the local time zone is unknown")
    try:
        chosen_tutor = tutor or _claude_tutor()
    except StudyCommandError as error:
        say(str(error))
        return 1
    engine = open_study(args.data_dir, chosen_tutor, now=now, timer=time.monotonic, zone=zone, notify=say)
    cards, state, lessons = engine.cards, engine.state, engine.lessons
    try:
        say(report.sync_summary(engine.synced, len(cards)))
        if args.command == "topics":
            say(report.topics_list(cards, state.all(), state.chosen_topics()))
        elif args.command == "choose":
            state.choose_topics(topic_choices(cards, [ALL_TOPICS] if args.all else args.topics))
            say(report.topics_list(cards, state.all(), state.chosen_topics()))
        elif args.command == "limit":
            if args.new_per_day < 0:
                raise StudyCommandError(f"Лимит новых карточек в день — целое число от нуля, а не {args.new_per_day}. Сейчас: {state.new_per_day()}.")
            state.set_new_per_day(args.new_per_day)
            say(f"Новых карточек в день: {state.new_per_day()}.")
        elif args.command == "queue":
            say(report.queue(engine.plan(), engine.new_left_today(), state.new_per_day(), lessons, now(), zone))
        elif args.command == "progress":
            say(report.progress_table(progress(cards, state.all(), state.reviews(), now())))
        elif args.command == PREPARE_COMMAND and args.background:
            engine.plan()
            started = in_background(args.data_dir, args.steps)
            say(f"Готовлю в фоне шагов очереди: {args.steps}. Журнал: {started.log}")
        elif args.command == PREPARE_COMMAND:
            written = 0
            for step in engine.prepare_ahead(args.steps):
                written += step.written
                say(_prepared(step))
            say(f"Написано сейчас: {written}. Сессия начнёт эти шаги без ожидания.")
        else:
            _session(engine, stdin, say, args.new)
    except NoTopicsChosen:
        say(CHOOSE_FIRST)
        return 1
    except (StudyCommandError, BadTopicChoice, TutorError) as error:
        say(str(error))
        return 1
    finally:
        engine.close()
    return 0


def _session(engine: StudyEngine, stdin: TextIO, say: Callable[[str], None], anew: bool) -> None:
    turn = None if anew else engine.resume()
    if turn is None:
        turn = engine.start()
    else:
        say(texts.RESUMED)
    while True:
        say("\n\n".join(turn.messages))
        if turn.waiting is None:
            return
        say("\n(ответ заканчивается пустой строкой; /skip пропустить, /stop закончить)")
        turn = engine.reply(_reply(stdin))


def _prepared(step: PreparedStep) -> str:
    lesson = step.lesson
    what = "Справка" if lesson.form is LessonForm.REFRESHER else "Урок"
    how = f"готов{'а' if lesson.form is LessonForm.REFRESHER else ''} за {lesson.seconds:.0f} с" if step.written else "уже есть"
    return f"{what} {how}: {lesson.topic} · {lesson.subtopic}, карточек {len(lesson.covers)}."


def _reply(stdin: TextIO) -> str:
    lines: list[str] = []
    while True:
        line = stdin.readline()
        if not line:
            return "\n".join(lines) if lines else "/stop"
        text = line.rstrip("\n")
        if not lines and text.startswith(COMMAND_PREFIX):
            return text
        if not text.strip() and lines:
            return "\n".join(lines)
        if text.strip():
            lines.append(text)


def _claude_tutor() -> ClaudeCodeTutor:
    executable = shutil.which(CLAUDE_EXECUTABLE)
    if executable is None:
        raise StudyCommandError(f"{CLAUDE_EXECUTABLE} is not installed: lessons and checks run through it")
    return ClaudeCodeTutor(executable)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m content_scraper.study")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("topics")
    choosing = commands.add_parser("choose")
    choosing.add_argument("topics", nargs="*")
    choosing.add_argument("--all", action="store_true")
    limiting = commands.add_parser("limit")
    limiting.add_argument("new_per_day", type=int)
    commands.add_parser("queue")
    commands.add_parser("progress")
    preparing = commands.add_parser(PREPARE_COMMAND)
    preparing.add_argument("--steps", type=int, default=3)
    preparing.add_argument("--background", action="store_true")
    starting = commands.add_parser("start")
    starting.add_argument("--new", action="store_true")
    return parser


if __name__ == "__main__":
    raise SystemExit(main())

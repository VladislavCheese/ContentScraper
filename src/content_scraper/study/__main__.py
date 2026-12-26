import argparse
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from content_scraper.cards import CARDS_FILE, Card, load_cards
from content_scraper.study import report
from content_scraper.study.claude_tutor import ClaudeCodeTutor
from content_scraper.study.engine import NoTopicsChosen, StudyEngine
from content_scraper.study.external import STUDY_DIRECTORY
from content_scraper.study.lessons import LessonStore
from content_scraper.study.progress import progress
from content_scraper.study.state import LearnerState, TopicChoice
from content_scraper.study.tutor import Tutor, TutorError

CLAUDE_EXECUTABLE = "claude"
SUBTOPIC_SEPARATOR = "::"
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
) -> int:
    args = _parser().parse_args(argv)

    def say(text: str) -> None:
        print(text, file=stdout, flush=True)

    cards_path = args.data_dir / CARDS_FILE
    if not cards_path.exists():
        say(f"Нет файла {cards_path}: базу карточек готовит сторона базы знаний.")
        return 1
    cards = load_cards(cards_path).cards
    study_directory = args.data_dir / STUDY_DIRECTORY
    state = LearnerState(study_directory)
    lessons = LessonStore(study_directory)
    zone = datetime.now().astimezone().tzinfo
    if zone is None:
        raise StudyCommandError("the local time zone is unknown")
    try:
        engine = StudyEngine(
            cards,
            state,
            lessons,
            tutor or _claude_tutor(),
            now=now,
            timer=time.monotonic,
            zone=zone,
            notify=say,
        )
        say(report.sync_summary(engine.synced, len(cards)))
        if args.command == "topics":
            say(report.topics_list(cards, state.all(), state.chosen_topics()))
        elif args.command == "choose":
            state.choose_topics(_choices(cards, args.topics, args.all))
            say(report.topics_list(cards, state.all(), state.chosen_topics()))
        elif args.command == "limit":
            state.set_new_per_day(args.new_per_day)
            say(f"Новых карточек в день: {state.new_per_day()}.")
        elif args.command == "queue":
            say(report.queue(engine.plan(), engine.new_left_today(), state.new_per_day(), lessons, now(), zone))
        elif args.command == "progress":
            say(report.progress_table(progress(cards, state.all(), state.reviews(), now())))
        elif args.command == "lessons":
            for lesson in engine.prepare_lessons(args.limit):
                say(f"Урок готов за {lesson.seconds:.0f} с: {lesson.topic} · {lesson.subtopic}, карточек {len(lesson.covers)}.")
        else:
            _session(engine, stdin, say)
    except NoTopicsChosen:
        say(CHOOSE_FIRST)
        return 1
    except (StudyCommandError, TutorError) as error:
        say(str(error))
        return 1
    finally:
        state.close()
    return 0


def _session(engine: StudyEngine, stdin: TextIO, say: Callable[[str], None]) -> None:
    turn = engine.start()
    while True:
        say("\n\n".join(turn.messages))
        if turn.waiting is None:
            return
        say("\n(ответ заканчивается пустой строкой; /skip пропустить, /stop закончить)")
        turn = engine.reply(_reply(stdin))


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


def _choices(cards: Sequence[Card], wanted: Sequence[str], everything: bool) -> tuple[TopicChoice, ...]:
    names = report.topic_names(cards)
    if everything:
        return tuple(TopicChoice(topic=name, subtopics=None) for name in names)
    if not wanted:
        raise StudyCommandError("Назови темы: номер или название из списка topics, подтему через «::», или --all.")
    subtopics: dict[str, list[str] | None] = {}
    for item in wanted:
        named, separator, subtopic = item.partition(SUBTOPIC_SEPARATOR)
        topic = _topic(named.strip(), names)
        if not separator:
            subtopics[topic] = None
            continue
        known = {card.subtopic for card in cards if card.topic == topic}
        if subtopic.strip() not in known:
            raise StudyCommandError(f"В теме «{topic}» нет подтемы «{subtopic.strip()}».")
        if topic not in subtopics:
            subtopics[topic] = []
        chosen = subtopics[topic]
        if chosen is not None:
            chosen.append(subtopic.strip())
    return tuple(TopicChoice(topic=topic, subtopics=None if chosen is None else tuple(chosen)) for topic, chosen in subtopics.items())


def _topic(named: str, names: Sequence[str]) -> str:
    if named.isdigit():
        if not 1 <= int(named) <= len(names):
            raise StudyCommandError(f"Темы с номером {named} нет, всего тем {len(names)}.")
        return names[int(named) - 1]
    if named not in names:
        raise StudyCommandError(f"Темы «{named}» нет. Есть: {'; '.join(names)}.")
    return named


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
    preparing = commands.add_parser("lessons")
    preparing.add_argument("--limit", type=int, default=3)
    commands.add_parser("start")
    return parser


if __name__ == "__main__":
    raise SystemExit(main())

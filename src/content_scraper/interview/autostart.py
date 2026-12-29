import plistlib
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from content_scraper.interview.botlog import bot_log, launchd_output
from content_scraper.interview.selfcheck import CLAUDE_EXECUTABLE, GO, GOFMT, Surroundings, check
from content_scraper.interview.speech import FFMPEG

LABEL = "com.contentscraper.interview-bot"
LAUNCHCTL = "/bin/launchctl"
LAUNCHCTL_SECONDS = 30.0
AGENTS_DIRECTORY = Path("Library") / "LaunchAgents"
THROTTLE_SECONDS = 30
SYSTEM_DIRECTORIES = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
RUNNER = "uv"
PROGRAMS_OF_THE_BOT = (RUNNER, CLAUDE_EXECUTABLE, FFMPEG, GO, GOFMT)
ENV_FILE = ".env"
PROJECT_FILE = "pyproject.toml"
MODULE = "content_scraper.interview"
SERVICE_NOT_FOUND = 113
UNLOAD_CHECKS = 50
UNLOAD_CHECK_SECONDS = 0.2
STATE_LINE = re.compile(r"^\tstate = (?P<state>.+)$", re.MULTILINE)
PID_LINE = re.compile(r"^\tpid = (?P<pid>\d+)$", re.MULTILINE)
LAST_EXIT_LINE = re.compile(r"^\tlast exit code = (?P<code>.+)$", re.MULTILINE)
TURN_ON_HINT = f"python -m {MODULE} autostart on"


class AutostartError(Exception):
    pass


@dataclass(frozen=True)
class Answer:
    code: int
    text: str


Launchctl = Callable[[Sequence[str]], Answer]


def real_launchctl(arguments: Sequence[str]) -> Answer:
    done = subprocess.run(
        [LAUNCHCTL, *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=LAUNCHCTL_SECONDS,
    )
    return Answer(done.returncode, done.stdout)


def directories_of(programs: Sequence[str], which: Callable[[str], str | None]) -> tuple[str, ...]:
    found = [which(program) for program in programs]
    directories = [str(Path(place).parent) for place in found if place is not None]
    return tuple(dict.fromkeys([*directories, *SYSTEM_DIRECTORIES]))


def agent_plist(runner: str, repository: Path, data_directory: Path, path: Sequence[str]) -> bytes:
    output = str(launchd_output(data_directory))
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [runner, "run", "--env-file", ENV_FILE, "python", "-m", MODULE, "--data-dir", str(data_directory), "bot"],
            "WorkingDirectory": str(repository),
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": THROTTLE_SECONDS,
            "ProcessType": "Interactive",
            "StandardOutPath": output,
            "StandardErrorPath": output,
            "EnvironmentVariables": {"PATH": ":".join(path)},
        }
    )


@dataclass(frozen=True)
class State:
    written: bool
    loaded: bool
    pid: int | None
    last_exit: str | None


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else "без текста"


class Autostart:
    def __init__(self, home: Path, uid: int, launchctl: Launchctl, pause: Callable[[float], None]):
        self._home = home
        self._uid = uid
        self._launchctl = launchctl
        self._pause = pause

    @property
    def plist_file(self) -> Path:
        return self._home / AGENTS_DIRECTORY / f"{LABEL}.plist"

    @property
    def for_root(self) -> bool:
        return self._uid == 0

    @property
    def _domain(self) -> str:
        return f"gui/{self._uid}"

    @property
    def _target(self) -> str:
        return f"{self._domain}/{LABEL}"

    def _done(self, *arguments: str) -> None:
        answer = self._launchctl(arguments)
        if answer.code != 0:
            raise AutostartError(f"launchctl {arguments[0]}: код {answer.code}: {_first_line(answer.text)}")

    def state(self) -> State:
        answer = self._launchctl(("print", self._target))
        written = self.plist_file.exists()
        if answer.code == SERVICE_NOT_FOUND:
            return State(written=written, loaded=False, pid=None, last_exit=None)
        if answer.code != 0:
            raise AutostartError(f"launchctl print: код {answer.code}: {_first_line(answer.text)}")
        if STATE_LINE.search(answer.text) is None:
            raise AutostartError("в ответе launchctl print нет строки state: состояние агента не прочитано")
        pid = PID_LINE.search(answer.text)
        last_exit = LAST_EXIT_LINE.search(answer.text)
        return State(
            written=written,
            loaded=True,
            pid=None if pid is None else int(pid["pid"]),
            last_exit=None if last_exit is None else last_exit["code"],
        )

    def unload(self) -> bool:
        if not self.state().loaded:
            return False
        asked = self._launchctl(("bootout", self._target))
        for _ in range(UNLOAD_CHECKS):
            if not self.state().loaded:
                return True
            self._pause(UNLOAD_CHECK_SECONDS)
        waited = UNLOAD_CHECKS * UNLOAD_CHECK_SECONDS
        raise AutostartError(f"агент {LABEL} не выгрузился за {waited:.0f} с, launchctl bootout ответил кодом {asked.code}: {_first_line(asked.text)}")

    def load(self, plist: bytes) -> None:
        self.plist_file.parent.mkdir(parents=True, exist_ok=True)
        self.plist_file.write_bytes(plist)
        self._done("enable", self._target)
        self._done("bootstrap", self._domain, str(self.plist_file))

    def forget(self) -> bool:
        if not self.plist_file.exists():
            return False
        self.plist_file.unlink()
        return True


def described(autostart: Autostart, data_directory: Path) -> str:
    state = autostart.state()
    log = bot_log(data_directory)
    if state.loaded and state.pid is not None:
        return f"Автозапуск бота включён, бот работает: процесс {state.pid}. Лог: {log}."
    if state.loaded:
        exited = "" if state.last_exit is None else f": последний код выхода {state.last_exit}"
        return f"Автозапуск бота включён, но бот сейчас не запущен{exited}. Лог: {log}. Вывод запуска: {launchd_output(data_directory)}."
    if state.written:
        return (
            f"Автозапуск бота записан в {autostart.plist_file}, но агент не загружен: "
            "он загрузится при следующем входе в систему или командой autostart on."
        )
    return f"Автозапуск бота выключен. Включить: {TURN_ON_HINT}."


def turn_on(autostart: Autostart, data_directory: Path, repository: Path, surroundings: Surroundings, show: Callable[[str], None]) -> int:
    if autostart.for_root:
        raise AutostartError("Автозапуск ставится только для обычного пользователя, не для root.")
    if not (repository / ENV_FILE).is_file() or not (repository / PROJECT_FILE).is_file():
        raise AutostartError(f"В {repository} нет {ENV_FILE} или {PROJECT_FILE}: запусти команду из корня репозитория.")
    runner = surroundings.which(RUNNER)
    if runner is None:
        raise AutostartError(f"Не нашёл программу {RUNNER}: через неё агент запускает бота.")
    problems, _ = check(data_directory, surroundings)
    if problems:
        for problem in problems:
            show(problem)
        show("Автозапуск не включён: сначала исправь перечисленное выше.")
        return 1
    plist = agent_plist(runner, repository, data_directory, directories_of(PROGRAMS_OF_THE_BOT, surroundings.which))
    replaced = autostart.unload()
    autostart.load(plist)
    show(
        f"{'Прежний агент выгружен. ' if replaced else ''}"
        "Автозапуск бота включён: бот стартует при входе в систему и поднимается сам после сбоя. "
        f"Лог: {bot_log(data_directory)}. Вывод запуска: {launchd_output(data_directory)}. Агент: {autostart.plist_file}."
    )
    return 0


def turn_off(autostart: Autostart, show: Callable[[str], None]) -> int:
    unloaded = autostart.unload()
    removed = autostart.forget()
    if not unloaded and not removed:
        show("Автозапуск бота уже выключен.")
        return 0
    did = [part for part, done in (("агент выгружен", unloaded), (f"файл {autostart.plist_file} удалён", removed)) if done]
    show(f"Автозапуск бота выключен: {', '.join(did)}.")
    return 0


def show_status(autostart: Autostart, data_directory: Path, show: Callable[[str], None]) -> int:
    show(described(autostart, data_directory))
    return 0

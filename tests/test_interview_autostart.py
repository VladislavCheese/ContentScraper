import plistlib
from pathlib import Path

import pytest
from test_interview_selfcheck import TOKEN, base, surroundings

import content_scraper.interview.__main__ as launch
from content_scraper.interview.__main__ import main
from content_scraper.interview.autostart import (
    LABEL,
    THROTTLE_SECONDS,
    UNLOAD_CHECK_SECONDS,
    UNLOAD_CHECKS,
    Answer,
    Autostart,
    AutostartError,
    agent_plist,
    described,
    directories_of,
    show_status,
    turn_off,
    turn_on,
)
from content_scraper.interview.botlog import bot_log, launchd_output

UID = 501
TARGET = f"gui/{UID}/{LABEL}"
NOT_FOUND = Answer(113, f'Bad request.\nCould not find service "{LABEL}" in domain for user gui: {UID}\n')
SYSTEM = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")


def printed(pid: int | None, last_exit: str) -> str:
    running = "running" if pid is not None else "not running"
    lines = [f"{TARGET} = {{", "\tactive count = 1", "\ttype = LaunchAgent", f"\tstate = {running}", "", "\tprogram = /opt/homebrew/bin/uv", "\truns = 4"]
    if pid is not None:
        lines.append(f"\tpid = {pid}")
    lines += [f"\tlast exit code = {last_exit}", "", "\tresource coalition = {", "\t\tstate = active", "\t\tpid = 1", "\t}", "}"]
    return "\n".join(lines) + "\n"


class FakeLaunchd:
    def __init__(self):
        self.calls: list[tuple[str, ...]] = []
        self.loaded: dict | None = None
        self.pid: int | None = None
        self.last_exit = "(never exited)"
        self.prints_before_an_unloaded_agent_is_gone = 0
        self.unloading_never_ends = False
        self.bootstrap_answer = Answer(0, "")
        self._still_listed = 0

    def load(self, pid: int | None, last_exit: str = "(never exited)") -> None:
        self.loaded = {"Label": LABEL}
        self.pid = pid
        self.last_exit = last_exit

    def changes(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if call[0] != "print"]

    def __call__(self, arguments) -> Answer:
        call = tuple(arguments)
        self.calls.append(call)
        verb = call[0]
        if verb == "print":
            assert call == ("print", TARGET)
            if self._still_listed > 0 and not self.unloading_never_ends:
                self._still_listed -= 1
                if self._still_listed == 0:
                    self.loaded = None
            if self.loaded is None:
                return NOT_FOUND
            return Answer(0, printed(self.pid, self.last_exit))
        if verb == "bootout":
            assert call == ("bootout", TARGET)
            self._still_listed = self.prints_before_an_unloaded_agent_is_gone + 1
            return Answer(0, "")
        if verb == "enable":
            assert call == ("enable", TARGET)
            return Answer(0, "")
        if verb == "bootstrap":
            assert call[1] == f"gui/{UID}"
            if self.bootstrap_answer.code == 0:
                self.loaded = plistlib.loads(Path(call[2]).read_bytes())
                self.pid = 4321
            return self.bootstrap_answer
        raise AssertionError(call)


class Mac:
    def __init__(self, tmp_path: Path, uid: int = UID):
        self.launchd = FakeLaunchd()
        self.pauses: list[float] = []
        self.home = tmp_path / "home"
        self.repository = tmp_path / "repository"
        self.repository.mkdir()
        (self.repository / ".env").write_text("", encoding="utf-8")
        (self.repository / "pyproject.toml").write_text("", encoding="utf-8")
        self.data = self.repository / "data"
        self.data.mkdir()
        base(self.data)
        self.autostart = Autostart(self.home, uid, self.launchd, self.pauses.append)
        self.shown: list[str] = []
        self.plist_file = self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    def on(self, around=None, repository: Path | None = None) -> int:
        return turn_on(
            self.autostart,
            self.data,
            self.repository if repository is None else repository,
            surroundings() if around is None else around,
            self.shown.append,
        )


def test_the_agent_starts_the_bot_through_uv_in_the_repository_and_brings_it_back():
    path = ("/opt/homebrew/bin", *SYSTEM)

    plist = agent_plist("/opt/homebrew/bin/uv", Path("/Users/me/repo"), Path("/Users/me/repo/data"), path)

    assert plistlib.loads(plist) == {
        "Label": "com.contentscraper.interview-bot",
        "ProgramArguments": [
            "/opt/homebrew/bin/uv",
            "run",
            "--env-file",
            ".env",
            "python",
            "-m",
            "content_scraper.interview",
            "--data-dir",
            "/Users/me/repo/data",
            "bot",
        ],
        "WorkingDirectory": "/Users/me/repo",
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": THROTTLE_SECONDS,
        "ProcessType": "Interactive",
        "StandardOutPath": "/Users/me/repo/data/interview/bot.launchd.log",
        "StandardErrorPath": "/Users/me/repo/data/interview/bot.launchd.log",
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
    }
    assert THROTTLE_SECONDS == 30


def test_the_path_of_the_agent_holds_the_directories_where_the_programs_were_found_and_the_system_ones():
    found = {
        "uv": "/opt/homebrew/bin/uv",
        "claude": "/Users/me/.local/bin/claude",
        "ffmpeg": "/opt/homebrew/bin/ffmpeg",
        "go": "/usr/local/go/bin/go",
        "say": "/usr/bin/say",
    }

    directories = directories_of(("uv", "claude", "ffmpeg", "go", "gofmt", "say"), found.get)

    assert directories == ("/opt/homebrew/bin", "/Users/me/.local/bin", "/usr/local/go/bin", *SYSTEM)


def test_turning_it_on_writes_the_agent_of_the_user_and_loads_it_without_any_secret(tmp_path):
    mac = Mac(tmp_path)

    code = mac.on()

    assert code == 0
    assert mac.launchd.calls == [("print", TARGET), ("enable", TARGET), ("bootstrap", f"gui/{UID}", str(mac.plist_file))]
    written = mac.plist_file.read_bytes()
    assert written == agent_plist("/somewhere/uv", mac.repository, mac.data, ("/somewhere", *SYSTEM))
    assert TOKEN.encode() not in written and b"TELEGRAM" not in written
    assert mac.launchd.loaded == plistlib.loads(written)
    assert mac.shown == [
        "Автозапуск бота включён: бот стартует при входе в систему и поднимается сам после сбоя. "
        f"Лог: {bot_log(mac.data)}. Вывод запуска: {launchd_output(mac.data)}. Агент: {mac.plist_file}."
    ]


def test_turning_it_on_again_replaces_the_loaded_agent_after_it_is_really_gone(tmp_path):
    mac = Mac(tmp_path)
    mac.launchd.load(pid=77)
    mac.launchd.prints_before_an_unloaded_agent_is_gone = 2

    code = mac.on()

    assert code == 0
    assert mac.launchd.calls == [
        ("print", TARGET),
        ("bootout", TARGET),
        ("print", TARGET),
        ("print", TARGET),
        ("print", TARGET),
        ("enable", TARGET),
        ("bootstrap", f"gui/{UID}", str(mac.plist_file)),
    ]
    assert mac.pauses == [UNLOAD_CHECK_SECONDS, UNLOAD_CHECK_SECONDS]
    assert mac.launchd.loaded["WorkingDirectory"] == str(mac.repository)
    assert mac.shown[0].startswith("Прежний агент выгружен. Автозапуск бота включён:")


def test_it_is_not_turned_on_while_the_check_fails(tmp_path):
    mac = Mac(tmp_path)

    code = mac.on(surroundings(missing_programs=("ffmpeg",), environment={}))

    assert code == 1
    assert mac.shown == [
        "Не установлена программа ffmpeg: без неё не разобрать и не записать голосовое сообщение.",
        "Для бота не заданы переменные: TELEGRAM_BOT_TOKEN, TELEGRAM_OWNER_ID. Локальный режим работает и без них.",
        "Автозапуск не включён: сначала исправь перечисленное выше.",
    ]
    assert mac.launchd.calls == [] and not mac.plist_file.exists()


def test_it_is_not_turned_on_from_outside_the_repository_for_root_or_without_uv(tmp_path):
    mac = Mac(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    with pytest.raises(AutostartError, match="нет .env или pyproject.toml: запусти команду из корня репозитория"):
        mac.on(repository=elsewhere)
    with pytest.raises(AutostartError, match="Не нашёл программу uv"):
        mac.on(surroundings(missing_programs=("uv",)))
    (tmp_path / "root").mkdir()
    root = Mac(tmp_path / "root", uid=0)
    with pytest.raises(AutostartError, match="только для обычного пользователя, не для root"):
        root.on()

    assert mac.launchd.changes() == [] and root.launchd.calls == [] and not mac.plist_file.exists()


def test_a_load_that_launchd_refuses_is_reported_with_its_words(tmp_path):
    mac = Mac(tmp_path)
    mac.launchd.bootstrap_answer = Answer(5, "Bootstrap failed: 5: Input/output error\n")

    with pytest.raises(AutostartError, match="launchctl bootstrap: код 5: Bootstrap failed: 5: Input/output error"):
        mac.on()


def test_turning_it_off_unloads_the_agent_and_removes_its_file(tmp_path):
    mac = Mac(tmp_path)
    mac.on()
    mac.shown.clear()
    mac.launchd.calls.clear()

    code = turn_off(mac.autostart, mac.shown.append)
    again = turn_off(mac.autostart, mac.shown.append)

    assert code == 0 and again == 0
    assert mac.launchd.changes() == [("bootout", TARGET)]
    assert not mac.plist_file.exists() and mac.launchd.loaded is None
    assert mac.shown == [f"Автозапуск бота выключен: агент выгружен, файл {mac.plist_file} удалён.", "Автозапуск бота уже выключен."]


def test_an_agent_that_does_not_unload_is_an_error_and_its_file_stays(tmp_path):
    mac = Mac(tmp_path)
    mac.on()
    mac.launchd.unloading_never_ends = True

    with pytest.raises(AutostartError, match=f"агент {LABEL} не выгрузился"):
        turn_off(mac.autostart, mac.shown.append)

    assert len(mac.pauses) == UNLOAD_CHECKS and mac.plist_file.exists()


def test_the_state_says_whether_it_is_on_and_whether_the_bot_runs(tmp_path):
    mac = Mac(tmp_path)
    off = described(mac.autostart, mac.data)
    mac.on()
    running = described(mac.autostart, mac.data)
    mac.launchd.load(pid=None, last_exit="3")
    stopped = described(mac.autostart, mac.data)
    mac.launchd.loaded = None
    not_loaded = described(mac.autostart, mac.data)

    assert off == "Автозапуск бота выключен. Включить: python -m content_scraper.interview autostart on."
    assert running == f"Автозапуск бота включён, бот работает: процесс 4321. Лог: {bot_log(mac.data)}."
    assert stopped == (
        "Автозапуск бота включён, но бот сейчас не запущен: последний код выхода 3. "
        f"Лог: {bot_log(mac.data)}. Вывод запуска: {launchd_output(mac.data)}."
    )
    assert not_loaded == (
        f"Автозапуск бота записан в {mac.plist_file}, но агент не загружен: "
        "он загрузится при следующем входе в систему или командой autostart on."
    )
    assert show_status(mac.autostart, mac.data, mac.shown.append) == 0 and mac.shown[-1] == not_loaded


def test_an_answer_of_launchctl_that_cannot_be_read_is_an_error(tmp_path):
    mac = Mac(tmp_path)
    mac.autostart = Autostart(mac.home, UID, lambda arguments: Answer(1, "Unrecognized target specifier.\n"), mac.pauses.append)

    with pytest.raises(AutostartError, match="launchctl print: код 1: Unrecognized target specifier."):
        described(mac.autostart, mac.data)

    mac.autostart = Autostart(mac.home, UID, lambda arguments: Answer(0, "something else\n"), mac.pauses.append)
    with pytest.raises(AutostartError, match="в ответе launchctl print нет строки state"):
        described(mac.autostart, mac.data)


def test_the_command_reports_the_state_and_an_error_in_one_line(monkeypatch, capsys, tmp_path):
    mac = Mac(tmp_path)
    monkeypatch.setattr(launch, "autostart_of_this_user", lambda: mac.autostart)

    code = main(["--data-dir", str(mac.data), "autostart", "status"])
    shown = capsys.readouterr()
    mac.autostart = Autostart(mac.home, UID, lambda arguments: Answer(1, "Unrecognized target specifier.\n"), mac.pauses.append)
    failed = main(["--data-dir", str(mac.data), "autostart", "off"])

    assert code == 0 and shown.out == "Автозапуск бота выключен. Включить: python -m content_scraper.interview autostart on.\n"
    assert failed == 2 and capsys.readouterr().err == "launchctl print: код 1: Unrecognized target specifier.\n"

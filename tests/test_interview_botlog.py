import logging
import sys

import pytest

import content_scraper.interview.__main__ as launch
from content_scraper.interview.__main__ import main
from content_scraper.interview.botlog import HIDDEN, LAUNCHD_OUTPUT_BYTES, LOG_BACKUPS, LOG_BYTES, bot_log, bot_log_kept, launchd_output
from content_scraper.interview.telegram import OWNER_VARIABLE, TOKEN_VARIABLE, AnotherCopyPolls

TOKEN = "123456:made-up-token"


@pytest.fixture
def quiet_root():
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.INFO)
    yield
    root.setLevel(level)


def test_the_bot_log_never_holds_the_token_whatever_is_logged(tmp_path, quiet_root):
    with bot_log_kept(tmp_path, (TOKEN,), on_a_terminal=False):
        logging.getLogger("transport").info("HTTP Request: POST https://api.telegram.org/bot%s/getUpdates", TOKEN)
        try:
            raise RuntimeError(f"could not reach https://api.telegram.org/bot{TOKEN}/sendMessage")
        except RuntimeError:
            logging.getLogger("bot").exception("a turn failed")

    written = bot_log(tmp_path).read_text(encoding="utf-8")
    assert TOKEN not in written
    assert f"POST https://api.telegram.org/bot{HIDDEN}/getUpdates" in written
    assert f"RuntimeError: could not reach https://api.telegram.org/bot{HIDDEN}/sendMessage" in written


def test_the_bot_log_is_cut_into_files_of_a_limited_size_and_only_a_few_are_kept(tmp_path, quiet_root):
    with bot_log_kept(tmp_path, (TOKEN,), on_a_terminal=False, log_bytes=2000):
        for number in range(400):
            logging.getLogger("bot").info("line %03d %s", number, "x" * 80)

    files = sorted(bot_log(tmp_path).parent.iterdir())
    assert [file.name for file in files] == ["bot.log", *(f"bot.log.{number}" for number in range(1, LOG_BACKUPS + 1))]
    assert all(file.stat().st_size <= 2000 for file in files)
    assert "line 399" in bot_log(tmp_path).read_text(encoding="utf-8")
    assert LOG_BYTES == 2_000_000 and LOG_BACKUPS == 3


def test_what_is_written_to_stderr_goes_to_the_log_by_lines_and_a_progress_bar_as_its_last_state(tmp_path, quiet_root):
    with bot_log_kept(tmp_path, (TOKEN,), on_a_terminal=False):
        sys.stderr.write("\r  0%|          | 0/300 [00:00<?, ?frames/s]")
        sys.stderr.write("\r 50%|#####     | 150/300")
        sys.stderr.write("\r100%|##########| 300/300\n")
        print(f"warning from a library about {TOKEN}", file=sys.stderr)
        print("", file=sys.stderr)

    lines = bot_log(tmp_path).read_text(encoding="utf-8").splitlines()
    assert [line.split(" stderr: ", 1)[1] for line in lines] == ["100%|##########| 300/300", f"warning from a library about {HIDDEN}"]


def test_on_a_terminal_the_log_is_also_shown_there(tmp_path, quiet_root, capsys):
    with bot_log_kept(tmp_path, (TOKEN,), on_a_terminal=True):
        logging.getLogger("bot").info("polling with %s", TOKEN)
    shown = capsys.readouterr().err
    with bot_log_kept(tmp_path / "other", (TOKEN,), on_a_terminal=False):
        logging.getLogger("bot").info("polling again")

    assert shown.endswith(f"INFO bot: polling with {HIDDEN}\n")
    assert capsys.readouterr().err == ""


def test_the_output_file_of_launchd_is_emptied_at_a_start_once_it_has_grown(tmp_path, quiet_root):
    grown, small = tmp_path / "grown", tmp_path / "small"
    for home, size in ((grown, LAUNCHD_OUTPUT_BYTES + 1), (small, LAUNCHD_OUTPUT_BYTES)):
        launchd_output(home).parent.mkdir(parents=True)
        launchd_output(home).write_bytes(b"x" * size)
        with bot_log_kept(home, (TOKEN,), on_a_terminal=False):
            pass

    assert launchd_output(grown).stat().st_size == 0
    assert launchd_output(small).stat().st_size == LAUNCHD_OUTPUT_BYTES


def with_the_bot_variables(monkeypatch) -> None:
    monkeypatch.setenv(TOKEN_VARIABLE, TOKEN)
    monkeypatch.setenv(OWNER_VARIABLE, "4242")


def test_the_command_ends_with_its_own_code_and_one_line_when_another_copy_polls(monkeypatch, tmp_path):
    def served(args, token, owner) -> None:
        raise AnotherCopyPolls("getUpdates: HTTP 409: Conflict: terminated by other getUpdates request")

    with_the_bot_variables(monkeypatch)
    monkeypatch.setattr(launch, "serve", served)

    code = main(["--data-dir", str(tmp_path), "bot"])

    assert code == launch.ANOTHER_COPY_EXIT_CODE == 3
    (line,) = bot_log(tmp_path).read_text(encoding="utf-8").splitlines()
    assert line.endswith(
        "another copy of the bot polls Telegram with the same token, this copy stops: getUpdates: HTTP 409: Conflict: terminated by other getUpdates request"
    )


def test_an_error_that_stops_the_bot_is_in_its_log(monkeypatch, tmp_path):
    def served(args, token, owner) -> None:
        raise RuntimeError(f"broke while calling bot{TOKEN}")

    with_the_bot_variables(monkeypatch)
    monkeypatch.setattr(launch, "serve", served)

    with pytest.raises(RuntimeError):
        main(["--data-dir", str(tmp_path), "bot"])

    written = bot_log(tmp_path).read_text(encoding="utf-8")
    assert "the bot stopped on an error" in written and f"RuntimeError: broke while calling bot{HIDDEN}" in written
    assert TOKEN not in written

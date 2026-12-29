import io
import sys

import pytest
from test_interview_support import ScriptedInterviewer, ScriptedTutor, card, desk_over, everything_covered, map_card, moving_on
from test_interview_tasks_desk import desk_with_tasks, said
from test_interview_tasks_support import ScriptedTaskModel

import content_scraper.interview.__main__ as launch

GOROUTINE = card("q-goroutine", topic="Concurrency", subtopic="Goroutines", question="What is a goroutine?")


def one_question() -> ScriptedInterviewer:
    return ScriptedInterviewer([moving_on(next_question=None)], everything_covered)


def launched(monkeypatch, capsys, tmp_path, desk, *argv: str, typed: str = "") -> tuple[int, str, str]:
    monkeypatch.setattr(launch, "build_desk", lambda args: desk)
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    code = launch.main(["--data-dir", str(tmp_path), *argv])
    printed = capsys.readouterr()
    return code, printed.out, printed.err


INTERVIEW = ("local", "--kind", "technical", "--language", "en")


@pytest.mark.parametrize(
    "options, says",
    [
        (("--questions", "1", "--topic", "No such topic"), "Не нашёл одну тему для этого вида и языка по словам: No such topic.\n\nТемы для этого вида и языка, с числом карточек:\nGo — 1\nConcurrency — 1"),
        (("--questions", "1", "--subtopic", "Runtime"), "Подтема уточняет одну тему: сначала выбери ровно одну через /topics."),
        (("--questions", "1", "--topic", "Go", "--subtopic", "No such subtopic"), "Подтемы темы Go:\nRuntime"),
        (("--questions", "0"), "Длина — число вопросов (например 5) или минуты (например 20m)."),
        (("--minutes", "0"), "Длина — число вопросов (например 5) или минуты (например 20m)."),
    ],
)
def test_an_option_that_cannot_be_honoured_ends_the_command_and_starts_no_interview(monkeypatch, capsys, tmp_path, options, says):
    model = one_question()
    desk = desk_over(tmp_path, (map_card(), GOROUTINE), model)

    code, out, err = launched(monkeypatch, capsys, tmp_path, desk, *INTERVIEW, *options, typed="It is a hash table.\n")

    assert code == 2
    assert err.strip().startswith(says)
    assert "Tell me" not in out and model.turn_requests == []
    assert desk.listening() is None


@pytest.mark.parametrize(
    "options, says",
    [
        (("--kind", "coding", "--task", "lc-0999"), "Задачи lc-0999 в банке нет. Есть: lc-0001, lc-0002, sd-0001."),
        (("--kind", "coding", "--task", "sd-0001"), "Задача sd-0001 — не с кодом. С кодом: lc-0001, lc-0002."),
        (("--kind", "coding", "--code", "cobol"), "Задач на cobol в банке нет. Языки кода: Go."),
        (("--kind", "sysdesign", "--minutes", "0"), "Время на задачу: минуты, например /time 30, или /time recorded — как в записи."),
    ],
)
def test_a_task_option_that_cannot_be_honoured_ends_the_command_and_gives_no_task(monkeypatch, capsys, tmp_path, options, says):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([]))

    code, out, err = launched(monkeypatch, capsys, tmp_path, desk, "local", *options)

    assert code == 2
    assert err.strip() == says
    assert desk.listening() is None


def test_a_study_option_that_cannot_be_honoured_ends_the_command_and_starts_no_lesson(monkeypatch, capsys, tmp_path):
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (map_card(),), one_question(), tutor=tutor)

    code, out, err = launched(monkeypatch, capsys, tmp_path, desk, "study", "--learn", "No such topic")
    assert (code, tutor.lessons_written) == (2, [])
    assert "No such topic" in err

    code, out, err = launched(monkeypatch, capsys, tmp_path, desk, "study", "--learn", "1", "--daily", "-1")
    assert (code, tutor.lessons_written) == (2, [])
    assert err.strip() == "Лимит — целое число новых карточек в день, например /daily 5."


def test_in_the_bot_a_refused_setting_leaves_the_previous_one(tmp_path):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([]))
    said(desk, "/kind coding", "/task lc-0001", "/code go")

    assert said(desk, "/task lc-0999") == ["Задачи lc-0999 в банке нет. Есть: lc-0001, lc-0002, sd-0001."]
    assert said(desk, "/task sd-0001") == ["Задача sd-0001 — не с кодом. С кодом: lc-0001, lc-0002."]
    assert said(desk, "/code cobol") == ["Задач на cobol в банке нет. Языки кода: Go."]
    assert "задача: lc-0001; вид: любой; язык кода: go" in said(desk, "/voice off")[-1]


def test_the_dialogue_shows_settings_once_and_after_a_change_and_the_log_goes_to_a_file(monkeypatch, capsys, tmp_path):
    desk = desk_over(tmp_path, (map_card(), GOROUTINE), one_question())

    code, out, err = launched(
        monkeypatch, capsys, tmp_path, desk, *INTERVIEW, "--questions", "1", "--topic", "Go", typed="/voice off\nIt is a hash table.\n"
    )

    assert code == 0
    settings = [line for line in out.splitlines() if line.startswith("Настройки: ")]
    assert settings == ["Настройки: техническое по темам; темы: Go; вопросов: 1; язык: en; голос: off"] * 2
    assert out.index(settings[0]) < out.index("Tell me, How is a map implemented in Go?")
    assert "[ход:" not in out and " INFO " not in out and err == ""
    log = (tmp_path / "interview" / "local.log").read_text(encoding="utf-8")
    assert log.count("turn: recognition") == 3


def test_after_a_break_the_command_says_once_that_the_interview_continues_and_repeats_the_open_question(monkeypatch, capsys, tmp_path):
    model = one_question()
    options = (*INTERVIEW, "--questions", "1", "--topic", "Go")
    launched(monkeypatch, capsys, tmp_path, desk_over(tmp_path, (map_card(), GOROUTINE), model), *options)

    again = desk_over(tmp_path, (map_card(), GOROUTINE), model)
    code, out, err = launched(monkeypatch, capsys, tmp_path, again, *options, typed="It is a hash table.\n")

    assert code == 0
    assert "Сначала закончи" not in out and "Настройки" not in out
    assert out.startswith("Интервью не закончено, продолжаем его. Закончить: /end.\nTell me, How is a map implemented in Go?\n")
    assert out.count("Tell me, How is a map implemented in Go?") == 1
    assert "Interview debrief" in out and again.listening() is None


def test_after_a_break_an_open_task_is_continued_whatever_the_command_asked_for(monkeypatch, capsys, tmp_path):
    model = ScriptedTaskModel([])
    launched(monkeypatch, capsys, tmp_path, desk_with_tasks(tmp_path, model), "local", "--kind", "coding", "--task", "lc-0002")

    again = desk_with_tasks(tmp_path, model)
    code, out, err = launched(monkeypatch, capsys, tmp_path, again, *INTERVIEW, "--questions", "1")

    assert code == 0
    assert out == "Задача не закончена, продолжаем её. Сдать: /submit, закончить: /end.\nWhat will this program print?\n"
    assert again.listening() is not None


def test_after_a_break_the_study_step_is_shown_again_once(monkeypatch, capsys, tmp_path):
    tutor = ScriptedTutor()
    launched(monkeypatch, capsys, tmp_path, desk_over(tmp_path, (map_card(),), one_question(), tutor=tutor), "study", "--learn", "1")

    again = desk_over(tmp_path, (map_card(),), one_question(), tutor=tutor)
    code, out, err = launched(monkeypatch, capsys, tmp_path, again, "study", "--learn", "1")

    assert code == 0
    assert out.count("Урок: Go · Runtime") == 1 and "Сначала закончи" not in out
    assert len(tutor.lessons_written) == 1


class PlayedAloud:
    replies: list[tuple[str, str]] = []

    def speak(self, text: str, language: str, target) -> None:
        self.replies.append((text, language))


def test_with_voice_the_terminal_plays_the_reply_instead_of_only_writing_a_file(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(launch, "Loudspeaker", PlayedAloud)
    desk = desk_over(tmp_path, (map_card(), GOROUTINE), one_question())

    code, out, err = launched(monkeypatch, capsys, tmp_path, desk, *INTERVIEW, "--questions", "1", "--topic", "Go", "--voice")

    assert code == 0
    assert PlayedAloud.replies == [("Hello. Let's get started. Tell me, How is a map implemented in Go?", "en")]


def test_a_launch_does_not_talk_about_the_task_chosen_in_an_earlier_run(monkeypatch, capsys, tmp_path):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([]))
    said(desk, "/kind coding", "/task lc-0001")

    code, out, err = launched(monkeypatch, capsys, tmp_path, desk, "local", "--kind", "sysdesign")

    assert code == 0 and "сброшен" not in out
    assert out.startswith("Настройки: system design по задачам из записей; задача: любая;")

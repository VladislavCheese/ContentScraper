import io
import sys
from datetime import UTC, datetime

import pytest
from test_study_support import MORNING, ScriptedTutor, card, outline_of

from content_scraper.cards import CARDS_FILE, Retired, TopicOutline, save_cards
from content_scraper.study import prepare_in_background
from content_scraper.study.__main__ import main
from content_scraper.study.ahead import PREPARE_LOG
from content_scraper.study.engine import open_study
from content_scraper.study.state import LearnerState, Stage, TopicChoice

CARDS = (
    card("go-1", topic="Go", subtopic="map", question="How is a map built?", answer="Buckets."),
    card("go-2", topic="Go", subtopic="slice", question="What is a slice?"),
    card("db-1", topic="Databases / PostgreSQL", subtopic="index", question="What is a B-tree?"),
)


@pytest.fixture
def data_dir(tmp_path):
    save_cards(tmp_path / CARDS_FILE, CARDS, (), outline_of(CARDS), datetime(2026, 3, 1, tzinfo=UTC))
    return tmp_path


def _run(data_dir, *arguments: str, typed: str = "", tutor: ScriptedTutor | None = None) -> tuple[int, str]:
    output = io.StringIO()
    code = main(
        ["--data-dir", str(data_dir), *arguments],
        stdin=io.StringIO(typed),
        stdout=output,
        tutor=tutor or ScriptedTutor(),
        now=lambda: MORNING,
    )
    return code, output.getvalue()


def _chosen(data_dir) -> tuple[TopicChoice, ...]:
    state = LearnerState(data_dir / "study")
    try:
        return state.chosen_topics()
    finally:
        state.close()


def test_every_command_syncs_the_base_first(data_dir):
    code, output = _run(data_dir, "topics")

    assert code == 0
    assert output.startswith("В базе карточек: 3, новых: 3.\n")
    assert "[ ] 1. Databases / PostgreSQL: карточек 1, новых 1" in output
    assert "[ ] 2. Go: карточек 2, новых 2" in output
    assert _run(data_dir, "topics")[1].startswith("В базе карточек: 3.\n")


def test_topics_are_chosen_by_number_by_name_and_by_subtopic(data_dir):
    assert _run(data_dir, "choose", "1", "Go::slice")[0] == 0
    assert _chosen(data_dir) == (
        TopicChoice(topic="Databases / PostgreSQL", subtopics=None),
        TopicChoice(topic="Go", subtopics=("slice",)),
    )

    code, output = _run(data_dir, "choose", "--all")

    assert code == 0 and "[x] 2. Go" in output
    assert _chosen(data_dir) == (
        TopicChoice(topic="Databases / PostgreSQL", subtopics=None),
        TopicChoice(topic="Go", subtopics=None),
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (("choose", "Rust"), "Темы «Rust» нет"),
        (("choose", "7"), "Темы с номером 7 нет"),
        (("choose", "Go::generics"), "нет подтемы «generics»"),
        (("choose",), "Назови темы"),
        (("queue",), "Темы не выбраны"),
        (("start",), "Темы не выбраны"),
    ],
)
def test_a_wrong_choice_is_explained_and_changes_nothing(data_dir, arguments, message):
    code, output = _run(data_dir, *arguments)

    assert code == 1 and message in output
    assert _chosen(data_dir) == ()


def test_a_missing_cards_file_is_named(tmp_path):
    code, output = _run(tmp_path, "topics")

    assert code == 1 and CARDS_FILE in output


def test_the_limit_the_queue_and_the_progress_are_shown(data_dir):
    _run(data_dir, "choose", "Go")

    assert "Новых карточек в день: 1." in _run(data_dir, "limit", "1")[1]
    queue = _run(data_dir, "queue")[1]
    assert "Новых сегодня можно ещё: 1 из 1." in queue and queue.count("новое:") == 1
    assert "Go: новых 2, учу 0, в повторении 0, пора повторить 0, ответов за две недели нет" in _run(data_dir, "progress")[1]


def test_a_negative_limit_is_refused_in_one_line_and_the_limit_stays(data_dir):
    _run(data_dir, "limit", "4")

    code, output = _run(data_dir, "limit", "-1")

    assert code == 1
    assert output.strip().splitlines()[-1] == "Лимит новых карточек в день — целое число от нуля, а не -1. Сейчас: 4."
    assert "Новых карточек в день: 4." in _run(data_dir, "limit", "4")[1]


def test_lessons_are_prepared_ahead_and_only_once(data_dir):
    tutor = ScriptedTutor()
    _run(data_dir, "choose", "Go")

    first = _run(data_dir, "lessons", "--steps", "1", tutor=tutor)[1]
    second = _run(data_dir, "lessons", "--steps", "5", tutor=tutor)[1]
    third = _run(data_dir, "lessons", tutor=tutor)[1]

    assert first.count("Урок готов") == 1 and "Написано сейчас: 1." in first
    assert second.count("Урок готов") == 1 and second.count("Урок уже есть") == 1
    assert third.count("Урок готов") == 0 and third.count("Урок уже есть") == 2 and "Написано сейчас: 0." in third
    assert sorted(tutor.lessons_written) == [("go-1",), ("go-2",)]


def test_preparing_in_the_background_starts_the_same_command_detached_and_returns_at_once(data_dir):
    launched = []
    tutor = ScriptedTutor()
    _run(data_dir, "choose", "Go")

    def launch(command, log):
        launched.append((list(command), log.name))
        return 4242

    output = io.StringIO()
    code = main(
        ["--data-dir", str(data_dir), "lessons", "--steps", "2", "--background"],
        stdin=io.StringIO(""),
        stdout=output,
        tutor=tutor,
        now=lambda: MORNING,
        in_background=lambda directory, steps: prepare_in_background(directory, steps, launch=launch),
    )

    log = data_dir / "study" / PREPARE_LOG
    assert code == 0 and f"Готовлю в фоне шагов очереди: 2. Журнал: {log}" in output.getvalue()
    assert launched == [([sys.executable, "-m", "content_scraper.study", "--data-dir", str(data_dir), "lessons", "--steps", "2"], str(log))]
    assert tutor.lessons_written == []


def test_preparing_in_the_background_without_chosen_topics_starts_nothing(data_dir):
    launched = []

    code = main(
        ["--data-dir", str(data_dir), "lessons", "--background"],
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        tutor=ScriptedTutor(),
        now=lambda: MORNING,
        in_background=lambda directory, steps: launched.append(steps),
    )

    assert code == 1 and launched == []


def test_nothing_is_prepared_for_less_than_one_step(data_dir):
    with pytest.raises(ValueError, match="at least one step"):
        prepare_in_background(data_dir, 0, launch=lambda command, log: 1)


def test_a_session_runs_over_the_terminal_with_answers_of_several_lines(data_dir):
    tutor = ScriptedTutor()
    _run(data_dir, "choose", "Go::map")
    typed = "a map is\na hash table\n\n+- it has\nbuckets\n\n"

    code, output = _run(data_dir, "start", typed=typed, tutor=tutor)

    assert code == 0
    assert tutor.retellings == ["a map is\na hash table"]
    assert tutor.answers == [("go-1", "+- it has\nbuckets")]
    assert output.index("Урок: Go · map") < output.index("Feedback on") < output.index("How is a map built?") < output.index("Оценка: Hard")
    assert "Сессия закончена." in output
    state = LearnerState(data_dir / "study")
    assert state.get("go-1").stage is Stage.LEARNING
    assert state.get("go-2").stage is Stage.NEW


def test_the_end_of_input_stops_the_session(data_dir):
    _run(data_dir, "choose", "Go::map")

    code, output = _run(data_dir, "start", typed="/skip\n")

    assert code == 0 and "Пропущено" in output and "Сессия закончена." in output


def _interrupted_after_the_lesson(data_dir, tutor: ScriptedTutor) -> None:
    engine = open_study(data_dir, tutor, now=lambda: MORNING, timer=lambda: 0.0, zone=UTC, notify=lambda text: None)
    engine.start()
    engine.reply("a map is a hash table")
    engine.close()


def test_an_interrupted_session_is_picked_up_by_the_next_start(data_dir):
    tutor = ScriptedTutor()
    _run(data_dir, "choose", "Go::map")
    _interrupted_after_the_lesson(data_dir, tutor)

    code, output = _run(data_dir, "start", typed="++ buckets\n\n", tutor=tutor)

    assert code == 0
    assert "Продолжаю сессию" in output and "Урок: Go · map" not in output
    assert output.index("How is a map built?") < output.index("Оценка: Good")
    assert tutor.lessons_written == [("go-1",)]
    assert "Продолжаю сессию" not in _run(data_dir, "start", typed="/stop\n", tutor=tutor)[1]


def test_a_new_session_can_be_asked_for_over_an_interrupted_one(data_dir):
    tutor = ScriptedTutor()
    _run(data_dir, "choose", "Go::map")
    _interrupted_after_the_lesson(data_dir, tutor)

    code, output = _run(data_dir, "start", "--new", typed="/stop\n", tutor=tutor)

    assert code == 0 and "Продолжаю сессию" not in output
    assert "How is a map built?" in output and "Сессия закончена." in output


def test_retired_ids_and_the_outline_are_taken_from_the_cards_file(data_dir):
    tutor = ScriptedTutor()
    _run(data_dir, "choose", "Go")
    _run(data_dir, "start", typed="a map is a hash table\n\n++\n\n/stop\n", tutor=tutor)
    successor = card("go-9", topic="Go", subtopic="map", question="How is a map built and grown?")
    cards = (successor, *CARDS[1:])
    outline = (TopicOutline(topic="Go", subtopics=("slice", "map")), TopicOutline(topic="Databases / PostgreSQL", subtopics=("index",)))
    save_cards(data_dir / CARDS_FILE, cards, (Retired(id="go-1", successor="go-9"),), outline, datetime(2026, 3, 2, tzinfo=UTC))

    code, output = _run(data_dir, "queue", tutor=tutor)

    assert code == 0
    assert "заменены преемником, расписание перенесено: 1" in output
    assert output.index("к уроку: Go · map") < output.index("новое: Go · slice")
    state = LearnerState(data_dir / "study")
    assert state.get("go-9").stage is Stage.LEARNING and state.get("go-1").retired_to == "go-9"
    assert "заменены преемником" not in _run(data_dir, "queue", tutor=tutor)[1]

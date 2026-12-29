import httpx
import pytest
from test_interview_tasks_desk import desk_with_tasks
from test_interview_tasks_support import DONE, ScriptedTaskModel, answered, lockers, summing
from test_interview_telegram import OWNER, TOKEN, VOICE_BYTES, FakeEar, FakeTelegram, FakeVoice, text_from

from content_scraper.interview.__main__ import converse, main, settings_commands
from content_scraper.interview.desk import FILES_ONLY_IN_A_TASK
from content_scraper.interview.drawings import render_page
from content_scraper.interview.taskphrases import TASK_PHRASES
from content_scraper.interview.taskroom import TaskRoom
from content_scraper.interview.telegram import MAX_DOCUMENT_BYTES, Bot, TelegramApi
from content_scraper.tasks.files import DRAWIO_APP

EN = TASK_PHRASES["en"]
needs_drawio = pytest.mark.skipif(not DRAWIO_APP.exists(), reason="draw.io is not installed")


@pytest.fixture
def telegram():
    fake = FakeTelegram()
    yield fake
    fake.close()


def document_from(sender: int, name: str) -> dict:
    return {"message_id": 3, "from": {"id": sender}, "chat": {"id": sender, "type": "private"}, "document": {"file_id": "doc-1", "file_name": name}}


def bot_over(telegram, tmp_path, model, ear=None) -> Bot:
    desk = desk_with_tasks(tmp_path, model)
    return Bot(TelegramApi(httpx.Client(), telegram.base_url, TOKEN), OWNER, desk, ear if ear is not None else FakeEar(), FakeVoice(), lambda seconds: None)


def polled(bot: Bot, telegram, *messages: dict) -> None:
    for message in messages:
        telegram.will_deliver(message)
        bot.poll()


def test_in_telegram_the_starter_code_comes_as_a_message_and_as_a_document(telegram, tmp_path):
    bot = bot_over(telegram, tmp_path, ScriptedTaskModel([]))
    polled(bot, telegram, text_from(OWNER, "/kind coding"), text_from(OWNER, "/task lc-0001"), text_from(OWNER, "/begin"))
    assert any("func sum(values []int) int" in text for text in telegram.texts())
    assert [method for method, _ in telegram.files] == ["sendDocument"]
    assert b"func sum(values []int) int" in telegram.files[0][1]
    assert b'filename="main.go"' in telegram.files[0][1]


def test_a_document_sent_during_a_task_is_the_solution_and_the_follow_up_comes_next(telegram, tmp_path):
    bot = bot_over(telegram, tmp_path, ScriptedTaskModel([]))
    polled(bot, telegram, text_from(OWNER, "/kind coding"), text_from(OWNER, "/task lc-0001"), text_from(OWNER, "/begin"))
    telegram.file_bytes = DONE.encode("utf-8")
    polled(bot, telegram, document_from(OWNER, "main.go"))
    assert telegram.texts()[-1] == f"{EN.got_solution} What changes for a very long slice?"


def test_a_spoken_answer_in_a_task_is_recognised_in_the_language_of_the_task(telegram, tmp_path):
    ear = FakeEar(heard="It prints zero.")
    bot = bot_over(telegram, tmp_path, ScriptedTaskModel([answered()]), ear)
    polled(bot, telegram, text_from(OWNER, "/kind coding"), text_from(OWNER, "/task lc-0002"), text_from(OWNER, "/begin"))
    voice = {"message_id": 2, "from": {"id": OWNER}, "chat": {"id": OWNER, "type": "private"}, "voice": {"file_id": "voice-7", "duration": 9}}
    polled(bot, telegram, voice)
    recording, language, hint = ear.recordings[0]
    assert (recording, language) == (VOICE_BYTES, "en")
    assert hint.startswith("What will this program print?")
    assert any(text.startswith("Разбор задачи") for text in telegram.texts())


def test_a_design_task_sends_the_picture_and_the_drawing_and_takes_a_diagram_back(telegram, tmp_path):
    bot = bot_over(telegram, tmp_path, ScriptedTaskModel([]))
    polled(bot, telegram, text_from(OWNER, "/kind sysdesign"), text_from(OWNER, "/begin"))
    assert [method for method, _ in telegram.files] == ["sendPhoto", "sendDocument", "sendDocument"]
    assert b'filename="given-1.mmd"' in telegram.files[1][1] and b'filename="design.drawio"' in telegram.files[2][1]
    telegram.file_bytes = b"flowchart LR\n  courier --> gateway\n"
    polled(bot, telegram, document_from(OWNER, "mine.mmd"))
    assert telegram.texts()[-1] == EN.got_diagram
    telegram.file_bytes = b"\x89PNG\r\n\x1a\n\xff\xff"
    polled(bot, telegram, document_from(OWNER, "board.png"))
    assert telegram.texts()[-1].startswith("Не принято")


def test_a_document_outside_a_task_or_a_huge_one_is_not_taken(telegram, tmp_path):
    bot = bot_over(telegram, tmp_path, ScriptedTaskModel([]))
    polled(bot, telegram, document_from(OWNER, "main.go"))
    assert telegram.texts()[-1] == FILES_ONLY_IN_A_TASK
    telegram.file_bytes = b"x" * (MAX_DOCUMENT_BYTES + 1)
    polled(bot, telegram, document_from(OWNER, "main.go"))
    assert telegram.texts()[-1].startswith("Файл больше 512 КБ")


def args(**given):
    values = {"kind": "coding", "task": None, "form": None, "code": None, "minutes": None, "voice": False}
    return type("Args", (), values | given)


def test_the_command_line_of_a_task_sets_the_choice_and_the_time():
    assert settings_commands(args()) == ["/task any", "/kind coding", "/task any", "/form any", "/code any", "/time recorded", "/voice off"]
    chosen = args(kind="sysdesign", task="sd-0003", minutes=10, voice=True)
    assert settings_commands(chosen) == ["/task any", "/kind sysdesign", "/task sd-0003", "/form any", "/code any", "/time 10", "/voice on"]


def test_the_command_line_tells_task_options_from_interview_options(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["--data-dir", str(tmp_path), "local", "--kind", "technical"])
    assert "needs --language" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["--data-dir", str(tmp_path), "local", "--kind", "coding", "--questions", "3"])
    assert "--questions does not apply" in capsys.readouterr().err


def test_in_local_mode_a_task_is_solved_by_typing_and_a_file_is_handed_in_by_its_path(tmp_path):
    shown: list[str] = []
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([answered(covered=(0, 1))]), tasks=[lockers()])
    chart = tmp_path / "mine.mmd"
    chart.write_text("flowchart LR\n  courier --> gateway\n", encoding="utf-8")
    lines = [f"/submit {chart}\n", "That is the whole design.\n", "/answer\n"]
    converse(desk, FakeEar(), FakeVoice(), settings_commands(args(kind="sysdesign")), "/begin", lines, shown.append)
    assert EN.got_diagram in shown
    assert any(line.startswith("Разбор задачи «A parcel locker network»") for line in shown)
    assert any(line.startswith("Решение из записи: «A parcel locker network»") for line in shown)


@needs_drawio
def test_a_page_of_the_drawing_is_rendered_to_a_picture(tmp_path):
    drawing = tmp_path / "design.drawio"
    drawing.write_text(TaskRoom._blank_drawing(None, lockers()), encoding="utf-8")
    render_page(drawing, 0, tmp_path / "given-1.png")
    assert (tmp_path / "given-1.png").read_bytes().startswith(b"\x89PNG")


def test_what_follows_a_handed_in_document_is_sent_as_it_is_produced_not_after_the_debrief(telegram, tmp_path):
    model = ScriptedTaskModel([])
    seen_when_the_debrief_began: list[str] = []
    assess = model.task_assess

    def watched(request):
        seen_when_the_debrief_began.extend(telegram.texts())
        return assess(request)

    model.task_assess = watched
    desk = desk_with_tasks(tmp_path, model, tasks=[summing().model_copy(update={"follow_ups": ()})])
    bot = Bot(TelegramApi(httpx.Client(), telegram.base_url, TOKEN), OWNER, desk, FakeEar(), FakeVoice(), lambda seconds: None)
    polled(bot, telegram, text_from(OWNER, "/kind coding"), text_from(OWNER, "/begin"))
    telegram.file_bytes = DONE.encode("utf-8")
    polled(bot, telegram, document_from(OWNER, "main.go"))
    assert seen_when_the_debrief_began[-2:] == [f"{EN.got_solution} {EN.that_is_all}", "Готовлю разбор, это около минуты."]


def test_in_the_chat_a_coding_task_says_how_to_hand_in_there_and_names_no_local_path(telegram, tmp_path):
    bot = bot_over(telegram, tmp_path, ScriptedTaskModel([answered()]))
    polled(bot, telegram, text_from(OWNER, "/kind coding"), text_from(OWNER, "/task lc-0001"), text_from(OWNER, "/time 12"), text_from(OWNER, "/begin"))
    assert telegram.texts()[-1] == (
        "Заготовка — в файле ниже.\n\n"
        "Время: 12 мин. Сдать код: /submit и код одним сообщением или файл документом. Закончить: /end."
    )
    polled(bot, telegram, text_from(OWNER, "/end"), text_from(OWNER, "/answer"))
    assert telegram.texts()[-1].startswith("Решение из записи: «Sum of a slice» (lc-0001)") and "Файлы:" not in telegram.texts()[-1]
    assert not any(str(tmp_path) in text for text in telegram.texts())


def test_in_the_chat_a_design_task_says_how_to_hand_in_there_and_names_no_local_path(telegram, tmp_path):
    bot = bot_over(telegram, tmp_path, ScriptedTaskModel([]))
    polled(bot, telegram, text_from(OWNER, "/kind sysdesign"), text_from(OWNER, "/time 20"), text_from(OWNER, "/begin"))
    assert telegram.texts()[-1].endswith(
        "Схемы из записи и заготовка design.drawio — в файлах ниже.\n\n"
        "Время: 20 мин. Свою схему можно сдать в любой момент: документом (design.drawio со страницей «Моё решение» или .mmd) "
        "или /submit и описание словами. Закончить: /end."
    )
    polled(bot, telegram, text_from(OWNER, "/end"), text_from(OWNER, "/answer"))
    assert not any(str(tmp_path) in text for text in telegram.texts())

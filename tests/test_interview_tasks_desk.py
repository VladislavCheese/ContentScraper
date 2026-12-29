from test_interview_support import Clock, ScriptedInterviewer, desk_over, everything_covered, map_card, moving_on, texts
from test_interview_tasks_support import GENERATED_AT, SECRET_OUTLINE, Renderer, ScriptedTaskModel, answered, asks, lockers, reading, summing

from content_scraper.interview.desk import FILES_ONLY_IN_A_TASK
from content_scraper.interview.taskphrases import TASK_PHRASES
from content_scraper.tasks.contract import save_tasks

EN = TASK_PHRASES["en"]


class BothModels(ScriptedInterviewer, ScriptedTaskModel):
    def __init__(self, task_turns, card_turns=()):
        ScriptedInterviewer.__init__(self, card_turns, everything_covered)
        self.cards_asked_about = self.turn_requests
        ScriptedTaskModel.__init__(self, task_turns)


def desk_with_tasks(tmp_path, model, tasks=None, clock=None, render=None):
    bank = [summing(), reading(), lockers()] if tasks is None else tasks
    home = tmp_path / "tasks"
    home.mkdir(exist_ok=True)
    save_tasks(home / "tasks.json", tuple(task for task in bank if task.id.startswith("lc-")), tuple(task for task in bank if task.id.startswith("sd-")), GENERATED_AT)
    return desk_over(tmp_path, [map_card(id="q-0001")], model, clock, render=render if render is not None else Renderer())


def said(desk, *lines) -> list[str]:
    return [text for line in lines for text in texts(desk.handle(line))]


def test_live_coding_is_a_kind_of_its_own_with_its_own_settings(tmp_path):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([]))
    assert said(desk, "/kind coding", "/form read", "/code go", "/time 12")[-1] == (
        "Настройки: live coding по задачам из записей; задача: любая; вид: read; язык кода: go; время: 12 мин; голос: off"
    )
    opening = said(desk, "/begin")
    assert opening[0].endswith("Подходящих задач: 1.")
    assert opening[1] == reading().statement
    assert "Время: 12 мин." in opening[-1]


def test_a_task_is_named_solved_by_voice_and_debriefed_through_the_desk(tmp_path):
    model = ScriptedTaskModel([asks(0), answered()])
    desk = desk_with_tasks(tmp_path, model)
    said(desk, "/kind coding", "/task lc-0002", "/begin")
    assert desk.listening().language == "en"
    assert "sum(nil)" in desk.listening().hint
    assert texts(desk.handle("Any packages allowed?", spoken=True)) == ["Распознано: Any packages allowed?", "No third-party packages."]
    ending = texts(desk.handle("It prints zero.", spoken=True))
    assert ending[:2] == ["Распознано: It prints zero.", EN.that_is_all]
    assert "Разбор задачи «Sum of a slice» (lc-0002)" in ending[-1]
    assert desk.listening() is None
    assert "Разбор задачи" in said(desk, "/report")[-1]
    assert SECRET_OUTLINE in said(desk, "/answer")[-1]


def test_code_is_handed_in_with_a_command_and_files_are_taken_only_during_a_task(tmp_path):
    model = ScriptedTaskModel([])
    desk = desk_with_tasks(tmp_path, model, tasks=[summing().model_copy(update={"follow_ups": ()})])
    assert texts(desk.hand_in("main.go", b"package main\n")) == [FILES_ONLY_IN_A_TASK]
    assert "задача не идёт" in said(desk, "/submit")[0]
    said(desk, "/kind coding", "/begin")
    assert "Не принято" in texts(desk.hand_in("photo.jpg", b"\xff\xd8\xff"))[0]
    ending = texts(desk.hand_in("main.go", b"package main\n\nfunc main() {}\n"))
    assert ending[0] == f"{EN.got_solution} {EN.that_is_all}"
    assert "Сдача 1: main.go." in ending[-1]


def test_nothing_else_starts_while_a_task_is_on_and_the_task_ends_on_request(tmp_path):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([]))
    said(desk, "/kind sysdesign", "/begin")
    busy = "Идёт задача. Сначала закончи её: /end."
    assert said(desk, "/study", "/kind technical", "/task lc-0001", "/begin", "/report", "/queue") == [busy] * 6
    assert said(desk, "/skip") == ["В задаче пропускать нечего. Закончить её: /end."]
    ending = said(desk, "/end")
    assert ending[0] == EN.that_is_all
    assert "Разбор задачи «A parcel locker network» (sd-0001)" in ending[-1]


def test_a_design_task_lists_its_cards_to_study_and_writes_nothing_into_the_study_plan(tmp_path):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([answered(covered=(0, 1))]))
    said(desk, "/kind sysdesign", "/begin")
    report = texts(desk.handle("Everything is covered.", spoken=True))[-1]
    assert "- q-0001 — How is a map implemented in Go?" in report
    assert not (tmp_path / "study").exists()


def test_a_task_goes_on_after_the_desk_restarts(tmp_path):
    desk_one = desk_with_tasks(tmp_path, ScriptedTaskModel([]))
    said(desk_one, "/kind coding", "/task lc-0002", "/begin")
    desk_two = desk_with_tasks(tmp_path, ScriptedTaskModel([answered()]))
    assert "Идёт задача." in said(desk_two, "/start")[0]
    assert texts(desk_two.handle("It prints zero.", spoken=False))[0] == EN.that_is_all


def test_a_wrong_choice_or_a_missing_bank_is_said_plainly(tmp_path):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([]))
    assert said(desk, "/kind coding", "/form fix", "/begin")[-1] == "В банке нет задач под эти настройки. Поменяй /task, /form или /code."
    assert said(desk, "/form any", "/task sd-0001")[-1] == "Задача sd-0001 — не с кодом. С кодом: lc-0001, lc-0002."
    assert said(desk, "/form essay")[0].startswith("Вид задачи с кодом: implement, read, fix, review или any.")
    assert said(desk, "/task any")[-1].startswith("Настройки: live coding по задачам из записей; задача: любая")
    (tmp_path / "tasks" / "tasks.json").unlink()
    assert said(desk, "/begin") == ["Банка задач нет: его собирает python -m content_scraper.tasks rebuild."]


def test_the_report_and_the_answer_follow_whichever_finished_last(tmp_path):
    clock = Clock()
    model = BothModels([answered()], [moving_on(None, covered=(0, 1, 2))])
    desk = desk_with_tasks(tmp_path, model, clock=clock)
    said(desk, "/kind coding", "/task lc-0002", "/begin")
    list(desk.handle("It prints zero."))
    assert "Разбор задачи" in said(desk, "/report")[-1]
    clock.advance(5)
    said(desk, "/kind technical", "/language en", "/length 1", "/begin")
    list(desk.handle("A hash table with buckets of eight entries."))
    assert "Разбор задачи" not in said(desk, "/report")[0]
    assert "Укажи номер вопроса" in said(desk, "/answer")[0]


def test_a_change_of_kind_drops_the_choice_of_a_task_of_the_other_kind_and_says_so(tmp_path):
    desk = desk_with_tasks(tmp_path, ScriptedTaskModel([]))
    said(desk, "/kind coding", "/task lc-0001")
    assert said(desk, "/kind coding") == ["Настройки: live coding по задачам из записей; задача: lc-0001; вид: любой; язык кода: любой; время: как в записи; голос: off"]
    changed = said(desk, "/kind sysdesign")
    assert changed[0] == "Задача lc-0001 — не по system design, её выбор сброшен: /task — выбрать другую."
    assert "задача: любая" in changed[1]
    assert said(desk, "/begin")[0].endswith("Подходящих задач: 1.")

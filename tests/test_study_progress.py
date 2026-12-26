import pytest
from test_study_support import MORNING, Study, card

from content_scraper.cards import Verification
from content_scraper.study import report
from content_scraper.study.progress import progress

CARDS = [
    card("go-1", subtopic="map", question="How is a map built?"),
    card("go-2", subtopic="map", question="Is a map safe?"),
    card("go-3", subtopic="slice", question="What is a slice?"),
    card("go-4", subtopic="slice", question="What does append do?", verification=Verification.DISPUTED),
    card("db-1", topic="Databases", subtopic="index", question="What is a B-tree?"),
]


def _studied(tmp_path) -> Study:
    study = Study(tmp_path / "study", CARDS)
    study.choose("Go")
    study.state.set_new_per_day(2)
    study.engine.start()
    study.engine.reply("retold")
    study.engine.reply("+-")
    study.engine.reply("++")
    return study


def test_progress_counts_stages_due_cards_and_recall_per_topic(tmp_path):
    study = _studied(tmp_path)
    study.clock.advance(minutes=10)

    databases, go = progress(CARDS, study.state.all(), study.state.reviews(), study.clock())

    assert (go.topic, go.new, go.learning, go.in_review, go.due, go.held) == ("Go", 1, 2, 0, 2, 1)
    assert go.recalled == pytest.approx(3 / 4)
    assert [(weak.card_id, weak.recalled) for weak in go.weakest] == [("go-1", 0.5)]
    assert (databases.new, databases.learning, databases.due, databases.recalled, databases.weakest) == (1, 0, 0, None, ())


def test_recall_looks_only_at_the_last_two_weeks(tmp_path):
    study = _studied(tmp_path)
    study.clock.advance(days=15)

    _, go = progress(CARDS, study.state.all(), study.state.reviews(), study.clock())

    assert go.recalled is None and go.weakest == ()
    assert go.due == 2


def test_a_lapsed_card_counts_as_weak_even_after_full_answers(tmp_path):
    study = Study(tmp_path / "study", CARDS[:1])
    study.choose("Go")
    study.engine.start()
    study.engine.reply("retold")
    study.engine.reply("++")
    study.clock.advance(minutes=10)
    study.engine.start()
    study.engine.reply("++")
    study.clock.advance(days=3)
    study.engine.start()
    study.engine.reply("--")
    study.engine.reply("/stop")

    (go,) = progress(CARDS[:1], study.state.all(), study.state.reviews(), study.clock())

    assert [(weak.card_id, weak.lapses) for weak in go.weakest] == [("go-1", 1)]
    assert go.recalled == pytest.approx(4 / 6)


def test_the_reports_name_what_the_owner_asked_to_see(tmp_path):
    study = _studied(tmp_path)
    study.clock.advance(minutes=10)

    table = report.progress_table(progress(CARDS, study.state.all(), study.state.reviews(), study.clock()))
    queue = report.queue(study.engine.plan(), study.engine.new_left_today(), 2, study.lessons, study.clock(), MORNING.tzinfo)
    topics = report.topics_list(CARDS, study.state.all(), study.state.chosen_topics())

    assert "Go: новых 1, учу 2, в повторении 0, пора повторить 2, придержано 1, вспомнено пунктов за две недели 75%" in table
    assert "слабая: 50%, провалов 0: How is a map built?" in table
    assert "Повторений на сейчас: 2." in queue
    assert "Новых сегодня можно ещё: 0 из 2." in queue
    assert "[x] 2. Go: карточек 4, новых 2" in topics
    assert "[ ] 1. Databases: карточек 1, новых 1" in topics
    assert "    [x] slice: карточек 2, новых 2" in topics


def test_the_queue_lists_the_new_subtopics_that_fit_today(tmp_path):
    study = Study(tmp_path / "study", CARDS)
    study.choose("Go", "Databases")
    study.state.set_new_per_day(3)

    queue = report.queue(study.engine.plan(), study.engine.new_left_today(), 3, study.lessons, study.clock(), MORNING.tzinfo)

    assert queue.count("новое:") == 2
    assert "Всего новых карточек в выбранных темах: 4." in queue
    assert "урок готов для 0" in queue


def test_the_sync_summary_names_every_kind_of_change(tmp_path):
    study = Study(tmp_path / "study", CARDS)

    assert report.sync_summary(study.engine.synced, len(CARDS)) == "В базе карточек: 5, новых: 5, спорных, придержаны до разбора: 1."
    assert report.sync_summary(study.engine_for(CARDS[:2]).synced, 2) == "В базе карточек: 2, исчезли из базы и отложены: 3."


def test_a_weak_card_with_a_long_question_takes_one_short_line(tmp_path):
    long_question = "What does this print and why, " + "really " * 20 + "?\n\n```go\nfmt.Println(1)\n```"
    cards = [card("go-1", question=long_question)]
    study = Study(tmp_path / "study", cards)
    study.choose("Go")
    study.engine.start()
    study.engine.reply("retold")
    study.engine.reply("+-")

    table = report.progress_table(progress(cards, study.state.all(), study.state.reviews(), study.clock()))

    (weak_line,) = [line for line in table.splitlines() if "слабая" in line]
    assert weak_line.endswith("…") and "fmt.Println" not in table
    assert len(table.splitlines()) == 2

from datetime import timedelta

import pytest
from fsrs import Rating
from test_study_support import MORNING, Study, card

from content_scraper.cards import CardKind, fingerprint
from content_scraper.study.engine import LESSON_CARDS, NoTopicsChosen, Waiting
from content_scraper.study.state import Stage, Step
from content_scraper.study.tutor import TutorError

MAP_CARDS = [
    card("map-1", question="How is a map built?", answer="Buckets of eight slots.", key_points=("buckets", "grows by doubling"), asked=3),
    card("map-2", question="Is a map safe for concurrent writes?", answer="No, it panics.", key_points=("not safe", "fatal error"), asked=1),
]
STORY_CARD = card(
    "soft-1",
    topic="Behavioural",
    subtopic="conflict",
    kind=CardKind.BEHAVIOURAL,
    question="Tell me about a conflict with a colleague.",
    answer="Somebody else's story about a code review argument.",
    key_points=("names the disagreement", "own actions", "measurable result"),
    common_mistake="Blaming the colleague.",
)


def _study(tmp_path, cards, *topics) -> Study:
    study = Study(tmp_path / "study", cards)
    study.choose(*(topics or sorted({member.topic for member in cards})))
    return study


def _text(turn) -> str:
    return "\n\n".join(turn.messages)


def _teach(study: Study, answers: list[str]):
    turn = study.engine.start()
    assert turn.waiting is Waiting.RETELLING
    turn = study.engine.reply("my retelling")
    for answer in answers:
        assert turn.waiting is Waiting.ANSWER
        turn = study.engine.reply(answer)
    return turn


def test_a_session_without_chosen_topics_does_not_start(tmp_path):
    study = Study(tmp_path / "study", MAP_CARDS)

    with pytest.raises(NoTopicsChosen):
        study.engine.start()


def test_a_new_subtopic_goes_through_lesson_retelling_and_questions_one_by_one(tmp_path):
    study = _study(tmp_path, MAP_CARDS)

    lesson = study.engine.start()

    assert lesson.waiting is Waiting.RETELLING and lesson.card_id is None
    assert "Lesson 1 about map for map-1, map-2." in _text(lesson)
    assert "https://docs.example.test/page" in _text(lesson)
    assert "Buckets of eight slots." not in _text(lesson)
    assert study.tutor.lessons_written == [("map-1", "map-2")]
    assert study.state.get("map-1").stage is Stage.NEW

    first_question = study.engine.reply("a map is a hash table")

    assert study.tutor.retellings == ["a map is a hash table"]
    assert "Feedback on: a map is a hash table" in first_question.messages[0]
    assert "Оценка" not in _text(first_question)
    assert first_question.waiting is Waiting.ANSWER and first_question.card_id == "map-1"
    assert first_question.messages[-1].endswith("How is a map built?")
    assert "buckets" not in first_question.messages[-1] and "Buckets" not in first_question.messages[-1]
    assert study.state.get("map-1").stage is Stage.EXPLAINED
    assert study.state.get("map-2").stage is Stage.EXPLAINED

    second_question = study.engine.reply("+- it has buckets")

    graded = second_question.messages[0]
    assert "Hard" in graded and "1 из 2" in graded
    assert "+ buckets" in graded and "− grows by doubling" in graded
    assert "Buckets of eight slots." in graded
    assert second_question.waiting is Waiting.ANSWER and second_question.card_id == "map-2"
    assert study.state.get("map-1").stage is Stage.LEARNING
    assert study.state.get("map-1").last_grade is Rating.Hard

    end = study.engine.reply("++ no, fatal error")

    assert "Good" in end.messages[0]
    assert end.waiting is None
    assert "Сессия закончена" in end.messages[-1]
    assert study.state.get("map-2").memory.due == MORNING + timedelta(minutes=10)


def test_every_step_is_logged_with_the_answer_and_the_result_per_key_point(tmp_path):
    study = _study(tmp_path, MAP_CARDS)

    _teach(study, ["+- partly", "--! wrong"])

    log = study.state.reviews()
    assert [(entry.card_id, entry.step) for entry in log] == [
        ("map-1", Step.EXPLAIN),
        ("map-2", Step.EXPLAIN),
        ("map-1", Step.QUESTION),
        ("map-2", Step.QUESTION),
    ]
    explained, _, answered, failed = log
    assert explained.answer == "my retelling" and explained.grade is None and explained.key_points == ()
    assert answered.answer == "+- partly"
    assert [(result.point, result.covered) for result in answered.key_points] == [("buckets", True), ("grows by doubling", False)]
    assert answered.grade is Rating.Hard
    assert answered.at == MORNING and answered.source == "study"
    assert answered.fingerprint == fingerprint(MAP_CARDS[0])
    assert failed.grade is Rating.Again and failed.mistakes == ("A wrong statement.",)


def test_a_stored_lesson_is_reused_and_not_written_again(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    first = study.engine.start()
    study.engine.reply("/stop")

    again = study.engine_for(MAP_CARDS).start()

    assert study.tutor.lessons_written == [("map-1", "map-2")]
    assert again.messages == first.messages
    assert study.notices == ["Пишу урок по первоисточникам, это занимает пару минут."]


def test_a_changed_card_gets_a_fresh_lesson_and_the_unchanged_one_keeps_the_old(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    _teach(study, ["++", "++"])
    reworded = card("map-1", question="How is a map built?", answer="A new answer.", key_points=("swiss table",), asked=3)
    study.clock.advance(days=30)

    engine = study.engine_for([reworded, MAP_CARDS[1]])

    assert engine.synced.changed == ("map-1",)
    first = engine.start()
    assert first.waiting is Waiting.ANSWER and first.card_id == "map-2"
    refreshed = engine.reply("++")
    assert refreshed.waiting is Waiting.RETELLING
    assert study.tutor.lessons_written == [("map-1", "map-2"), ("map-1",)]
    assert "Lesson 2 about map for map-1." in _text(refreshed)
    question = engine.reply("retold again")
    assert question.card_id == "map-1"
    engine.reply("+")
    assert not study.state.get("map-1").changed
    assert study.state.get("map-1").fingerprint == fingerprint(reworded)
    assert study.lessons.covering(MAP_CARDS[1]).text == "Lesson 1 about map for map-1, map-2."
    assert study.lessons.covering(reworded).text == "Lesson 2 about map for map-1."
    assert study.lessons.covering(MAP_CARDS[0]).text == "Lesson 1 about map for map-1, map-2."


def test_a_card_added_to_a_taught_subtopic_gets_its_own_lesson(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    _teach(study, ["++", "++"])
    added = card("map-3", question="Why is iteration order random?")
    study.clock.advance(days=1)

    engine = study.engine_for([*MAP_CARDS, added])
    engine.start()
    engine.reply("++")
    lesson = engine.reply("++")

    assert lesson.waiting is Waiting.RETELLING
    assert study.tutor.lessons_written == [("map-1", "map-2"), ("map-3",)]


def test_a_large_subtopic_is_taught_in_lessons_of_a_few_cards(tmp_path):
    cards = [card(f"map-{number}", asked=9 - number) for number in range(LESSON_CARDS + 2)]
    study = _study(tmp_path, cards)
    study.state.set_new_per_day(100)

    turn = _teach(study, ["++"] * LESSON_CARDS)

    assert turn.waiting is Waiting.RETELLING
    assert study.tutor.lessons_written == [
        tuple(f"map-{number}" for number in range(LESSON_CARDS)),
        tuple(f"map-{number}" for number in range(LESSON_CARDS, LESSON_CARDS + 2)),
    ]


def test_the_daily_limit_stops_new_lessons_until_the_next_day_and_can_be_changed(tmp_path):
    cards = [
        card("map-1", subtopic="map", asked=5),
        card("map-2", subtopic="map", asked=5),
        card("slice-1", subtopic="slice", asked=2),
        card("chan-1", subtopic="channel", asked=1),
    ]
    study = _study(tmp_path, cards)
    study.state.set_new_per_day(2)

    end = _teach(study, ["++", "++"])

    assert end.waiting is None
    assert "дневной лимит на сегодня исчерпан" in end.messages[-1]
    assert study.engine.new_left_today() == 0
    assert study.state.get("slice-1").stage is Stage.NEW

    study.state.set_new_per_day(3)
    more = study.engine.start()
    assert more.waiting is Waiting.RETELLING
    assert study.tutor.lessons_written[-1] == ("slice-1",)
    study.engine.reply("retold")
    assert study.engine.reply("++").waiting is None

    study.clock.advance(days=1)
    next_day = study.engine_for(cards)
    assert next_day.new_left_today() == 3
    turn = next_day.start()
    while turn.waiting is Waiting.ANSWER:
        turn = next_day.reply("++")
    assert turn.waiting is Waiting.RETELLING
    assert study.tutor.lessons_written[-1] == ("chan-1",)


def test_a_started_lesson_takes_its_whole_group_past_the_daily_limit(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.state.set_new_per_day(1)

    end = _teach(study, ["++", "++"])

    assert end.waiting is None
    assert study.state.introduced_on(MORNING.date()) == 2
    assert study.engine.new_left_today() == 0


def test_due_reviews_come_before_new_cards_and_without_a_lesson(tmp_path):
    cards = [*MAP_CARDS, card("slice-1", subtopic="slice", asked=1)]
    study = _study(tmp_path, cards)
    study.state.set_new_per_day(2)
    _teach(study, ["++", "++"])
    study.clock.advance(minutes=10)

    review = study.engine.start()

    assert review.waiting is Waiting.ANSWER
    assert len(review.messages) == 1
    assert "Lesson" not in _text(review)
    second = study.engine.reply("++")
    assert second.waiting is Waiting.ANSWER
    assert {review.card_id, second.card_id} == {"map-1", "map-2"}
    study.state.set_new_per_day(3)
    lesson = study.engine.reply("++")
    assert lesson.waiting is Waiting.RETELLING
    assert study.state.get("map-1").stage is Stage.REVIEW


def test_a_second_full_recall_in_review_is_rated_easy(tmp_path):
    study = _study(tmp_path, MAP_CARDS[:1])
    _teach(study, ["++"])
    study.clock.advance(minutes=10)
    study.engine.start()
    study.engine.reply("++")
    assert study.state.get("map-1").stage is Stage.REVIEW
    study.clock.advance(days=3)

    study.engine.start()
    graded = study.engine.reply("++")

    assert "Easy" in graded.messages[0]
    assert study.state.get("map-1").last_grade is Rating.Easy


def test_a_lapse_sends_the_card_back_to_its_stored_lesson(tmp_path):
    study = _study(tmp_path, MAP_CARDS[:1])
    _teach(study, ["++"])
    study.clock.advance(minutes=10)
    study.engine.start()
    study.engine.reply("++")
    study.clock.advance(days=3)

    study.engine.start()
    back = study.engine.reply("-- forgot")

    assert "Again" in back.messages[0]
    assert study.state.get("map-1").lapses == 1
    assert back.waiting is Waiting.RETELLING
    assert "Lesson 1 about map for map-1." in _text(back)
    assert study.tutor.lessons_written == [("map-1",)]
    question = study.engine.reply("retold after the lapse")
    assert question.waiting is Waiting.ANSWER and question.card_id == "map-1"
    end = study.engine.reply("++")
    assert end.waiting is None
    after = study.state.get("map-1")
    assert not after.back_to_lesson and after.stage is Stage.REVIEW and after.lapses == 1


def test_a_card_failed_after_two_lessons_is_set_aside_for_the_session(tmp_path):
    study = _study(tmp_path, MAP_CARDS[:1])

    turn = _teach(study, ["--"])
    assert turn.waiting is Waiting.RETELLING
    turn = study.engine.reply("second retelling")
    end = study.engine.reply("--")

    assert end.waiting is None
    assert "уже дважды проходила урок" in _text(end)
    assert study.state.get("map-1").back_to_lesson
    assert study.engine.start().waiting is Waiting.RETELLING


def test_a_session_stopped_after_the_lesson_resumes_with_the_questions(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("retold")
    stopped = study.engine.reply("/stop")
    assert stopped.waiting is None
    assert "Осталось на сейчас: 2" in _text(stopped)

    resumed = study.engine_for(MAP_CARDS).start()

    assert resumed.waiting is Waiting.ANSWER
    assert "Lesson" not in _text(resumed)


def test_skip_leaves_the_card_for_the_next_session(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("retold")

    skipped = study.engine.reply("/skip")

    assert skipped.card_id == "map-2"
    end = study.engine.reply("++")
    assert end.waiting is None
    assert study.state.get("map-1").stage is Stage.EXPLAINED
    assert study.engine.start().card_id == "map-1"


def test_skipping_a_lesson_sets_its_cards_aside(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()

    end = study.engine.reply("/skip")

    assert end.waiting is None
    assert study.tutor.retellings == []
    assert study.state.get("map-1").stage is Stage.NEW


def test_an_empty_reply_is_asked_again(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()

    turn = study.engine.reply("   ")

    assert turn.waiting is Waiting.RETELLING
    assert study.tutor.retellings == []


def test_a_failed_model_call_changes_nothing_and_the_reply_can_be_repeated(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("retold")
    study.tutor.fail_next = TutorError("the model did not answer")

    with pytest.raises(TutorError):
        study.engine.reply("++")

    assert study.state.get("map-1").stage is Stage.EXPLAINED
    assert study.engine.waiting is Waiting.ANSWER
    assert study.engine.reply("++").card_id == "map-2"
    assert study.state.get("map-1").last_grade is Rating.Good


def test_a_judgement_of_the_wrong_length_is_an_error(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("retold")

    with pytest.raises(TutorError, match="2 key points"):
        study.engine.reply("+++")

    assert study.state.get("map-1").stage is Stage.EXPLAINED


def test_a_reply_outside_a_session_is_an_error(tmp_path):
    study = _study(tmp_path, MAP_CARDS)

    with pytest.raises(RuntimeError, match="start"):
        study.engine.reply("hello")


def test_a_behavioural_card_asks_for_the_owner_story_instead_of_a_lesson(tmp_path):
    study = _study(tmp_path, [STORY_CARD])

    brief = study.engine.start()

    assert brief.waiting is Waiting.STORY and brief.card_id == "soft-1"
    text = _text(brief)
    assert "Tell me about a conflict with a colleague." in text
    assert "- names the disagreement" in text and "- measurable result" in text
    assert "Blaming the colleague." in text
    assert study.tutor.lessons_written == []

    review = study.engine.reply("We argued about a migration and I ran a benchmark. ++-")

    assert review.waiting is Waiting.STORY_REVISION
    assert "− measurable result" in _text(review)
    assert "Оценка" not in _text(review)
    assert study.state.get("soft-1").story == "We argued about a migration and I ran a benchmark. ++-"
    assert study.state.get("soft-1").stage is Stage.EXPLAINED
    assert study.state.get("soft-1").memory is None

    revised = study.engine.reply("We argued, I ran a benchmark, latency fell by 30%. +++")

    assert revised.waiting is Waiting.STORY_REVISION
    assert study.state.get("soft-1").story == "We argued, I ran a benchmark, latency fell by 30%. +++"

    retell = study.engine.reply("Дальше")

    assert retell.waiting is Waiting.RETOLD_STORY
    assert "latency fell" not in _text(retell)

    end = study.engine.reply("I ran a benchmark and it got faster ++-")

    assert study.tutor.retold == [
        ("soft-1", "We argued, I ran a benchmark, latency fell by 30%. +++", "I ran a benchmark and it got faster ++-")
    ]
    assert "Hard" in end.messages[0]
    assert "We argued, I ran a benchmark, latency fell by 30%. +++" in end.messages[0]
    assert study.state.get("soft-1").stage is Stage.LEARNING
    assert [entry.step for entry in study.state.reviews()] == [Step.STORY, Step.STORY, Step.QUESTION]
    assert study.state.introduced_on(MORNING.date()) == 1


def test_a_behavioural_review_checks_the_retelling_against_the_stored_story(tmp_path):
    study = _study(tmp_path, [STORY_CARD])
    study.engine.start()
    study.engine.reply("My story +++")
    study.engine.reply("дальше")
    study.engine.reply("retold +++")
    study.clock.advance(minutes=10)

    review = study.engine.start()

    assert review.waiting is Waiting.RETOLD_STORY
    assert "My story" not in _text(review)
    assert "- names the disagreement" not in _text(review)
    end = study.engine.reply("again from memory +++")
    assert study.tutor.retold[-1] == ("soft-1", "My story +++", "again from memory +++")
    assert end.waiting is None
    assert study.state.get("soft-1").stage is Stage.REVIEW


def test_a_failed_behavioural_card_shows_the_brief_and_the_story_again(tmp_path):
    study = _study(tmp_path, [STORY_CARD])
    study.engine.start()
    study.engine.reply("My story +++")
    study.engine.reply("дальше")

    back = study.engine.reply("no idea ---")

    assert back.waiting is Waiting.STORY_REVISION
    assert "My story +++" in _text(back) and "- own actions" in _text(back)
    assert study.engine.reply("дальше").waiting is Waiting.RETOLD_STORY
    assert study.tutor.stories == [("soft-1", "My story +++")]


def test_technical_and_behavioural_cards_share_one_session(tmp_path):
    study = _study(tmp_path, [STORY_CARD, MAP_CARDS[0]])

    first = study.engine.start()

    assert first.waiting is Waiting.RETELLING
    study.engine.reply("retold")
    story = study.engine.reply("++")
    assert story.waiting is Waiting.STORY and story.card_id == "soft-1"


def test_the_owner_can_rewrite_the_story_before_retelling_it(tmp_path):
    study = _study(tmp_path, [STORY_CARD])
    study.engine.start()
    study.engine.reply("My story ++-")
    study.engine.reply("дальше")
    study.engine.reply("retold ++-")
    study.clock.advance(minutes=10)
    review = study.engine.start()
    assert "/story" in _text(review)

    brief = study.engine.reply("/story")

    assert brief.waiting is Waiting.STORY_REVISION and "My story ++-" in _text(brief)
    study.engine.reply("My better story with a number +++")
    assert study.state.get("soft-1").story == "My better story with a number +++"
    study.engine.reply("дальше")
    end = study.engine.reply("retold with the number +++")
    assert "Good" in end.messages[0]
    assert "Твоя история:\nMy better story with a number +++" in end.messages[0]


def test_the_story_command_means_nothing_on_a_technical_card(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()

    turn = study.engine.reply("/story")

    assert turn.waiting is Waiting.RETELLING
    assert "только на поведенческом" in _text(turn)

import threading
from datetime import UTC, timedelta

import pytest
from fsrs import Rating
from test_study_support import MORNING, ScriptedTutor, Study, card, outline_of

from content_scraper.cards import CardKind, TopicOutline, Verification, fingerprint
from content_scraper.study import record_external_result, report, texts
from content_scraper.study.engine import LESSON_CARDS, SKIP_COMMAND, STOP_COMMAND, NoTopicsChosen, StudyEngine, Waiting
from content_scraper.study.lessons import LessonForm
from content_scraper.study.state import LearnerState, Stage, Step
from content_scraper.study.tutor import Judgement, LessonDraft, TutorError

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
    reworded = card("map-1", question="How is a map built?", answer="A new answer.", key_points=("swiss table", "groups of eight slots"), asked=3)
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
    engine.reply("++")
    assert not study.state.get("map-1").changed
    assert study.state.get("map-1").fingerprint == fingerprint(reworded)
    assert study.lessons.covering(MAP_CARDS[1], LessonForm.LESSON).text == "Lesson 1 about map for map-1, map-2."
    assert study.lessons.covering(reworded, LessonForm.LESSON).text == "Lesson 2 about map for map-1."
    assert study.lessons.covering(MAP_CARDS[0], LessonForm.LESSON).text == "Lesson 1 about map for map-1, map-2."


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


def test_a_large_subtopic_is_taught_in_lessons_of_a_few_cards_of_even_size(tmp_path):
    cards = [card(f"map-{number:02}", asked=30 - number) for number in range(2 * LESSON_CARDS + 1)]
    study = _study(tmp_path, cards)
    study.state.set_new_per_day(100)

    turn = _teach(study, ["++"] * 4)

    assert turn.waiting is Waiting.RETELLING
    assert study.tutor.lessons_written == [
        tuple(f"map-{number:02}" for number in range(4)),
        tuple(f"map-{number:02}" for number in range(4, 8)),
    ]
    assert [(len(step.lesson.covers), step.written) for step in study.engine.prepare_ahead(5)] == [(4, False), (3, True)]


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


def test_a_lesson_introduces_no_more_cards_than_the_daily_limit_leaves(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.state.set_new_per_day(1)

    lesson = study.engine.start()
    assert "после него вопросов: 1" in lesson.messages[0]
    question = study.engine.reply("my retelling")
    assert question.card_id == "map-1"
    end = study.engine.reply("++")

    assert end.waiting is None
    assert study.state.introduced_on(MORNING.date()) == 1
    assert study.engine.new_left_today() == 0
    assert study.state.get("map-2").stage is Stage.NEW

    study.clock.advance(days=1)
    next_day = study.engine_for(MAP_CARDS)
    turn = next_day.start()
    while turn.waiting is Waiting.ANSWER:
        turn = next_day.reply("++")
    assert turn.waiting is Waiting.RETELLING and "после него вопросов: 1" in turn.asks[0]
    assert next_day.reply("my retelling").card_id == "map-2"
    assert study.tutor.lessons_written == [("map-1", "map-2")]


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


BONUS_CARD = card(
    "map-1",
    question="How is a map built?",
    answer="Buckets of eight slots.",
    key_points=("buckets", "grows by doubling"),
    bonus_points=("overflow buckets", "incremental evacuation"),
)


def test_every_must_have_is_good_and_every_bonus_point_on_top_of_them_is_easy(tmp_path):
    study = _study(tmp_path, [BONUS_CARD])
    taught = _teach(study, ["++ | ++"])
    assert "Good" in taught.messages[0] and study.state.get("map-1").last_grade is Rating.Good
    study.clock.advance(minutes=10)

    study.engine.start()
    without_bonus = study.engine.reply("++ | --")

    assert "Good" in without_bonus.messages[0]
    assert "Дополнений сверх обязательного: 0 из 2, оценку они не снижают." in without_bonus.messages[0]
    assert "Что сделало бы ответ сильнее:\n· overflow buckets\n· incremental evacuation" in without_bonus.messages[0]
    assert study.state.get("map-1").stage is Stage.REVIEW
    study.clock.advance(days=3)

    study.engine.start()
    with_one = study.engine.reply("++ | +-")

    assert "Good" in with_one.messages[0]
    assert "Дополнений сверх обязательного: 1 из 2" in with_one.messages[0]
    assert "· incremental evacuation" in with_one.messages[0] and "· overflow buckets" not in with_one.messages[0]
    study.clock.advance(days=30)

    study.engine.start()
    with_all = study.engine.reply("++ | ++")

    assert "Easy" in with_all.messages[0] and "Что сделало бы ответ сильнее" not in with_all.messages[0]
    assert study.state.get("map-1").last_grade is Rating.Easy
    assert [[result.covered for result in entry.bonus_points] for entry in study.state.reviews() if entry.step is Step.QUESTION] == [
        [True, True],
        [False, False],
        [True, False],
        [True, True],
    ]


def test_bonus_points_do_not_save_an_answer_that_misses_a_must_have(tmp_path):
    study = _study(tmp_path, [BONUS_CARD])
    _teach(study, ["++ | --"])
    study.clock.advance(minutes=10)

    study.engine.start()
    graded = study.engine.reply("+- | ++")

    assert "Hard" in graded.messages[0] and "1 из 2" in graded.messages[0]


def test_a_judgement_that_skips_the_bonus_points_is_an_error(tmp_path):
    study = _study(tmp_path, [BONUS_CARD])
    study.engine.start()
    study.engine.reply("my retelling")

    with pytest.raises(TutorError, match="bonus points"):
        study.engine.reply("++ | +")

    assert study.state.get("map-1").stage is Stage.EXPLAINED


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
    study = _study(tmp_path, [STORY_CARD, MAP_CARDS[0]], "Go", "Behavioural")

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


def test_a_turn_says_which_language_the_reply_is_expected_in_and_what_to_hint_to_speech_recognition(tmp_path):
    cards = [
        card("map-1", question="How is a map built?", key_points=("buckets", "doubling"), terms=("bucket", "load factor")),
        card("map-2", question="Is a map safe for concurrent writes?", key_points=("no", "fatal error"), terms=("sync.Map", "bucket")),
    ]
    study = _study(tmp_path, cards)

    lesson = study.engine.start()

    (stored,) = study.lessons.all()
    assert lesson.said == () and len(lesson.asks) == 2
    assert lesson.language == "ru"
    assert lesson.speech_hints == ("bucket", "load factor", "sync.Map", "map")
    assert lesson.lesson_key == stored.key

    question = study.engine.reply("my retelling")

    assert question.said == (question.messages[0],) and question.asks == (question.messages[-1],)
    assert "Feedback on" in question.said[0] and question.asks[0].endswith("How is a map built?")
    assert question.language == "en"
    assert question.speech_hints == ("bucket", "load factor", "map")
    assert question.lesson_key == stored.key

    end = study.engine.reply("++")
    end = study.engine.reply("++")

    assert end.asks == () and end.language is None and end.speech_hints == () and end.lesson_key is None


class NamingTutor(ScriptedTutor):
    def write_lesson(self, topic, subtopic, cards):
        draft = super().write_lesson(topic, subtopic, cards)
        text = "Про `hmap` и `runtime.mapassign`, а ещё `x := 1`, `s`, `Map`, `HMAP` и `load factor`."
        return LessonDraft(text=text, sources=draft.sources, disagreements=())


def test_names_the_lesson_puts_in_backticks_are_hinted_too(tmp_path):
    study = Study(tmp_path / "study", MAP_CARDS, tutor=NamingTutor())
    study.choose("Go")

    lesson = study.engine.start()

    assert lesson.speech_hints == ("map", "hmap", "runtime.mapassign", "load factor")


def test_a_review_question_belongs_to_no_lesson(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    _teach(study, ["++", "++"])
    study.clock.advance(minutes=11)

    review = study.engine.start()

    assert review.waiting is Waiting.ANSWER and review.lesson_key is None and review.language == "en"


def test_a_spoken_reply_is_checked_by_the_tutor_for_speech_and_logged_as_spoken(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()

    study.engine.reply("retold aloud", spoken=True)
    study.engine.reply("++ said aloud", spoken=True)
    study.engine.reply("++ typed")

    assert study.tutor.heard_aloud == ["retold aloud", "++ said aloud"]
    assert study.tutor.answers == [("map-1", "++ said aloud"), ("map-2", "++ typed")]
    spoken = {(entry.card_id, entry.step): entry.spoken for entry in study.state.reviews()}
    assert spoken == {
        ("map-1", Step.EXPLAIN): True,
        ("map-2", Step.EXPLAIN): True,
        ("map-1", Step.QUESTION): True,
        ("map-2", Step.QUESTION): False,
    }


def test_a_session_is_resumed_after_a_restart_at_the_question_it_stopped_on_and_counts_what_came_before(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("my retelling")
    shown = study.engine.reply("+- partly")
    assert shown.card_id == "map-2" and study.engine.unfinished

    again = study.restarted(MAP_CARDS)
    resumed = again.engine.resume()

    assert resumed.said == () and resumed.asks == shown.asks
    assert (resumed.waiting, resumed.card_id, resumed.language, resumed.speech_hints, resumed.lesson_key) == (
        shown.waiting,
        shown.card_id,
        shown.language,
        shown.speech_hints,
        shown.lesson_key,
    )

    end = again.engine.reply("++ all of it")

    assert end.waiting is None and not again.engine.unfinished
    assert "Good 1" in end.messages[-1] and "Hard 1" in end.messages[-1]
    assert again.tutor.lessons_written == [("map-1", "map-2")]
    assert again.engine.resume() is None


def test_a_session_is_resumed_at_the_lesson_without_writing_it_again(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    shown = study.engine.start()

    again = study.restarted(MAP_CARDS)
    resumed = again.engine.resume()

    assert resumed.waiting is Waiting.RETELLING and resumed.asks == shown.asks
    assert again.tutor.lessons_written == [("map-1", "map-2")]
    assert again.engine.reply("my retelling").card_id == "map-1"


def test_a_resumed_session_keeps_what_was_set_aside_and_how_many_lessons_a_card_has_seen(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("my retelling")
    study.engine.reply(SKIP_COMMAND)
    study.engine.reply("-- nothing")
    study.engine.reply("my retelling again")

    again = study.restarted(MAP_CARDS)
    resumed = again.engine.resume()
    end = again.engine.reply("-- nothing again")

    assert resumed.card_id == "map-2"
    assert texts.SET_ASIDE in end.messages and end.waiting is None
    assert "Again 2" in end.messages[-1]


def test_a_behavioural_session_is_resumed_at_the_story_review_and_not_at_the_question(tmp_path):
    study = _study(tmp_path, [STORY_CARD])
    study.engine.start()
    shown = study.engine.reply("We argued about a review and I fixed the build +++")
    assert shown.waiting is Waiting.STORY_REVISION

    again = study.restarted([STORY_CARD])
    resumed = again.engine.resume()

    assert resumed.waiting is Waiting.STORY_REVISION and resumed.asks == shown.asks
    assert again.engine.reply("дальше").waiting is Waiting.RETOLD_STORY


def test_nothing_is_resumed_before_a_session_or_after_it_ended(tmp_path):
    study = _study(tmp_path, MAP_CARDS)

    assert study.engine.resume() is None and not study.engine.unfinished

    study.engine.start()
    study.engine.reply(STOP_COMMAND)

    assert study.restarted(MAP_CARDS).engine.resume() is None


def test_starting_anew_drops_the_unfinished_session(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("my retelling")
    study.engine.reply("-- nothing")
    again = study.restarted(MAP_CARDS)

    again.engine.start()
    end = again.engine.reply(STOP_COMMAND)

    assert "Again" not in end.messages[-1]


def test_a_step_whose_card_changed_meanwhile_is_not_resumed_and_the_session_goes_on(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("my retelling")
    study.engine.reply("++ all")
    reworded = [MAP_CARDS[0], card("map-2", question="Can two goroutines write to a map?", key_points=("no", "fatal error"))]

    again = study.restarted(reworded)
    resumed = again.engine.resume()

    assert resumed.said == (texts.STEP_GONE,)
    assert resumed.waiting is Waiting.RETELLING
    assert again.tutor.lessons_written[-1] == ("map-2",)
    again.engine.reply("my retelling")
    assert "Good 2" in again.engine.reply("++ all").messages[-1]


def test_a_question_answered_elsewhere_meanwhile_is_not_asked_again_on_resume(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.engine.reply("my retelling")
    assert study.engine.reply("++ all").card_id == "map-2"
    study.state.close()
    record_external_result(
        study.directory, MAP_CARDS[1], answer="said at the interview", covered=(True, True), mistakes=(), at=study.clock(), source="interview"
    )

    resumed = Study(study.directory, MAP_CARDS, study.clock, study.tutor).engine.resume()

    assert resumed.said[0] == texts.STEP_GONE and resumed.waiting is None


def test_a_failed_model_call_leaves_the_saved_step_in_place(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    shown = study.engine.reply("my retelling")
    study.tutor.fail_next = TutorError("the model did not answer")
    with pytest.raises(TutorError):
        study.engine.reply("++ all")

    resumed = study.restarted(MAP_CARDS).engine.resume()

    assert resumed.asks == shown.asks and resumed.card_id == "map-1"


def test_a_saved_session_of_another_version_is_an_error(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    study.engine.start()
    study.state.save_session(study.state.saved_session().replace('"version":1', '"version":7'))

    with pytest.raises(ValueError, match="version 7"):
        study.engine.resume()


def test_a_retired_card_named_to_the_engine_hands_its_schedule_over_before_the_session(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    _teach(study, ["++", "++"])
    merged = card("map-merged", question="How is a map built and is it safe?", key_points=("buckets", "not safe"))
    study.state.close()
    state = LearnerState(study.directory)

    engine = StudyEngine(
        [merged],
        state,
        study.lessons,
        study.tutor,
        outline=outline_of([merged]),
        now=study.clock,
        timer=lambda: 0.0,
        zone=UTC,
        notify=study.notices.append,
        retired={"map-1": "map-merged", "map-2": "map-merged"},
    )

    assert engine.synced.handed_over == (("map-1", "map-merged"), ("map-2", "map-merged"))
    assert state.get("map-merged").stage is Stage.LEARNING and state.get("map-merged").changed
    lesson = engine.start()
    assert lesson.waiting is Waiting.RETELLING and study.tutor.lessons_written[-1] == ("map-merged",)
    engine.reply("my retelling")
    assert "Good 1" in engine.reply("++").messages[-1]
    assert len([entry for entry in state.reviews() if entry.card_id == "map-merged"]) == 6


NOTE_OUTLINE = (TopicOutline(topic="Go", subtopics=("map", "slice")),)
MAP_NOTES = [
    card("note-1", question="Что такое bucket?", answer="Мой конспект про bucket.", note="go-page", terms=("bucket",)),
    card("note-2", question="Как растёт map?", answer="Мой конспект про рост.", note="go-page", bonus_points=("evacuation",)),
]


def test_an_owner_note_gets_a_short_refresher_and_then_the_question_without_a_retelling(tmp_path):
    study = _study(tmp_path, MAP_NOTES)

    turn = study.engine.start()

    (stored,) = study.lessons.all()
    assert stored.form is LessonForm.REFRESHER and [covered.card_id for covered in stored.covers] == ["note-1", "note-2"]
    assert study.tutor.refreshers_written == [("note-1", "note-2")] and study.tutor.lessons_written == []
    assert study.notices == [texts.WRITING_REFRESHER]
    assert turn.waiting is Waiting.ANSWER and turn.card_id == "note-1" and turn.lesson_key == stored.key
    assert turn.asks[0].startswith("Справка по твоим заметкам: Go · map (после неё вопросов: 2)")
    assert "Refresher 1 on the notes about map for note-1, note-2." in turn.asks[0]
    assert turn.asks[1].endswith("Что такое bucket?")
    assert study.state.get("note-1").stage is Stage.EXPLAINED and study.state.get("note-2").stage is Stage.EXPLAINED

    second = study.engine.reply("++")

    assert "Good" in second.said[0] and second.card_id == "note-2"
    assert second.asks == (second.messages[-1],) and "Справка" not in second.asks[0]
    assert "Good 2" in study.engine.reply("++ | +").messages[-1]
    assert study.tutor.retellings == []


def test_a_full_answer_straight_after_the_refresher_is_good_and_easy_only_at_a_later_review(tmp_path):
    study = _study(tmp_path, MAP_NOTES[1:])
    study.engine.start()

    assert "Good" in study.engine.reply("++ | +").messages[0]
    study.clock.advance(minutes=10)
    study.engine.start()

    assert "Easy" in study.engine.reply("++ | +").messages[0]


def test_a_refresher_names_where_the_note_disagrees_with_the_source_and_keeps_it_in_the_file(tmp_path):
    study = _study(tmp_path, [card("outdated-1", note="go-page")])

    turn = study.engine.start()

    assert "Где заметки расходятся с первоисточником:\n- Card 1 says eight, the documentation says sixteen." in turn.asks[0]
    assert study.lessons.all()[0].disagreements == ("Card 1 says eight, the documentation says sixteen.",)


def test_interview_cards_of_a_subtopic_are_learnt_before_the_notes_on_it(tmp_path):
    cards = [*MAP_NOTES, MAP_CARDS[0], card("slice-1", subtopic="slice")]
    study = Study(tmp_path / "study", cards, outline=NOTE_OUTLINE)
    study.choose("Go")
    study.state.set_new_per_day(100)

    first = _teach(study, ["++"])

    assert study.tutor.lessons_written == [("map-1",)]
    assert first.card_id == "note-1" and "Справка по твоим заметкам" in first.asks[0]
    study.engine.reply("++")
    lesson = study.engine.reply("++ | +")
    assert lesson.waiting is Waiting.RETELLING and study.tutor.lessons_written[-1] == ("slice-1",)


def test_a_note_that_was_not_recalled_goes_to_a_full_lesson(tmp_path):
    study = _study(tmp_path, MAP_NOTES[:1])
    study.engine.start()

    lesson = study.engine.reply("-- nothing")

    assert lesson.said == ()
    assert "Again" in study.notices[-2] and study.notices[-1] == texts.WRITING_LESSON
    assert lesson.waiting is Waiting.RETELLING and "Урок: Go · map" in lesson.asks[0]
    assert study.tutor.lessons_written == [("note-1",)]
    assert {stored.form for stored in study.lessons.all()} == {LessonForm.REFRESHER, LessonForm.LESSON}
    question = study.engine.reply("my retelling")
    assert question.card_id == "note-1"
    assert "Good 1" in study.engine.reply("++").messages[-1]


def test_notes_of_one_page_are_refreshed_together_and_other_pages_apart(tmp_path):
    cards = [
        card("note-a1", note="first-page", asked=0),
        card("note-b1", note="second-page"),
        card("note-a2", note="first-page"),
    ]
    study = _study(tmp_path, cards)

    list(study.engine.prepare_ahead(5))

    assert study.tutor.refreshers_written == [("note-a1", "note-a2"), ("note-b1",)]


def test_lessons_and_refreshers_are_prepared_ahead_each_for_its_own_cards(tmp_path):
    study = _study(tmp_path, [MAP_CARDS[0], *MAP_NOTES])

    prepared = list(study.engine.prepare_ahead(5))

    assert [(step.lesson.form, [covered.card_id for covered in step.lesson.covers], step.written) for step in prepared] == [
        (LessonForm.LESSON, ["map-1"], True),
        (LessonForm.REFRESHER, ["note-1", "note-2"], True),
    ]
    assert [step.written for step in study.engine.prepare_ahead(5)] == [False, False]
    study.engine.start()
    assert study.notices == []


def test_a_note_the_owner_edited_gets_a_fresh_refresher_and_keeps_its_schedule(tmp_path):
    study = _study(tmp_path, MAP_NOTES[:1])
    study.engine.start()
    study.engine.reply("++")
    scheduled = study.state.get("note-1").memory
    edited = card("note-1", question="Что такое bucket?", answer="Переписанный конспект.", note="go-page", terms=("bucket",))
    study.clock.advance(minutes=10)

    turn = study.engine_for([edited]).start()

    assert study.engine.synced.changed == ("note-1",)
    assert turn.waiting is Waiting.ANSWER and "Refresher 2" in turn.asks[0]
    assert study.state.get("note-1").memory == scheduled
    study.engine.reply("++")
    assert not study.state.get("note-1").changed


def test_a_session_is_resumed_inside_a_refresher_block(tmp_path):
    study = _study(tmp_path, MAP_NOTES)
    shown = study.engine.start()

    again = study.restarted(MAP_NOTES)
    resumed = again.engine.resume()

    assert resumed.asks == shown.asks and resumed.card_id == "note-1"
    assert again.engine.reply("++").card_id == "note-2"
    assert again.tutor.refreshers_written == [("note-1", "note-2")]


def test_a_behavioural_note_is_the_owner_story_already(tmp_path):
    own = card(
        "soft-note",
        topic="Behavioural",
        subtopic="conflict",
        kind=CardKind.BEHAVIOURAL,
        question="Tell me about a conflict.",
        answer="I disagreed about a release and we measured both options.",
        key_points=("own actions", "result"),
        note="soft-page",
    )
    study = _study(tmp_path, [own])

    brief = study.engine.start()

    assert brief.waiting is Waiting.STORY_REVISION
    assert "Твоя история:\nI disagreed about a release and we measured both options." in brief.asks[0]
    assert "Пример чужого ответа" not in brief.asks[0] and "В заметке сейчас" not in brief.asks[0]
    assert study.state.get("soft-note").story == "I disagreed about a release and we measured both options."
    assert study.engine.reply("дальше").waiting is Waiting.RETOLD_STORY
    assert "Good" in study.engine.reply("I disagreed and we measured ++").messages[0]
    assert study.tutor.stories == []


def test_a_behavioural_note_edited_later_is_shown_next_to_the_stored_story(tmp_path):
    asked = "Tell me about a failure."
    own = card("soft-note", topic="Behavioural", kind=CardKind.BEHAVIOURAL, question=asked, answer="The first wording.", note="soft-page")
    study = _study(tmp_path, [own])
    study.engine.start()
    study.engine.reply("дальше")
    study.engine.reply("retold ++")
    edited = card("soft-note", topic="Behavioural", kind=CardKind.BEHAVIOURAL, question=asked, answer="The second wording.", note="soft-page")
    study.clock.advance(minutes=10)

    brief = study.engine_for([edited]).start()

    assert brief.waiting is Waiting.STORY_REVISION
    assert "Твоя история:\nThe first wording." in brief.asks[0] and "В заметке сейчас:\nThe second wording." in brief.asks[0]


def test_a_story_review_names_what_would_make_the_story_stronger_and_leaves_no_gap_for_an_empty_comment():
    asked = card(
        "soft-9",
        kind=CardKind.BEHAVIOURAL,
        question="Describe a situation where a release went wrong.",
        key_points=("own actions", "result"),
        bonus_points=("a number", "what was learnt"),
    )

    review = texts.story_review(asked, Judgement(covered=(True, False), mistakes=(), comment="", bonus=(True, False)))

    assert "+ own actions\n− result" in review
    assert "Что сделало бы историю сильнее:\n· what was learnt" in review and "a number" not in review
    assert "\n\n\n" not in review


def test_an_owner_story_marked_as_nothing_to_check_is_taught_and_a_disputed_card_is_not(tmp_path):
    own = card(
        "soft-own",
        topic="Behavioural",
        kind=CardKind.BEHAVIOURAL,
        question="Why are you looking for a job?",
        answer="I want to own a service end to end.",
        note="soft-page",
        verification=Verification.NOT_APPLICABLE,
    )
    doubted = card("soft-doubted", topic="Behavioural", kind=CardKind.BEHAVIOURAL, note="soft-page", verification=Verification.DISPUTED)
    study = _study(tmp_path, [doubted, own])

    brief = study.engine.start()

    assert study.engine.synced.held == ("soft-doubted",)
    assert brief.card_id == "soft-own" and brief.waiting is Waiting.STORY_REVISION
    assert "Твой ответ:\nI want to own a service end to end." in brief.asks[0]
    study.engine.reply("дальше")
    assert study.engine.reply("to own a service ++").waiting is None


CORRECTED_NOTE = card(
    "note-fixed",
    question="Сколько слотов в bucket?",
    answer="Восемь в классической реализации, в новых версиях устройство другое.",
    note="go-page",
    verification=Verification.CORRECTED,
    verification_note="В заметке сказано, что слотов всегда восемь; по документации это верно только для старой реализации.",
)


def test_a_refresher_says_what_in_the_owner_note_differs_from_the_source_with_the_sources_and_the_link_to_the_note(tmp_path):
    study = _study(tmp_path, [CORRECTED_NOTE, card("note-right", note="go-page")])

    turn = study.engine.start()

    shown = turn.asks[0]
    assert "В карточках это уже исправлено, ответы проверяются по исправленному, а в Notion заметка осталась прежней:" in shown
    assert (
        "- В заметке сказано, что слотов всегда восемь; по документации это верно только для старой реализации.\n"
        "  Источники: https://docs.example.test/page\n"
        "  Поправить в Notion: https://notes.example.test/go-page#note-fixed"
    ) in shown
    assert shown.count("Поправить в Notion") == 1
    assert study.tutor.refreshers_written == [("note-fixed", "note-right")]

    graded = study.engine.reply("+-")

    assert study.tutor.answers == [("note-fixed", "+-")]
    assert "Эталонный ответ:\nВосемь в классической реализации, в новых версиях устройство другое." in graded.said[0]
    assert "При проверке по первоисточникам исправлено: В заметке сказано, что слотов всегда восемь" in graded.said[0]
    assert "Поправить в Notion: https://notes.example.test/go-page#note-fixed" in graded.said[0]


def test_a_lesson_names_in_one_line_what_is_commonly_said_wrong_about_a_corrected_interview_card(tmp_path):
    fixed = card("map-fixed", verification=Verification.CORRECTED, verification_note="The card said a stack starts at 2 KB; that is only the minimum.")
    study = _study(tmp_path, [fixed, MAP_CARDS[0]])
    study.state.set_new_per_day(100)

    lesson = study.engine.start()

    shown = lesson.asks[0]
    assert "Что в этих вопросах часто говорят неверно, карточки исправлены по первоисточникам:\n- The card said a stack starts at 2 KB; that is only the minimum." in shown
    assert "Поправить в Notion" not in shown
    assert study.tutor.lessons_written == [("map-1", "map-fixed")]


def test_a_lesson_about_cards_that_were_not_corrected_has_no_such_part(tmp_path):
    study = _study(tmp_path, MAP_CARDS)

    assert "часто говорят неверно" not in study.engine.start().asks[0]


ASKED = card("map-asked", question="How does a map grow?", answer="It doubles and evacuates.", key_points=("doubles", "evacuates"), asked=5)
OWN_NOTE = card("note-own", question="Как растёт map?", answer="Мой конспект про рост map.", note="go-page", same_as="map-asked")


def test_a_note_and_the_interview_card_with_the_same_question_are_learnt_as_one_thing(tmp_path):
    study = _study(tmp_path, [OWN_NOTE, ASKED, MAP_NOTES[0]])
    study.state.set_new_per_day(100)

    lesson = study.engine.start()

    assert [member.id for member in study.engine.cards] == ["map-asked", "note-1"]
    assert study.engine.synced.added == ("map-asked", "note-1") and not study.state.knows("note-own")
    assert lesson.waiting is Waiting.RETELLING and study.tutor.lessons_written == [("map-asked",)]
    assert (
        "Твои заметки по вопросам этого урока:\n\n"
        "К вопросу «How does a map grow?»:\nМой конспект про рост map.\nЗаметка: https://notes.example.test/go-page#note-own"
    ) in lesson.asks[0]
    question = study.engine.reply("my retelling")
    assert question.card_id == "map-asked" and question.asks[0].endswith("How does a map grow?")

    refresher = study.engine.reply("++")

    assert study.tutor.refreshers_written == [("note-1",)] and refresher.card_id == "note-1"
    end = study.engine.reply("++")
    assert end.waiting is None and [asked for asked, _ in study.tutor.answers] == ["map-asked", "note-1"]
    assert "Go: карточек 2, новых 0" in report.topics_list(study.engine.cards, study.state.all(), study.state.chosen_topics())


def test_a_disputed_note_is_not_shown_with_the_lesson_of_its_twin_and_two_notes_of_one_twin_are_both_shown(tmp_path):
    doubted = card("note-doubted", answer="Спорный конспект.", note="go-page", same_as="map-asked", verification=Verification.DISPUTED)
    second = card(
        "note-second",
        answer="Второй конспект.",
        note="other-page",
        same_as="map-asked",
        verification=Verification.CORRECTED,
        verification_note="В заметке рост назван мгновенным.",
    )
    study = _study(tmp_path, [ASKED, OWN_NOTE, doubted, second])

    shown = study.engine.start().asks[0]

    assert "Мой конспект про рост map." in shown and "Второй конспект." in shown and "Спорный конспект." not in shown
    assert "В Notion эта заметка расходится с первоисточником: В заметке рост назван мгновенным." in shown
    assert study.engine.synced.held == ()


def test_a_state_that_studied_the_note_and_its_twin_apart_keeps_the_later_schedule_under_the_twin(tmp_path):
    apart = [ASKED, card("note-own", question="Как растёт map?", answer="Мой конспект про рост map.", note="go-page")]
    study = _study(tmp_path, apart)
    study.state.set_new_per_day(100)
    _teach(study, ["++"])
    study.clock.advance(minutes=5)
    assert "Good" in study.engine.reply("++").said[0]
    later = study.state.get("note-own").memory

    together = study.restarted([ASKED, OWN_NOTE])

    assert together.engine.synced.merged == (("note-own", "map-asked"),)
    assert together.state.get("map-asked").memory == later and not together.state.get("map-asked").changed
    study.clock.advance(minutes=10)
    review = together.engine.start()
    assert review.card_id == "map-asked" and review.waiting is Waiting.ANSWER and "Урок" not in _text(review)
    assert together.engine.reply("++ ").waiting is None


def test_a_behavioural_twin_starts_from_the_owner_note_as_the_story_and_still_shows_the_example(tmp_path):
    asked = card(
        "soft-asked",
        topic="Behavioural",
        kind=CardKind.BEHAVIOURAL,
        question="Why do you want to leave your current job?",
        answer="Somebody else's reasons.",
    )
    own = card(
        "soft-own",
        topic="Behavioural",
        kind=CardKind.BEHAVIOURAL,
        question="Почему ищешь работу?",
        answer="Хочу отвечать за сервис целиком.",
        note="soft-page",
        same_as="soft-asked",
    )
    study = _study(tmp_path, [asked, own])

    brief = study.engine.start()

    assert brief.card_id == "soft-asked" and brief.waiting is Waiting.STORY_REVISION
    assert "Why do you want to leave your current job?" in brief.asks[0]
    assert "Твой ответ:\nХочу отвечать за сервис целиком." in brief.asks[0]
    assert "Пример чужого ответа, не для заучивания:\nSomebody else's reasons." in brief.asks[0]
    assert "В заметке сейчас" not in brief.asks[0]
    assert study.state.get("soft-asked").story == "Хочу отвечать за сервис целиком."
    assert study.tutor.stories == []


def test_a_note_that_names_a_twin_the_engine_does_not_have_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="same_as map-asked is not a card studied on its own"):
        Study(tmp_path / "study", [OWN_NOTE])


def test_preparing_ahead_covers_the_next_steps_of_the_queue_in_the_order_of_the_session(tmp_path):
    cards = [*MAP_NOTES, MAP_CARDS[0], card("slice-1", subtopic="slice"), STORY_CARD]
    study = Study(tmp_path / "study", cards, outline=(*NOTE_OUTLINE, TopicOutline(topic="Behavioural", subtopics=("conflict",))))
    study.choose("Go", "Behavioural")
    study.state.set_new_per_day(1)

    first = list(study.engine.prepare_ahead(2))

    assert [[covered.card_id for covered in step.lesson.covers] for step in first] == [["map-1"], ["note-1", "note-2"]]
    assert study.tutor.lessons_written == [("map-1",)] and study.tutor.refreshers_written == [("note-1", "note-2")]

    again = list(study.engine.prepare_ahead(3))

    assert [step.written for step in again] == [False, False, True]
    assert study.tutor.lessons_written == [("map-1",), ("slice-1",)]
    assert [step.written for step in study.engine.prepare_ahead(10)] == [False, False, False]
    assert study.notices == []


def test_a_prepared_lesson_is_used_while_the_wording_matches_and_written_again_after_a_card_changed(tmp_path):
    study = _study(tmp_path, MAP_CARDS)
    list(study.engine.prepare_ahead(1))

    assert "Lesson 1 about map" in study.engine.start().asks[0]
    assert study.notices == [] and len(study.tutor.lessons_written) == 1

    reworded = card("map-1", question="How is a map built?", answer="A newer layout.", key_points=("buckets", "grows by doubling"), asked=3)
    again = study.restarted([reworded, MAP_CARDS[1]])
    again.engine.start()

    assert again.notices[-1] == texts.WRITING_LESSON and again.tutor.lessons_written[-1] == ("map-1",)


class SlowTutor(ScriptedTutor):
    def __init__(self):
        super().__init__()
        self.began = threading.Event()
        self.may_finish = threading.Event()

    def write_lesson(self, topic, subtopic, cards):
        self.began.set()
        assert self.may_finish.wait(timeout=10)
        return super().write_lesson(topic, subtopic, cards)


def test_a_session_that_needs_a_lesson_another_process_is_writing_waits_for_it_and_pays_nothing(tmp_path):
    slow = SlowTutor()
    asked_to_write = threading.Event()
    shown: list[str] = []

    def prepare() -> None:
        preparing = Study(tmp_path / "study", MAP_CARDS, tutor=slow)
        list(preparing.engine.prepare_ahead(1))
        preparing.state.close()

    def session() -> None:
        study = Study(tmp_path / "study", MAP_CARDS, tutor=waiting_tutor)
        study.notices = NoticeBoard(asked_to_write)
        study.engine_for(MAP_CARDS)
        shown.append(study.engine.start().asks[0])
        study.state.close()

    setup = _study(tmp_path, MAP_CARDS)
    setup.state.close()
    waiting_tutor = ScriptedTutor()
    preparer = threading.Thread(target=prepare)
    learner = threading.Thread(target=session)
    preparer.start()
    assert slow.began.wait(timeout=10)
    learner.start()
    assert asked_to_write.wait(timeout=10)
    slow.may_finish.set()
    preparer.join(timeout=10)
    learner.join(timeout=10)

    assert waiting_tutor.lessons_written == [] and slow.lessons_written == [("map-1", "map-2")]
    assert shown and "Lesson 1 about map for map-1, map-2." in shown[0]
    assert list((tmp_path / "study" / "lessons").glob("*.lock")) == []


class NoticeBoard(list):
    def __init__(self, noticed: threading.Event):
        super().__init__()
        self._noticed = noticed

    def append(self, text):
        super().append(text)
        self._noticed.set()

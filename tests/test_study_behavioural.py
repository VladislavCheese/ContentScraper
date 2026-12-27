import pytest
from test_study_support import card

from content_scraper.cards import CardKind
from content_scraper.study import asks_for_a_past_situation, texts
from content_scraper.study.tutor import Judgement


@pytest.mark.parametrize(
    "question",
    [
        "Tell me about a time when a release went wrong.",
        "Can you describe a situation where you disagreed with a manager?",
        "Tell me about a conflict with a colleague.",
        "Give me an example of a decision you later regretted.",
        "Have you ever missed a deadline?",
        "Has there been a project you did not enjoy?",
        "How did you bring a late project back on track?",
        "Did you run into problems in your last migration?",
        "Приведи пример, когда ты ошибся в оценке сроков.",
        "Был ли у тебя провал на проекте?",
        "Расскажи про конфликт в команде и чем он закончился.",
        "Расскажи про самую сложную задачу,\nкоторую ты делал.",
    ],
)
def test_a_question_about_one_past_episode_is_told_by_its_wording(question):
    assert asks_for_a_past_situation(question)


@pytest.mark.parametrize(
    "question",
    [
        "What do you expect from your next job?",
        "Why do you want to leave your current company?",
        "Do you prefer working alone or in a team?",
        "How do you see your career in five years?",
        "What would you do if a release had to ship with a known defect?",
        "How do you give feedback to other people?",
        "Can you tell me about your experience of leading teams?",
        "Tell me about yourself.",
        "Что для тебя важно в компании?",
        "Почему ищешь работу?",
        "Расскажи о себе",
    ],
)
def test_a_question_about_motives_preferences_plans_or_approach_is_not_a_past_episode(question):
    assert not asks_for_a_past_situation(question)


SITUATION = card("soft-1", kind=CardKind.BEHAVIOURAL, question="Tell me about a time you missed a deadline.")
STANCE = card("soft-2", kind=CardKind.BEHAVIOURAL, question="What do you expect from your next job?")
HARD = Judgement(covered=(True, False), mistakes=("Something about the form.",), comment="")


def test_a_past_episode_is_prompted_as_a_story_with_situation_actions_and_result():
    brief = texts.story_brief(SITUATION, None, ())

    assert "Структура: ситуация, задача, твои действия, результат" in brief
    assert "Напиши свою историю" in brief
    assert "Расскажи свою историю по памяти" in texts.behavioural_question(SITUATION)
    assert "Что не так со структурой:" in texts.story_review(SITUATION, HARD)


def test_a_question_about_motives_is_prompted_for_a_direct_answer_with_reasons_and_something_concrete():
    brief = texts.story_brief(STANCE, None, ())

    assert "прямой ответ в первой же фразе" in brief and "причины" in brief and "примером или фактом" in brief
    assert "Структура: ситуация" not in brief and "истори" not in brief.replace("Историю по схеме", "")
    assert "Напиши свой ответ" in brief
    assert "Твой ответ:\nA written answer." in texts.story_brief(STANCE, "A written answer.", ())
    asked = texts.behavioural_question(STANCE)
    assert "Ответь по памяти" in asked and "истори" not in asked
    review = texts.story_review(STANCE, HARD)
    assert review.startswith("Ответ сохранён.") and "Что не так с формой ответа:" in review
    assert texts.retell_story_now(STANCE).startswith("Теперь ответь по памяти")

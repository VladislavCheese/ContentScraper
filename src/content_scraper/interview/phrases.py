from dataclasses import dataclass


@dataclass(frozen=True)
class Phrases:
    opening: str
    acknowledgements: tuple[str, ...]
    skipped: str
    closing: str
    no_reveal: str
    no_clarification: str
    report_title: str
    verdict: str
    nothing_answered: str
    covered: str
    missed: str
    also_strong: str
    story_difference: str
    grades: dict[str, str]
    common_mistake: str
    delivery: str
    structure_parts: dict[str, str]
    structure_missing: str
    structure_complete: str
    no_concrete_result: str
    lengths: dict[str, str]
    study: str
    nothing_to_study: str
    reference_hint: str
    reference_title: str
    card_changed: str
    card_gone: str
    question_title: str
    your_answer: str
    no_answer_given: str


PHRASES = {
    "ru": Phrases(
        opening="Здравствуйте. Начнём.",
        acknowledgements=("Понял.", "Хорошо.", "Принято.", "Ясно, идём дальше.", "Хорошо, следующий вопрос."),
        skipped="Хорошо, пропускаем.",
        closing="Спасибо, на этом вопросы закончились. Разбор пришлю отдельно.",
        no_reveal="Во время интервью я не подсказываю и не оцениваю. Отвечайте, как считаете нужным, или скажите, что хотите перейти дальше.",
        no_clarification="Добавить к вопросу мне нечего, отвечайте так, как его поняли.",
        report_title="Разбор интервью",
        verdict="Итог",
        nothing_answered="Ни на один вопрос ответа не было, оценивать нечего.",
        covered="+",
        missed="−",
        also_strong="Ещё сильное",
        story_difference="Чем ответ отличается от твоей записанной истории",
        grades={"passed": "ответ засчитан", "partial": "ответ неполный", "failed": "ответ не засчитан", "skipped": "без ответа"},
        common_mistake="Типичная ошибка допущена",
        delivery="Подача",
        structure_parts={"situation": "ситуация", "task": "задача", "action": "действия", "result": "результат"},
        structure_missing="в рассказе не хватает",
        structure_complete="ситуация, задача, действия и результат на месте",
        no_concrete_result="нет конкретного результата",
        lengths={"short": "слишком коротко", "fine": "длина в норме", "long": "слишком длинно"},
        study="Повторить",
        nothing_to_study="Повторять нечего: все ответы засчитаны.",
        reference_hint="Эталонный ответ на вопрос: /answer и его номер.",
        reference_title="Эталонный ответ",
        card_changed="Карточка изменилась после интервью, ниже её текущий текст.",
        card_gone="Этой карточки в базе больше нет.",
        question_title="Вопрос",
        your_answer="Твой ответ, как он распознан",
        no_answer_given="Ответа не было.",
    ),
    "en": Phrases(
        opening="Hello. Let's get started.",
        acknowledgements=("Okay.", "Got it.", "Alright.", "Okay, let's move on.", "Right, next question."),
        skipped="Okay, let's skip that one.",
        closing="Thank you, that's all the questions I had. I'll send the debrief separately.",
        no_reveal="I don't give hints or feedback during the interview. Answer as you see fit, or tell me you'd like to move on.",
        no_clarification="I have nothing to add to the question, answer it the way you understand it.",
        report_title="Interview debrief",
        verdict="Verdict",
        nothing_answered="No question was answered, there is nothing to assess.",
        covered="+",
        missed="−",
        also_strong="Also strong",
        story_difference="How the answer differs from your written story",
        grades={"passed": "answer accepted", "partial": "answer incomplete", "failed": "answer not accepted", "skipped": "no answer"},
        common_mistake="Fell into the common mistake",
        delivery="Delivery",
        structure_parts={"situation": "situation", "task": "task", "action": "action", "result": "result"},
        structure_missing="the story lacks",
        structure_complete="situation, task, action and result are all there",
        no_concrete_result="no concrete result",
        lengths={"short": "too short", "fine": "length is fine", "long": "too long"},
        study="To study",
        nothing_to_study="Nothing to study: every answer was accepted.",
        reference_hint="Reference answer to a question: /answer and its number.",
        reference_title="Reference answer",
        card_changed="The card has changed since the interview, its current text is below.",
        card_gone="This card is no longer in the base.",
        question_title="Question",
        your_answer="Your answer as it was recognised",
        no_answer_given="No answer was given.",
    ),
}

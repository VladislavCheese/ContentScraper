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
    stance_parts: dict[str, str]
    stance_missing: str
    stance_complete: str
    lengths: dict[str, str]
    words_in_the_answer: str
    study: str
    nothing_to_study: str
    reference_hint: str
    reference_title: str
    reference_corrected: str
    corrected: dict[str, str]
    what_was_corrected: str
    checked_on: str
    date_format: str
    sources_title: str
    card_changed: str
    card_gone: str
    question_title: str
    your_answer: str
    no_answer_given: str
    answer_mentions: str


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
        stance_parts={"direct": "прямого ответа на вопрос", "reasons": "своих причин", "concrete": "конкретики"},
        stance_missing="в ответе не хватает",
        stance_complete="отвечено прямо, с причинами и конкретикой",
        lengths={"short": "слишком коротко", "fine": "длина в норме", "long": "слишком длинно"},
        words_in_the_answer="слов в ответе",
        study="Повторить",
        nothing_to_study="Повторять нечего: все ответы засчитаны.",
        reference_hint="Эталонный ответ на вопрос: /answer и его номер.",
        reference_title="Эталонный ответ",
        reference_corrected="Эталон этой карточки исправлен по первоисточникам, что именно: /answer",
        corrected={
            "interview": "Ответ исправлен по первоисточникам: на интервью он звучал иначе.",
            "owner_note": "Ответ исправлен по первоисточникам: в твоей заметке было иначе.",
        },
        what_was_corrected="Что исправлено",
        checked_on="Проверено",
        date_format="%d.%m.%Y",
        sources_title="Первоисточники",
        card_changed="Карточка изменилась после интервью, ниже её текущий текст.",
        card_gone="Этой карточки в базе больше нет.",
        question_title="Вопрос",
        your_answer="Твой ответ, как он распознан",
        no_answer_given="Ответа не было.",
        answer_mentions="В ответе встречаются: {}.",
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
        stance_parts={"direct": "a direct answer to the question", "reasons": "reasons of your own", "concrete": "specifics"},
        stance_missing="the answer lacks",
        stance_complete="direct, with reasons and specifics",
        lengths={"short": "too short", "fine": "length is fine", "long": "too long"},
        words_in_the_answer="words in the answer",
        study="To study",
        nothing_to_study="Nothing to study: every answer was accepted.",
        reference_hint="Reference answer to a question: /answer and its number.",
        reference_title="Reference answer",
        reference_corrected="The reference answer of this card was corrected against primary sources, see what changed: /answer",
        corrected={
            "interview": "The answer was corrected against primary sources: at the interview it was given differently.",
            "owner_note": "The answer was corrected against primary sources: your note said otherwise.",
        },
        what_was_corrected="What was corrected",
        checked_on="Checked on",
        date_format="%Y-%m-%d",
        sources_title="Primary sources",
        card_changed="The card has changed since the interview, its current text is below.",
        card_gone="This card is no longer in the base.",
        question_title="Question",
        your_answer="Your answer as it was recognised",
        no_answer_given="No answer was given.",
        answer_mentions="The answer mentions: {}.",
    ),
}

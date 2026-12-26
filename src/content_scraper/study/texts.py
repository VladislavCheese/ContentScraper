from collections import Counter
from datetime import datetime, tzinfo

from fsrs import Rating

from content_scraper.cards import Card, CardKind
from content_scraper.study.lessons import Lesson
from content_scraper.study.tutor import Judgement

EMPTY_REPLY = "Пустой ответ. Напиши текст, /skip чтобы пропустить или /stop чтобы закончить."
ASK_TO_RETELL = (
    "Теперь закрой урок и перескажи своими словами: что это, зачем оно нужно и где ловушка. "
    "Оценки за пересказ нет, я только назову, чего не хватило."
)
WRITING_LESSON = "Пишу урок по первоисточникам, это занимает пару минут."
HEARING_RETELLING = "Читаю пересказ."
CHECKING_ANSWER = "Проверяю ответ."
STORY_ONLY_ON_BEHAVIOURAL = "Команда /story работает только на поведенческом вопросе."
SKIPPED = "Пропущено до следующей сессии."
RESUMED = "Продолжаю сессию с шага, на котором ты остановился."
STEP_GONE = "Шаг, на котором ты остановился, больше не актуален: карточка с тех пор изменилась или уже проверена. Иду дальше по плану."
SET_ASIDE = "Эта карточка уже дважды проходила урок в этой сессии, вернёмся к ней в следующий раз."

RATING_NAMES = {
    Rating.Again: "Again, не вспомнил",
    Rating.Hard: "Hard, с пробелами",
    Rating.Good: "Good, вспомнил",
    Rating.Easy: "Easy, уверенно второй раз подряд",
}


def lesson(written: Lesson, questions: int) -> str:
    title = written.topic if written.subtopic is None else f"{written.topic} · {written.subtopic}"
    sources = "\n".join(f"- {source.title}: {source.url}" for source in written.sources)
    parts = [f"Урок: {title} (после него вопросов: {questions})", written.text]
    if written.disagreements:
        parts.append("Где урок расходится с карточками:\n" + "\n".join(f"- {line}" for line in written.disagreements))
    parts.append(f"Источники:\n{sources}")
    return "\n\n".join(parts)


def retelling_feedback(feedback: str, questions: int) -> str:
    return f"{feedback}\n\nДальше вопросы по уроку без подсказок: {questions}."


def question(card: Card) -> str:
    return f"Вопрос · {card.topic}\n\n{card.question}"


def behavioural_question(card: Card) -> str:
    return (
        f"Вопрос · {card.topic}\n\n{card.question}\n\n"
        "Расскажи свою историю по памяти, не подглядывая. Чтобы сначала переписать её, отправь /story."
    )


def story_brief(card: Card, story: str | None) -> str:
    parts = [
        f"Поведенческий вопрос · {card.topic}\n\n{card.question}",
        "Сильный ответ содержит:\n" + "\n".join(f"- {point}" for point in card.key_points),
        "Структура: ситуация, задача, твои действия, результат с цифрой или фактом. От первого лица, полторы-две минуты речи.",
    ]
    if card.common_mistake is not None:
        parts.append(f"Частая ошибка: {card.common_mistake}")
    parts.append(f"Пример чужого ответа, не для заучивания:\n{card.answer}")
    if story is None:
        parts.append("Напиши свою историю на языке вопроса. Она сохранится, и дальше я буду сверять с ней твой пересказ.")
    else:
        parts.append(f"Твоя история:\n{story}")
        parts.append("Пришли обновлённую версию или напиши «дальше», чтобы оставить эту.")
    return "\n\n".join(parts)


def story_review(card: Card, judgement: Judgement) -> str:
    parts = ["История сохранена.", _points(card, judgement)]
    if judgement.mistakes:
        parts.append("Что не так со структурой:\n" + "\n".join(f"- {mistake}" for mistake in judgement.mistakes))
    parts.append(judgement.comment)
    parts.append("Пришли исправленную версию или напиши «дальше», чтобы оставить эту.")
    return "\n\n".join(parts)


def retell_story_now(card: Card) -> str:
    return f"Теперь расскажи её по памяти, не подглядывая.\n\n{card.question}"


def graded(
    card: Card,
    judgement: Judgement,
    rating: Rating,
    reference: str,
    due: datetime,
    now: datetime,
    zone: tzinfo,
) -> str:
    covered = sum(judgement.covered)
    parts = [
        f"Оценка: {RATING_NAMES[rating]}. Раскрыто ключевых пунктов: {covered} из {len(judgement.covered)}.",
        _points(card, judgement),
    ]
    behavioural = card.kind is CardKind.BEHAVIOURAL
    if judgement.mistakes:
        title = "Структура и расхождения с твоей историей" if behavioural else "Неточности"
        parts.append(f"{title}:\n" + "\n".join(f"- {mistake}" for mistake in judgement.mistakes))
    if judgement.comment:
        parts.append(judgement.comment)
    parts.append(f"{'Твоя история' if behavioural else 'Эталонный ответ'}:\n{reference}")
    if card.common_mistake is not None:
        parts.append(f"Частая ошибка: {card.common_mistake}")
    parts.append(f"Следующее повторение: {when(due, now, zone)}.")
    return "\n\n".join(parts)


def session_end(
    *,
    grades: Counter[Rating],
    due_now: int,
    new_waiting: int,
    new_left: int,
    next_due: datetime | None,
    now: datetime,
    zone: tzinfo,
) -> str:
    lines = ["Сессия закончена."]
    if grades:
        counted = ", ".join(f"{rating.name} {grades[rating]}" for rating in Rating if grades[rating])
        lines.append(f"Ответов с оценкой: {sum(grades.values())} ({counted}).")
    if due_now:
        lines.append(f"Осталось на сейчас: {due_now}.")
    if new_waiting and new_left == 0:
        lines.append(f"Новых карточек ждёт {new_waiting}, дневной лимит на сегодня исчерпан.")
    if next_due is not None:
        lines.append(f"Ближайшее повторение: {when(next_due, now, zone)}.")
    return "\n".join(lines)


def when(due: datetime, now: datetime, zone: tzinfo) -> str:
    seconds = (due - now).total_seconds()
    if seconds <= 0:
        return "уже пора"
    if seconds < 3600:
        return f"через {max(1, round(seconds / 60))} мин"
    if seconds < 86400:
        return f"через {round(seconds / 3600)} ч"
    local = due.astimezone(zone)
    return f"{local:%d.%m} (через {round(seconds / 86400)} дн.)"


def _points(card: Card, judgement: Judgement) -> str:
    marks = [f"{'+' if covered else '−'} {point}" for point, covered in zip(card.key_points, judgement.covered, strict=True)]
    return "\n".join(marks)

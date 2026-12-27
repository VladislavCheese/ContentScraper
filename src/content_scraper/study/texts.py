from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, tzinfo

from fsrs import Rating

from content_scraper.cards import Card, CardKind, Origin, Verification
from content_scraper.study.behavioural import asks_for_a_past_situation
from content_scraper.study.lessons import Lesson
from content_scraper.study.tutor import Judgement

EMPTY_REPLY = "Пустой ответ. Напиши текст, /skip чтобы пропустить или /stop чтобы закончить."
ASK_TO_RETELL = (
    "Теперь закрой урок и перескажи своими словами: что это, зачем оно нужно и где ловушка. "
    "Оценки за пересказ нет, я только назову, чего не хватило."
)
WRITING_LESSON = "Пишу урок по первоисточникам, это занимает пару минут."
WRITING_REFRESHER = "Сверяю твои заметки с первоисточниками, это занимает около минуты."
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
    Rating.Easy: "Easy, всё обязательное и все дополнения",
}


def lesson(written: Lesson, cards: Sequence[Card], notes: Mapping[str, Sequence[Card]]) -> str:
    title = written.topic if written.subtopic is None else f"{written.topic} · {written.subtopic}"
    added = []
    corrected = [card for card in cards if card.verification is Verification.CORRECTED]
    if corrected:
        lines = [f"- {card.verification_note}{_note_to_fix(card)}" for card in corrected]
        added.append("Что в этих вопросах часто говорят неверно, карточки исправлены по первоисточникам:\n" + "\n".join(lines))
    own = [_own_note(card, note) for card in cards for note in notes.get(card.id, ())]
    if own:
        added.append("Твои заметки по вопросам этого урока:\n\n" + "\n\n".join(own))
    return _taught(f"Урок: {title} (после него вопросов: {len(cards)})", written, added, "Где урок расходится с карточками")


def refresher(written: Lesson, cards: Sequence[Card]) -> str:
    heading = f"Справка по твоим заметкам: {written.topic} · {written.subtopic} (после неё вопросов: {len(cards)})"
    added = []
    corrected = [card for card in cards if card.verification is Verification.CORRECTED]
    if corrected:
        lines = [f"- {card.verification_note}{_checked_against(card)}{_note_to_fix(card)}" for card in corrected]
        added.append(
            "Что в твоих заметках расходится с первоисточником. В карточках это уже исправлено, "
            "ответы проверяются по исправленному, а в Notion заметка осталась прежней:\n" + "\n".join(lines)
        )
    return _taught(heading, written, added, "Где заметки расходятся с первоисточником")


def _checked_against(card: Card) -> str:
    return f"\n  Источники: {'; '.join(card.sources)}" if card.sources else ""


def _note_to_fix(card: Card) -> str:
    return "" if card.note_url is None else f"\n  Поправить в Notion: {card.note_url}"


def _own_note(card: Card, note: Card) -> str:
    lines = [f"К вопросу «{_one_line(card.question)}»:", note.answer]
    if note.verification is Verification.CORRECTED:
        lines.append(f"В Notion эта заметка расходится с первоисточником: {note.verification_note}")
    lines.append(f"Заметка: {note.note_url}")
    return "\n".join(lines)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _taught(heading: str, written: Lesson, added: Sequence[str], disagreements_title: str) -> str:
    sources = "\n".join(f"- {source.title}: {source.url}" for source in written.sources)
    parts = [heading, written.text, *added]
    if written.disagreements:
        parts.append(f"{disagreements_title}:\n" + "\n".join(f"- {line}" for line in written.disagreements))
    parts.append(f"Источники:\n{sources}")
    return "\n\n".join(parts)


def retelling_feedback(feedback: str, questions: int) -> str:
    return f"{feedback}\n\nДальше вопросы по уроку без подсказок: {questions}."


def question(card: Card) -> str:
    return f"Вопрос · {card.topic}\n\n{card.question}"


@dataclass(frozen=True)
class _OwnWords:
    yours: str
    retell: str
    shape: str
    write: str
    saved: str
    stronger: str
    wrong_shape: str
    now_from_memory: str
    differs: str


_STORY = _OwnWords(
    yours="Твоя история",
    retell="Расскажи свою историю по памяти, не подглядывая. Чтобы сначала переписать её, отправь /story.",
    shape="Структура: ситуация, задача, твои действия, результат с цифрой или фактом. От первого лица, полторы-две минуты речи.",
    write="Напиши свою историю на языке вопроса. Она сохранится, и дальше я буду сверять с ней твой пересказ.",
    saved="История сохранена.",
    stronger="Что сделало бы историю сильнее",
    wrong_shape="Что не так со структурой",
    now_from_memory="Теперь расскажи её по памяти, не подглядывая.",
    differs="Структура и расхождения с твоей историей",
)
_STANCE = _OwnWords(
    yours="Твой ответ",
    retell="Ответь по памяти, не подглядывая в свой записанный ответ. Чтобы сначала переписать его, отправь /story.",
    shape=(
        "Форма: прямой ответ в первой же фразе, затем две-три причины, каждая с примером или фактом из твоего опыта. "
        "Историю по схеме «ситуация, действия, результат» здесь не ждут. От первого лица, около минуты речи."
    ),
    write="Напиши свой ответ на языке вопроса. Он сохранится, и дальше я буду сверять с ним то, что ты скажешь по памяти.",
    saved="Ответ сохранён.",
    stronger="Что сделало бы ответ сильнее",
    wrong_shape="Что не так с формой ответа",
    now_from_memory="Теперь ответь по памяти, не подглядывая.",
    differs="Форма ответа и расхождения с записанным",
)


def _own_words(card: Card) -> _OwnWords:
    return _STORY if asks_for_a_past_situation(card.question) else _STANCE


def behavioural_question(card: Card) -> str:
    return f"Вопрос · {card.topic}\n\n{card.question}\n\n{_own_words(card).retell}"


def story_brief(card: Card, story: str | None, notes: Sequence[Card]) -> str:
    words = _own_words(card)
    parts = [
        f"Поведенческий вопрос · {card.topic}\n\n{card.question}",
        "Сильный ответ содержит:\n" + "\n".join(f"- {point}" for point in card.key_points),
        words.shape,
    ]
    if card.common_mistake is not None:
        parts.append(f"Частая ошибка: {card.common_mistake}")
    if card.origin is Origin.INTERVIEW:
        parts.append(f"Пример чужого ответа, не для заучивания:\n{card.answer}")
    if story is None:
        parts.append(words.write)
    else:
        parts.append(f"{words.yours}:\n{story}")
        in_notes = text_of_notes(card, notes)
        if in_notes is not None and story.strip() != in_notes.strip():
            parts.append(f"В заметке сейчас:\n{in_notes}")
        parts.append("Пришли обновлённую версию или напиши «дальше», чтобы оставить эту.")
    return "\n\n".join(parts)


def text_of_notes(card: Card, notes: Sequence[Card]) -> str | None:
    written = [card, *notes] if card.origin is Origin.OWNER_NOTE else list(notes)
    return "\n\n".join(note.answer.strip() for note in written) if written else None


def story_review(card: Card, judgement: Judgement) -> str:
    words = _own_words(card)
    parts = [words.saved, _points(card, judgement)]
    stronger = _stronger(card, judgement)
    if stronger:
        parts.append(f"{words.stronger}:\n" + "\n".join(f"· {point}" for point in stronger))
    if judgement.mistakes:
        parts.append(f"{words.wrong_shape}:\n" + "\n".join(f"- {mistake}" for mistake in judgement.mistakes))
    if judgement.comment:
        parts.append(judgement.comment)
    parts.append("Пришли исправленную версию или напиши «дальше», чтобы оставить эту.")
    return "\n\n".join(parts)


def retell_story_now(card: Card) -> str:
    return f"{_own_words(card).now_from_memory}\n\n{card.question}"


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
    stronger = _stronger(card, judgement)
    if card.bonus_points:
        named = len(card.bonus_points) - len(stronger)
        lines = [f"Дополнений сверх обязательного: {named} из {len(card.bonus_points)}, оценку они не снижают."]
        if stronger:
            lines.append("Что сделало бы ответ сильнее:")
            lines.extend(f"· {point}" for point in stronger)
        parts.append("\n".join(lines))
    behavioural = card.kind is CardKind.BEHAVIOURAL
    if judgement.mistakes:
        title = _own_words(card).differs if behavioural else "Неточности"
        parts.append(f"{title}:\n" + "\n".join(f"- {mistake}" for mistake in judgement.mistakes))
    if judgement.comment:
        parts.append(judgement.comment)
    parts.append(f"{_own_words(card).yours if behavioural else 'Эталонный ответ'}:\n{reference}")
    if card.verification is Verification.CORRECTED:
        parts.append(f"При проверке по первоисточникам исправлено: {card.verification_note}{_note_to_fix(card)}")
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


def _stronger(card: Card, judgement: Judgement) -> list[str]:
    return [point for point, said in zip(card.bonus_points, judgement.bonus, strict=True) if not said]


def _points(card: Card, judgement: Judgement) -> str:
    marks = [f"{'+' if covered else '−'} {point}" for point, covered in zip(card.key_points, judgement.covered, strict=True)]
    return "\n".join(marks)

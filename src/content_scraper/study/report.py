from collections.abc import Mapping, Sequence
from datetime import datetime, tzinfo

from content_scraper.cards import Card, CardKind, Origin
from content_scraper.study.lessons import LessonForm, LessonStore
from content_scraper.study.plan import Group, Plan
from content_scraper.study.progress import TopicProgress
from content_scraper.study.state import CardState, Stage, SyncReport, TopicChoice
from content_scraper.study.texts import when
from content_scraper.study.topics import subtopic_names, topic_names

QUESTION_CHARS = 100


def sync_summary(report: SyncReport, total: int) -> str:
    parts = [f"В базе карточек: {total}"]
    if report.added:
        parts.append(f"новых: {len(report.added)}")
    if report.changed:
        parts.append(f"изменилась формулировка, пойдут на проверку: {len(report.changed)}")
    if report.reactivated:
        parts.append(f"вернулись в базу: {len(report.reactivated)}")
    if report.deactivated:
        parts.append(f"исчезли из базы и отложены: {len(report.deactivated)}")
    if report.handed_over:
        parts.append(f"заменены преемником, расписание перенесено: {len(report.handed_over)}")
    if report.merged:
        parts.append(f"твоих заметок слито с тем же вопросом из собеседований, расписание общее: {len(report.merged)}")
    if report.held:
        parts.append(f"спорных, придержаны до разбора: {len(report.held)}")
    return ", ".join(parts) + "."


def topics_list(cards: Sequence[Card], states: Mapping[str, CardState], choices: Sequence[TopicChoice]) -> str:
    lines = []
    for number, topic in enumerate(topic_names(cards), start=1):
        topic_cards = [card for card in cards if card.topic == topic]
        choice = next((choice for choice in choices if choice.topic == topic), None)
        mark = "[x]" if choice is not None else "[ ]"
        lines.append(f"{mark} {number}. {topic}: {_counts(topic_cards, states)}")
        for subtopic in subtopic_names(cards, topic):
            inside = [card for card in topic_cards if card.subtopic == subtopic]
            chosen = choice is not None and (choice.subtopics is None or subtopic in choice.subtopics)
            lines.append(f"    {'[x]' if chosen else '[ ]'} {subtopic}: {_counts(inside, states)}")
    return "\n".join(lines)


def queue(plan: Plan, new_left: int, new_per_day: int, lessons: LessonStore, now: datetime, zone: tzinfo) -> str:
    relearn = sum(len(group.cards) for group in plan.relearn)
    lines = [
        f"Повторений на сейчас: {len(plan.reviews)}.",
        f"Вернуться к уроку (провал или новая формулировка): {relearn}.",
        f"Новых сегодня можно ещё: {new_left} из {new_per_day}.",
    ]
    for group in plan.relearn:
        lines.append(f"  к уроку: {_group_line(group, lessons)}")
    taken = 0
    for group in plan.new:
        if taken >= new_left:
            break
        lines.append(f"  новое: {_group_line(group, lessons)}")
        taken += len(group.cards)
    waiting = sum(len(group.cards) for group in plan.new)
    lines.append(f"Всего новых карточек в выбранных темах: {waiting}.")
    if plan.next_due is not None:
        lines.append(f"Ближайшее из остальных повторений: {when(plan.next_due, now, zone)}.")
    return "\n".join(lines)


def progress_table(topics: Sequence[TopicProgress]) -> str:
    lines = []
    for topic in topics:
        recalled = "ответов за две недели нет" if topic.recalled is None else f"вспомнено пунктов за две недели {topic.recalled:.0%}"
        held = f", придержано {topic.held}" if topic.held else ""
        lines.append(
            f"{topic.topic}: новых {topic.new}, учу {topic.learning}, в повторении {topic.in_review}, "
            f"пора повторить {topic.due}{held}, {recalled}"
        )
        for weak in topic.weakest:
            lines.append(f"    слабая: {weak.recalled:.0%}, провалов {weak.lapses}: {_one_line(weak.question)}")
    return "\n".join(lines)


def _one_line(question: str) -> str:
    first = question.strip().splitlines()[0]
    return first if len(first) <= QUESTION_CHARS else first[: QUESTION_CHARS - 1] + "…"


def _counts(cards: Sequence[Card], states: Mapping[str, CardState]) -> str:
    new = sum(1 for card in cards if states[card.id].stage is Stage.NEW)
    return f"карточек {len(cards)}, новых {new}"


def _group_line(group: Group, lessons: LessonStore) -> str:
    notes = group.origin is Origin.OWNER_NOTE
    title = f"{group.topic} · {group.subtopic}{', твои заметки' if notes else ''}"
    taught = [card for card in group.cards if card.kind is not CardKind.BEHAVIOURAL]
    if not taught:
        return f"{title}, карточек {len(group.cards)}"
    if notes:
        ready = sum(1 for card in taught if lessons.covering(card, LessonForm.REFRESHER) is not None)
        return f"{title}, карточек {len(group.cards)}, справка готова для {ready}"
    ready = sum(1 for card in taught if lessons.covering(card, LessonForm.LESSON) is not None)
    return f"{title}, карточек {len(group.cards)}, урок готов для {ready}"

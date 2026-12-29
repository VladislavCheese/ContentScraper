from collections.abc import Sequence
from typing import Protocol

from content_scraper.tasks.contract import (
    Arrow,
    Clarification,
    CodingTask,
    DesignTask,
    Diagram,
    Difference,
    Example,
    FollowUp,
    Number,
    RaisedBy,
    Note,
    Place,
    Source,
    Withheld,
)
from content_scraper.tasks.diagram import Page, TextBlock, picture_of

FENCE = "```"


class _Code(Protocol):
    path: str
    language: str
    content: str


class _Text(Protocol):
    what: str
    language: str | None
    content: str


class _DiagramLike(Protocol):
    title: str


class CodingView(Protocol):
    title: str
    statement: str
    constraints: Sequence[str]
    clarifications: Sequence[Clarification]
    starter: Sequence[_Code]
    examples: Sequence[Example]
    follow_ups: Sequence[FollowUp]


class DesignView(Protocol):
    title: str
    statement: str
    functional: Sequence[str]
    non_functional: Sequence[str]
    numbers: Sequence[Number]
    clarifications: Sequence[Clarification]
    supplied_texts: Sequence[_Text]


WITHHELD_TITLE = "Убрано из условия до попытки: выдаёт ответ"
PLACE_NAMES = {
    Place.STATEMENT: "Условие",
    Place.CONSTRAINT: "Ограничение",
    Place.FUNCTIONAL: "Функциональное требование",
    Place.NON_FUNCTIONAL: "Нефункциональное требование",
    Place.CLARIFICATION: "Уточнение",
    Place.FOLLOW_UP: "Продолжение",
    Note.TITLE: "Название",
    Note.EXAMPLE: "Пример",
    Note.NUMBER: "Цифра",
    Note.SUPPLIED_TEXT: "Подпись к тексту",
    Note.DIAGRAM: "Подпись к схеме",
    Note.MISSING: "Чего не хватает",
    Note.UNRECOVERED: "Не восстановлено из записи",
    Note.INFERRED: "Восстановлено по контексту",
    Note.ASSUMPTION: "Допущение проверяющего",
}


def clock(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


def coding_body(task: CodingView) -> str:
    parts = [f"# {task.title}", task.statement]
    parts += _bullets("Ограничения", task.constraints)
    parts += _clarifications(task.clarifications)
    if task.examples:
        parts.append("## Примеры")
        parts += [f"Дано:\n{_fenced(example.given, '')}\nОжидается:\n{_fenced(example.expected, '')}" for example in task.examples]
    if task.starter:
        parts.append("## Стартовый код")
        parts += [f"`{code.path}`\n{_fenced(code.content, code.language)}" for code in task.starter]
    if task.follow_ups:
        parts += _bullets("Продолжение после первого решения", [item.request for item in task.follow_ups])
    return "\n\n".join(parts) + "\n"


def design_body(task: DesignView, diagrams: Sequence[_DiagramLike]) -> str:
    parts = [f"# {task.title}", task.statement]
    parts += _bullets("Функциональные требования", task.functional)
    parts += _bullets("Нефункциональные требования", task.non_functional)
    parts += _bullets("Цифры", [f"{number.what}: {number.value}" for number in task.numbers])
    parts += _clarifications(task.clarifications)
    for text in task.supplied_texts:
        parts.append(f"## Дано: {text.what}\n\n{_fenced(text.content, text.language or '')}")
    if diagrams:
        parts += _bullets("Дано: схемы", [f"{diagram.title} (страница в task.drawio)" for diagram in diagrams])
    return "\n\n".join(parts) + "\n"


def diagram_text(diagram: Diagram) -> str:
    picture = picture_of(diagram)
    captions = {shape.id: shape.caption for shape in picture.shapes}
    frames = {frame.id: frame.caption for frame in picture.frames}
    lines = [f"Схема «{diagram.title}»"]
    lines += [f"- {shape.kind}: {shape.caption}" + (f" (в зоне «{frames[shape.frame]}»)" if shape.frame is not None else "") for shape in picture.shapes]
    arrows = {Arrow.FORWARD: "→", Arrow.BOTH: "↔", Arrow.NONE: "—"}
    lines += [f"- {captions[link.source]} {arrows[link.arrow]} {captions[link.target]}" + (f": {link.caption}" if link.caption else "") for link in picture.links]
    lines += [f"- текст на схеме: {note}" for note in picture.notes]
    return "\n".join(lines)


def withheld_lines(withheld: Sequence[Withheld]) -> list[str]:
    return [f"{PLACE_NAMES[item.place]}: {item.said}" for item in withheld]


def unrecovered_text(items: Sequence[str]) -> str:
    if not items:
        return ""
    return "\n\nИз записи не удалось восстановить:\n" + "\n".join(f"- {item}" for item in items) + "\n"


def source_lines(source: Source) -> str:
    where = " · ".join(part for part in (source.company, str(source.stage) if source.stage else None, f"итог: {source.outcome}") if part)
    return "\n".join(
        [
            f"Источник: [{source.title}]({source.url}) от {source.published_on.isoformat()}",
            f"Отрезок записи: {clock(source.start_seconds)} – {clock(source.end_seconds)}",
            where,
        ]
    )


def coding_task_page(task: CodingTask) -> str:
    return "\n\n".join([coding_body(task).rstrip(), "---", f"`{task.id}` · {task.form} · {task.programming_language}", source_lines(task.source), _state(task)]) + "\n"


def coding_solution_page(task: CodingTask) -> str:
    solution = task.solution
    parts = [f"# Решение: {task.title}", f"`{task.id}`", "## Ожидаемое решение", solution.outline]
    if solution.complexity:
        parts.append(f"Сложность: {solution.complexity}")
    parts += _bullets("Что проверял интервьюер", task.evaluated)
    parts += ["## Как справился кандидат", solution.candidate_progress]
    parts += _bullets("Замечания интервьюера", solution.feedback)
    if solution.final_code:
        parts.append("## Код кандидата в конце")
        parts += [f"`{code.path}`\n{_fenced(code.content, code.language)}" for code in solution.final_code]
    parts += _bullets(WITHHELD_TITLE, withheld_lines(task.withheld))
    parts += _validation(task.validation.screen_against_speech, task)
    return "\n\n".join(parts) + "\n"


def design_task_page(task: DesignTask) -> str:
    return "\n\n".join([design_body(task, task.supplied_diagrams).rstrip(), "---", f"`{task.id}`", source_lines(task.source), _state(task)]) + "\n"


def design_steering_page(task: DesignTask) -> str:
    parts = [f"# Вопросы интервьюера по ходу: {task.title}", f"`{task.id}`. Открывать после своей первой попытки: вопросы идут в том порядке, в каком их задавали."]
    parts += [f"{position}. {item.question}\n   Что проверяется: {item.probes} ({clock(item.at_seconds)})" for position, item in enumerate(task.steering, start=1)]
    if task.phases:
        parts.append("## Как шло обсуждение")
        parts += [f"- {clock(phase.start_seconds)} – {clock(phase.end_seconds)} {phase.name}: {phase.summary}" for phase in task.phases]
    return "\n\n".join(parts) + "\n"


def design_solution_page(task: DesignTask) -> str:
    solution = task.solution
    parts = [f"# Решение: {task.title}", f"`{task.id}`", "## К чему пришёл кандидат", solution.summary]
    parts += _bullets("Решения и доводы", solution.decisions)
    for text in solution.texts:
        parts.append(f"## {text.what}\n\n{_fenced(text.content, text.language or '')}")
    if solution.diagrams:
        parts += _bullets("Схемы кандидата", [f"{diagram.title} (страница в solution.drawio)" for diagram in solution.diagrams])
    parts += _bullets("Что критиковал интервьюер", solution.criticism)
    parts += _bullets("Что проверял интервьюер", task.evaluated)
    parts += ["## Как далеко зашли", solution.candidate_progress]
    parts += _bullets(WITHHELD_TITLE, withheld_lines(task.withheld))
    parts += _validation(task.validation.screen_against_speech, task)
    return "\n\n".join(parts) + "\n"


def design_task_pages(task: DesignTask) -> tuple[Page, ...]:
    blocks = [TextBlock(task.title, _plain_requirements(task), False)]
    blocks += [TextBlock(f"Дано: {text.what}", text.content, True) for text in task.supplied_texts]
    pages = [Page("Задача", tuple(blocks), None)]
    pages += [Page(_page_name("Дано", diagram, position), (), diagram) for position, diagram in enumerate(task.supplied_diagrams, start=1)]
    pages.append(Page("Моё решение", (TextBlock("Моё решение", "Рисуйте здесь. Фигуры со страницы «Дано» можно скопировать сюда.", False),), None))
    return tuple(pages)


def design_solution_pages(task: DesignTask) -> tuple[Page, ...]:
    solution = task.solution
    summary = "\n".join([solution.summary, "", *[f"• {decision}" for decision in solution.decisions]])
    blocks = [TextBlock(f"Решение: {task.title}", summary, False)]
    blocks += [TextBlock(text.what, text.content, True) for text in solution.texts]
    pages = [Page("Решение", tuple(blocks), None)]
    pages += [Page(_page_name("Схема", diagram, position), (), diagram) for position, diagram in enumerate(solution.diagrams, start=1)]
    return tuple(pages)


def _page_name(prefix: str, diagram: Diagram, position: int) -> str:
    return f"{prefix} {position}: {diagram.title}"[:60]


def _plain_requirements(task: DesignTask) -> str:
    lines = [task.statement]
    for title, items in (
        ("Функциональные требования", task.functional),
        ("Нефункциональные требования", task.non_functional),
        ("Цифры", [f"{number.what}: {number.value}" for number in task.numbers]),
    ):
        if items:
            lines += ["", f"{title}:", *[f"• {item}" for item in items]]
    if task.clarifications:
        lines += ["", "Уточнения:", *[f"• {_clarification(item)}" for item in task.clarifications]]
    lines += ["", f"Источник: {task.source.url}", f"Отрезок записи: {clock(task.source.start_seconds)} – {clock(task.source.end_seconds)}"]
    return "\n".join(lines)


def _clarifications(items: Sequence[Clarification]) -> list[str]:
    return _bullets("Уточнения", [_clarification(item) for item in items])


def _clarification(item: Clarification) -> str:
    if item.raised_by is RaisedBy.CANDIDATE:
        return f"Вопрос: {item.question} Ответ: {item.answer}"
    return f"Интервьюер добавил: {item.answer}"


def _bullets(title: str, items: Sequence[str]) -> list[str]:
    if not items:
        return []
    return [f"## {title}", "\n".join(f"- {item}" for item in items)]


def _fenced(content: str, language: str) -> str:
    fence = FENCE
    while fence in content:
        fence += "`"
    return f"{fence}{language.lower()}\n{content.rstrip()}\n{fence}"


def _state(task: CodingTask | DesignTask) -> str:
    inferred = "".join(f"\n- не удалось восстановить из записи: {item}" for item in task.unrecovered)
    inferred += "".join(f"\n- восстановлено по контексту: {item}" for item in task.inferred)
    assumed = task.validation.sufficiency.assumptions
    if assumed:
        inferred += "\n\nВ записи остались без ответа вопросы, которые проверяющему пришлось решить самому:\n" + "\n".join(f"- {item}" for item in assumed)
    if not task.missing:
        return f"Состояние: условие полное.{inferred}"
    return "Состояние: условие неполное. Не хватает:\n" + "\n".join(f"- {item}" for item in task.missing) + inferred


def _validation(differences: Sequence[Difference], task: CodingTask | DesignTask) -> list[str]:
    validation = task.validation
    lines = [f"- Сверка независимым проверяющим: {validation.audit.state}"]
    lines += [f"  - исправлено: {item}" for item in validation.audit.corrections]
    lines += [f"  - замечание отклонено: {item}" for item in validation.audit.disputed]
    if isinstance(task, CodingTask):
        build = validation.build
        lines.append(f"- Сборка стартового кода: {build.state}" + (f" ({build.tool})" if build.tool else ""))
        lines += [f"  - {line}" for line in build.output.splitlines() if line.strip()]
    sufficiency = validation.sufficiency
    lines.append(f"- Хватает ли условия, чтобы решать: {sufficiency.verdict} (просмотров записи: {sufficiency.looks})")
    lines += [f"  - пришлось допустить: {item}" for item in sufficiency.assumptions]
    lines += [f"  - не хватило: {item}" for item in sufficiency.missing]
    lines += [f"- Экран и речь расходятся ({item.about}): на экране {item.on_screen}, в речи {item.in_speech}" for item in differences]
    evidence = [f"- {clock(item.at_seconds)} `{item.frame}`: {item.shows}" for item in task.evidence]
    return ["## Проверка", "\n".join(lines), "## Кадры-подтверждения", "\n".join(evidence)] if evidence else ["## Проверка", "\n".join(lines)]

from collections.abc import Mapping
from pathlib import Path

from content_scraper.interview.engine import ModelBrokeContract
from content_scraper.interview.handin import changed
from content_scraper.interview.taskphrases import TASK_PHRASES
from content_scraper.interview.taskrecords import (
    Numbered,
    Outcome,
    Rubric,
    Section,
    TaskAssessment,
    TaskAssessReply,
    TaskAssessRequest,
    TaskInterviewer,
    TaskSessionState,
)
from content_scraper.interview.tasktexts import Entry, fenced, given_to_the_model, record_of
from content_scraper.tasks.contract import Build, CodingTask, DesignTask
from content_scraper.tasks.files import SOLUTION_DRAWING, SOLUTION_PAGE, STEERING_PAGE, task_directory
from content_scraper.tasks.render import diagram_text, source_lines

Task = CodingTask | DesignTask

SHOWN = ("shown", "partly", "missing")
ANSWERED = ("answered", "partly", "missing")
COVERED = ("covered", "partly", "missing")
CRITICISM = ("avoided", "not reached", "repeated")
NUMBERS = ("used", "changed", "ignored")
UNASKED = "unasked"
ALREADY_GIVEN = "already given"
WORTH_ASKING = "worth asking"
SIGNS = ("+", "±", "−")
CODING_REMARKS = ("delivered", "correctness", "complexity", "edge_cases", "clarifying", "communication")
DESIGN_REMARKS = ("clarifying", "communication")
SECTION_TITLES = {
    "evaluated": "Что проверял интервьюер",
    "follow_ups": "Продолжения после первого решения",
    "phases": "По этапам записи",
    "criticism": "Что критиковали в записи",
    "numbers": "Цифры из условия",
    UNASKED: "Уточнения из записи, о которых ты не спросил",
}
MARK_NAMES = {
    "shown": "показано",
    "answered": "отвечено",
    "covered": "пройдено",
    "partly": "частично",
    "missing": "нет",
    "avoided": "не повторил",
    "not reached": "до этого не дошли",
    "repeated": "повторил ту же ошибку",
    "used": "использована",
    "changed": "взята другая",
    "ignored": "не использована",
}
REMARK_TITLES = {
    "delivered": "Что просили и что сдано",
    "correctness": "Корректность",
    "complexity": "Сложность",
    "edge_cases": "Крайние случаи",
    "clarifying": "Как уточнял условие",
    "communication": "Как объяснял",
}
OUTCOME_NAMES = {Outcome.SOLVED: "задача решена", Outcome.PARTLY: "решена частично", Outcome.NOT_SOLVED: "не решена"}
BUILD_NAMES = {
    Build.BUILDS: "собирается",
    Build.FAILS: "не собирается",
    Build.FRAGMENT: "фрагмент без package, проверен только синтаксис",
    Build.NO_TOOL: "сборку проверить нечем",
    Build.NO_CODE: "кода нет",
}
REACHED_ALONE = "сам"
NEEDED_THE_QUESTION = "после вопроса"
NOT_REACHED = "не дошли"
DECLINED = "сказал, что не знает"


def _numbered(items: tuple[str, ...]) -> tuple[Numbered, ...]:
    return tuple(Numbered(number=number, text=text) for number, text in enumerate(items))


def _sections(named: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...]) -> tuple[Section, ...]:
    return tuple(Section(name=name, title=SECTION_TITLES[name], items=_numbered(items), marks=marks) for name, items, marks in named if items)


def _from_the_recording(task: Task, state: TaskSessionState, asked: bool) -> list[Entry]:
    record = enumerate(record_of(task, TASK_PHRASES[state.language]))
    return [entry for number, entry in record if entry.from_the_recording and (number in state.told) is asked]


def _unasked(task: Task, state: TaskSessionState) -> list[Entry]:
    return _from_the_recording(task, state, asked=False)


def rubric_of(task: Task, state: TaskSessionState) -> Rubric:
    unasked = (UNASKED, tuple(entry.for_model for entry in _unasked(task, state)), (ALREADY_GIVEN, WORTH_ASKING))
    if isinstance(task, CodingTask):
        asked = tuple(item.request for item in task.follow_ups[: state.follow_ups_asked])
        return Rubric(sections=_sections((("evaluated", task.evaluated, SHOWN), ("follow_ups", asked, ANSWERED), unasked)), remarks=CODING_REMARKS)
    phases = tuple(f"{phase.name}: {phase.summary}" for phase in task.phases)
    numbers = tuple(f"{number.what}: {number.value}" for number in task.numbers)
    named = (("phases", phases, COVERED), ("criticism", task.solution.criticism, CRITICISM), ("numbers", numbers, NUMBERS), ("evaluated", task.evaluated, SHOWN), unasked)
    return Rubric(sections=_sections(named), remarks=DESIGN_REMARKS)


def steering_reached(task: DesignTask, state: TaskSessionState) -> tuple[str, ...]:
    return tuple(_reached(number, state) for number in range(len(task.steering)))


def _reached(number: int, state: TaskSessionState) -> str:
    if number in state.steering_prompted:
        return NEEDED_THE_QUESTION
    if number in state.steering_alone:
        return REACHED_ALONE
    if number in state.steering_declined:
        return DECLINED
    return NOT_REACHED


def _reference(task: Task, state: TaskSessionState) -> tuple[str, ...]:
    if isinstance(task, CodingTask):
        solution = task.solution
        return (
            f"Solution outline from the recording: {solution.outline}",
            f"Complexity: {solution.complexity}",
            *(f"Final code in the recording:\n{fenced(code.path, code.content)}" for code in solution.final_code),
            *(f"Feedback given in the recording: {feedback}" for feedback in solution.feedback),
            f"How the recorded candidate did: {solution.candidate_progress}",
        )
    reached = steering_reached(task, state)
    names = {
        REACHED_ALONE: "reached alone",
        NEEDED_THE_QUESTION: "needed the interviewer's question",
        DECLINED: "said they could not answer it, so it was not asked",
        NOT_REACHED: "not reached",
    }
    return (
        f"The recorded final design: {task.solution.summary}",
        *(f"Decision in the recording: {decision}" for decision in task.solution.decisions),
        *(diagram_text(diagram) for diagram in task.solution.diagrams),
        *(f"{text.what}:\n{text.content}" for text in task.solution.texts),
        *(f"Steering question: {item.question} It probed: {item.probes} The candidate: {names[how]}." for item, how in zip(task.steering, reached)),
        f"How the recorded candidate did: {task.solution.candidate_progress}",
    )


def _facts(task: Task, state: TaskSessionState) -> tuple[str, ...]:
    finished = state.finished_at if state.finished_at is not None else state.deadline
    used = round((finished - state.started_at).total_seconds() / 60)
    box = round((state.deadline - state.started_at).total_seconds() / 60)
    facts = [f"Time: {used} of {box} minutes used{', the time ran out' if state.timed_out else ''}."]
    entries = record_of(task, TASK_PHRASES[state.language])
    facts += [f"The candidate asked and was told from the record: {entries[number].for_model}" for number in state.told]
    facts += [f"A question the record does not answer, left to the candidate: {assumption}" for assumption in state.assumptions]
    if isinstance(task, DesignTask):
        return tuple(facts)
    if not state.hand_ins:
        facts.append("No code was handed in.")
    for position, hand_in in enumerate(state.hand_ins, start=1):
        files = ", ".join(file.path for file in changed(hand_in.files, task.starter))
        build = "not built" if hand_in.build is None else f"{hand_in.build.state} ({hand_in.build.tool}) {hand_in.build.output}".strip()
        facts.append(f"Hand-in {position}, after {hand_in.follow_ups_asked} follow-ups: {files}. Build: {build}")
    facts += [f"A follow-up from the recording that was not reached: {item.request}" for item in task.follow_ups[state.follow_ups_asked :]]
    return tuple(facts)


def assess_request(task: Task, state: TaskSessionState, rejected_because: str | None) -> TaskAssessRequest:
    return TaskAssessRequest(
        kind=state.kind,
        form=task.form if isinstance(task, CodingTask) else None,
        language=state.language,
        statement=task.statement,
        given=given_to_the_model(task),
        reference=_reference(task, state),
        facts=_facts(task, state),
        rubric=rubric_of(task, state),
        said=tuple(state.said),
        rejected_because=rejected_because,
    )


def misfit(reply: TaskAssessReply, rubric: Rubric) -> str | None:
    if set(reply.marks) != {section.name for section in rubric.sections}:
        return f"sections {sorted(reply.marks)} instead of {sorted(section.name for section in rubric.sections)}"
    for section in rubric.sections:
        marks = reply.marks[section.name]
        if [mark.number for mark in marks] != [item.number for item in section.items]:
            return f"section {section.name}: marks for {[mark.number for mark in marks]} instead of {[item.number for item in section.items]}"
        strange = sorted({mark.mark for mark in marks} - set(section.marks))
        if strange:
            return f"section {section.name}: marks {strange} instead of one of {list(section.marks)}"
    if set(reply.remarks) != set(rubric.remarks):
        return f"remarks {sorted(reply.remarks)} instead of {sorted(rubric.remarks)}"
    return None


def assess(task: Task, state: TaskSessionState, model: TaskInterviewer) -> TaskAssessment:
    request = assess_request(task, state, None)
    reply = model.task_assess(request)
    problem = misfit(reply, request.rubric)
    if problem is not None:
        reply = model.task_assess(request.model_copy(update={"rejected_because": problem}))
        still = misfit(reply, request.rubric)
        if still is not None:
            raise ModelBrokeContract(f"{problem}; asked again with this reason, and then: {still}")
    return TaskAssessment(session_id=state.session_id, rubric=request.rubric, reply=reply)


def _hand_in_lines(task: CodingTask, state: TaskSessionState) -> list[str]:
    if not state.hand_ins:
        return ["Код не сдан."]
    lines = []
    for position, hand_in in enumerate(state.hand_ins, start=1):
        files = ", ".join(file.path for file in changed(hand_in.files, task.starter))
        if hand_in.build is None:
            lines.append(f"Сдача {position}: {files}. Сборка не проверялась.")
            continue
        lines.append(f"Сдача {position}: {files}. Сборка: {BUILD_NAMES[hand_in.build.state]}.")
        if hand_in.build.output:
            lines.append(hand_in.build.output)
    return lines


def _steering_lines(task: DesignTask, state: TaskSessionState) -> list[str]:
    reached = steering_reached(task, state)
    counts = ", ".join(f"{how}: {reached.count(how)}" for how in (REACHED_ALONE, NEEDED_THE_QUESTION, DECLINED, NOT_REACHED))
    lines = ["", f"Вопросы интервьюера из записи ({counts}):"]
    lines += [f"{how} — {item.question} Проверялось: {item.probes}" for item, how in zip(task.steering, reached)]
    return lines


def render_report(task: Task, state: TaskSessionState, assessment: TaskAssessment, card_questions: Mapping[str, str]) -> str:
    reply = assessment.reply
    finished = state.finished_at if state.finished_at is not None else state.deadline
    used = round((finished - state.started_at).total_seconds() / 60)
    box = round((state.deadline - state.started_at).total_seconds() / 60)
    lines = [
        f"Разбор задачи «{task.title}» ({task.id})",
        f"Итог: {OUTCOME_NAMES[reply.outcome]}. {reply.summary}",
        f"Время: {used} из {box} мин.{' Время вышло.' if state.timed_out else ''}",
    ]
    if isinstance(task, CodingTask):
        lines += _hand_in_lines(task, state)
    for section in assessment.rubric.sections:
        if section.name == UNASKED:
            continue
        lines += ["", f"{section.title}:"]
        for item, mark in zip(section.items, reply.marks[section.name]):
            lines.append(f"{SIGNS[section.marks.index(mark.mark)]} {item.text} — {MARK_NAMES[mark.mark]}. {mark.remark}")
    if isinstance(task, DesignTask):
        lines += _steering_lines(task, state)
    lines.append("")
    lines += [f"{REMARK_TITLES[name]}: {reply.remarks[name]}" for name in assessment.rubric.remarks]
    marked = any(section.name == UNASKED for section in assessment.rubric.sections)
    unasked_marks = reply.marks[UNASKED] if marked else ()
    worth_asking = [entry.in_the_debrief for entry, mark in zip(_unasked(task, state), unasked_marks) if mark.mark == WORTH_ASKING]
    asked = len(_from_the_recording(task, state, asked=True))
    if asked or worth_asking:
        lines += ["", f"Уточнений из записи, которых нет в условии: спрошено {asked} из {asked + len(worth_asking)}."]
    if worth_asking:
        lines += ["В записи было, но ты не спросил:", *[f"- {text}" for text in worth_asking]]
    if state.assumptions:
        lines += ["Допущения, которые остались за тобой:", *[f"- {assumption}" for assumption in state.assumptions]]
    if task.card_ids:
        lines += ["", "Что повторить, карточки по этой задаче:"]
        lines += [f"- {card_id} — {card_questions[card_id]}" if card_id in card_questions else f"- {card_id} — карточки уже нет в базе" for card_id in task.card_ids]
    lines += ["", "Решение из записи и ссылка на неё: /answer"]
    return "\n".join(lines)


def _bullets(title: str, items: tuple[str, ...]) -> list[str]:
    return ["", f"{title}:", *[f"- {item}" for item in items]] if items else []


def render_reference(task: Task, home: Path, named_files: tuple[Path, ...] | None) -> str:
    directory = task_directory(home, task)
    lines = [f"Решение из записи: «{task.title}» ({task.id})", ""]
    if isinstance(task, CodingTask):
        solution = task.solution
        lines.append(solution.outline)
        if solution.complexity is not None:
            lines += ["", f"Сложность: {solution.complexity}"]
        lines += [f"\n{fenced(code.path, code.content)}" for code in solution.final_code]
        lines += _bullets("Что проверял интервьюер", task.evaluated)
        lines += ["", f"Как справился автор записи: {solution.candidate_progress}"]
        lines += _bullets("Обратная связь в записи", solution.feedback)
    else:
        lines.append(task.solution.summary)
        lines += _bullets("Решения и доводы", task.solution.decisions)
        lines += _bullets("Что критиковал интервьюер", task.solution.criticism)
        lines += _bullets("Что проверял интервьюер", task.evaluated)
        lines += ["", f"Как далеко зашёл автор записи: {task.solution.candidate_progress}"]
    lines += ["", source_lines(task.source)]
    if named_files is None:
        if reference_files(task, home):
            lines += ["", "Файлы решения — ниже."]
    else:
        lines += ["", "Файлы:", *[str(path) for path in named_files]]
        if not (directory / SOLUTION_PAGE).exists():
            lines.append(f"Страницы решения нет на диске: {directory / SOLUTION_PAGE}")
    return "\n".join(lines)


def reference_files(task: Task, home: Path) -> tuple[Path, ...]:
    directory = task_directory(home, task)
    names = [SOLUTION_PAGE]
    if isinstance(task, DesignTask):
        names += [SOLUTION_DRAWING, *[f"solution-{position}.mmd" for position in range(1, len(task.solution.diagrams) + 1)], STEERING_PAGE]
    return tuple(directory / name for name in names if (directory / name).exists())

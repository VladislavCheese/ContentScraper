import random
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from content_scraper.interview.engine import ModelBrokeContract, ModelFailed
from content_scraper.interview.handin import (
    NotReadable,
    build_of,
    changed,
    collected,
    diagram_as_text,
    handed,
    lay_out,
)
from content_scraper.interview.hearing import identifiers, names_hint
from content_scraper.interview.plan import LANGUAGES
from content_scraper.interview.records import Listening, Out, Role
from content_scraper.interview.taskdebrief import assess, render_reference, render_report, reference_files
from content_scraper.interview.taskphrases import TASK_PHRASES, TaskPhrases
from content_scraper.interview.taskrecords import (
    HandedFile,
    HandIn,
    Intent,
    Move,
    Numbered,
    Said,
    TaskAssessment,
    TaskInterviewer,
    TaskKind,
    TaskSessionState,
    TaskTurnReply,
    TaskTurnRequest,
)
from content_scraper.interview.taskselection import NoTasks, Task, Wanted, fingerprint, kind_of, matching, pick, task_by_id
from content_scraper.interview.taskstore import TaskStore
from content_scraper.interview.tasktexts import Entry, fenced, given_to_the_candidate, given_to_the_model, record_of
from content_scraper.tasks.contract import TASKS_FILE, CodingForm, CodingTask, DesignTask, TaskFile, load_tasks
from content_scraper.tasks.diagram import Page, TextBlock, drawio, mermaid

TASKS_DIRECTORY = "tasks"
KIND_SHORT = {TaskKind.CODING: "с кодом", TaskKind.SYSDESIGN: "по system design"}
WORK_DIRECTORY = "work"
DESIGN_DRAWING = "design.drawio"
MY_PAGE = "Моё решение"
SHORTEST_BOX = timedelta(minutes=5)
PACE_SLACK = 0.15
WARN_BEFORE = timedelta(minutes=5)
WARN_ONLY_IN_BOXES_FROM = timedelta(minutes=15)
HAND_IN_FORMS = frozenset({CodingForm.IMPLEMENT, CodingForm.FIX})
ASKS = frozenset({Move.STATEMENT, Move.FOLLOW_UP, Move.STEERING})
INLINE_NAMES = {TaskKind.SYSDESIGN: "description.txt"}
INLINE_CODE = "solution{}"
CODE_SUFFIXES = {"go": ".go", "sql": ".sql", "python": ".py"}
MAX_PATH_CHARS = 1000

Render = Callable[[Path, int, Path], None]


class RenderFailed(Exception):
    pass


@dataclass(frozen=True)
class Opened:
    state: TaskSessionState
    task: Task


def _minutes(span: timedelta) -> int:
    return max(1, round(span.total_seconds() / 60))


class TaskRoom:
    def __init__(
        self,
        data_directory: Path,
        store: TaskStore,
        model: TaskInterviewer,
        clock: Callable[[], datetime],
        rng: random.Random,
        new_session_id: Callable[[], str],
        render: Render,
        card_questions: Callable[[], Mapping[str, str]],
    ):
        self._home = data_directory / TASKS_DIRECTORY
        self._work = store.directory / WORK_DIRECTORY
        self._store = store
        self._model = model
        self._clock = clock
        self._rng = rng
        self._new_session_id = new_session_id
        self._render = render
        self._card_questions = card_questions
        self._open: Opened | None = self._resumed()

    def active(self) -> bool:
        return self._open is not None

    def kind(self) -> TaskKind | None:
        return None if self._open is None else self._open.state.kind

    def last_finished_at(self) -> datetime | None:
        last = self._store.last_finished()
        return None if last is None else last[0].finished_at

    def available(self) -> bool:
        return (self._home / TASKS_FILE).exists()

    def on_offer(self, wanted: Wanted) -> tuple[Task, ...]:
        return matching(self._file(), wanted)

    def listening(self) -> Listening | None:
        if self._open is None:
            return None
        state, task = self._open.state, self._open.task
        phrases = TASK_PHRASES[state.language]
        code = task.starter if isinstance(task, CodingTask) else task.supplied_texts
        names = names_hint(name for part in (task.statement, *(item.content for item in code)) for name in identifiers(part))
        ask = self._current_ask(state)
        return Listening(state.language, ask if names is None else f"{ask} {phrases.names_in_the_code.format(names)}")

    def begin(self, wanted: Wanted, minutes: int | None) -> Iterator[Out]:
        task = pick(self._file(), wanted, self._store.last_outcomes(), self._rng)
        if task.language not in LANGUAGES:
            raise NoTasks
        now = self._clock()
        recorded = timedelta(seconds=task.source.end_seconds - task.source.start_seconds)
        box = timedelta(minutes=minutes) if minutes is not None else max(recorded, SHORTEST_BOX)
        session_id = self._new_session_id()
        state = TaskSessionState(
            session_id=session_id,
            kind=kind_of(task),
            task_id=task.id,
            fingerprint=fingerprint(task),
            language=task.language,
            started_at=now,
            deadline=now + box,
            workspace=str(self._work / session_id),
            said=[Said(role=Role.INTERVIEWER, move=Move.STATEMENT, text=task.statement, spoken=False, at=now)],
            told=[],
            assumptions=[],
            follow_ups_asked=0,
            steering_prompted=[],
            steering_alone=[],
            hand_ins=[],
            pace_warned=False,
            timed_out=False,
            finished_at=None,
        )
        self._open = Opened(state, task)
        opening = list(self._opening(state, task, box))
        self._store.save_state(state)
        yield from opening

    def hear(self, text: str, spoken: bool) -> Iterator[Out]:
        state, task = self._opened()
        now = self._clock()
        state.said.append(Said(role=Role.OWNER, move=Move.TALK, text=text, spoken=spoken, at=now))
        if now >= state.deadline:
            yield from self._out_of_time(state, task)
            return
        try:
            reply = self._checked_turn(state, task)
        except ModelFailed:
            state.said.pop()
            raise
        yield from self._react(state, task, reply, now)

    def submit(self, inline: str) -> Iterator[Out]:
        state, task = self._opened()
        phrases = TASK_PHRASES[state.language]
        workspace = Path(state.workspace)
        try:
            if not inline:
                files = collected(workspace) if isinstance(task, CodingTask) else self._drawn(workspace)
            elif "\n" not in inline and len(inline) <= MAX_PATH_CHARS and Path(inline).expanduser().is_file():
                path = Path(inline).expanduser()
                files = (handed(path.name, path.read_bytes()),)
            else:
                files = (HandedFile(path=self._inline_name(task), content=inline),)
        except NotReadable as error:
            yield Out(f"Не принято: {error}")
            return
        if not files:
            yield Out(phrases.nothing_handed_in)
            return
        yield from self.hand_in(files)

    def hand_in(self, files: Sequence[HandedFile]) -> Iterator[Out]:
        state, task = self._opened()
        phrases = TASK_PHRASES[state.language]
        now = self._clock()
        if isinstance(task, DesignTask):
            try:
                texts = [f"{file.path}:\n{diagram_as_text(file)}" for file in files]
            except NotReadable as error:
                yield Out(f"Не принято: {error}")
                return
            state.hand_ins.append(HandIn(at=now, files=tuple(files), build=None, follow_ups_asked=0))
            state.said.append(Said(role=Role.OWNER, move=Move.HAND_IN, text="\n\n".join(texts), spoken=False, at=now))
            yield self._say(state, Move.NOTICE, phrases.got_diagram)
            self._store.save_state(state)
            return
        solution = changed(files, task.starter)
        if not solution:
            yield Out(phrases.nothing_handed_in)
            return
        self._take(state, task, files, now)
        if now >= state.deadline:
            yield from self._out_of_time(state, task)
            return
        yield from self._part_done(state, task, phrases.got_solution)

    def end(self) -> Iterator[Out]:
        state, task = self._opened()
        yield from self._finish(state, task, TASK_PHRASES[state.language].that_is_all)

    def report(self) -> Iterator[Out]:
        last = self._store.last_finished()
        if last is None:
            yield Out("Завершённых задач пока нет.")
            return
        state, assessment = last
        task = task_by_id(self._file()).get(state.task_id)
        if task is None or fingerprint(task) != state.fingerprint:
            yield Out("Задача изменилась после этой попытки, разбор по ней уже не построить.")
            return
        if assessment is None:
            yield from self._debrief(state, task)
            return
        yield Out(render_report(task, state, assessment, self._card_questions()))

    def reference(self) -> Iterator[Out]:
        last = self._store.last_finished()
        if last is None or last[1] is None:
            yield Out("Решение показывается после разбора: /report.")
            return
        task = task_by_id(self._file()).get(last[0].task_id)
        if task is None:
            yield Out("Этой задачи больше нет в банке.")
            return
        files = reference_files(task, self._home)
        yield Out(render_reference(task, self._home, files), files=files, in_the_chat=render_reference(task, self._home, None))

    def kind_of_task(self, task_id: str) -> TaskKind | None:
        task = task_by_id(self._file()).get(task_id)
        return None if task is None else kind_of(task)

    def open_question(self) -> Iterator[Out]:
        state = self._opened()[0]
        asked = next(said for said in reversed(state.said) if said.role is Role.INTERVIEWER and said.move in ASKS)
        yield Out(asked.text, spoken_in=state.language)

    def why_not(self, setting: str, value: str, kind: TaskKind | None) -> str | None:
        tasks = task_by_id(self._file())
        if setting == "task":
            if value not in tasks:
                return f"Задачи {value} в банке нет. Есть: {', '.join(sorted(tasks))}."
            if kind is not None and kind_of(tasks[value]) is not kind:
                same_kind = sorted(task_id for task_id, task in tasks.items() if kind_of(task) is kind)
                return f"Задача {value} — не {KIND_SHORT[kind]}. {KIND_SHORT[kind].capitalize()}: {', '.join(same_kind)}."
        if setting == "code":
            languages = sorted({task.programming_language for task in tasks.values() if isinstance(task, CodingTask)})
            if value.casefold() not in {language.casefold() for language in languages}:
                return f"Задач на {value} в банке нет. Языки кода: {', '.join(languages)}."
        return None

    def _file(self) -> TaskFile:
        return load_tasks(self._home / TASKS_FILE)

    def _opened(self) -> tuple[TaskSessionState, Task]:
        if self._open is None:
            raise RuntimeError("no task is being solved")
        return self._open.state, self._open.task

    def _resumed(self) -> Opened | None:
        state = self._store.unfinished()
        if state is None:
            return None
        task = task_by_id(self._file()).get(state.task_id) if self.available() else None
        if task is None or fingerprint(task) != state.fingerprint:
            state.finished_at = self._clock()
            self._store.save_state(state)
            return None
        return Opened(state, task)

    def _inline_name(self, task: Task) -> str:
        if isinstance(task, DesignTask):
            return INLINE_NAMES[TaskKind.SYSDESIGN]
        return INLINE_CODE.format(CODE_SUFFIXES.get(task.programming_language.casefold(), ".txt"))

    def _drawn(self, workspace: Path) -> tuple[HandedFile, ...]:
        drawing = workspace / DESIGN_DRAWING
        content = drawing.read_text(encoding="utf-8")
        if content == self._blank_drawing(self._opened()[1]):
            return ()
        return (handed(drawing.name, content.encode("utf-8")),)

    def _blank_drawing(self, task: Task) -> str:
        if not isinstance(task, DesignTask):
            raise RuntimeError("only a design task has a drawing")
        pages = [Page(f"Дано {position}: {diagram.title}"[:60], (), diagram) for position, diagram in enumerate(task.supplied_diagrams, start=1)]
        pages.append(Page(MY_PAGE, (TextBlock(MY_PAGE, "Рисуйте здесь.", False),), None))
        return drawio(pages)

    def _opening(self, state: TaskSessionState, task: Task, box: timedelta) -> Iterator[Out]:
        workspace = Path(state.workspace)
        yield Out(task.statement, spoken_in=state.language)
        for part in given_to_the_candidate(task):
            yield Out(part)
        if isinstance(task, CodingTask):
            written = lay_out(workspace, task)
            listed = "\n".join(str(path) for path in written)
            sent = tuple(path for path in written if task.starter)
            in_the_chat = f"Время: {_minutes(box)} мин. Сдать код: /submit и код одним сообщением или файл документом. Закончить: /end."
            if sent:
                in_the_chat = f"Заготовка — в {'файле' if len(sent) == 1 else 'файлах'} ниже.\n\n{in_the_chat}"
            yield Out(
                f"Рабочие файлы:\n{listed}\n\nВремя: {_minutes(box)} мин. Сдать код: /submit (рабочие файлы), /submit и путь к файлу или /submit и код. "
                "Закончить: /end.",
                files=sent,
                in_the_chat=in_the_chat,
            )
            return
        workspace.mkdir(parents=True, exist_ok=True)
        drawing = workspace / DESIGN_DRAWING
        drawing.write_text(self._blank_drawing(task), encoding="utf-8")
        files, notes = [], []
        for position, diagram in enumerate(task.supplied_diagrams, start=1):
            picture = workspace / f"given-{position}.png"
            try:
                self._render(drawing, position - 1, picture)
                files.append(picture)
            except RenderFailed as error:
                notes.append(f"Картинку схемы {position} построить не удалось: {error}. Схема есть в {drawing.name}.")
            chart = workspace / f"given-{position}.mmd"
            chart.write_text(mermaid(diagram), encoding="utf-8")
            files.append(chart)
        files.append(drawing)
        listed = "\n".join(str(path) for path in files)
        yield Out(
            "\n".join(
                [
                    *notes,
                    f"Файлы:\n{listed}",
                    "",
                    f"Время: {_minutes(box)} мин. Свою схему можно сдать в любой момент: /submit ({drawing.name} со страницей «{MY_PAGE}»), "
                    "/submit и путь к .drawio или .mmd, /submit и описание словами. Закончить: /end.",
                ]
            ),
            files=tuple(files),
            in_the_chat="\n".join(
                [
                    *notes,
                    f"Схемы из записи и заготовка {drawing.name} — в файлах ниже.",
                    "",
                    f"Время: {_minutes(box)} мин. Свою схему можно сдать в любой момент: документом ({drawing.name} со страницей «{MY_PAGE}» или .mmd) "
                    "или /submit и описание словами. Закончить: /end.",
                ]
            ),
        )

    def _current_ask(self, state: TaskSessionState) -> str:
        return next(said.text for said in reversed(state.said) if said.role is Role.INTERVIEWER and said.move in ASKS)

    def _entries(self, state: TaskSessionState, task: Task) -> tuple[Entry, ...]:
        return record_of(task, TASK_PHRASES[state.language])

    def _steering_left(self, state: TaskSessionState, task: Task) -> list[int]:
        if not isinstance(task, DesignTask):
            return []
        settled = {*state.steering_prompted, *state.steering_alone, *state.steering_declined}
        return [number for number in range(len(task.steering)) if number not in settled]

    def _request(self, state: TaskSessionState, task: Task, rejected_because: str | None) -> TaskTurnRequest:
        steering = task.steering if isinstance(task, DesignTask) else ()
        return TaskTurnRequest(
            kind=state.kind,
            form=task.form if isinstance(task, CodingTask) else None,
            language=state.language,
            statement=task.statement,
            given=given_to_the_model(task),
            record=tuple(Numbered(number=number, text=entry.for_model) for number, entry in enumerate(self._entries(state, task))),
            current_ask=self._current_ask(state),
            steering=tuple(Numbered(number=number, text=steering[number].question) for number in self._steering_left(state, task)),
            said=tuple(state.said),
            rejected_because=rejected_because,
        )

    def _checked_turn(self, state: TaskSessionState, task: Task) -> TaskTurnReply:
        request = self._request(state, task, None)
        reply = self._model.task_turn(request)
        problem = _misfit(reply, request)
        if problem is None:
            return reply
        again = self._model.task_turn(request.model_copy(update={"rejected_because": problem}))
        still = _misfit(again, request)
        if still is not None:
            raise ModelBrokeContract(f"{problem}; asked again with this reason, and then: {still}")
        return again

    def _say(self, state: TaskSessionState, move: Move, text: str) -> Out:
        state.said.append(Said(role=Role.INTERVIEWER, move=move, text=text, spoken=False, at=self._clock()))
        return Out(text, spoken_in=state.language)

    def _react(self, state: TaskSessionState, task: Task, reply: TaskTurnReply, now: datetime) -> Iterator[Out]:
        phrases = TASK_PHRASES[state.language]
        entries = self._entries(state, task)
        state.steering_alone.extend(number for number in reply.covered if number not in state.steering_alone)
        state.steering_declined.extend(number for number in reply.declined if number not in state.steering_declined)
        if reply.intent is Intent.ASKS and reply.record:
            state.told.extend(number for number in reply.record if number not in state.told)
            yield self._say(state, Move.FROM_RECORD, "\n".join(entries[number].for_candidate for number in reply.record))
        elif reply.intent is Intent.ASKS and reply.assumption is not None:
            state.assumptions.append(reply.assumption)
            yield self._say(state, Move.OWN_CHOICE, phrases.own_choice)
        elif reply.intent is Intent.ASKS_GIVEN:
            yield self._say(state, Move.NOTICE, phrases.in_the_statement)
        elif reply.intent is Intent.ASKS_REPEAT:
            yield Out(self._current_ask(state), spoken_in=state.language)
        elif reply.intent is Intent.ASKS_REVEAL:
            yield self._say(state, Move.NOTICE, phrases.no_hints)
        elif isinstance(task, DesignTask):
            yield from self._lead(state, task, reply.intent, phrases, now)
        elif reply.intent is Intent.ANSWERED:
            yield from self._part_done(state, task, None)
            return
        elif reply.intent is Intent.STUCK:
            volunteered = [number for number, entry in enumerate(entries) if entry.volunteered and number not in state.told]
            if volunteered:
                state.told.append(volunteered[0])
                yield self._say(state, Move.FROM_RECORD, entries[volunteered[0]].for_candidate)
            else:
                yield self._say(state, Move.NOTICE, phrases.take_your_time)
        else:
            yield self._say(state, Move.NOTICE, phrases.go_on)
        if state.finished_at is None:
            self._store.save_state(state)

    def _lead(self, state: TaskSessionState, task: DesignTask, intent: Intent, phrases: TaskPhrases, now: datetime) -> Iterator[Out]:
        left = self._steering_left(state, task)
        behind = self._behind(state, task, now)
        if not left and intent is Intent.ANSWERED:
            yield from self._finish(state, task, phrases.that_is_all)
            return
        warning = self._warning(state, phrases, now)
        if left and (intent in (Intent.ANSWERED, Intent.STUCK) or behind):
            state.steering_prompted.append(left[0])
            prefix = [phrases.lets_move_on] if behind and intent is Intent.WORKING else []
            yield self._say(state, Move.STEERING, " ".join([*warning, *prefix, task.steering[left[0]].question]))
            return
        yield self._say(state, Move.NOTICE, " ".join([*warning, phrases.take_your_time if intent is Intent.STUCK else phrases.go_on]))

    def _behind(self, state: TaskSessionState, task: DesignTask, now: datetime) -> bool:
        if not task.steering:
            return False
        done = len({*state.steering_prompted, *state.steering_alone, *state.steering_declined}) / len(task.steering)
        elapsed = (now - state.started_at) / (state.deadline - state.started_at)
        return done + PACE_SLACK < elapsed

    def _warning(self, state: TaskSessionState, phrases: TaskPhrases, now: datetime) -> list[str]:
        left = state.deadline - now
        if state.pace_warned or left > WARN_BEFORE or state.deadline - state.started_at < WARN_ONLY_IN_BOXES_FROM:
            return []
        state.pace_warned = True
        return [phrases.minutes_left.format(_minutes(left))]

    def _take(self, state: TaskSessionState, task: CodingTask, files: Sequence[HandedFile], now: datetime) -> None:
        solution = changed(files, task.starter)
        state.hand_ins.append(HandIn(at=now, files=tuple(files), build=build_of(files, task), follow_ups_asked=state.follow_ups_asked))
        shown = "\n\n".join(fenced(file.path, file.content) for file in solution)
        state.said.append(Said(role=Role.OWNER, move=Move.HAND_IN, text=shown, spoken=False, at=now))

    def _part_done(self, state: TaskSessionState, task: CodingTask, taken: str | None) -> Iterator[Out]:
        phrases = TASK_PHRASES[state.language]
        if task.form in HAND_IN_FORMS and not state.hand_ins:
            yield self._say(state, Move.NOTICE, phrases.hand_in_first)
            self._store.save_state(state)
            return
        if state.follow_ups_asked == len(task.follow_ups):
            yield from self._finish(state, task, " ".join(part for part in (taken, phrases.that_is_all) if part))
            return
        request = task.follow_ups[state.follow_ups_asked].request
        state.follow_ups_asked += 1
        yield self._say(state, Move.FOLLOW_UP, " ".join(part for part in (taken, request) if part))
        self._store.save_state(state)

    def _out_of_time(self, state: TaskSessionState, task: Task) -> Iterator[Out]:
        state.timed_out = True
        yield from self._finish(state, task, TASK_PHRASES[state.language].time_is_up)

    def _finish(self, state: TaskSessionState, task: Task, parting: str) -> Iterator[Out]:
        now = self._clock()
        if isinstance(task, CodingTask):
            files = collected(Path(state.workspace))
            if changed(files, task.starter) and (not state.hand_ins or state.hand_ins[-1].files != files):
                self._take(state, task, files, now)
        yield self._say(state, Move.NOTICE, parting)
        state.finished_at = now
        self._store.save_state(state)
        self._open = None
        yield from self._debrief(state, task)

    def _debrief(self, state: TaskSessionState, task: Task) -> Iterator[Out]:
        yield Out("Готовлю разбор, это около минуты.")
        try:
            assessment: TaskAssessment = assess(task, state, self._model)
        except ModelBrokeContract as error:
            yield Out(f"Разбор не получился: модель дважды вернула оценки не по форме. Ход задачи сохранён, повторить разбор: /report.\n\nЧто не сошлось: {error}")
            return
        except ModelFailed as error:
            yield Out(f"Разбор не получился: {error}\n\nХод задачи сохранён, повторить разбор: /report.")
            return
        self._store.save_assessment(assessment)
        yield Out(render_report(task, state, assessment, self._card_questions()))


def _misfit(reply: TaskTurnReply, request: TaskTurnRequest) -> str | None:
    known = {entry.number for entry in request.record}
    offered = {question.number for question in request.steering}
    if not set(reply.record) <= known:
        return f"record numbers {sorted(set(reply.record) - known)} are not in the record"
    if reply.record and reply.intent is not Intent.ASKS:
        return "record numbers are given only when the candidate asks a question about the task"
    if reply.intent is Intent.ASKS and not reply.record and (reply.assumption is None or not reply.assumption.strip()):
        return "a question the record does not answer needs the assumption left to the candidate, in one line"
    if not set(reply.covered) <= offered:
        return f"steering questions {sorted(set(reply.covered) - offered)} were not offered"
    if not set(reply.declined) <= offered:
        return f"steering questions {sorted(set(reply.declined) - offered)} were not offered"
    if set(reply.covered) & set(reply.declined):
        return f"steering questions {sorted(set(reply.covered) & set(reply.declined))} are named both answered and declined"
    return None

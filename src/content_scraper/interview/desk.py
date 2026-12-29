import json
import random
from collections.abc import Callable, Iterator
from datetime import datetime, tzinfo
from pathlib import Path

from pydantic import ValidationError

from content_scraper.cards import CARDS_FILE, Card, CardFile, CardKind, fingerprint, load_cards
from content_scraper.interview.assessment import NoSuchQuestion, assess, render_reference, render_report
from content_scraper.interview.classroom import Classroom
from content_scraper.interview.engine import Interview, ModelBrokeContract, ModelFailed, StaleSession, answered, last_question
from content_scraper.interview.hearing import hint_after_a_question
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.plan import LANGUAGES, InterviewKind, Plan
from content_scraper.interview.records import Assessment, Interviewer, Listening, Out, SessionState
from content_scraper.interview.selection import NoCards, Picker, question_of, topics_on_offer
from content_scraper.interview.storage import SessionStore
from content_scraper.interview.handin import NotReadable, handed
from content_scraper.interview.taskrecords import TaskKind
from content_scraper.interview.taskroom import KIND_SHORT, Render, TaskRoom
from content_scraper.interview.taskselection import NoTasks, Wanted
from content_scraper.interview.taskstore import TaskStore
from content_scraper.tasks.contract import CodingForm
from content_scraper.study import STUDY_DIRECTORY, owner_story, record_external_result
from content_scraper.study.engine import REWRITE_STORY_COMMAND, SKIP_COMMAND
from content_scraper.study.tutor import Tutor

TOPIC_BUTTONS = 20
DEFAULTS = {"kind": "technical", "language": "ru", "topics": "[]", "subtopic": "", "length": "5", "voice": "off", "task": "", "form": "", "code": "", "time": ""}
KIND_NAMES = {
    InterviewKind.TECHNICAL: "техническое по темам",
    InterviewKind.DESIGN: "system design",
    InterviewKind.BEHAVIOURAL: "поведенческое",
    InterviewKind.RECRUITER: "скрининг с рекрутером",
    InterviewKind.MIXED: "смешанное, как технический раунд",
}
TASK_KIND_NAMES = {
    TaskKind.CODING: "live coding по задачам из записей",
    TaskKind.SYSDESIGN: "system design по задачам из записей",
}
TASK_KINDS = frozenset(kind.value for kind in TaskKind)
ANY = "any"
AS_RECORDED = "recorded"
COMMANDS = """\
Учёба:
/learn — темы для учёбы
/daily — сколько новых карточек в день
/queue — что на сегодня, /progress — прогресс по темам
/study — начать занятие, /stop — закончить его
/skip — пропустить шаг, /story — переписать свою историю

Интервью:
/kind — вид интервью
/topics — темы, /subtopic — подтема
/length — длина: число вопросов или минуты, например 20m
/language — язык: ru или en
/voice — отвечать ещё и голосом: on или off
/begin — начать интервью
/skip — пропустить вопрос
/end — закончить досрочно
/report — разбор последнего интервью
/answer и номер — эталонный ответ на вопрос из разбора

Задачи (вид coding или sysdesign):
/task — номер задачи или any, /form — вид задачи с кодом, /code — язык кода
/time — время на задачу в минутах или recorded, как в записи
/begin — получить задачу, /submit — сдать код или схему, /end — закончить
/report — разбор, /answer — решение из записи и ссылка на неё"""
IDLE = "Сейчас ничего не идёт. /begin — интервью или задача, /study — занятие, /start — все команды."
FILES_ONLY_IN_A_TASK = "Файлы принимаю только во время задачи: как код или схему."
STUDY_SOURCE = "interview"
DEBRIEF_DID_NOT_FIT = (
    "Разбор не получился: модель дважды вернула оценки, которые не сходятся с карточками. "
    "Ответы сохранены, повторить разбор: /report."
)
MISTAKE_THE_CARD_NO_LONGER_NAMES = "Типичная ошибка, которую карточка называла во время интервью."


def _named(name: str, on_offer: list[str]) -> list[str]:
    exact = [offered for offered in on_offer if offered.casefold() == name.casefold()]
    return exact or [offered for offered in on_offer if name.casefold() in offered.casefold()]


def _by_id(file: CardFile) -> dict[str, Card]:
    return {card.id: card for card in file.cards}


def _successors(file: CardFile) -> dict[str, str]:
    return {retired.id: retired.successor for retired in file.retired}


def _question_asked_under(file: CardFile) -> dict[str, str]:
    today = {card.id: question_of(card) for card in file.cards}
    return today | {old_id: today[successor] for old_id, successor in _successors(file).items()}


def _by_id_asked_under(file: CardFile) -> dict[str, Card]:
    cards = _by_id(file)
    return cards | {old_id: cards[successor] for old_id, successor in _successors(file).items()}


def _no_channel(notice: str) -> None:
    raise RuntimeError("the desk has no channel for notices: call notices_to first")


class Desk:
    def __init__(
        self,
        data_directory: Path,
        store: SessionStore,
        model: Interviewer,
        tutor: Tutor,
        clock: Callable[[], datetime],
        rng: random.Random,
        new_session_id: Callable[[], str],
        zone: tzinfo,
        task_store: TaskStore,
        render: Render,
    ):
        self._cards_file = data_directory / CARDS_FILE
        self._study_directory = data_directory / STUDY_DIRECTORY
        self._store = store
        self._model = model
        self._clock = clock
        self._rng = rng
        self._new_session_id = new_session_id
        self._send_notice: Callable[[str], None] = _no_channel
        self._classroom = Classroom(data_directory, store, tutor, clock, zone, self._notify)
        self._tasks = TaskRoom(
            data_directory, task_store, model, clock, rng, new_session_id, render, self._card_questions
        )
        self._interview: Interview | None = None
        self._cards: dict[str, Card] = {}
        self._resume()
        if self._store.not_in_study_yet():
            self._into_study(self._load_cards())

    def notices_to(self, send: Callable[[str], None]) -> None:
        self._send_notice = send

    def listening(self) -> Listening | None:
        if self._tasks.active():
            return self._tasks.listening()
        if self._interview is None:
            return self._classroom.listening()
        state = self._interview.state
        asked = self._cards[state.asked[-1].card_id]
        frame = PHRASES[state.plan.language].answer_mentions
        return Listening(state.plan.language, hint_after_a_question(self._interview.listening_to(), asked, frame))

    def voice_on(self) -> bool:
        return self._setting("voice") == "on"

    def handle(self, text: str, spoken: bool = False) -> Iterator[Out]:
        text = text.strip()
        if text.startswith("/"):
            name, _, argument = text.partition(" ")
            yield from self._command(name.partition("@")[0].lower(), argument.strip())
        elif self._interview is None and not self._tasks.active() and not self._classroom.active():
            yield Out(IDLE)
        else:
            if spoken:
                yield Out(f"Распознано: {text}")
            yield from self._heard(text, spoken)

    def _heard(self, text: str, spoken: bool) -> Iterator[Out]:
        if self._interview is not None:
            reply = self._interview.hear(text, spoken=spoken)
            yield from self._after(reply.text, reply.finished)
        elif self._tasks.active():
            yield from self._tasks.hear(text, spoken)
        else:
            yield from self._classroom.hear(text, spoken)

    def hand_in(self, name: str, content: bytes) -> Iterator[Out]:
        if not self._tasks.active():
            yield Out(FILES_ONLY_IN_A_TASK)
            return
        try:
            file = handed(name, content)
        except NotReadable as error:
            yield Out(f"Не принято: {error}")
            return
        yield from self._tasks.hand_in((file,))

    def _card_questions(self) -> dict[str, str]:
        return {card_id: card.question for card_id, card in _by_id_asked_under(self._load_file()).items()}

    def _notify(self, notice: str) -> None:
        self._send_notice(notice)

    def _resume(self) -> None:
        state = self._store.unfinished()
        if state is None:
            return
        file = self._load_file()
        cards = _by_id(file)
        try:
            picker = Picker(tuple(cards.values()), state.plan, self._to_bring_back(file), self._rng)
            self._interview = Interview(cards, picker, self._model, self._clock, state)
        except (StaleSession, NoCards):
            state.finished_at = self._clock()
            state.pending_card_id = None
            self._store.save_state(state)
            return
        self._cards = cards

    def _load_file(self) -> CardFile:
        return load_cards(self._cards_file)

    def _load_cards(self) -> dict[str, Card]:
        return _by_id(self._load_file())

    def _to_bring_back(self, file: CardFile) -> frozenset[str]:
        return self._store.questions_to_bring_back(_question_asked_under(file))

    def _setting(self, name: str) -> str:
        stored = self._store.setting(name)
        return DEFAULTS[name] if stored is None else stored

    def _plan(self) -> Plan:
        length = self._setting("length")
        in_minutes = length.endswith("m")
        return Plan(
            kind=InterviewKind(self._setting("kind")),
            language=self._setting("language"),
            topics=tuple(json.loads(self._setting("topics"))),
            subtopic=self._setting("subtopic") or None,
            questions=None if in_minutes else int(length),
            minutes=int(length.removesuffix("m")) if in_minutes else None,
        )

    def _task_kind(self) -> TaskKind | None:
        return TaskKind(self._setting("kind")) if self._setting("kind") in TASK_KINDS else None

    def _wanted(self, kind: TaskKind) -> Wanted:
        return Wanted(
            kind=kind,
            task_id=self._setting("task") or None,
            form=CodingForm(self._setting("form")) if self._setting("form") and kind is TaskKind.CODING else None,
            programming_language=self._setting("code") or None,
            language=None,
        )

    def _task_minutes(self) -> int | None:
        return int(self._setting("time")) if self._setting("time") else None

    def _task_settings_line(self, kind: TaskKind) -> str:
        minutes = self._task_minutes()
        coding = kind is TaskKind.CODING
        parts = [
            TASK_KIND_NAMES[kind],
            f"задача: {self._setting('task') or 'любая'}",
            *([f"вид: {self._setting('form') or 'любой'}", f"язык кода: {self._setting('code') or 'любой'}"] if coding else []),
            "время: как в записи" if minutes is None else f"время: {minutes} мин",
            f"голос: {self._setting('voice')}",
        ]
        return "; ".join(parts)

    def _settings_line(self) -> str:
        task_kind = self._task_kind()
        if task_kind is not None:
            return self._task_settings_line(task_kind)
        topics = json.loads(self._setting("topics"))
        length = self._setting("length")
        parts = [
            KIND_NAMES[InterviewKind(self._setting("kind"))],
            f"темы: {', '.join(topics) if topics else 'все'}",
            *([f"подтема: {self._setting('subtopic')}"] if self._setting("subtopic") else []),
            f"{length.removesuffix('m')} мин" if length.endswith("m") else f"вопросов: {length}",
            f"язык: {self._setting('language')}",
            f"голос: {self._setting('voice')}",
        ]
        return "; ".join(parts)

    def _command(self, name: str, argument: str) -> Iterator[Out]:
        handlers = {
            "/start": self._help,
            "/help": self._help,
            "/kind": self._set_kind,
            "/topics": self._set_topics,
            "/subtopic": self._set_subtopic,
            "/length": self._set_length,
            "/language": self._set_language,
            "/voice": self._set_voice,
            "/begin": self._begin,
            "/skip": self._skip,
            "/end": self._end,
            "/report": self._report,
            "/answer": self._reference,
            "/learn": self._learn,
            "/daily": self._daily,
            "/queue": self._queue,
            "/progress": self._progress,
            "/study": self._study,
            "/stop": self._stop,
            "/story": self._story,
            "/task": self._set_task,
            "/form": self._set_form,
            "/code": self._set_code,
            "/time": self._set_time,
            "/submit": self._submit,
        }
        if name not in handlers:
            yield Out(f"Такой команды нет: {name}\n\n{COMMANDS}")
            return
        yield from handlers[name](argument)

    def _help(self, argument: str) -> Iterator[Out]:
        lines = ["Учёба и тренировочное интервью по базе знаний. Отвечай голосовым сообщением или текстом.", ""]
        if self._interview is not None:
            lines.extend(["Интервью идёт. Последний вопрос:", last_question(self._interview.state.asked[-1]), ""])
        if self._tasks.active():
            lines.extend(["Идёт задача. Сдать: /submit, закончить: /end.", ""])
        if self._classroom.active():
            lines.extend(["Идёт занятие. Показать текущий шаг: /study", ""])
        lines.extend([f"Настройки интервью: {self._settings_line()}", "", COMMANDS])
        yield Out("\n".join(lines))

    def _busy(self) -> Out | None:
        if self._interview is not None:
            return Out("Идёт интервью. Сначала закончи его: /end.")
        if self._tasks.active():
            return Out("Идёт задача. Сначала закончи её: /end.")
        if self._classroom.active():
            return Out("Идёт занятие. Сначала закончи его: /stop.")
        return None

    def _learn(self, argument: str) -> Iterator[Out]:
        busy = self._busy()
        yield from [busy] if busy is not None else self._classroom.choose(argument)

    def _daily(self, argument: str) -> Iterator[Out]:
        busy = self._busy()
        yield from [busy] if busy is not None else self._classroom.daily(argument)

    def _queue(self, argument: str) -> Iterator[Out]:
        yield from [self._busy()] if self._in_a_session() else self._classroom.queue()

    def _progress(self, argument: str) -> Iterator[Out]:
        yield from [self._busy()] if self._in_a_session() else self._classroom.progress()

    def _in_a_session(self) -> bool:
        return self._interview is not None or self._tasks.active()

    def _study(self, argument: str) -> Iterator[Out]:
        if self._in_a_session():
            yield self._busy()
            return
        yield from self._classroom.start()

    def _stop(self, argument: str) -> Iterator[Out]:
        yield from self._classroom.stop()

    def _story(self, argument: str) -> Iterator[Out]:
        yield from self._classroom.hear(REWRITE_STORY_COMMAND, spoken=False)

    def continued(self) -> Iterator[Out]:
        if self._interview is not None:
            yield Out("Интервью не закончено, продолжаем его. Закончить: /end.")
            yield Out(self._interview.listening_to(), spoken_in=self._interview.state.plan.language)
        elif self._tasks.active():
            yield Out("Задача не закончена, продолжаем её. Сдать: /submit, закончить: /end.")
            yield from self._tasks.open_question()
        elif self._classroom.active():
            yield from self._classroom.start()

    def settings_text(self) -> str:
        return f"Настройки: {self._settings_line()}"

    def _changed(self) -> Out:
        return Out(self.settings_text())

    def _set_kind(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        names = KIND_NAMES | TASK_KIND_NAMES
        if argument not in {kind.value for kind in names}:
            listed = "\n".join(f"{kind.value} — {name}" for kind, name in names.items())
            yield Out(f"Вид интервью:\n{listed}", choices=tuple(f"/kind {kind.value}" for kind in names), refused=True)
            return
        self._store.set_setting("kind", argument)
        self._store.set_setting("topics", "[]")
        self._store.set_setting("subtopic", "")
        chosen = self._setting("task")
        if argument in TASK_KINDS and chosen and self._tasks.available():
            belongs_to = self._tasks.kind_of_task(chosen)
            if belongs_to is not None and belongs_to.value != argument:
                self._store.set_setting("task", "")
                yield Out(f"Задача {chosen} — не {KIND_SHORT[TaskKind(argument)]}, её выбор сброшен: /task — выбрать другую.")
        yield self._changed()

    def _set_language(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        if argument not in LANGUAGES:
            yield Out("Язык интервью: ru или en.", choices=tuple(f"/language {language}" for language in LANGUAGES), refused=True)
            return
        self._store.set_setting("language", argument)
        self._store.set_setting("topics", "[]")
        self._store.set_setting("subtopic", "")
        yield self._changed()

    def _set_topics(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        if argument == "all":
            self._store.set_setting("topics", "[]")
            self._store.set_setting("subtopic", "")
            yield self._changed()
            return
        on_offer = topics_on_offer(tuple(self._load_cards().values()), self._plan())
        listed = "\n".join(f"{topic} — {count}" for topic, count in on_offer)
        on_offer_text = f"Темы для этого вида и языка, с числом карточек:\n{listed}\n\nНесколько тем — через запятую. /topics all — все темы."
        buttons = ("/topics all", *(f"/topics {topic}" for topic, _ in on_offer[:TOPIC_BUTTONS]))
        if argument == "":
            yield Out(on_offer_text, choices=buttons)
            return
        wanted = [name.strip() for name in argument.split(",") if name.strip()]
        found = [_named(name, [topic for topic, _ in on_offer]) for name in wanted]
        unclear = [name for name, matches in zip(wanted, found) if len(matches) != 1]
        if unclear:
            yield Out(f"Не нашёл одну тему для этого вида и языка по словам: {', '.join(unclear)}.\n\n{on_offer_text}", choices=buttons, refused=True)
            return
        self._store.set_setting("topics", json.dumps([matches[0] for matches in found], ensure_ascii=False))
        self._store.set_setting("subtopic", "")
        yield self._changed()

    def _set_subtopic(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        topics = json.loads(self._setting("topics"))
        if len(topics) != 1:
            yield Out("Подтема уточняет одну тему: сначала выбери ровно одну через /topics.", refused=True)
            return
        on_offer = sorted(
            {
                card.subtopic
                for card in self._load_cards().values()
                if card.topic == topics[0] and card.language == self._setting("language")
            }
        )
        names = {subtopic.casefold(): subtopic for subtopic in on_offer}
        if argument == "none":
            self._store.set_setting("subtopic", "")
        elif argument.casefold() in names:
            self._store.set_setting("subtopic", names[argument.casefold()])
        else:
            yield Out(
                f"Подтемы темы {topics[0]}:\n" + "\n".join(on_offer) + "\n\n/subtopic none — без подтемы.",
                choices=("/subtopic none", *(f"/subtopic {subtopic}" for subtopic in on_offer[:TOPIC_BUTTONS])),
                refused=True,
            )
            return
        yield self._changed()

    def _set_length(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        amount = argument.removesuffix("m")
        if not amount.isascii() or not amount.isdigit() or int(amount) == 0:
            yield Out(
                "Длина — число вопросов (например 5) или минуты (например 20m).",
                choices=("/length 3", "/length 5", "/length 10", "/length 20m"),
                refused=True,
            )
            return
        self._store.set_setting("length", f"{int(amount)}m" if argument.endswith("m") else str(int(amount)))
        yield self._changed()

    def _set_voice(self, argument: str) -> Iterator[Out]:
        if argument not in ("on", "off"):
            yield Out("Голосовые ответы интервьюера: on или off.", choices=("/voice on", "/voice off"), refused=True)
            return
        self._store.set_setting("voice", argument)
        yield self._changed()

    def _set_task(self, argument: str) -> Iterator[Out]:
        yield from self._set_task_filter("task", argument, None, "Номер задачи, например /task lc-0007, или /task any.")

    def _set_form(self, argument: str) -> Iterator[Out]:
        forms = tuple(form.value for form in CodingForm)
        yield from self._set_task_filter("form", argument, forms, f"Вид задачи с кодом: {', '.join(forms)} или any.")

    def _set_code(self, argument: str) -> Iterator[Out]:
        yield from self._set_task_filter("code", argument, None, "Язык кода, например /code go, или /code any.")

    def _set_time(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        if argument != AS_RECORDED and (not argument.isascii() or not argument.isdigit() or int(argument) == 0):
            yield Out(
                "Время на задачу: минуты, например /time 30, или /time recorded — как в записи.",
                choices=("/time recorded", "/time 15", "/time 30", "/time 45"),
                refused=True,
            )
            return
        self._store.set_setting("time", "" if argument == AS_RECORDED else str(int(argument)))
        yield self._changed()

    def _set_task_filter(self, name: str, argument: str, allowed: tuple[str, ...] | None, usage: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        if not argument or " " in argument or (allowed is not None and argument not in (*allowed, ANY)):
            yield Out(usage, choices=() if allowed is None else tuple(f"/{name} {value}" for value in (*allowed, ANY)), refused=True)
            return
        if argument != ANY and self._tasks.available():
            not_in_the_bank = self._tasks.why_not(name, argument, self._task_kind())
            if not_in_the_bank is not None:
                yield Out(not_in_the_bank, refused=True)
                return
        self._store.set_setting(name, "" if argument == ANY else argument)
        yield self._changed()

    def _submit(self, argument: str) -> Iterator[Out]:
        if not self._tasks.active():
            yield Out("Сдавать нечего: задача не идёт. Начать: /kind coding или /kind sysdesign, затем /begin.")
            return
        yield from self._tasks.submit(argument)

    def _begin_task(self, kind: TaskKind) -> Iterator[Out]:
        if not self._tasks.available():
            yield Out("Банка задач нет: его собирает python -m content_scraper.tasks rebuild.", refused=True)
            return
        wanted = self._wanted(kind)
        yield Out(f"Задача: {self._task_settings_line(kind)}. Подходящих задач: {len(self._tasks.on_offer(wanted))}.")
        try:
            yield from self._tasks.begin(wanted, self._task_minutes())
        except NoTasks:
            yield Out("В банке нет задач под эти настройки. Поменяй /task, /form или /code.", refused=True)

    def _begin(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        task_kind = self._task_kind()
        if task_kind is not None:
            yield from self._begin_task(task_kind)
            return
        try:
            plan = self._plan()
            file = self._load_file()
            cards = _by_id(file)
            picker = Picker(tuple(cards.values()), plan, self._to_bring_back(file), self._rng)
        except ValidationError as error:
            yield Out(f"С такими настройками интервью не начать: {'; '.join(issue['msg'] for issue in error.errors())}", refused=True)
            return
        except NoCards:
            yield Out(f"В базе нет карточек под эти настройки ({self._settings_line()}). Поменяй вид, язык или темы.", refused=True)
            return
        yield Out(f"Интервью: {self._settings_line()}. Подходящих карточек: {picker.available()}.")
        interview, reply = Interview.begin(self._new_session_id(), plan, cards, picker, self._model, self._clock)
        self._interview = interview
        self._cards = cards
        self._store.save_state(interview.state)
        yield Out(reply.text, spoken_in=plan.language)

    def _skip(self, argument: str) -> Iterator[Out]:
        if self._tasks.active():
            yield Out("В задаче пропускать нечего. Закончить её: /end.")
            return
        if self._interview is None:
            yield from self._classroom.hear(SKIP_COMMAND, spoken=False) if self._classroom.active() else [Out(IDLE)]
            return
        reply = self._interview.skip()
        yield from self._after(reply.text, reply.finished)

    def _end(self, argument: str) -> Iterator[Out]:
        if self._tasks.active():
            yield from self._tasks.end()
            return
        if self._interview is None:
            yield Out("Интервью не идёт. Занятие заканчивает /stop." if self._classroom.active() else IDLE)
            return
        reply = self._interview.end()
        yield from self._after(reply.text, reply.finished)

    def _after(self, said: str, finished: bool) -> Iterator[Out]:
        state = self._interview.state
        self._store.save_state(state)
        yield Out(said, spoken_in=state.plan.language)
        if not finished:
            return
        cards = self._cards
        self._interview = None
        yield from self._debrief(state, cards)

    def _debrief(self, state: SessionState, cards: dict[str, Card]) -> Iterator[Out]:
        yield Out("Готовлю разбор, это около минуты.")
        try:
            assessment = self._assessed(state, cards)
        except ModelBrokeContract as error:
            yield Out(f"{DEBRIEF_DID_NOT_FIT}\n\nЧто не сошлось: {error}")
            return
        except ModelFailed as error:
            yield Out(f"Разбор не получился: {error}\n\nОтветы сохранены, повторить разбор: /report.")
            return
        yield Out(render_report(assessment, cards))
        yield from self._into_study(cards)

    def _assessed(self, state: SessionState, cards: dict[str, Card]) -> Assessment:
        assessment = assess(state, cards, self._model, self._owner_stories(state, cards))
        self._store.save_assessment(state, assessment)
        return assessment

    def _owner_stories(self, state: SessionState, cards: dict[str, Card]) -> dict[str, str]:
        told = [asked.card_id for asked in state.asked if answered(asked) and cards[asked.card_id].kind is CardKind.BEHAVIOURAL]
        stories = {card_id: owner_story(self._study_directory, card_id) for card_id in told}
        return {card_id: story for card_id, story in stories.items() if story is not None}

    def _into_study(self, cards: dict[str, Card]) -> list[Out]:
        recorded, back_to_lesson, changed = 0, 0, 0
        pending = self._store.not_in_study_yet()
        for record in pending:
            card = cards.get(record.card_id)
            if card is None or fingerprint(card) != record.fingerprint:
                changed += 1
                continue
            mistake = card.common_mistake if card.common_mistake is not None else MISTAKE_THE_CARD_NO_LONGER_NAMES
            result = record_external_result(
                self._study_directory,
                card,
                answer=record.answer_text,
                covered=[point.covered for point in record.key_points],
                bonus_covered=[point.covered for point in record.bonus_points],
                mistakes=(mistake,) if record.fell_into_common_mistake else (),
                at=record.answered_at,
                source=f"{STUDY_SOURCE}:{record.session_id}",
                key=f"{STUDY_SOURCE}:{record.session_id}:{record.position}",
                spoken=record.spoken,
            )
            if not result.repeated:
                recorded += 1
                back_to_lesson += result.back_to_lesson
        for session_id in sorted({record.session_id for record in pending}):
            self._store.mark_in_study(session_id, self._clock())
        if not recorded and not changed:
            return []
        parts = [f"В план учёбы записано ответов: {recorded}, из них вернутся к уроку: {back_to_lesson}."]
        if changed:
            parts.append(f"Не записано, потому что карточка с тех пор изменилась или ушла из базы: {changed}.")
        return [Out(" ".join(parts))]

    def _report(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        last = self._store.last_finished()
        if self._a_task_was_last(last):
            yield from self._tasks.report()
            return
        if last is None:
            yield Out("Завершённых интервью пока нет.")
            return
        state, assessment = last
        file = self._load_file()
        cards = _by_id(file)
        if assessment is None:
            if any(asked.card_id not in cards or fingerprint(cards[asked.card_id]) != asked.fingerprint for asked in state.asked):
                yield Out("База изменилась после этого интервью, разбор по нему уже не построить.")
                return
            yield from self._debrief(state, cards)
            return
        yield Out(render_report(assessment, _by_id_asked_under(file)))
        yield from self._into_study(cards)

    def _reference(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        last = self._store.last_finished()
        if self._a_task_was_last(last):
            yield from self._tasks.reference()
            return
        if last is None or last[1] is None:
            yield Out("Эталонные ответы показываются после разбора: /report.")
            return
        if not argument.isascii() or not argument.isdigit():
            yield Out("Укажи номер вопроса из разбора, например /answer 2.")
            return
        try:
            yield Out(render_reference(last[1], _by_id_asked_under(self._load_file()), int(argument)))
        except NoSuchQuestion:
            yield Out(f"В разборе вопросы с 1 по {len(last[1].results)}.")

    def _a_task_was_last(self, last: tuple[SessionState, Assessment | None] | None) -> bool:
        task_finished_at = self._tasks.last_finished_at()
        if task_finished_at is None:
            return False
        return last is None or last[0].finished_at is None or task_finished_at >= last[0].finished_at

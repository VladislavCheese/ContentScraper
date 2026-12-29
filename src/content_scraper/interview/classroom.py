import time
from collections.abc import Callable, Iterator
from datetime import datetime, tzinfo
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from content_scraper.interview.hearing import names_hint, names_to_recognise
from content_scraper.interview.records import Listening, Out
from content_scraper.interview.storage import SessionStore
from content_scraper.study import BadTopicChoice, report, texts, topic_choices
from content_scraper.study.engine import (
    REWRITE_STORY_COMMAND,
    SKIP_COMMAND,
    STOP_COMMAND,
    NoTopicsChosen,
    StudyEngine,
    Turn,
    Waiting,
    open_study,
)
from content_scraper.study.progress import progress
from content_scraper.study.topics import SUBTOPIC_SEPARATOR, topic_names
from content_scraper.study.tutor import Tutor, TutorError

ACTIVE_SETTING = "study"
SHOWN_SETTING = "study_step"
SEVERAL_SUBTOPICS_SEPARATOR = ";"
SEVERAL_TOPICS_SEPARATOR = ","
TOPIC_BUTTONS = 20
KEEP_STORY = "дальше"
STEP_CHOICES = {
    Waiting.RETELLING: (SKIP_COMMAND, STOP_COMMAND),
    Waiting.ANSWER: (SKIP_COMMAND, STOP_COMMAND),
    Waiting.STORY: (SKIP_COMMAND, STOP_COMMAND),
    Waiting.STORY_REVISION: (KEEP_STORY, SKIP_COMMAND, STOP_COMMAND),
    Waiting.RETOLD_STORY: (REWRITE_STORY_COMMAND, SKIP_COMMAND, STOP_COMMAND),
}
NOT_RUNNING = "Занятие не идёт. /study — начать."
CHOOSE_FIRST = "Темы для учёбы не выбраны. /learn — список тем и выбор."
STOPPED = "Занятие закончено. Что осталось на сегодня: /queue."
RESTARTED = "Бот перезапускался, и занятие стоит не на том шаге, который ты видел последним, поэтому это сообщение не засчитано. Текущий шаг:"
ALREADY_RUNNING = "Занятие уже идёт. Текущий шаг:"
LEARN_HINT = (
    "Выбор: /learn и номера или названия через запятую, например /learn 1, 3. /learn all — все темы.\n"
    "Подтема через «::», несколько таких через «;»: /learn 3::map; 3::slice"
)


class _Shown(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    asks: tuple[str, ...]
    language: str
    speech_hints: tuple[str, ...]


def wanted_topics(argument: str) -> list[str]:
    narrowed = SUBTOPIC_SEPARATOR in argument or SEVERAL_SUBTOPICS_SEPARATOR in argument
    return argument.split(SEVERAL_SUBTOPICS_SEPARATOR if narrowed else SEVERAL_TOPICS_SEPARATOR)


class Classroom:
    def __init__(
        self,
        data_directory: Path,
        store: SessionStore,
        tutor: Tutor,
        clock: Callable[[], datetime],
        zone: tzinfo,
        notify: Callable[[str], None],
    ):
        self._data_directory = data_directory
        self._store = store
        self._tutor = tutor
        self._clock = clock
        self._zone = zone
        self._notify = notify
        self._engine: StudyEngine | None = None

    def active(self) -> bool:
        return self._store.setting(ACTIVE_SETTING) == "on"

    def listening(self) -> Listening | None:
        if not self.active():
            return None
        shown = self._shown()
        return Listening(language=shown.language, hint=names_hint(shown.speech_hints))

    def choose(self, argument: str) -> list[Out]:
        engine = self._open()
        try:
            if argument:
                engine.state.choose_topics(topic_choices(engine.cards, wanted_topics(argument)))
            listed = report.topics_list(engine.cards, engine.state.all(), engine.state.chosen_topics())
            numbers = range(1, len(topic_names(engine.cards)) + 1)
        except BadTopicChoice as error:
            return [Out(str(error), refused=True)]
        finally:
            engine.close()
        buttons = ("/learn all", *(f"/learn {number}" for number in numbers))[: TOPIC_BUTTONS + 1]
        return [Out(f"Темы для учёбы, отмечены выбранные:\n{listed}\n\n{LEARN_HINT}", choices=() if argument else buttons)]

    def daily(self, argument: str) -> list[Out]:
        engine = self._open()
        try:
            if argument.isascii() and argument.isdigit():
                engine.state.set_new_per_day(int(argument))
            elif argument:
                return [Out("Лимит — целое число новых карточек в день, например /daily 5.", refused=True)]
            return [Out(f"Новых карточек в день: {engine.state.new_per_day()}. Поменять: /daily и число.")]
        finally:
            engine.close()

    def queue(self) -> list[Out]:
        engine = self._engine if self._engine is not None else self._open()
        try:
            listed = report.queue(
                engine.plan(), engine.new_left_today(), engine.state.new_per_day(), engine.lessons, self._clock(), self._zone
            )
        except NoTopicsChosen:
            return [Out(CHOOSE_FIRST)]
        finally:
            if engine is not self._engine:
                engine.close()
        return [Out(listed)]

    def progress(self) -> list[Out]:
        engine = self._engine if self._engine is not None else self._open()
        try:
            table = report.progress_table(progress(engine.cards, engine.state.all(), engine.state.reviews(), self._clock()))
        finally:
            if engine is not self._engine:
                engine.close()
        return [Out(table)]

    def start(self) -> Iterator[Out]:
        running = self.active()
        if running and self._engine is not None:
            yield Out(ALREADY_RUNNING)
            yield from self._asked(self._shown().asks, self._engine.waiting)
            return
        engine = self._open()
        try:
            turn = engine.resume()
            resumed = turn is not None
            if turn is None:
                turn = engine.start()
        except NoTopicsChosen:
            engine.close()
            yield Out(CHOOSE_FIRST, refused=True)
            return
        except TutorError as error:
            engine.close()
            yield Out(f"Занятие не началось: {error}", refused=True)
            return
        self._engine = engine
        if running and resumed:
            yield Out(ALREADY_RUNNING)
        else:
            yield Out(report.sync_summary(engine.synced, len(engine.cards)))
            if resumed:
                yield Out(texts.RESUMED)
        yield from self._show(turn)

    def stop(self) -> Iterator[Out]:
        if not self.active():
            yield Out(NOT_RUNNING)
            return
        try:
            turn = self._stopped()
        except (NoTopicsChosen, TutorError):
            turn = None
        if turn is None:
            self._leave()
            yield Out(STOPPED)
            return
        yield from self._show(turn)

    def _stopped(self) -> Turn | None:
        if self._engine is None:
            saved = self._rejoined()
            if saved is None or saved.waiting is None:
                return saved
        return self._engine.reply(STOP_COMMAND)

    def hear(self, said: str, spoken: bool) -> Iterator[Out]:
        if not self.active():
            yield Out(NOT_RUNNING)
            return
        try:
            if self._engine is None:
                saved = self._rejoined()
                if saved is None:
                    self._leave()
                    yield Out(NOT_RUNNING)
                    return
                if saved.said or saved.waiting is None or saved.asks != self._shown().asks:
                    yield Out(RESTARTED)
                    yield from self._show(saved)
                    return
            turn = self._engine.reply(said, spoken=spoken)
        except NoTopicsChosen:
            self._leave()
            yield Out(CHOOSE_FIRST)
            return
        except TutorError as error:
            yield Out(f"Не получилось, шаг не засчитан: {error}\n\nПовтори ответ или закончи занятие: /stop.")
            return
        yield from self._show(turn)

    def _open(self) -> StudyEngine:
        return open_study(
            self._data_directory,
            self._tutor,
            now=self._clock,
            timer=time.monotonic,
            zone=self._zone,
            notify=self._notify,
        )

    def _rejoined(self) -> Turn | None:
        engine = self._open()
        try:
            saved = engine.resume()
        except BaseException:
            engine.close()
            raise
        if saved is None:
            engine.close()
        else:
            self._engine = engine
        return saved

    def _shown(self) -> _Shown:
        stored = self._store.setting(SHOWN_SETTING)
        if stored is None:
            raise RuntimeError("a study session is marked as running and no step of it is stored")
        return _Shown.model_validate_json(stored)

    def _leave(self) -> None:
        if self._engine is not None:
            self._engine.close()
            self._engine = None
        self._store.set_setting(ACTIVE_SETTING, "off")

    def _show(self, turn: Turn) -> Iterator[Out]:
        if turn.waiting is None:
            self._leave()
        elif turn.asks:
            asked = [card for card in self._engine.cards if card.id == turn.card_id]
            names = (*turn.speech_hints, *(name for card in asked for name in names_to_recognise(card)))
            shown = _Shown(asks=turn.asks, language=turn.language, speech_hints=names)
            self._store.set_setting(SHOWN_SETTING, shown.model_dump_json())
            self._store.set_setting(ACTIVE_SETTING, "on")
        yield from self._asked(turn.messages, turn.waiting)

    def _asked(self, messages: tuple[str, ...], waiting: Waiting | None) -> Iterator[Out]:
        for message in messages[:-1]:
            yield Out(message)
        yield Out(messages[-1], choices=() if waiting is None else STEP_CHOICES[waiting])

import json
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, tzinfo
from pathlib import Path

from content_scraper.cards import Card
from content_scraper.interview.records import Listening, Out
from content_scraper.interview.storage import SessionStore
from content_scraper.study import report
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
from content_scraper.study.state import TopicChoice
from content_scraper.study.tutor import Tutor, TutorError

ACTIVE_SETTING = "study"
STEP_SETTING = "study_step"
LESSON_LANGUAGE = "ru"
LESSON_STEP_MESSAGES = 2
SUBTOPIC_SEPARATOR = "::"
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
STOPPED_AFTER_RESTART = "Занятие закончено. Что осталось на сегодня: /queue."
RESTARTED = "После перезапуска бота занятие продолжается с другого шага, поэтому последнее сообщение не засчитано. Текущий шаг:"
ALREADY_RUNNING = "Занятие уже идёт. Текущий шаг:"
LEARN_HINT = (
    "Выбор: /learn и номера или названия через запятую, например /learn 1, 3. /learn all — все темы.\n"
    "Подтема через «::», несколько таких через «;»: /learn 3::map; 3::slice"
)


class BadChoice(Exception):
    pass


def _named(name: str, on_offer: Sequence[str], what: str) -> str:
    exact = [offered for offered in on_offer if offered.casefold() == name.casefold()]
    found = exact or [offered for offered in on_offer if name.casefold() in offered.casefold()]
    if len(found) != 1:
        raise BadChoice(f"Не нашёл одну {what} по словам «{name}».")
    return found[0]


def _topic(named: str, names: Sequence[str]) -> str:
    if named.isascii() and named.isdigit():
        if not 1 <= int(named) <= len(names):
            raise BadChoice(f"Темы с номером {named} нет, всего тем {len(names)}.")
        return names[int(named) - 1]
    return _named(named, names, "тему")


def topic_choices(cards: Sequence[Card], argument: str) -> tuple[TopicChoice, ...]:
    names = report.topic_names(cards)
    if argument.strip().casefold() == "all":
        return tuple(TopicChoice(topic=name, subtopics=None) for name in names)
    separator = ";" if SUBTOPIC_SEPARATOR in argument or ";" in argument else ","
    chosen: dict[str, list[str] | None] = {}
    for item in (item.strip() for item in argument.split(separator)):
        if not item:
            continue
        named, narrowed, subtopic = item.partition(SUBTOPIC_SEPARATOR)
        topic = _topic(named.strip(), names)
        if not narrowed:
            chosen[topic] = None
            continue
        known = sorted({card.subtopic for card in cards if card.topic == topic and card.subtopic is not None})
        subtopics = chosen.setdefault(topic, [])
        if subtopics is not None:
            subtopics.append(_named(subtopic.strip(), known, f"подтему темы «{topic}»"))
    if not chosen:
        raise BadChoice("Назовите хотя бы одну тему.")
    return tuple(TopicChoice(topic=topic, subtopics=None if subtopics is None else tuple(subtopics)) for topic, subtopics in chosen.items())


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
        step = self._shown_step()
        return Listening(language=step["language"], question=step["hint"])

    def choose(self, argument: str) -> list[Out]:
        engine = self._open()
        try:
            if argument:
                engine.state.choose_topics(topic_choices(engine.cards, argument))
            listed = report.topics_list(engine.cards, engine.state.all(), engine.state.chosen_topics())
            numbers = range(1, len(report.topic_names(engine.cards)) + 1)
        except BadChoice as error:
            return [Out(f"{error} Список: /learn")]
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
                return [Out("Лимит — целое число новых карточек в день, например /daily 5.")]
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
        if self.active():
            step = self._shown_step()
            yield Out(ALREADY_RUNNING)
            for message in step["messages"][-step["own_messages"] : -1]:
                yield Out(message)
            yield Out(step["messages"][-1], choices=tuple(step["choices"]))
            return
        engine = self._open()
        try:
            turn = engine.start()
        except NoTopicsChosen:
            engine.close()
            yield Out(CHOOSE_FIRST)
            return
        except TutorError as error:
            engine.close()
            yield Out(f"Занятие не началось: {error}")
            return
        self._engine = engine
        yield Out(report.sync_summary(engine.synced, len(engine.cards)))
        yield from self._show(turn)

    def stop(self) -> Iterator[Out]:
        if not self.active():
            yield Out(NOT_RUNNING)
        elif self._engine is None:
            self._leave()
            yield Out(STOPPED_AFTER_RESTART)
        else:
            yield from self._show(self._engine.reply(STOP_COMMAND))

    def hear(self, said: str) -> Iterator[Out]:
        if not self.active():
            yield Out(NOT_RUNNING)
            return
        try:
            if self._engine is None:
                turn = self._rejoined()
                if turn.waiting is None or not self._is_shown_step(turn):
                    yield Out(RESTARTED)
                    yield from self._show(turn)
                    return
            turn = self._engine.reply(said)
        except NoTopicsChosen:
            self._leave()
            yield Out(CHOOSE_FIRST)
            return
        except TutorError as error:
            yield Out(f"Не получилось, шаг не засчитан: {error}\n\nПовторите ответ или закончите занятие: /stop.")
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

    def _rejoined(self) -> Turn:
        engine = self._open()
        try:
            turn = engine.start()
        except BaseException:
            engine.close()
            raise
        self._engine = engine
        return turn

    def _shown_step(self) -> dict:
        stored = self._store.setting(STEP_SETTING)
        if stored is None:
            raise RuntimeError("a study session is marked as running and no step of it is stored")
        return json.loads(stored)

    def _is_shown_step(self, turn: Turn) -> bool:
        shown = self._shown_step()["messages"]
        return tuple(shown[-len(turn.messages) :]) == turn.messages

    def _leave(self) -> None:
        if self._engine is not None:
            self._engine.close()
            self._engine = None
        self._store.set_setting(ACTIVE_SETTING, "off")

    def _show(self, turn: Turn) -> Iterator[Out]:
        if turn.waiting is None:
            self._leave()
            choices: tuple[str, ...] = ()
        else:
            language, hint = self._expected(turn)
            choices = STEP_CHOICES[turn.waiting]
            step = {
                "messages": list(turn.messages),
                "own_messages": LESSON_STEP_MESSAGES if turn.waiting is Waiting.RETELLING else 1,
                "language": language,
                "hint": hint,
                "choices": list(choices),
            }
            self._store.set_setting(STEP_SETTING, json.dumps(step, ensure_ascii=False))
            self._store.set_setting(ACTIVE_SETTING, "on")
        for message in turn.messages[:-1]:
            yield Out(message)
        yield Out(turn.messages[-1], choices=choices)

    def _expected(self, turn: Turn) -> tuple[str, str | None]:
        if turn.waiting is Waiting.RETELLING:
            return LESSON_LANGUAGE, turn.messages[-LESSON_STEP_MESSAGES].splitlines()[0]
        card = next(card for card in self._engine.cards if card.id == turn.card_id)
        return card.language, card.question

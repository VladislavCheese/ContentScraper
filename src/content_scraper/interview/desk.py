import json
import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from content_scraper.cards import Card, fingerprint, load_cards
from content_scraper.interview.assessment import NoSuchQuestion, assess, render_reference, render_report
from content_scraper.interview.engine import Interview, ModelFailed, StaleSession, last_question
from content_scraper.interview.plan import LANGUAGES, InterviewKind, Plan
from content_scraper.interview.records import Assessment, Interviewer, SessionState
from content_scraper.interview.selection import NoCards, Picker, topics_on_offer
from content_scraper.interview.storage import SessionStore

TOPIC_BUTTONS = 20
DEFAULTS = {"kind": "technical", "language": "ru", "topics": "[]", "subtopic": "", "length": "5", "voice": "off"}
KIND_NAMES = {
    InterviewKind.TECHNICAL: "техническое по темам",
    InterviewKind.DESIGN: "system design",
    InterviewKind.BEHAVIOURAL: "поведенческое",
    InterviewKind.RECRUITER: "скрининг с рекрутером",
    InterviewKind.MIXED: "смешанное, как технический раунд",
}
COMMANDS = """\
/kind — вид интервью
/topics — темы, /subtopic — подтема
/length — длина: число вопросов или минуты, например 20m
/language — язык: ru или en
/voice — отвечать ещё и голосом: on или off
/begin — начать интервью
/skip — пропустить вопрос
/end — закончить досрочно
/report — разбор последнего интервью
/answer и номер — эталонный ответ на вопрос из разбора"""


def _named(name: str, on_offer: list[str]) -> list[str]:
    exact = [offered for offered in on_offer if offered.casefold() == name.casefold()]
    return exact or [offered for offered in on_offer if name.casefold() in offered.casefold()]


@dataclass(frozen=True)
class Out:
    text: str
    spoken_in: str | None = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Listening:
    language: str
    question: str


class Desk:
    def __init__(
        self,
        cards_file: Path,
        store: SessionStore,
        model: Interviewer,
        clock: Callable[[], datetime],
        rng: random.Random,
        new_session_id: Callable[[], str],
    ):
        self._cards_file = cards_file
        self._store = store
        self._model = model
        self._clock = clock
        self._rng = rng
        self._new_session_id = new_session_id
        self._interview: Interview | None = None
        self._cards: dict[str, Card] = {}
        self._resume()

    def listening(self) -> Listening | None:
        if self._interview is None:
            return None
        return Listening(self._interview.state.plan.language, self._interview.listening_to())

    def voice_on(self) -> bool:
        return self._setting("voice") == "on"

    def handle(self, text: str) -> Iterator[Out]:
        text = text.strip()
        if text.startswith("/"):
            name, _, argument = text.partition(" ")
            yield from self._command(name.partition("@")[0].lower(), argument.strip())
        elif self._interview is None:
            yield Out("Интервью не идёт. /begin — начать, /start — настройки и команды.")
        else:
            reply = self._interview.hear(text)
            yield from self._after(reply.text, reply.finished)

    def _resume(self) -> None:
        state = self._store.unfinished()
        if state is None:
            return
        cards = self._load_cards()
        try:
            picker = Picker(tuple(cards.values()), state.plan, self._store.cards_to_bring_back(), self._rng)
            self._interview = Interview(cards, picker, self._model, self._clock, state)
        except (StaleSession, NoCards):
            state.finished_at = self._clock()
            state.pending_card_id = None
            self._store.save_state(state)
            return
        self._cards = cards

    def _load_cards(self) -> dict[str, Card]:
        return {card.id: card for card in load_cards(self._cards_file).cards}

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

    def _settings_line(self) -> str:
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
        }
        if name not in handlers:
            yield Out(f"Такой команды нет: {name}\n\n{COMMANDS}")
            return
        yield from handlers[name](argument)

    def _help(self, argument: str) -> Iterator[Out]:
        lines = ["Тренировочное интервью по базе знаний. Отвечайте голосовым сообщением или текстом.", ""]
        if self._interview is not None:
            lines.extend(["Интервью идёт. Последний вопрос:", last_question(self._interview.state.asked[-1]), ""])
        lines.extend([f"Настройки: {self._settings_line()}", "", COMMANDS])
        yield Out("\n".join(lines))

    def _busy(self) -> Out | None:
        if self._interview is None:
            return None
        return Out("Идёт интервью. Сначала закончите его: /end.")

    def _changed(self) -> Out:
        return Out(f"Настройки: {self._settings_line()}")

    def _set_kind(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        if argument not in {kind.value for kind in InterviewKind}:
            listed = "\n".join(f"{kind.value} — {name}" for kind, name in KIND_NAMES.items())
            yield Out(f"Вид интервью:\n{listed}", choices=tuple(f"/kind {kind.value}" for kind in InterviewKind))
            return
        self._store.set_setting("kind", argument)
        self._store.set_setting("topics", "[]")
        self._store.set_setting("subtopic", "")
        yield self._changed()

    def _set_language(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        if argument not in LANGUAGES:
            yield Out("Язык интервью: ru или en.", choices=tuple(f"/language {language}" for language in LANGUAGES))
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
        if argument == "":
            listed = "\n".join(f"{topic} — {count}" for topic, count in on_offer)
            yield Out(
                f"Темы для этого вида и языка, с числом карточек:\n{listed}\n\nНесколько тем — через запятую. /topics all — все темы.",
                choices=("/topics all", *(f"/topics {topic}" for topic, _ in on_offer[:TOPIC_BUTTONS])),
            )
            return
        wanted = [name.strip() for name in argument.split(",") if name.strip()]
        found = [_named(name, [topic for topic, _ in on_offer]) for name in wanted]
        unclear = [name for name, matches in zip(wanted, found) if len(matches) != 1]
        if unclear:
            yield Out(f"Не нашёл одну тему для этого вида и языка по словам: {', '.join(unclear)}. Список: /topics")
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
            yield Out("Подтема уточняет одну тему: сначала выберите ровно одну через /topics.")
            return
        on_offer = sorted(
            {
                card.subtopic
                for card in self._load_cards().values()
                if card.subtopic is not None and card.topic == topics[0] and card.language == self._setting("language")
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
            )
            return
        yield self._changed()

    def _set_length(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        amount = argument.removesuffix("m")
        if not amount.isascii() or not amount.isdigit() or int(amount) == 0:
            yield Out("Длина — число вопросов (например 5) или минуты (например 20m).", choices=("/length 3", "/length 5", "/length 10", "/length 20m"))
            return
        self._store.set_setting("length", f"{int(amount)}m" if argument.endswith("m") else str(int(amount)))
        yield self._changed()

    def _set_voice(self, argument: str) -> Iterator[Out]:
        if argument not in ("on", "off"):
            yield Out("Голосовые ответы интервьюера: on или off.", choices=("/voice on", "/voice off"))
            return
        self._store.set_setting("voice", argument)
        yield self._changed()

    def _begin(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        try:
            plan = self._plan()
            cards = self._load_cards()
            picker = Picker(tuple(cards.values()), plan, self._store.cards_to_bring_back(), self._rng)
        except ValidationError as error:
            yield Out(f"С такими настройками интервью не начать: {'; '.join(issue['msg'] for issue in error.errors())}")
            return
        except NoCards:
            yield Out(f"В базе нет карточек под эти настройки ({self._settings_line()}). Поменяйте вид, язык или темы.")
            return
        interview, reply = Interview.begin(self._new_session_id(), plan, cards, picker, self._model, self._clock)
        self._interview = interview
        self._cards = cards
        self._store.save_state(interview.state)
        yield Out(f"Интервью: {self._settings_line()}. Подходящих карточек: {picker.available()}.")
        yield Out(reply.text, spoken_in=plan.language)

    def _skip(self, argument: str) -> Iterator[Out]:
        if self._interview is None:
            yield Out("Интервью не идёт.")
            return
        reply = self._interview.skip()
        yield from self._after(reply.text, reply.finished)

    def _end(self, argument: str) -> Iterator[Out]:
        if self._interview is None:
            yield Out("Интервью не идёт.")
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
        except ModelFailed as error:
            yield Out(f"Разбор не получился: {error}\n\nОтветы сохранены, повторить разбор: /report.")
            return
        yield Out(render_report(assessment, cards))

    def _assessed(self, state: SessionState, cards: dict[str, Card]) -> Assessment:
        assessment = assess(state, cards, self._model)
        self._store.save_assessment(state, assessment)
        return assessment

    def _report(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        last = self._store.last_finished()
        if last is None:
            yield Out("Завершённых интервью пока нет.")
            return
        state, assessment = last
        cards = self._load_cards()
        if assessment is None:
            if any(asked.card_id not in cards or fingerprint(cards[asked.card_id]) != asked.fingerprint for asked in state.asked):
                yield Out("База изменилась после этого интервью, разбор по нему уже не построить.")
                return
            yield from self._debrief(state, cards)
            return
        yield Out(render_report(assessment, cards))

    def _reference(self, argument: str) -> Iterator[Out]:
        if (busy := self._busy()) is not None:
            yield busy
            return
        last = self._store.last_finished()
        if last is None or last[1] is None:
            yield Out("Эталонные ответы показываются после разбора: /report.")
            return
        if not argument.isascii() or not argument.isdigit():
            yield Out("Укажите номер вопроса из разбора, например /answer 2.")
            return
        try:
            yield Out(render_reference(last[1], self._load_cards(), int(argument)))
        except NoSuchQuestion:
            yield Out(f"В разборе вопросы с 1 по {len(last[1].results)}.")

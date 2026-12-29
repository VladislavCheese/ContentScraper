import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from test_interview_support import ScriptedInterviewer, ScriptedTutor, card, desk_over, everything_covered, map_card, moving_on

from content_scraper.cards import Term

import content_scraper.interview.__main__ as launch

from content_scraper.interview.__main__ import (
    HUB_OFFLINE_VARIABLE,
    MissingVariable,
    converse,
    main,
    owner_id,
    recording_named,
    required,
    study_commands,
)
from content_scraper.interview.desk import IDLE
from content_scraper.interview.phrases import PHRASES
from content_scraper.interview.speech import SpeechError
from content_scraper.study.texts import ASK_TO_RETELL, WRITING_LESSON
from content_scraper.interview.telegram import (
    CALL_SECONDS,
    CAME_WHILE_BUSY,
    LONGEST_RETRY_SECONDS,
    NOT_HEARD,
    POLL_GRACE_SECONDS,
    POLL_SECONDS,
    UPLOAD_SECONDS,
    AnotherCopyPolls,
    FENCE,
    MESSAGE_CHARS,
    OWNER_VARIABLE,
    RETRY_SECONDS,
    TOKEN_VARIABLE,
    Bot,
    TelegramApi,
    TelegramError,
    as_html,
    message_parts,
)

TOKEN = "123456:made-up-token"
TAG = re.compile(r'<(/?)(pre|code|a)((?: (?:href|class)="[^"<>]*")?)>')
ENTITIES = {"&lt;": "<", "&gt;": ">", "&quot;": '"', "&amp;": "&"}
EVERY_SPECIAL_CHARACTER = "a < b && c > d \"quoted\" 'single' </pre> <b>bold</b> &amp; &#42; ` lone mark, [not a link](nowhere) ] [ ) ( _ * ~ | # \\ \u00a0"


def read_as_telegram_reads(html: str) -> tuple[str, list[tuple[str, str, str]]]:
    spans: list[tuple[str, str, str]] = []
    open_tags: list[tuple[str, str, int]] = []
    shown = ""
    end = 0
    for found in TAG.finditer(html):
        shown += _plain(html[end : found.start()])
        end = found.end()
        closing, name, attribute = found.groups()
        if not closing:
            open_tags.append((name, attribute.strip(), len(shown)))
            continue
        opened, with_attribute, start = open_tags.pop()
        assert opened == name
        spans.append((name, with_attribute, shown[start:]))
    assert not open_tags
    return shown + _plain(html[end:]), spans


def _plain(escaped: str) -> str:
    assert "<" not in escaped and ">" not in escaped
    assert re.sub("|".join(ENTITIES), "", escaped).count("&") == 0
    return re.sub("|".join(ENTITIES), lambda entity: ENTITIES[entity.group()], escaped)
OWNER = 4242
STRANGER = 666
VOICE_BYTES = b"OggS-synthetic-voice-message"
EN = PHRASES["en"]


class FakeTelegram:
    def __init__(self):
        self.batches: list[list[dict]] = []
        self.meanwhile: list[list[dict]] = []
        self.calls: list[tuple[str, dict]] = []
        self.voices: list[bytes] = []
        self.files: list[tuple[str, bytes]] = []
        self.file_bytes = VOICE_BYTES
        self.failing: set[str] = set()
        self.polled_by_another_copy = False
        self._update_id = 100
        handler = self._handler()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def will_deliver(self, *messages: dict) -> None:
        self.batches.append(self._numbered(messages))

    def will_deliver_while_the_bot_is_busy(self, *messages: dict) -> None:
        self.meanwhile.append(self._numbered(messages))

    def _numbered(self, messages: tuple[dict, ...]) -> list[dict]:
        batch = []
        for message in messages:
            self._update_id += 1
            batch.append({"update_id": self._update_id, "message": message})
        return batch

    def polls(self) -> list[dict]:
        return [payload for payload in self.sent("getUpdates") if payload["timeout"] > 0]

    @staticmethod
    def _next(queue: list[list[dict]]) -> list[dict]:
        return queue.pop(0) if queue else []

    def sent(self, method: str = "sendMessage") -> list[dict]:
        return [payload for called, payload in self.calls if called == method]

    def texts(self) -> list[str]:
        return [read_as_telegram_reads(payload["text"])[0] for payload in self.sent()]

    def _handler(fake):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _reply(self, status: int, body: bytes, content_type: str = "application/json") -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == f"/file/bot{TOKEN}/voice/file_7.oga":
                    self._reply(200, fake.file_bytes, "audio/ogg")
                else:
                    self._reply(404, b"{}")

            def do_POST(self) -> None:
                prefix = f"/bot{TOKEN}/"
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if not self.path.startswith(prefix):
                    self._reply(401, json.dumps({"ok": False, "description": "Unauthorized"}).encode())
                    return
                method = self.path.removeprefix(prefix)
                if method == "getUpdates" and fake.polled_by_another_copy:
                    described = "Conflict: terminated by other getUpdates request; make sure that only one bot instance is running"
                    self._reply(409, json.dumps({"ok": False, "error_code": 409, "description": described}).encode())
                    return
                if method in fake.failing:
                    self._reply(500, json.dumps({"ok": False, "description": "Internal Server Error"}).encode())
                    return
                if method == "sendVoice":
                    fake.voices.append(body)
                    payload = {}
                elif method in ("sendDocument", "sendPhoto"):
                    fake.files.append((method, body))
                    payload = {}
                else:
                    payload = json.loads(body)
                fake.calls.append((method, payload))
                results = {
                    "getUpdates": lambda: fake._next(fake.batches if payload["timeout"] > 0 else fake.meanwhile),
                    "getFile": lambda: {"file_id": payload["file_id"], "file_path": "voice/file_7.oga"},
                }
                result = results.get(method, lambda: True)()
                self._reply(200, json.dumps({"ok": True, "result": result}).encode())

        return Handler


class FakeEar:
    def __init__(self, heard: str = "It is a hash table."):
        self.heard = heard
        self.recordings: list[tuple[bytes, str, str]] = []

    def hear(self, recording: Path, language: str, hint: str | None) -> str:
        self.recordings.append((recording.read_bytes(), language, hint))
        return self.heard


class FakeVoice:
    def __init__(self, broken: bool = False):
        self.broken = broken
        self.spoken: list[tuple[str, str]] = []

    def speak(self, text: str, language: str, target: Path) -> None:
        if self.broken:
            raise SpeechError("no voice on this machine")
        self.spoken.append((text, language))
        target.write_bytes(b"OggS-spoken-reply")


def text_from(sender: int, text: str) -> dict:
    return {"message_id": 1, "from": {"id": sender}, "chat": {"id": sender, "type": "private"}, "text": text}


def voice_from(sender: int) -> dict:
    return {"message_id": 2, "from": {"id": sender}, "chat": {"id": sender, "type": "private"}, "voice": {"file_id": "voice-7", "duration": 9}}


@pytest.fixture
def telegram():
    fake = FakeTelegram()
    yield fake
    fake.close()


class Setup:
    def __init__(self, telegram: FakeTelegram, tmp_path: Path, model: ScriptedInterviewer, ear=None, voice=None):
        self.http = httpx.Client()
        self.pauses: list[float] = []
        self.ear = ear if ear is not None else FakeEar()
        self.voice = voice if voice is not None else FakeVoice()
        self.tutor = ScriptedTutor()
        self.desk = desk_over(tmp_path, (map_card(terms=(LOAD_FACTOR,)),), model, tutor=self.tutor)
        self.bot = Bot(TelegramApi(self.http, telegram.base_url, TOKEN), OWNER, self.desk, self.ear, self.voice, self.pauses.append)


LOAD_FACTOR = Term(name="load factor", explanation="Entries per bucket at which the map grows.")


def one_question_interview() -> ScriptedInterviewer:
    return ScriptedInterviewer([moving_on(next_question=None)], everything_covered)


def test_the_owner_runs_an_interview_by_text_over_long_polling(telegram, tmp_path):
    setup = Setup(telegram, tmp_path, one_question_interview())
    telegram.will_deliver(text_from(OWNER, "/language en"), text_from(OWNER, "/length 1"))
    telegram.will_deliver(text_from(OWNER, "/begin"))
    telegram.will_deliver(text_from(OWNER, "It is a hash table."))

    for _ in range(4):
        setup.bot.poll()

    assert [payload["offset"] for payload in telegram.polls()] == [0, 103, 104, 105]
    said = telegram.texts()
    assert said[3] == f"{EN.opening} Tell me, How is a map implemented in Go?"
    assert said[4] == EN.closing
    assert said[6].startswith("Interview debrief\nVerdict: hire")
    assert {payload["chat_id"] for payload in telegram.sent()} == {OWNER}
    assert telegram.voices == []


def test_the_bot_is_silent_to_everyone_but_the_owner(telegram, tmp_path):
    model = one_question_interview()
    setup = Setup(telegram, tmp_path, model)
    telegram.will_deliver(text_from(STRANGER, "/start"), text_from(STRANGER, "/begin"), voice_from(STRANGER))
    telegram.will_deliver({"message_id": 3, "chat": {"id": -100, "type": "channel"}, "text": "/begin"})

    setup.bot.poll()
    setup.bot.poll()

    assert {method for method, _ in telegram.calls} == {"getUpdates"}
    assert setup.desk.listening() is None
    assert setup.ear.recordings == []
    assert model.phrased == []


def test_a_voice_message_is_downloaded_recognised_in_the_interview_language_and_answered(telegram, tmp_path):
    model = one_question_interview()
    setup = Setup(telegram, tmp_path, model)
    telegram.will_deliver(text_from(OWNER, "/language en"), text_from(OWNER, "/length 1"), text_from(OWNER, "/begin"))
    telegram.will_deliver(voice_from(OWNER))

    setup.bot.poll()
    setup.bot.poll()

    assert setup.ear.recordings == [(VOICE_BYTES, "en", "Tell me, How is a map implemented in Go? The answer mentions: load factor.")]
    assert all("load factor" not in said for said in telegram.texts()[:4])
    assert [exchange.spoken for exchange in model.turn_requests[0].exchanges] == [False, True]
    assert telegram.sent("getFile") == [{"file_id": "voice-7"}]
    heard = telegram.texts().index(f"Распознано: {setup.ear.heard}")
    assert heard < telegram.texts().index(EN.closing)
    assert setup.desk.listening() is None


def test_with_voice_on_the_interviewer_also_answers_with_a_voice_message(telegram, tmp_path):
    setup = Setup(telegram, tmp_path, one_question_interview())
    telegram.will_deliver(
        text_from(OWNER, "/language en"), text_from(OWNER, "/length 1"), text_from(OWNER, "/voice on"), text_from(OWNER, "/begin")
    )
    telegram.will_deliver(voice_from(OWNER))

    setup.bot.poll()
    setup.bot.poll()

    assert setup.voice.spoken == [(f"{EN.opening} Tell me, How is a map implemented in Go?", "en"), (EN.closing, "en")]
    assert len(telegram.voices) == 2
    assert all(b"OggS-spoken-reply" in body and str(OWNER).encode() in body for body in telegram.voices)
    assert {"chat_id": OWNER, "action": "record_voice"} in telegram.sent("sendChatAction")


def test_a_voice_reply_that_cannot_be_made_leaves_the_text_reply(telegram, tmp_path):
    setup = Setup(telegram, tmp_path, one_question_interview(), voice=FakeVoice(broken=True))
    telegram.will_deliver(
        text_from(OWNER, "/language en"), text_from(OWNER, "/length 1"), text_from(OWNER, "/voice on"), text_from(OWNER, "/begin")
    )

    setup.bot.poll()

    assert telegram.texts()[-2:] == [
        f"{EN.opening} Tell me, How is a map implemented in Go?",
        "Голосом ответить не получилось, ответ выше текстом.",
    ]
    assert setup.desk.listening() is not None


def test_a_voice_message_outside_an_interview_or_without_words_is_explained(telegram, tmp_path):
    setup = Setup(telegram, tmp_path, one_question_interview(), ear=FakeEar(heard="  "))
    telegram.will_deliver(voice_from(OWNER))
    telegram.will_deliver(text_from(OWNER, "/language en"), text_from(OWNER, "/begin"))
    telegram.will_deliver(voice_from(OWNER))
    telegram.will_deliver({"message_id": 4, "from": {"id": OWNER}, "chat": {"id": OWNER}, "sticker": {"file_id": "sticker"}})

    for _ in range(4):
        setup.bot.poll()

    said = telegram.texts()
    assert said[0] == IDLE
    assert said[-2] == "Не расслышал ответ, запиши его ещё раз."
    assert said[-1] == "Принимаю текст и голосовые сообщения."
    assert setup.desk.listening() is not None


def test_a_failed_turn_is_reported_and_the_bot_keeps_serving(telegram, tmp_path):
    model = ScriptedInterviewer([], everything_covered)
    setup = Setup(telegram, tmp_path, model)
    telegram.will_deliver(text_from(OWNER, "/language en"), text_from(OWNER, "/length 1"), text_from(OWNER, "/begin"))
    telegram.will_deliver(text_from(OWNER, "It is a hash table."))
    telegram.will_deliver(text_from(OWNER, "It is a hash table."))

    setup.bot.poll()
    setup.bot.poll()
    model.will_turn(moving_on(next_question=None))
    setup.bot.poll()

    said = telegram.texts()
    assert "Не получилось: IndexError. Ход не засчитан, повтори сообщение." in said
    assert said[-2].startswith("Interview debrief")


def test_an_unreachable_telegram_is_waited_out_without_showing_the_token(telegram, tmp_path, caplog):
    class Stop(Exception):
        pass

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 2:
            raise Stop

    pauses: list[float] = []
    setup = Setup(telegram, tmp_path, one_question_interview())
    bot = Bot(TelegramApi(setup.http, telegram.base_url, TOKEN), OWNER, setup.desk, setup.ear, setup.voice, pause)
    telegram.failing.add("getUpdates")

    with pytest.raises(Stop):
        bot.run()

    assert pauses == [RETRY_SECONDS, 2 * RETRY_SECONDS]
    assert "getUpdates: HTTP 500: Internal Server Error" in caplog.text
    assert TOKEN not in caplog.text


def test_a_refused_call_is_an_error_that_does_not_carry_the_token(telegram):
    with httpx.Client() as http:
        api = TelegramApi(http, telegram.base_url, "wrong-token")

        with pytest.raises(TelegramError, match="HTTP 401: Unauthorized") as raised:
            api.send_text(OWNER, "hello", ())

    assert "wrong-token" not in str(raised.value)


def test_a_choice_of_settings_comes_with_buttons(telegram, tmp_path):
    setup = Setup(telegram, tmp_path, one_question_interview())
    telegram.will_deliver(text_from(OWNER, "/language"), text_from(OWNER, "/language en"))

    setup.bot.poll()

    asked, changed = telegram.sent()
    assert asked["reply_markup"]["keyboard"] == [[{"text": "/language ru"}], [{"text": "/language en"}]]
    assert changed["reply_markup"] == {"remove_keyboard": True}


def test_a_long_report_is_sent_in_parts_cut_at_line_ends():
    lines = [f"line {number} " + "x" * 90 for number in range(100)]

    parts = message_parts("\n".join(lines))

    assert len(parts) == 3
    assert all(len(part) <= MESSAGE_CHARS for part in parts)
    assert "\n".join(parts).splitlines() == lines
    assert message_parts("y" * (MESSAGE_CHARS + 5)) == ["y" * MESSAGE_CHARS, "y" * 5]


def test_a_missing_variable_is_named(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv(TOKEN_VARIABLE, raising=False)
    monkeypatch.setenv(OWNER_VARIABLE, "4242")

    monkeypatch.setenv(HUB_OFFLINE_VARIABLE, "0")
    monkeypatch.delenv(HUB_OFFLINE_VARIABLE)

    assert main(["--data-dir", str(tmp_path), "bot"]) == 2
    assert capsys.readouterr().err.strip() == f"environment variable {TOKEN_VARIABLE} is not set"
    assert os.environ[HUB_OFFLINE_VARIABLE] == "1"

    with pytest.raises(MissingVariable, match=OWNER_VARIABLE):
        required({TOKEN_VARIABLE: TOKEN}, OWNER_VARIABLE)
    with pytest.raises(MissingVariable, match="numeric Telegram user id"):
        owner_id({OWNER_VARIABLE: "@someone"})
    assert owner_id({OWNER_VARIABLE: "4242"}) == 4242


def test_in_local_mode_a_line_that_names_a_file_is_a_recording_and_any_other_line_is_typed(tmp_path):
    recording = tmp_path / "answer.ogg"
    recording.write_bytes(VOICE_BYTES)

    assert recording_named(str(recording)) == recording
    assert recording_named("/skip") is None
    assert recording_named("It is a hash table. " * 200) is None


def test_local_mode_asks_before_it_reads_the_next_line_and_takes_typed_and_recorded_answers(tmp_path):
    recording = tmp_path / "answer.ogg"
    recording.write_bytes(VOICE_BYTES)
    shown: list[str] = []
    model = ScriptedInterviewer([moving_on(), moving_on(next_question=None)], everything_covered)
    desk = desk_over(tmp_path, (map_card(asked_times=300), card("q-goroutine", question="What is a goroutine?")), model)
    ear = FakeEar(heard="A lightweight thread.")
    voice = FakeVoice()

    def typed():
        assert any("How is a map implemented in Go?" in line for line in shown)
        yield "It is a hash table.\n"
        assert any("Here is the next question?" in line for line in shown)
        yield f"{recording}\n"
        yield "/answer 2\n"

    converse(desk, ear, voice, ["/language en", "/length 2", "/voice on"], "/begin", typed(), shown.append)

    assert ear.recordings == [(VOICE_BYTES, "en", "Here is the next question?")]
    assert [line for line in shown if "A lightweight thread." in line][0] == "Распознано: A lightweight thread."
    assert not any(line.startswith("[распознано]") for line in shown)
    assert [language for _, language in voice.spoken] == ["en", "en", "en"]
    assert any(line.startswith("Interview debrief") for line in shown)
    assert any(line.startswith("Question 2. What is a goroutine?") for line in shown)
    assert not any(line.startswith("[ход:") for line in shown)
    assert sum(line.startswith("Настройки: ") for line in shown) == 1


def test_a_lesson_is_split_between_paragraphs_and_never_inside_a_code_block():
    paragraphs = [f"paragraph {number} " + "x" * 90 for number in range(38)]
    code = "\n".join(["```go", *(f"value{number} := {number}" for number in range(40)), "```"])

    parts = message_parts("\n".join([*paragraphs, code, "The fragment prints forty values."]))

    assert len(parts) == 2
    assert all(len(part) <= MESSAGE_CHARS for part in parts)
    assert parts[0].splitlines() == paragraphs
    assert parts[1] == f"{code}\nThe fragment prints forty values."


def test_a_code_block_longer_than_a_message_is_cut_into_blocks_that_each_open_and_close():
    lines = [f"value{number} := {number} // " + "y" * 80 for number in range(100)]
    code = "\n".join(["```go", *lines, "```"])

    parts = message_parts(f"Before the fragment.\n{code}\nAfter the fragment.")

    assert len(parts) == 3
    assert all(len(part) <= MESSAGE_CHARS for part in parts)
    assert parts[0].startswith("Before the fragment.\n```go\n")
    assert parts[-1].endswith(f"{FENCE}\nAfter the fragment.")
    blocks = [part.removeprefix("Before the fragment.\n").removesuffix("\nAfter the fragment.").splitlines() for part in parts]
    assert all(block[0] == "```go" and block[-1] == FENCE for block in blocks)
    assert [line for block in blocks for line in block[1:-1]] == lines


def test_the_owner_studies_in_the_bot_by_voice(telegram, tmp_path):
    setup = Setup(telegram, tmp_path, ScriptedInterviewer(), ear=FakeEar(heard="A map is a hash table."))
    telegram.will_deliver(text_from(OWNER, "/learn 1"), text_from(OWNER, "/study"))
    telegram.will_deliver(voice_from(OWNER))
    telegram.will_deliver(voice_from(STRANGER))

    for _ in range(3):
        setup.bot.poll()

    said = telegram.texts()
    assert said[1:3] == [WRITING_LESSON, "В базе карточек: 1."]
    assert said[3].startswith("Урок: Go · Runtime (после него вопросов: 1)")
    assert '<pre><code class="language-go">fmt.Println(len(m))</code></pre>' in telegram.sent()[3]["text"]
    assert said[4] == ASK_TO_RETELL
    assert telegram.sent()[4]["reply_markup"]["keyboard"] == [[{"text": "/skip"}], [{"text": "/stop"}]]
    assert setup.ear.recordings == [(VOICE_BYTES, "ru", "load factor, Runtime")]
    assert setup.tutor.heard_aloud == ["A map is a hash table."]
    assert said[5:8] == [
        "Распознано: A map is a hash table.",
        "Читаю пересказ.",
        "Feedback on: A map is a hash table.\n\nДальше вопросы по уроку без подсказок: 1.",
    ]
    assert said[8] == "Вопрос · Go\n\nHow is a map implemented in Go?"
    assert len(said) == 9
    assert telegram.voices == []


def test_local_mode_runs_a_study_session_with_typed_and_recorded_answers(tmp_path):
    recording = tmp_path / "retelling.ogg"
    recording.write_bytes(VOICE_BYTES)
    shown: list[str] = []
    tutor = ScriptedTutor()
    desk = desk_over(tmp_path, (map_card(),), ScriptedInterviewer(), tutor=tutor)
    ear = FakeEar(heard="A map is a hash table.")

    def typed():
        assert ASK_TO_RETELL in shown
        yield f"{recording}\n"
        assert "Вопрос · Go\n\nHow is a map implemented in Go?" in shown
        yield "Buckets of eight entries.\n"
        yield "/progress\n"

    converse(desk, ear, FakeVoice(), ["/learn 1"], "/study", typed(), shown.append)

    assert WRITING_LESSON in shown
    assert ear.recordings == [(VOICE_BYTES, "ru", "Runtime")]
    assert "Распознано: A map is a hash table." in shown
    assert not any(line.startswith("[распознано]") for line in shown)
    assert (tutor.heard, tutor.heard_aloud) == (["A map is a hash table.", "Buckets of eight entries."], ["A map is a hash table."])
    assert any(line.startswith("Оценка: Good, вспомнил.") for line in shown)
    assert any(line.startswith("Go: новых 0, учу 1") for line in shown)
    assert desk.listening() is None


def test_local_study_mode_takes_its_topics_and_daily_limit_from_the_command_line():
    parser_like = type("Args", (), {"learn": "1, 3", "daily": 5})
    nothing_named = type("Args", (), {"learn": None, "daily": None})

    assert study_commands(parser_like) == ["/learn 1, 3", "/daily 5"]
    assert study_commands(nothing_named) == []


def test_a_message_sent_while_the_bot_was_still_answering_is_not_taken_for_an_answer(telegram, tmp_path):
    model = ScriptedInterviewer([moving_on(next_question=None)], everything_covered)
    setup = Setup(telegram, tmp_path, model)
    telegram.will_deliver(text_from(OWNER, "/language en"), text_from(OWNER, "/length 1"), text_from(OWNER, "/begin"), text_from(OWNER, "Are you there?"))
    telegram.will_deliver_while_the_bot_is_busy(voice_from(OWNER), text_from(STRANGER, "/begin"))
    telegram.will_deliver_while_the_bot_is_busy(text_from(OWNER, "/voice on"))

    setup.bot.poll()

    said = telegram.texts()
    assert said[3:] == [f"{EN.opening} Tell me, How is a map implemented in Go?", CAME_WHILE_BUSY, CAME_WHILE_BUSY, said[-1]]
    assert said[-1].startswith("Настройки:") and "голос: on" in said[-1]
    assert model.turn_requests == [] and setup.ear.recordings == []
    assert setup.desk.listening() is not None

    telegram.will_deliver(text_from(OWNER, "It is a hash table."))
    setup.bot.poll()

    assert len(model.turn_requests) == 1
    assert [payload["offset"] for payload in telegram.polls()] == [0, 108]


class EarThatTakesItsTime(FakeEar):
    def __init__(self, telegram: FakeTelegram, shown_meanwhile: int):
        super().__init__()
        self._telegram = telegram
        self._shown_meanwhile = shown_meanwhile
        self.shown_before: int | None = None

    def hear(self, recording: Path, language: str, hint: str | None) -> str:
        self.shown_before = len(self._telegram.sent("sendChatAction"))
        never = threading.Event()
        for _ in range(2000):
            if len(self._telegram.sent("sendChatAction")) >= self.shown_before + self._shown_meanwhile:
                break
            never.wait(0.005)
        return super().hear(recording, language, hint)


def test_the_owner_sees_that_the_bot_is_busy_from_the_first_second_and_for_as_long_as_a_step_takes(telegram, tmp_path):
    ear = EarThatTakesItsTime(telegram, shown_meanwhile=3)
    setup = Setup(telegram, tmp_path, one_question_interview(), ear=ear)
    bot = Bot(TelegramApi(setup.http, telegram.base_url, TOKEN), OWNER, setup.desk, ear, setup.voice, setup.pauses.append, activity_seconds=0.01)
    telegram.will_deliver(text_from(OWNER, "/language en"), text_from(OWNER, "/length 1"), text_from(OWNER, "/begin"))
    telegram.will_deliver(voice_from(OWNER))

    bot.poll()
    before_the_answer = len(telegram.sent("sendChatAction"))
    bot.poll()

    assert ear.shown_before == before_the_answer + 1
    assert len(telegram.sent("sendChatAction")) >= before_the_answer + 4
    assert {payload["action"] for payload in telegram.sent("sendChatAction")} == {"typing"}
    assert EN.closing in telegram.texts()


def test_in_local_mode_a_recording_without_speech_is_asked_for_again_and_is_not_an_answer(tmp_path):
    recording = tmp_path / "silence.ogg"
    recording.write_bytes(VOICE_BYTES)
    shown: list[str] = []
    model = one_question_interview()
    desk = desk_over(tmp_path, (map_card(),), model)

    converse(desk, FakeEar(heard=""), FakeVoice(), ["/language en", "/length 1"], "/begin", [f"{recording}\n"], shown.append)

    assert NOT_HEARD in shown
    assert model.turn_requests == []
    assert desk.listening() is not None


def test_code_goes_as_code_and_a_titled_link_as_a_link():
    text = "Run `go vet ./...` first.\n```go\nif a < b && ok {\n\treturn &v\n}\n```\nSee [the <spec> & more](https://example.test/a?b=1&c=\"2\")."

    shown, spans = read_as_telegram_reads(as_html(text))

    assert shown == "Run go vet ./... first.\nif a < b && ok {\n\treturn &v\n}\nSee the <spec> & more."
    assert spans == [
        ("code", "", "go vet ./..."),
        ("code", 'class="language-go"', "if a < b && ok {\n\treturn &v\n}"),
        ("pre", "", "if a < b && ok {\n\treturn &v\n}"),
        ("a", 'href="https://example.test/a?b=1&amp;c=&quot;2&quot;"', "the <spec> & more"),
    ]


@pytest.mark.parametrize(
    "written, shown_as",
    [
        (EVERY_SPECIAL_CHARACTER, EVERY_SPECIAL_CHARACTER),
        (f"`{EVERY_SPECIAL_CHARACTER.replace('`', '')}`", EVERY_SPECIAL_CHARACTER.replace("`", "")),
        (f"```\n{EVERY_SPECIAL_CHARACTER}\n```", EVERY_SPECIAL_CHARACTER),
        (f"```a \"lang\" <x>\n{EVERY_SPECIAL_CHARACTER}\n```", EVERY_SPECIAL_CHARACTER),
        (f"```go\n{EVERY_SPECIAL_CHARACTER}", EVERY_SPECIAL_CHARACTER),
        ("```\n```", "```\n```"),
        ("[`code` & <title>](https://example.test/x)", "`code` & <title>"),
        ("[title](javascript:alert(1)) and [title](https://example.test/a b)", "[title](javascript:alert(1)) and [title](https://example.test/a b)"),
    ],
)
def test_no_text_can_break_the_markup(written, shown_as):
    assert read_as_telegram_reads(as_html(written))[0] == shown_as


def test_every_part_of_a_long_message_is_whole_markup_within_the_limit():
    lines = [f"value{number} := a < b && {number} // " + "y" * 80 for number in range(100)]
    code = "\n".join(["```go", *lines, "```"])

    parts = message_parts(f"Before `the` fragment.\n{code}\nAfter [the](https://example.test/x) fragment.")
    read = [read_as_telegram_reads(as_html(part)) for part in parts]

    assert all(len(shown) <= MESSAGE_CHARS for shown, _ in read)
    assert [line for _, spans in read for name, _, text in spans if name == "pre" for line in text.splitlines()] == lines


def test_messages_are_sent_as_markup(telegram, tmp_path):
    Setup(telegram, tmp_path, ScriptedInterviewer())
    api = TelegramApi(httpx.Client(), telegram.base_url, TOKEN)

    api.send_text(OWNER, "Compare `a < b` & co.", ())

    assert [(payload["parse_mode"], payload["text"]) for payload in telegram.sent()] == [("HTML", "Compare <code>a &lt; b</code> &amp; co.")]


class Stop(Exception):
    pass


class ApiThatAnswersAsScripted:
    def __init__(self, *answers):
        self._answers = list(answers)

    def updates(self, offset: int) -> list[dict]:
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_an_outage_is_waited_out_with_a_growing_pause_and_written_down_once(tmp_path, caplog):
    no_network = httpx.ConnectError("nodename nor servname provided")
    api = ApiThatAnswersAsScripted(*[no_network] * 7, [], httpx.ReadTimeout("slept"), Stop())
    pauses: list[float] = []
    setup_desk = desk_over(tmp_path, (map_card(),), one_question_interview(), tutor=ScriptedTutor())
    bot = Bot(api, OWNER, setup_desk, FakeEar(), FakeVoice(), pauses.append)

    with caplog.at_level("INFO"), pytest.raises(Stop):
        bot.run()

    assert pauses == [5.0, 10.0, 20.0, 40.0, LONGEST_RETRY_SECONDS, LONGEST_RETRY_SECONDS, LONGEST_RETRY_SECONDS, 5.0]
    assert LONGEST_RETRY_SECONDS == 60.0
    lines = [record.getMessage() for record in caplog.records if record.name == "content_scraper.interview.telegram"]
    assert lines == [
        "Telegram does not answer: ConnectError; trying again with a growing pause",
        "Telegram answers again after 7 failed attempts",
        "Telegram does not answer: ReadTimeout; trying again with a growing pause",
    ]


def test_when_another_copy_polls_with_the_same_token_the_bot_stops_at_once(telegram, tmp_path, caplog):
    setup = Setup(telegram, tmp_path, one_question_interview())
    telegram.polled_by_another_copy = True

    with pytest.raises(AnotherCopyPolls, match="HTTP 409: Conflict: terminated by other getUpdates request") as stopped:
        setup.bot.run()

    assert setup.pauses == [] and len(telegram.calls) == 0
    assert TOKEN not in str(stopped.value) and TOKEN not in caplog.text


def test_the_command_ends_with_its_own_code_and_one_line_when_another_copy_polls(monkeypatch, caplog, tmp_path):
    def stopped(args) -> None:
        raise AnotherCopyPolls("getUpdates: HTTP 409: Conflict: terminated by other getUpdates request")

    monkeypatch.setattr(launch, "run_bot", stopped)

    with caplog.at_level("INFO"):
        code = main(["--data-dir", str(tmp_path), "bot"])

    assert code == launch.ANOTHER_COPY_EXIT_CODE == 3
    assert [record.getMessage() for record in caplog.records] == [
        "another copy of the bot polls Telegram with the same token, this copy stops: getUpdates: HTTP 409: Conflict: terminated by other getUpdates request"
    ]


def test_no_call_to_telegram_waits_for_an_answer_without_a_limit(tmp_path):
    waits: dict[str, dict] = {}

    def answered(request: httpx.Request) -> httpx.Response:
        waits[request.url.path.rsplit("/", 1)[-1]] = request.extensions["timeout"]
        return httpx.Response(200, json={"ok": True, "result": []})

    recording = tmp_path / "reply.ogg"
    recording.write_bytes(VOICE_BYTES)
    with httpx.Client(transport=httpx.MockTransport(answered)) as http:
        api = TelegramApi(http, "https://telegram.invalid", TOKEN)
        api.me()
        api.updates(0)
        api.send_text(OWNER, "hello", ())
        api.show_activity(OWNER, "typing")
        api.send_voice(OWNER, recording)
        api.send_file(OWNER, recording)

    assert {method: wait["read"] for method, wait in waits.items()} == {
        "getMe": CALL_SECONDS,
        "getUpdates": POLL_SECONDS + POLL_GRACE_SECONDS,
        "sendMessage": CALL_SECONDS,
        "sendChatAction": CALL_SECONDS,
        "sendVoice": UPLOAD_SECONDS,
        "sendDocument": UPLOAD_SECONDS,
    }
    assert all(wait["connect"] is not None for wait in waits.values())

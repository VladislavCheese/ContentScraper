import logging
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

from content_scraper.interview.desk import IDLE, Desk
from content_scraper.interview.records import Out
from content_scraper.interview.speech import Ear, SpeechError, Voice

API_BASE = "https://api.telegram.org"
TOKEN_VARIABLE = "TELEGRAM_BOT_TOKEN"
OWNER_VARIABLE = "TELEGRAM_OWNER_ID"
POLL_SECONDS = 50
POLL_GRACE_SECONDS = 15
RETRY_SECONDS = 5.0
LONGEST_RETRY_SECONDS = 60.0
CALL_SECONDS = 30.0
UPLOAD_SECONDS = 120.0
POLL_METHOD = "getUpdates"
ACTIVITY_SECONDS = 4.0
NOT_HEARD = "Не расслышал ответ, запиши его ещё раз."
CAME_WHILE_BUSY = (
    "Это сообщение пришло, пока я готовил ответ на предыдущее, поэтому оно не засчитано. "
    "Если это ответ на то, что сейчас на экране, пришли его ещё раз."
)
MESSAGE_CHARS = 4000
FENCE = "```"
MARKUP = "HTML"
CODE_OR_LINK = re.compile(r"`(?P<code>[^`\n]+)`|\[(?P<title>[^\[\]\n]+)\]\((?P<url>https?://[^\s()]+)\)")
LANGUAGE = re.compile(r"[A-Za-z0-9_+#.-]+")

logger = logging.getLogger(__name__)


class TelegramError(Exception):
    pass


class AnotherCopyPolls(TelegramError):
    pass


def retry_pause(failures_so_far: int) -> float:
    return min(RETRY_SECONDS * 2**failures_so_far, LONGEST_RETRY_SECONDS)


def _opens_code(line: str) -> bool:
    return line.lstrip().startswith(FENCE)


def _lines_and_code_blocks(text: str) -> list[str]:
    units: list[str] = []
    block: list[str] | None = None
    for line in text.split("\n"):
        if block is None:
            if _opens_code(line):
                block = [line]
            else:
                units.append(line)
            continue
        block.append(line)
        if line.strip() == FENCE:
            units.append("\n".join(block))
            block = None
    if block is not None:
        units.append("\n".join(block))
    return units


def _cut(line: str, room: int) -> list[str]:
    return [line[start : start + room] for start in range(0, len(line), room)] or [""]


def _code_block_in_pieces(block: str) -> list[str]:
    opening, *body = block.split("\n")
    if body and body[-1].strip() == FENCE:
        body = body[:-1]
    room = MESSAGE_CHARS - len(opening) - len(FENCE) - 2
    pieces: list[list[str]] = [[]]
    for line in (cut for line in body for cut in _cut(line, room)):
        if pieces[-1] and sum(len(kept) + 1 for kept in pieces[-1]) + len(line) > room:
            pieces.append([])
        pieces[-1].append(line)
    return ["\n".join([opening, *piece, FENCE]) for piece in pieces]


def message_parts(text: str) -> list[str]:
    parts: list[str] = []
    part = ""
    for unit in _lines_and_code_blocks(text):
        if len(unit) > MESSAGE_CHARS:
            pieces = _code_block_in_pieces(unit) if _opens_code(unit) else _cut(unit, MESSAGE_CHARS)
        else:
            pieces = [unit]
        for piece in pieces:
            if part and len(part) + 1 + len(piece) > MESSAGE_CHARS:
                parts.append(part)
                part = piece
            else:
                part = f"{part}\n{piece}" if part else piece
    if part.strip():
        parts.append(part)
    return parts


def _escaped(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _line_as_html(line: str) -> str:
    html: list[str] = []
    end = 0
    for found in CODE_OR_LINK.finditer(line):
        html.append(_escaped(line[end : found.start()]))
        end = found.end()
        if found["code"] is not None:
            html.append(f"<code>{_escaped(found['code'])}</code>")
        else:
            address = _escaped(found["url"]).replace('"', "&quot;")
            html.append(f'<a href="{address}">{_escaped(found["title"])}</a>')
    html.append(_escaped(line[end:]))
    return "".join(html)


def _code_block_as_html(block: str) -> str:
    opening, *body = block.split("\n")
    if body and body[-1].strip() == FENCE:
        body = body[:-1]
    code = _escaped("\n".join(body))
    if not code.strip():
        return _escaped(block)
    language = opening.strip().removeprefix(FENCE).strip()
    if LANGUAGE.fullmatch(language):
        return f'<pre><code class="language-{language}">{code}</code></pre>'
    return f"<pre>{code}</pre>"


def as_html(text: str) -> str:
    return "\n".join(_code_block_as_html(unit) if _opens_code(unit) else _line_as_html(unit) for unit in _lines_and_code_blocks(text))


@contextmanager
def every(seconds: float, action: Callable[[], None]) -> Iterator[None]:
    done = threading.Event()

    def repeat() -> None:
        while not done.wait(seconds):
            try:
                action()
            except (httpx.TransportError, TelegramError):
                return

    worker = threading.Thread(target=repeat, daemon=True)
    worker.start()
    try:
        yield
    finally:
        done.set()
        worker.join()


PICTURE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg"})
MAX_DOCUMENT_BYTES = 512 * 1024


class TelegramApi:
    def __init__(self, http: httpx.Client, base_url: str, token: str):
        self._http = http
        self._base_url = base_url
        self._token = token

    def _call(self, method: str, timeout: float = CALL_SECONDS, **request) -> object:
        response = self._http.post(f"{self._base_url}/bot{self._token}/{method}", timeout=timeout, **request)
        try:
            payload = response.json()
        except ValueError as error:
            raise TelegramError(f"{method}: HTTP {response.status_code} without a JSON body") from error
        if method == POLL_METHOD and response.status_code == httpx.codes.CONFLICT:
            raise AnotherCopyPolls(f"{method}: HTTP {response.status_code}: {payload.get('description')}")
        if response.status_code != httpx.codes.OK or payload.get("ok") is not True:
            raise TelegramError(f"{method}: HTTP {response.status_code}: {payload.get('description')}")
        return payload["result"]

    def me(self) -> dict:
        return self._call("getMe")

    def updates(self, offset: int) -> list[dict]:
        return self._call(
            POLL_METHOD,
            timeout=POLL_SECONDS + POLL_GRACE_SECONDS,
            json={"offset": offset, "timeout": POLL_SECONDS, "allowed_updates": ["message"]},
        )

    def arrived_by_now(self, offset: int) -> list[dict]:
        return self._call(POLL_METHOD, json={"offset": offset, "timeout": 0, "allowed_updates": ["message"]})

    def send_text(self, chat_id: int, text: str, choices: tuple[str, ...]) -> None:
        markup = (
            {"keyboard": [[{"text": choice}] for choice in choices], "resize_keyboard": True, "one_time_keyboard": True}
            if choices
            else {"remove_keyboard": True}
        )
        self._call("sendMessage", json={"chat_id": chat_id, "text": as_html(text), "parse_mode": MARKUP, "reply_markup": markup})

    def send_voice(self, chat_id: int, recording: Path) -> None:
        with recording.open("rb") as voice:
            self._call("sendVoice", timeout=UPLOAD_SECONDS, data={"chat_id": str(chat_id)}, files={"voice": (recording.name, voice, "audio/ogg")})

    def send_file(self, chat_id: int, file: Path) -> None:
        method, field = ("sendPhoto", "photo") if file.suffix.lower() in PICTURE_SUFFIXES else ("sendDocument", "document")
        with file.open("rb") as content:
            self._call(method, timeout=UPLOAD_SECONDS, data={"chat_id": str(chat_id)}, files={field: (file.name, content)})

    def show_activity(self, chat_id: int, activity: str) -> None:
        self._call("sendChatAction", json={"chat_id": chat_id, "action": activity})

    def download(self, file_id: str, target: Path) -> None:
        described = self._call("getFile", json={"file_id": file_id})
        response = self._http.get(f"{self._base_url}/file/bot{self._token}/{described['file_path']}", timeout=UPLOAD_SECONDS)
        if response.status_code != httpx.codes.OK:
            raise TelegramError(f"downloading a voice message: HTTP {response.status_code}")
        target.write_bytes(response.content)


class Bot:
    def __init__(
        self,
        api: TelegramApi,
        owner_id: int,
        desk: Desk,
        ear: Ear,
        voice: Voice,
        pause: Callable[[float], None] = time.sleep,
        activity_seconds: float = ACTIVITY_SECONDS,
    ):
        self._api = api
        self._owner_id = owner_id
        self._desk = desk
        self._ear = ear
        self._voice = voice
        self._pause = pause
        self._activity_seconds = activity_seconds
        self._offset = 0
        self._chat_id: int | None = None
        desk.notices_to(self._notice)

    def run(self) -> None:
        failures = 0
        while True:
            try:
                self.poll()
            except AnotherCopyPolls:
                raise
            except (httpx.TransportError, TelegramError) as error:
                if failures == 0:
                    detail = str(error) if isinstance(error, TelegramError) else type(error).__name__
                    logger.warning("Telegram does not answer: %s; trying again with a growing pause", detail)
                self._pause(retry_pause(failures))
                failures += 1
            else:
                if failures:
                    logger.info("Telegram answers again after %d failed attempts", failures)
                failures = 0

    def poll(self) -> None:
        updates = self._api.updates(self._offset)
        replied = False
        while updates:
            for update in updates:
                self._offset = update["update_id"] + 1
                replied = self._handle(update, sent_before_the_last_reply=replied) or replied
            updates = self._api.arrived_by_now(self._offset) if replied else []

    def _handle(self, update: dict, sent_before_the_last_reply: bool) -> bool:
        message = update.get("message")
        if message is None or message.get("from", {}).get("id") != self._owner_id:
            return False
        chat_id = message["chat"]["id"]
        self._chat_id = chat_id
        if sent_before_the_last_reply and not message.get("text", "").startswith("/"):
            self._api.send_text(chat_id, CAME_WHILE_BUSY, ())
            return True
        try:
            self._api.show_activity(chat_id, "typing")
            with every(self._activity_seconds, lambda: self._api.show_activity(chat_id, "typing")):
                self._turn(message, chat_id)
        except (httpx.TransportError, TelegramError):
            raise
        except Exception as error:
            logger.exception("a turn failed")
            self._api.send_text(chat_id, f"Не получилось: {type(error).__name__}. Ход не засчитан, повтори сообщение.", ())
        return True

    def _turn(self, message: dict, chat_id: int) -> None:
        started = time.monotonic()
        if "document" in message:
            for out in self._handed_in(message["document"], chat_id):
                self._send(chat_id, out)
            return
        said = self._said(message, chat_id)
        if said is None:
            return
        heard = time.monotonic()
        for out in self._desk.handle(said, spoken="voice" in message):
            self._send(chat_id, out)
        logger.info("turn: speech %.1f s, reply %.1f s", heard - started, time.monotonic() - heard)

    def _handed_in(self, document: dict, chat_id: int) -> Iterator[Out]:
        with tempfile.TemporaryDirectory() as scratch:
            received = Path(scratch) / "document"
            self._api.download(document["file_id"], received)
            content = received.read_bytes()
        if len(content) > MAX_DOCUMENT_BYTES:
            yield Out(f"Файл больше {MAX_DOCUMENT_BYTES // 1024} КБ, как решение или схему его не принимаю.")
            return
        yield from self._desk.hand_in(document["file_name"], content)

    def _said(self, message: dict, chat_id: int) -> str | None:
        if "text" in message:
            return message["text"]
        if "voice" not in message:
            self._api.send_text(chat_id, "Принимаю текст и голосовые сообщения.", ())
            return None
        listening = self._desk.listening()
        if listening is None:
            self._api.send_text(chat_id, IDLE, ())
            return None
        with tempfile.TemporaryDirectory() as scratch:
            recording = Path(scratch) / "answer.ogg"
            self._api.download(message["voice"]["file_id"], recording)
            said = self._ear.hear(recording, listening.language, listening.hint)
        if not said.strip():
            self._api.send_text(chat_id, NOT_HEARD, ())
            return None
        return said

    def _notice(self, text: str) -> None:
        if self._chat_id is None:
            raise RuntimeError("a notice arrived before any message of the owner")
        self._say(self._chat_id, text, ())

    def _say(self, chat_id: int, text: str, choices: tuple[str, ...]) -> None:
        for part in message_parts(text):
            self._api.send_text(chat_id, part, choices)

    def _send(self, chat_id: int, out: Out) -> None:
        self._say(chat_id, out.text if out.in_the_chat is None else out.in_the_chat, out.choices)
        for file in out.files:
            self._api.send_file(chat_id, file)
        if out.spoken_in is None or not self._desk.voice_on():
            return
        self._api.show_activity(chat_id, "record_voice")
        with tempfile.TemporaryDirectory() as scratch:
            recording = Path(scratch) / "reply.ogg"
            try:
                self._voice.speak(out.text, out.spoken_in, recording)
            except SpeechError as error:
                logger.warning("no voice reply: %s", error)
                self._api.send_text(chat_id, "Голосом ответить не получилось, ответ выше текстом.", ())
                return
            self._api.send_voice(chat_id, recording)

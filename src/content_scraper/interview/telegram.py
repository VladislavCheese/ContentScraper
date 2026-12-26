import logging
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from content_scraper.interview.desk import Desk, Out
from content_scraper.interview.speech import Ear, SpeechError, Voice

API_BASE = "https://api.telegram.org"
TOKEN_VARIABLE = "TELEGRAM_BOT_TOKEN"
OWNER_VARIABLE = "TELEGRAM_OWNER_ID"
POLL_SECONDS = 50
POLL_GRACE_SECONDS = 15
RETRY_SECONDS = 5.0
MESSAGE_CHARS = 4000

logger = logging.getLogger(__name__)


class TelegramError(Exception):
    pass


def message_parts(text: str) -> list[str]:
    parts: list[str] = []
    part = ""
    for line in text.split("\n"):
        while len(line) > MESSAGE_CHARS:
            if part:
                parts.append(part)
                part = ""
            parts.append(line[:MESSAGE_CHARS])
            line = line[MESSAGE_CHARS:]
        if part and len(part) + 1 + len(line) > MESSAGE_CHARS:
            parts.append(part)
            part = line
        else:
            part = f"{part}\n{line}" if part else line
    if part.strip():
        parts.append(part)
    return parts


class TelegramApi:
    def __init__(self, http: httpx.Client, base_url: str, token: str):
        self._http = http
        self._base_url = base_url
        self._token = token

    def _call(self, method: str, timeout: float | None = None, **request) -> object:
        response = self._http.post(f"{self._base_url}/bot{self._token}/{method}", timeout=timeout, **request)
        try:
            payload = response.json()
        except ValueError as error:
            raise TelegramError(f"{method}: HTTP {response.status_code} without a JSON body") from error
        if response.status_code != httpx.codes.OK or payload.get("ok") is not True:
            raise TelegramError(f"{method}: HTTP {response.status_code}: {payload.get('description')}")
        return payload["result"]

    def updates(self, offset: int) -> list[dict]:
        return self._call(
            "getUpdates",
            timeout=POLL_SECONDS + POLL_GRACE_SECONDS,
            json={"offset": offset, "timeout": POLL_SECONDS, "allowed_updates": ["message"]},
        )

    def send_text(self, chat_id: int, text: str, choices: tuple[str, ...]) -> None:
        markup = (
            {"keyboard": [[{"text": choice}] for choice in choices], "resize_keyboard": True, "one_time_keyboard": True}
            if choices
            else {"remove_keyboard": True}
        )
        self._call("sendMessage", json={"chat_id": chat_id, "text": text, "reply_markup": markup})

    def send_voice(self, chat_id: int, recording: Path) -> None:
        with recording.open("rb") as voice:
            self._call("sendVoice", data={"chat_id": str(chat_id)}, files={"voice": (recording.name, voice, "audio/ogg")})

    def show_activity(self, chat_id: int, activity: str) -> None:
        self._call("sendChatAction", json={"chat_id": chat_id, "action": activity})

    def download(self, file_id: str, target: Path) -> None:
        described = self._call("getFile", json={"file_id": file_id})
        response = self._http.get(f"{self._base_url}/file/bot{self._token}/{described['file_path']}")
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
    ):
        self._api = api
        self._owner_id = owner_id
        self._desk = desk
        self._ear = ear
        self._voice = voice
        self._pause = pause
        self._offset = 0

    def run(self) -> None:
        while True:
            try:
                self.poll()
            except (httpx.TransportError, TelegramError) as error:
                detail = str(error) if isinstance(error, TelegramError) else type(error).__name__
                logger.warning("Telegram did not answer: %s", detail)
                self._pause(RETRY_SECONDS)

    def poll(self) -> None:
        for update in self._api.updates(self._offset):
            self._offset = update["update_id"] + 1
            self._handle(update)

    def _handle(self, update: dict) -> None:
        message = update.get("message")
        if message is None or message.get("from", {}).get("id") != self._owner_id:
            return
        chat_id = message["chat"]["id"]
        try:
            started = time.monotonic()
            said = self._said(message, chat_id)
            if said is None:
                return
            heard = time.monotonic()
            self._api.show_activity(chat_id, "typing")
            for out in self._desk.handle(said):
                self._send(chat_id, out)
            logger.info("turn: speech %.1f s, reply %.1f s", heard - started, time.monotonic() - heard)
        except (httpx.TransportError, TelegramError):
            raise
        except Exception as error:
            logger.exception("a turn failed")
            self._api.send_text(chat_id, f"Не получилось: {type(error).__name__}. Ход не засчитан, повторите сообщение.", ())

    def _said(self, message: dict, chat_id: int) -> str | None:
        if "text" in message:
            return message["text"]
        if "voice" not in message:
            self._api.send_text(chat_id, "Принимаю текст и голосовые сообщения.", ())
            return None
        listening = self._desk.listening()
        if listening is None:
            self._api.send_text(chat_id, "Интервью не идёт. /begin — начать, /start — настройки и команды.", ())
            return None
        with tempfile.TemporaryDirectory() as scratch:
            recording = Path(scratch) / "answer.ogg"
            self._api.download(message["voice"]["file_id"], recording)
            said = self._ear.hear(recording, listening.language, listening.question)
        if not said.strip():
            self._api.send_text(chat_id, "Не расслышал ответ, запишите его ещё раз.", ())
            return None
        return said

    def _send(self, chat_id: int, out: Out) -> None:
        for part in message_parts(out.text):
            self._api.send_text(chat_id, part, out.choices)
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

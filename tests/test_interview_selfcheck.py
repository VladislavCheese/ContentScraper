import json
from pathlib import Path

import httpx
from test_interview_support import STARTED_AT, ScriptedInterviewer, card, desk_over, map_card, outline_of

from content_scraper.cards import CARDS_VERSION, save_cards
from content_scraper.interview.__main__ import run_check
from content_scraper.interview.selfcheck import NotInCache, Surroundings, check
from content_scraper.interview.speech import WHISPER_MODEL
from content_scraper.interview.telegram import OWNER_VARIABLE, TOKEN_VARIABLE, TelegramError

TOKEN = "123456:made-up-token"
VOICES_LISTED = "Milena (Russian (Russia)) ru_RU    # Здравствуйте!\nSamantha (English (US)) en_US    # Hello!\nSamanthaX en_US # no\n"
WITH_BOT = {TOKEN_VARIABLE: TOKEN, OWNER_VARIABLE: "4242"}


def surroundings(
    environment=WITH_BOT,
    missing_programs=(),
    model_files=("config.json", "weights.safetensors"),
    voices=VOICES_LISTED,
    telegram_refuses: Exception | None = None,
    asked_telegram: list[str] | None = None,
) -> Surroundings:
    def cached(model: str):
        assert model == WHISPER_MODEL
        if model_files is None:
            raise NotInCache(model)
        return set(model_files)

    def accepted(token: str) -> None:
        if asked_telegram is not None:
            asked_telegram.append(token)
        if telegram_refuses is not None:
            raise telegram_refuses

    return Surroundings(
        environment=environment,
        which=lambda program: None if program in missing_programs else f"/somewhere/{Path(program).name}",
        cached_model_files=cached,
        system_voices=lambda: voices,
        bot_accepted=accepted,
    )


def base(tmp_path: Path) -> Path:
    cards = (map_card(), card("q-goroutine"))
    save_cards(tmp_path / "cards.json", cards, (), outline_of(cards), STARTED_AT)
    return tmp_path


def test_when_everything_is_in_place_the_check_says_so_in_one_line_and_creates_nothing(tmp_path):
    shown: list[str] = []
    asked: list[str] = []

    code = run_check(base(tmp_path), surroundings(asked_telegram=asked), shown.append)

    assert code == 0
    assert shown == [
        f"Всё на месте: карточки версии {CARDS_VERSION}, 2 шт.; учёба ещё не начиналась; "
        "программы, голоса и модель распознавания есть; Telegram принял токен бота."
    ]
    assert asked == [TOKEN]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["cards.json"]


def test_a_study_state_that_exists_is_opened(tmp_path):
    desk = desk_over(base(tmp_path), (map_card(), card("q-goroutine")), ScriptedInterviewer())
    list(desk.handle("/learn 1"))

    problems, all_fine = check(tmp_path, surroundings())

    assert problems == []
    assert "состояние учёбы открывается" in all_fine

    (tmp_path / "study" / "state.sqlite").write_bytes(b"not a database")
    problems, _ = check(tmp_path, surroundings())

    assert len(problems) == 1 and problems[0].startswith(f"Состояние учёбы в {tmp_path / 'study'} не открывается: DatabaseError")


def test_everything_missing_is_named_line_by_line_and_the_token_is_never_shown(tmp_path):
    shown: list[str] = []
    wrong = surroundings(
        environment={TOKEN_VARIABLE: TOKEN, OWNER_VARIABLE: "@someone"},
        missing_programs=("claude", "ffmpeg"),
        model_files=None,
        voices="Samantha (English (US)) en_US    # Hello!\n",
        telegram_refuses=TelegramError("getMe: HTTP 401: Unauthorized"),
    )

    code = run_check(tmp_path, wrong, shown.append)

    assert code == 1
    assert shown == [
        f"Нет файла карточек {tmp_path / 'cards.json'}: его собирает content-scraper cards.",
        "Не установлена программа claude: через неё работают интервьюер и уроки.",
        "Не установлена программа ffmpeg: без неё не разобрать и не записать голосовое сообщение.",
        "Нет системного голоса Milena для языка ru: его ставят в настройках macOS, раздел «Устная речь».",
        f"Модели распознавания {WHISPER_MODEL} нет в кеше: бот работает без сети к Hugging Face и сам её не скачает.",
        f"{OWNER_VARIABLE} должна быть числовым идентификатором пользователя Telegram.",
        f"Telegram не принял токен из {TOKEN_VARIABLE}: getMe: HTTP 401: Unauthorized",
    ]
    assert all(TOKEN not in line for line in shown)


def test_a_cards_file_of_another_version_or_with_a_broken_card_is_told_apart(tmp_path):
    written = json.loads((base(tmp_path) / "cards.json").read_text(encoding="utf-8"))
    (tmp_path / "cards.json").write_text(json.dumps(written | {"version": 2}), encoding="utf-8")

    older, _ = check(tmp_path, surroundings())

    written["cards"][0]["key_points"] = ["the only point, with a made-up secret phrase"]
    (tmp_path / "cards.json").write_text(json.dumps(written), encoding="utf-8")
    broken, _ = check(tmp_path, surroundings())

    assert older == [f"Файл карточек {tmp_path / 'cards.json'} версии 2, а интервьюер читает версию {CARDS_VERSION}."]
    assert len(broken) == 1 and broken[0].startswith(f"Файл карточек {tmp_path / 'cards.json'} версии {CARDS_VERSION} не читается: cards.0.key_points:")
    assert "secret phrase" not in broken[0]


def test_without_the_bot_variables_telegram_is_not_asked_and_an_unreachable_telegram_is_named_without_its_address(tmp_path):
    asked: list[str] = []

    no_bot, _ = check(base(tmp_path), surroundings(environment={}, asked_telegram=asked))
    offline, _ = check(tmp_path, surroundings(telegram_refuses=httpx.ConnectError(f"https://api.telegram.org/bot{TOKEN}/getMe")))
    half_a_model, _ = check(tmp_path, surroundings(model_files=("config.json",)))

    assert no_bot == [f"Для бота не заданы переменные: {TOKEN_VARIABLE}, {OWNER_VARIABLE}. Локальный режим работает и без них."]
    assert asked == []
    assert offline == ["До Telegram не достучался, токен не проверен: ConnectError."]
    assert half_a_model == [f"Модель распознавания {WHISPER_MODEL} лежит в кеше не целиком: нет config.json или весов."]

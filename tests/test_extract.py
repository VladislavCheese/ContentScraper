import json
from datetime import date
from types import SimpleNamespace

import anthropic
import pytest

from interview_harvest.models import CatalogEntry, FetchedPost, Note, Transcript, TranscriptSegment
from interview_harvest.stages.extract import (
    API_KEY_VARIABLE,
    DEFAULT_MODEL,
    REPLY_SCHEMA,
    SYSTEM_PROMPT,
    ClaudeExtractor,
    ExtractError,
    ReplyNote,
    client_from_env,
)

TOPICS = (
    "Java / JVM / многопоточность / reactive",
    "Kotlin",
    "Базы данных / PostgreSQL / NoSQL",
    "Kafka / брокеры / Event-driven",
)

POST_TEXT = "Выдуманное собеседование на Go-разработчика в сервис доставки. Спрашивали про слайсы, уровни изоляции и доставку в Kafka."

SPOKEN = (
    "так ну давайте начнем расскажите коротко о себе",
    "да я пять лет пишу бэкенд последние два года на го",
    "хорошо а чем слайс отличается от массива в го",
    "ну массив это фиксированный размер а слайс это ну как бы ссылка на массив",
    "а что будет если сделать аппенд когда капасити закончилась",
    "он просто допишет в тот же массив",
    "окей давайте про базы что такое уровень изоляции рид комитед",
    "это когда транзакция видит только закоммиченные данные и фантомов там нет",
    "понял а как кафка гарантирует порядок сообщений",
    "порядок гарантируется внутри партиции по ключу",
    "хорошо и последнее по деньгам какие у вас ожидания",
    "ну хотелось бы от трехсот",
)

SLICE_NOTE = {
    "question": "Чем slice отличается от массива в Go?",
    "topic": "Go",
    "answer": "Массив — значение фиксированной длины, slice — дескриптор из указателя на массив, `len` и `cap`.\n\n- Длина массива входит в его тип.\n- Присваивание массива копирует элементы, присваивание slice — только дескриптор.",
    "correction": "Slice назван ссылкой: это структура из трёх полей, которая передаётся по значению.",
}
APPEND_NOTE = {
    "question": "Что происходит при `append`, когда `cap` исчерпана?",
    "topic": "Go",
    "answer": "Runtime выделяет новый массив большей ёмкости, копирует в него элементы и возвращает slice, который смотрит уже на него.",
    "correction": "Сказано, что запись идёт в тот же массив: при нехватке `cap` массив выделяется новый.",
}
ISOLATION_NOTE = {
    "question": "Что гарантирует уровень изоляции Read Committed?",
    "topic": "Базы данных / PostgreSQL / NoSQL",
    "answer": "Запрос видит только данные, закоммиченные к моменту его начала, поэтому dirty read невозможен.\n\nNon-repeatable read и phantom read на этом уровне возможны.",
    "correction": "Утверждалось, что фантомов нет: на Read Committed phantom read возможен.",
}
KAFKA_NOTE = {
    "question": "Как Kafka гарантирует порядок сообщений?",
    "topic": "Kafka / брокеры / Event-driven",
    "answer": "Порядок гарантирован только внутри одной partition; сообщения с одним ключом попадают в одну partition.",
    "correction": None,
}

ENTRY = CatalogEntry(
    source="fake",
    external_id="post-1",
    title="Собеседование Go middle, выдуманная компания",
    published_on=date(2026, 11, 3),
    tags=("интервью", "go"),
    url="https://example/post-1",
    access_level="Красавчик",
)


def _post(text: str = POST_TEXT) -> FetchedPost:
    return FetchedPost(
        external_id="post-1",
        title=ENTRY.title,
        has_access=True,
        text=text,
        media=(),
        signed_query="",
        skipped_block_types=(),
    )


def _transcript(lines: tuple[str, ...] = SPOKEN, media_id: str = "v1") -> Transcript:
    return Transcript(
        media_id=media_id,
        language="ru",
        segments=tuple(TranscriptSegment(start_seconds=10.0 * index, end_seconds=10.0 * index + 9.0, text=line) for index, line in enumerate(lines)),
    )


def _message(text: str | None, stop_reason: str = "end_turn") -> SimpleNamespace:
    content = [SimpleNamespace(type="thinking", thinking="")]
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(stop_reason=stop_reason, content=content, usage=SimpleNamespace(input_tokens=100, output_tokens=50))


def _reply(*notes: dict) -> SimpleNamespace:
    return _message(json.dumps({"notes": list(notes)}, ensure_ascii=False))


class FakeStream:
    def __init__(self, message: SimpleNamespace):
        self._message = message

    def __enter__(self) -> "FakeStream":
        return self

    def __exit__(self, *exc_info) -> None:
        return None

    def get_final_message(self) -> SimpleNamespace:
        return self._message


class FakeClient:
    def __init__(self, *messages: SimpleNamespace):
        self._messages = list(messages)
        self.requests: list[dict] = []
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **request) -> FakeStream:
        self.requests.append(request)
        return FakeStream(self._messages.pop(0))

    def user_text(self, index: int) -> str:
        (message,) = self.requests[index]["messages"]
        assert message["role"] == "user"
        return message["content"]


def _extract(client: FakeClient, transcripts: tuple[Transcript, ...] = (_transcript(),), post: FetchedPost | None = None, **options) -> tuple[Note, ...]:
    return ClaudeExtractor(client, DEFAULT_MODEL, **options).extract(ENTRY, post or _post(), transcripts, TOPICS)


def test_one_request_turns_the_reply_into_notes():
    client = FakeClient(_reply(SLICE_NOTE, ISOLATION_NOTE, KAFKA_NOTE))

    notes = _extract(client)

    assert notes == (
        Note(topic="Go", question=SLICE_NOTE["question"], answer=SLICE_NOTE["answer"], correction=SLICE_NOTE["correction"]),
        Note(topic=TOPICS[2], question=ISOLATION_NOTE["question"], answer=ISOLATION_NOTE["answer"], correction=ISOLATION_NOTE["correction"]),
        Note(topic=TOPICS[3], question=KAFKA_NOTE["question"], answer=KAFKA_NOTE["answer"], correction=None),
    )
    (request,) = client.requests
    assert request["model"] == DEFAULT_MODEL
    assert request["system"] == SYSTEM_PROMPT
    assert request["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": REPLY_SCHEMA}}
    text = client.user_text(0)
    assert POST_TEXT in text
    assert ENTRY.title in text
    assert all(line in text for line in SPOKEN)
    assert all(f"- {topic}" in text for topic in TOPICS)
    assert "<recorded_questions>" not in text


def test_the_prompt_asks_for_an_answer_written_anew():
    assert "Ответ ты пишешь сам, с нуля" in SYSTEM_PROMPT
    assert "не расшифровка, приведённая в порядок" in SYSTEM_PROMPT
    assert "не служат основой для ответа" in SYSTEM_PROMPT


def test_the_schema_and_the_validated_reply_have_the_same_fields():
    item = REPLY_SCHEMA["properties"]["notes"]["items"]
    assert set(item["properties"]) == set(item["required"]) == set(ReplyNote.model_fields)


def test_a_post_without_a_recording_is_extracted_from_its_text():
    client = FakeClient(_reply(KAFKA_NOTE))

    notes = _extract(client, transcripts=())

    assert [note.question for note in notes] == [KAFKA_NOTE["question"]]
    text = client.user_text(0)
    assert POST_TEXT in text
    assert "<transcript" not in text


def test_a_long_transcript_goes_in_overlapping_parts_and_notes_merge_without_duplicates():
    repeated_slice_note = SLICE_NOTE | {"question": "чем  slice отличается от массива в Go", "correction": None}
    client = FakeClient(
        _reply(SLICE_NOTE, APPEND_NOTE),
        _reply(repeated_slice_note, ISOLATION_NOTE),
        _reply(ISOLATION_NOTE, KAFKA_NOTE),
    )

    notes = _extract(client, part_chars=330, overlap_chars=120)

    assert [note.question for note in notes] == [SLICE_NOTE["question"], APPEND_NOTE["question"], ISOLATION_NOTE["question"], KAFKA_NOTE["question"]]
    assert notes[0].correction == SLICE_NOTE["correction"]

    assert len(client.requests) == 3
    texts = [client.user_text(index) for index in range(3)]
    spoken_per_part = [[line for line in SPOKEN if line in text] for text in texts]
    assert all(any(line in part for part in spoken_per_part) for line in SPOKEN)
    assert spoken_per_part[0][0] == SPOKEN[0] and spoken_per_part[2][-1] == SPOKEN[-1]
    for earlier, later in zip(spoken_per_part, spoken_per_part[1:]):
        assert set(earlier) & set(later)
        assert later[-1] not in earlier

    assert "<recorded_questions>" not in texts[0]
    assert f"- {SLICE_NOTE['question']}" in texts[1] and f"- {APPEND_NOTE['question']}" in texts[1]
    assert f"- {ISOLATION_NOTE['question']}" in texts[2]
    assert "- Go" not in texts[0] and "- Go" in texts[1]
    assert [POST_TEXT in text for text in texts] == [False, False, True]
    assert 'part="2" of="3"' in texts[1]


def test_the_same_question_twice_in_one_reply_gives_one_note():
    client = FakeClient(_reply(KAFKA_NOTE, SLICE_NOTE, KAFKA_NOTE | {"question": "Как Kafka гарантирует порядок сообщений"}))

    notes = _extract(client)

    assert [note.question for note in notes] == [KAFKA_NOTE["question"], SLICE_NOTE["question"]]


def test_several_recordings_are_marked_in_the_request():
    client = FakeClient(_reply(SLICE_NOTE))

    _extract(client, transcripts=(_transcript(SPOKEN[:6], "v1"), _transcript(SPOKEN[6:], "v2")))

    text = client.user_text(0)
    assert text.index("[запись 1]") < text.index(SPOKEN[0]) < text.index("[запись 2]") < text.index(SPOKEN[6])


@pytest.mark.parametrize(
    "reply_text",
    [
        "вот заметки",
        '{"notes": [{"question": "Что такое goroutine?"',
        json.dumps({"questions": []}),
        json.dumps({"notes": [{key: value for key, value in SLICE_NOTE.items() if key != "correction"}]}),
        json.dumps({"notes": [SLICE_NOTE | {"source": "transcript"}]}),
        json.dumps({"notes": [SLICE_NOTE | {"answer": "  "}]}),
        json.dumps({"notes": [SLICE_NOTE | {"correction": ""}]}),
        json.dumps({"notes": [SLICE_NOTE | {"answer": None}]}),
        json.dumps({"notes": [SLICE_NOTE | {"question": 7}]}),
        json.dumps({"notes": [KAFKA_NOTE, "Чем slice отличается от массива?"]}),
    ],
)
def test_a_malformed_reply_is_an_error(reply_text):
    client = FakeClient(_message(reply_text))

    with pytest.raises(ExtractError, match="does not match the notes schema"):
        _extract(client)


@pytest.mark.parametrize("topic", ["kotlin", "Kafka", "postgresql", "Go\nи всё остальное", "Г" * 61])
def test_a_topic_that_is_neither_an_existing_one_nor_a_short_new_name_is_an_error(topic):
    client = FakeClient(_reply(SLICE_NOTE | {"topic": topic}))

    with pytest.raises(ExtractError, match="topic"):
        _extract(client)


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal", "schema_enforcement_failed"])
def test_a_reply_that_did_not_finish_is_an_error(stop_reason):
    client = FakeClient(_message(json.dumps({"notes": [SLICE_NOTE]}), stop_reason=stop_reason))

    with pytest.raises(ExtractError, match=stop_reason):
        _extract(client)


def test_a_reply_without_text_is_an_error():
    client = FakeClient(_message(None))

    with pytest.raises(ExtractError, match="no text"):
        _extract(client)


def test_a_post_with_nothing_to_read_is_an_error():
    client = FakeClient()

    with pytest.raises(ExtractError, match="neither text nor transcript"):
        _extract(client, transcripts=(_transcript(("", "  ")),), post=_post(text=" "))

    assert client.requests == []


def test_a_segment_longer_than_a_part_is_an_error():
    client = FakeClient()

    with pytest.raises(ExtractError, match="does not fit"):
        _extract(client, part_chars=40, overlap_chars=10)


def test_an_overlap_larger_than_half_a_part_is_rejected():
    with pytest.raises(ValueError, match="overlap_chars"):
        ClaudeExtractor(FakeClient(), DEFAULT_MODEL, part_chars=100, overlap_chars=51)


def test_a_missing_api_key_names_the_variable(monkeypatch):
    monkeypatch.delenv(API_KEY_VARIABLE, raising=False)

    with pytest.raises(ExtractError, match=API_KEY_VARIABLE):
        client_from_env()


def test_the_client_is_built_from_the_environment_key(monkeypatch):
    monkeypatch.setenv(API_KEY_VARIABLE, "made-up-key")

    client = client_from_env()

    assert isinstance(client, anthropic.Anthropic)
    assert client.api_key == "made-up-key"

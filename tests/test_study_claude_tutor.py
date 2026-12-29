import json
import stat
import sys
from pathlib import Path

import pytest
from test_study_support import card

from content_scraper.cards import CardKind, Verification
from content_scraper.study.claude_tutor import (
    ANSWER_PROMPT,
    FAST_MODEL,
    JUDGEMENT_SCHEMA,
    LESSON_MODEL,
    LESSON_PROMPT,
    LESSON_SCHEMA,
    REFRESHER_PROMPT,
    RETELLING_PROMPT,
    RETOLD_STANCE_PROMPT,
    RETOLD_STORY_PROMPT,
    SPOKEN_ANSWER_PROMPT,
    SPOKEN_NOTE,
    SPOKEN_RETELLING_PROMPT,
    SPOKEN_RETOLD_STANCE_PROMPT,
    SPOKEN_RETOLD_STORY_PROMPT,
    SPOKEN_STANCE_PROMPT,
    SPOKEN_STORY_PROMPT,
    STANCE_PROMPT,
    STORY_PROMPT,
    TYPED_NOTE,
    ClaudeCodeTutor,
    lesson_request,
)
from content_scraper.study.lessons import Source
from content_scraper.study.tutor import Judgement, TutorError

FAKE_CLI_SOURCE = """#!{python}
import json
import os
import sys
from pathlib import Path

home = Path(__file__).parent
call_number = len(list(home.glob("call-*.json")))
record = {{
    "arguments": sys.argv[1:],
    "stdin": sys.stdin.buffer.read().decode("utf-8"),
    "directory_entries": os.listdir("."),
    "variables": sorted(os.environ),
}}
(home / f"call-{{call_number}}.json").write_text(json.dumps(record), encoding="utf-8")
behaviour = json.loads((home / "behaviour.json").read_text(encoding="utf-8"))[call_number]
sys.stdout.buffer.write(behaviour["stdout"].encode("utf-8"))
sys.exit(behaviour["exit_code"])
"""

MAP_CARD = card(
    "map-1",
    question="How is a map built in Go?",
    answer="A hash table of buckets.",
    key_points=("hash table of buckets", "grows by doubling"),
    bonus_points=("overflow buckets", "evacuation is incremental"),
    terms=("bucket",),
    common_mistake="Calling it safe for concurrent writes.",
)
STORY_CARD = card("soft-1", kind=CardKind.BEHAVIOURAL, question="Tell me about a conflict.", key_points=("own actions", "result"))
STANCE_CARD = card("soft-2", kind=CardKind.BEHAVIOURAL, question="What do you expect from your next job?", key_points=("what matters", "why"))
BOTH_BONUS = [{"number": 1, "covered": True}, {"number": 2, "covered": True}]
SPEC = "https://go.dev/ref/spec"
BLOG = "https://go.dev/blog/maps"


class FakeCli:
    def __init__(self, home: Path):
        self._home = home
        self.executable = str(home / "claude")
        Path(self.executable).write_text(FAKE_CLI_SOURCE.format(python=sys.executable), encoding="utf-8")
        Path(self.executable).chmod(stat.S_IRWXU)

    def will_print(self, *outputs: str, exit_code: int = 0) -> None:
        behaviour = [{"stdout": output, "exit_code": exit_code} for output in outputs]
        (self._home / "behaviour.json").write_text(json.dumps(behaviour), encoding="utf-8")

    def calls(self) -> list[dict]:
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(self._home.glob("call-*.json"))]


@pytest.fixture
def fake_cli(tmp_path) -> FakeCli:
    home = tmp_path / "fake-cli"
    home.mkdir()
    return FakeCli(home)


def _option(arguments: list[str], name: str) -> str:
    return arguments[arguments.index(name) + 1]


def _result(structured_output: dict, **overrides) -> str:
    result = {"type": "result", "subtype": "success", "is_error": False, "result": "done", "structured_output": structured_output}
    return json.dumps(result | overrides, ensure_ascii=False)


def _fetch(call_id: str, url: str, failed: bool = False) -> list[str]:
    asked = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": "WebFetch", "input": {"url": url, "prompt": "read"}}]}}
    answered = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": failed, "content": "page text"}]}}
    return [json.dumps(asked), json.dumps(answered)]


def _lesson_stream(sources: list[dict], *fetches: list[str], disagreements: tuple[str, ...] = ()) -> str:
    lines = [json.dumps({"type": "system", "subtype": "init"})]
    for fetch in fetches:
        lines.extend(fetch)
    lines.append(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "writing"}]}}))
    lines.append(json.dumps({"type": "user", "message": {"content": "plain text"}}))
    lines.append(_result({"lesson": " Урок про map. ", "sources": sources, "disagreements": list(disagreements)}))
    return "\n".join(lines) + "\n"


def test_a_lesson_is_written_with_web_tools_and_keeps_only_pages_it_opened(fake_cli):
    fake_cli.will_print(
        _lesson_stream(
            [{"title": "The Go Programming Language Specification", "url": f"{SPEC}#Map_types"}, {"title": "Go maps in action", "url": BLOG}],
            _fetch("call-1", SPEC),
            _fetch("call-2", f"{BLOG}/"),
            disagreements=("Карточка 1 говорит одно, спецификация другое.",),
        )
    )

    draft = ClaudeCodeTutor(fake_cli.executable).write_lesson("Go", "map", [MAP_CARD])

    assert draft.text == "Урок про map."
    assert draft.sources == (
        Source(title="The Go Programming Language Specification", url=f"{SPEC}#Map_types"),
        Source(title="Go maps in action", url=BLOG),
    )
    assert draft.disagreements == (f"Карточка «{MAP_CARD.question}» говорит одно, спецификация другое.",)
    (call,) = fake_cli.calls()
    arguments = call["arguments"]
    assert _option(arguments, "--tools") == "WebSearch,WebFetch"
    assert _option(arguments, "--allowedTools") == "WebSearch,WebFetch"
    assert _option(arguments, "--model") == LESSON_MODEL
    assert _option(arguments, "--system-prompt") == LESSON_PROMPT
    assert json.loads(_option(arguments, "--json-schema")) == LESSON_SCHEMA
    assert _option(arguments, "--output-format") == "stream-json"
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(arguments)
    assert call["stdin"] == lesson_request("Go", "map", [MAP_CARD], "Open the primary sources and write the lesson for these cards.")
    assert call["directory_entries"] == []
    assert not [name for name in call["variables"] if name.startswith(("ANTHROPIC_", "CLAUDE"))]


def test_a_refresher_of_the_owner_notes_is_written_with_its_own_prompt_and_the_same_rule_for_sources(fake_cli):
    note = card("note-1", question="Что такое map?", key_points=("хеш-таблица", "не потокобезопасен"), bonus_points=("порядок обхода случаен",), note="go")
    opened = _lesson_stream([{"title": "Go maps in action", "url": BLOG}], _fetch("call-1", BLOG), disagreements=("Карточка 1 устарела.",))
    not_opened = _lesson_stream([{"title": "Go maps in action", "url": BLOG}])
    fake_cli.will_print(opened, not_opened)
    tutor = ClaudeCodeTutor(fake_cli.executable)

    draft = tutor.write_refresher("Go", "map", [note])

    assert draft.text == "Урок про map." and draft.disagreements == ("Карточка «Что такое map?» устарела.",)
    (call,) = fake_cli.calls()
    assert _option(call["arguments"], "--system-prompt") == REFRESHER_PROMPT
    assert _option(call["arguments"], "--tools") == "WebSearch,WebFetch"
    assert _option(call["arguments"], "--model") == LESSON_MODEL
    assert call["stdin"] == lesson_request("Go", "map", [note], "Open the primary sources and write the refresher for these notes.")
    assert "Worth adding:\n- порядок обхода случаен" in call["stdin"]
    with pytest.raises(TutorError, match="did not open"):
        tutor.write_refresher("Go", "map", [note])


def test_the_refresher_prompt_restates_the_note_adds_what_sources_say_and_names_disagreements():
    assert "wrote these notes themselves" in REFRESHER_PROMPT
    assert "It is not a lesson" in REFRESHER_PROMPT
    assert "What the sources add" in REFRESHER_PROMPT
    assert "120 to 250 words" in REFRESHER_PROMPT
    assert "disagreements gets one sentence in Russian per case" in REFRESHER_PROMPT
    assert "are not sources" in REFRESHER_PROMPT


def test_a_lesson_that_cites_a_page_it_did_not_open_is_refused(fake_cli):
    fake_cli.will_print(_lesson_stream([{"title": "Spec", "url": SPEC}, {"title": "Blog", "url": BLOG}], _fetch("call-1", SPEC)))

    with pytest.raises(TutorError, match=f"did not open: {BLOG}"):
        ClaudeCodeTutor(fake_cli.executable).write_lesson("Go", "map", [MAP_CARD])


def test_a_page_that_failed_to_open_does_not_count_as_a_source(fake_cli):
    fake_cli.will_print(_lesson_stream([{"title": "Spec", "url": SPEC}], _fetch("call-1", SPEC, failed=True)))

    with pytest.raises(TutorError, match="did not open"):
        ClaudeCodeTutor(fake_cli.executable).write_lesson("Go", "map", [MAP_CARD])


def test_a_lesson_without_sources_is_refused(fake_cli):
    fake_cli.will_print(_lesson_stream([]))

    with pytest.raises(TutorError, match="lesson schema"):
        ClaudeCodeTutor(fake_cli.executable).write_lesson("Go", "map", [MAP_CARD])


@pytest.mark.parametrize(
    ("stdout", "exit_code", "message"),
    [
        ("not json\n", 0, "not JSON"),
        (json.dumps({"type": "system"}) + "\n", 0, "no result"),
        (_result({}, subtype="error_max_turns", is_error=True) + "\n", 0, "error_max_turns"),
        (json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "text"}) + "\n", 0, "no structured output"),
        (_result({"lesson": "x", "sources": [], "disagreements": []}) + "\n", 1, "exited with 1"),
    ],
)
def test_a_lesson_run_that_did_not_finish_properly_is_an_error(fake_cli, stdout, exit_code, message):
    fake_cli.will_print(stdout, exit_code=exit_code)

    with pytest.raises(TutorError, match=message):
        ClaudeCodeTutor(fake_cli.executable).write_lesson("Go", "map", [MAP_CARD])


def test_a_missing_cli_is_an_error(tmp_path):
    with pytest.raises(TutorError, match="no Claude Code CLI"):
        ClaudeCodeTutor(str(tmp_path / "absent")).write_lesson("Go", "map", [MAP_CARD])
    with pytest.raises(TutorError, match="no Claude Code CLI"):
        ClaudeCodeTutor(str(tmp_path / "absent")).judge_answer(MAP_CARD, "an answer")


def test_the_lesson_request_carries_the_cards_with_terms_trap_and_links():
    request = lesson_request("Go", "map", [MAP_CARD, card("map-2", question="Is a map ordered?")], "Write it.")

    assert "Topic: Go\nSubtopic: map" in request
    assert '<card number="1" kind="theory" language="en">' in request
    assert "Question: How is a map built in Go?" in request
    assert "- hash table of buckets" in request
    assert "- bucket: What bucket means." in request
    assert "Common mistake: Calling it safe for concurrent writes." in request
    assert "- https://docs.example.test/page" in request
    assert "Worth adding:\n- overflow buckets\n- evacuation is incremental" in request
    assert '<card number="2"' in request and "Question: Is a map ordered?" in request
    assert "Worth adding" not in request.split('<card number="2"')[1]
    assert request.endswith("Write it.")


def test_the_request_says_what_was_corrected_in_a_card_and_only_for_a_corrected_one():
    fixed = card("map-3", verification=Verification.CORRECTED, verification_note="The card said eight slots; the source says it depends on the version.")

    request = lesson_request("Go", "map", [MAP_CARD, fixed], "Write it.")

    line = "Corrected after a check against primary sources: The card said eight slots; the source says it depends on the version."
    assert line in request.split('<card number="2"')[1]
    assert "Corrected after a check" not in request.split('<card number="2"')[0]


def test_the_prompts_teach_the_corrected_version_and_name_what_was_said_wrong():
    assert "Teach the corrected version, never state the old claim as true" in LESSON_PROMPT
    assert "say in one line what is commonly said wrong here" in LESSON_PROMPT
    assert "say plainly, in one sentence at the place it belongs, that the note says otherwise and what is right" in REFRESHER_PROMPT
    assert "do not repeat them in disagreements" in REFRESHER_PROMPT


def test_the_check_of_an_answer_to_a_corrected_card_knows_what_was_corrected_and_counts_the_old_claim_as_a_mistake(fake_cli):
    reply = _result({"points": BOTH_BONUS, "bonus": [], "mistakes": [], "comment": ""})
    fake_cli.will_print(reply, reply)
    fixed = card("map-3", verification=Verification.CORRECTED, verification_note="The card said eight slots; the source says it depends on the version.")
    tutor = ClaudeCodeTutor(fake_cli.executable)

    tutor.judge_answer(fixed, "Eight slots.")
    tutor.judge_answer(card("map-4"), "Eight slots.")

    first, second = fake_cli.calls()
    assert "<correction>\nThe card said eight slots; the source says it depends on the version.\n</correction>" in first["stdin"]
    assert "<correction>" not in second["stdin"]
    assert "An answer that repeats that old claim states a mistake" in ANSWER_PROMPT


def test_the_lesson_prompt_asks_for_what_the_owner_asked():
    assert "official documentation, the language specification, an RFC" in LESSON_PROMPT
    assert "are not sources" in LESSON_PROMPT
    assert "Written in Russian" in LESSON_PROMPT
    assert "it must not restate the cards" in LESSON_PROMPT
    assert "Java, Kotlin or Spring" in LESSON_PROMPT
    assert "The usual trap" in LESSON_PROMPT
    assert "worked example" in LESSON_PROMPT
    assert "five minutes" in LESSON_PROMPT
    assert "worth adding and the terms are material" in LESSON_PROMPT


def test_an_answer_is_judged_per_key_point_by_the_fast_model_without_tools(fake_cli):
    fake_cli.will_print(
        _result(
            {
                "points": [{"number": 2, "covered": False}, {"number": 1, "covered": True}],
                "bonus": [{"number": 1, "covered": False}, {"number": 2, "covered": True}],
                "mistakes": [" Map не потокобезопасен. ", " "],
                "comment": " Добавь про рост. ",
            }
        )
    )

    judgement = ClaudeCodeTutor(fake_cli.executable).judge_answer(MAP_CARD, "it is a hash table")

    assert judgement == Judgement(covered=(True, False), mistakes=("Map не потокобезопасен.",), comment="Добавь про рост.", bonus=(False, True))
    (call,) = fake_cli.calls()
    arguments = call["arguments"]
    assert _option(arguments, "--model") == FAST_MODEL
    assert _option(arguments, "--effort") == "low"
    assert _option(arguments, "--tools") == ""
    assert _option(arguments, "--system-prompt") == ANSWER_PROMPT
    assert json.loads(_option(arguments, "--json-schema")) == JUDGEMENT_SCHEMA
    assert "<question>\nHow is a map built in Go?\n</question>" in call["stdin"]
    assert "1. hash table of buckets\n2. grows by doubling" in call["stdin"]
    assert "<bonus_points>\n1. overflow buckets\n2. evacuation is incremental\n</bonus_points>" in call["stdin"]
    assert "<answer>\nit is a hash table\n</answer>" in call["stdin"]
    assert "never a mistake and never a reason to criticise" in ANSWER_PROMPT


@pytest.mark.parametrize(
    "points",
    [
        [{"number": 1, "covered": True}],
        [{"number": 1, "covered": True}, {"number": 3, "covered": True}],
        [{"number": 1, "covered": True}, {"number": 1, "covered": False}, {"number": 2, "covered": True}],
        [{"number": 1, "covered": "yes"}, {"number": 2, "covered": True}],
    ],
)
def test_a_judgement_that_does_not_match_the_key_points_is_refused(fake_cli, points):
    fake_cli.will_print(_result({"points": points, "bonus": BOTH_BONUS, "mistakes": [], "comment": ""}))

    with pytest.raises(TutorError, match="judgement"):
        ClaudeCodeTutor(fake_cli.executable).judge_answer(MAP_CARD, "an answer")


@pytest.mark.parametrize(
    "bonus",
    [
        [],
        [{"number": 1, "covered": True}],
        [{"number": 1, "covered": True}, {"number": 2, "covered": True}, {"number": 3, "covered": True}],
        [{"number": 1, "covered": True}, {"number": 1, "covered": True}],
    ],
)
def test_a_judgement_that_does_not_match_the_bonus_points_is_refused(fake_cli, bonus):
    fake_cli.will_print(_result({"points": BOTH_BONUS, "bonus": bonus, "mistakes": [], "comment": ""}))

    with pytest.raises(TutorError, match="bonus points"):
        ClaudeCodeTutor(fake_cli.executable).judge_answer(MAP_CARD, "an answer")


def test_a_card_without_bonus_points_is_judged_without_them(fake_cli):
    fake_cli.will_print(_result({"points": BOTH_BONUS, "bonus": [], "mistakes": [], "comment": ""}))

    judgement = ClaudeCodeTutor(fake_cli.executable).judge_answer(card("map-9"), "an answer")

    assert judgement.bonus == ()
    assert "<bonus_points>" not in fake_cli.calls()[0]["stdin"]


def test_a_retelling_gets_feedback_against_the_lesson_and_the_key_points(fake_cli):
    fake_cli.will_print(_result({"feedback": " Верно про buckets.\n- Не сказал про рост. "}))
    code_card = card("map-2", kind=CardKind.CODE, question="What does this print?", key_points=("prints 42", "prints 42 once"))

    feedback = ClaudeCodeTutor(fake_cli.executable).hear_retelling("Текст урока.", [MAP_CARD, code_card], "map это хеш-таблица")

    assert feedback == "Верно про buckets.\n- Не сказал про рост."
    (call,) = fake_cli.calls()
    assert _option(call["arguments"], "--system-prompt") == RETELLING_PROMPT
    assert "<lesson>\nТекст урока.\n</lesson>" in call["stdin"]
    assert "<takeaways>\n- hash table of buckets\n- grows by doubling\n</takeaways>" in call["stdin"]
    assert "<retelling>\nmap это хеш-таблица\n</retelling>" in call["stdin"]
    assert "You do not grade it" in RETELLING_PROMPT
    assert "never hand over a finished answer" in RETELLING_PROMPT


def test_the_retelling_check_does_not_see_the_questions_the_answers_or_the_output_of_a_code_card(fake_cli):
    fake_cli.will_print(_result({"feedback": "Всё на месте."}), _result({"feedback": "Всё на месте."}))
    code_card = card("map-2", kind=CardKind.CODE, question="What does this print?", key_points=("prints 42", "prints 42 once"))
    tutor = ClaudeCodeTutor(fake_cli.executable)

    tutor.hear_retelling("Текст урока.", [MAP_CARD, code_card], "пересказ")
    tutor.hear_retelling("Текст урока.", [code_card], "пересказ")

    mixed, only_code = fake_cli.calls()
    for call in (mixed, only_code):
        assert "prints 42" not in call["stdin"]
        assert "What does this print?" not in call["stdin"]
        assert "How is a map built in Go?" not in call["stdin"]
        assert "A hash table of buckets." not in call["stdin"]
    assert "compare with the lesson alone" in only_code["stdin"]


def test_a_story_and_its_retelling_are_checked_with_their_own_prompts(fake_cli):
    reply = _result({"points": [{"number": 1, "covered": True}, {"number": 2, "covered": False}], "bonus": [], "mistakes": ["Нет результата."], "comment": ""})
    fake_cli.will_print(reply, reply)
    tutor = ClaudeCodeTutor(fake_cli.executable)

    written = tutor.review_story(STORY_CARD, "We argued and I fixed it.")
    retold = tutor.judge_retold_story(STORY_CARD, "We argued and I fixed it.", "I fixed it.")

    assert written == retold == Judgement(covered=(True, False), mistakes=("Нет результата.",), comment="")
    first, second = fake_cli.calls()
    assert _option(first["arguments"], "--system-prompt") == STORY_PROMPT
    assert "<story>\nWe argued and I fixed it.\n</story>" in first["stdin"]
    assert _option(second["arguments"], "--system-prompt") == RETOLD_STORY_PROMPT
    assert "<written_story>\nWe argued and I fixed it.\n</written_story>" in second["stdin"]
    assert "<retelling>\nI fixed it.\n</retelling>" in second["stdin"]
    assert "never add facts" in STORY_PROMPT


def test_an_answer_about_motives_is_checked_for_directness_reasons_and_concreteness_and_not_as_a_story(fake_cli):
    reply = _result({"points": [{"number": 1, "covered": True}, {"number": 2, "covered": True}], "bonus": [], "mistakes": [], "comment": ""})
    fake_cli.will_print(reply, reply, reply, reply)
    tutor = ClaudeCodeTutor(fake_cli.executable)

    tutor.review_story(STANCE_CARD, "I want more ownership.")
    tutor.judge_retold_story(STANCE_CARD, "I want more ownership.", "More ownership.")
    tutor.for_speech().review_story(STANCE_CARD, "i want more ownership")
    tutor.for_speech().judge_retold_story(STANCE_CARD, "I want more ownership.", "more ownership")

    prompts = [_option(call["arguments"], "--system-prompt") for call in fake_cli.calls()]
    assert prompts == [STANCE_PROMPT, RETOLD_STANCE_PROMPT, SPOKEN_STANCE_PROMPT, SPOKEN_RETOLD_STANCE_PROMPT]
    for prompt in (STANCE_PROMPT, RETOLD_STANCE_PROMPT):
        assert "never ask for a situation, a task, actions and a result" in prompt
    assert "do not answer the question directly" in STANCE_PROMPT
    assert "a claim stands without a reason" in STANCE_PROMPT
    assert "no example, fact or number from the reader's own experience" in STANCE_PROMPT
    assert "the direct answer at the start, a reason, the example or fact" in RETOLD_STANCE_PROMPT


def test_a_spoken_answer_is_judged_with_the_prompt_that_reads_through_recognition_noise(fake_cli):
    judged = _result({"points": BOTH_BONUS, "bonus": BOTH_BONUS, "mistakes": [], "comment": ""})
    story_judged = _result({"points": BOTH_BONUS, "bonus": [], "mistakes": [], "comment": ""})
    fake_cli.will_print(judged, story_judged, story_judged, _result({"feedback": "Всё на месте."}), judged)
    typed = ClaudeCodeTutor(fake_cli.executable, fast_model="made-up-model", fast_timeout_seconds=30.0)
    spoken = typed.for_speech()

    spoken.judge_answer(MAP_CARD, "хэш таблица из бакетов растёт вдвое")
    spoken.review_story(STORY_CARD, "we argued and i fixed it")
    spoken.judge_retold_story(STORY_CARD, "We argued and I fixed it.", "i fixed it")
    spoken.hear_retelling("Текст урока.", [MAP_CARD], "мап это хэш таблица")
    typed.judge_answer(MAP_CARD, "a hash table of buckets that doubles")

    prompts = [_option(call["arguments"], "--system-prompt") for call in fake_cli.calls()]
    assert prompts == [SPOKEN_ANSWER_PROMPT, SPOKEN_STORY_PROMPT, SPOKEN_RETOLD_STORY_PROMPT, SPOKEN_RETELLING_PROMPT, ANSWER_PROMPT]
    assert {_option(call["arguments"], "--model") for call in fake_cli.calls()} == {"made-up-model"}


def test_the_spoken_prompts_differ_from_the_typed_ones_only_in_how_the_text_arrived():
    pairs = [
        (ANSWER_PROMPT, SPOKEN_ANSWER_PROMPT),
        (STORY_PROMPT, SPOKEN_STORY_PROMPT),
        (RETOLD_STORY_PROMPT, SPOKEN_RETOLD_STORY_PROMPT),
        (STANCE_PROMPT, SPOKEN_STANCE_PROMPT),
        (RETOLD_STANCE_PROMPT, SPOKEN_RETOLD_STANCE_PROMPT),
        (RETELLING_PROMPT, SPOKEN_RETELLING_PROMPT),
    ]

    for typed, spoken in pairs:
        assert TYPED_NOTE in typed and SPOKEN_NOTE in spoken
        assert typed.replace(TYPED_NOTE, "") == spoken.replace(SPOKEN_NOTE, "")
        assert "<<" not in typed and "<<" not in spoken


def test_the_spoken_note_forgives_recognition_noise_and_not_substance():
    for forgiven in ("similar-sounding word", "split or merged", "numbers are misheard", "never a mistake and never a gap"):
        assert forgiven in SPOKEN_NOTE
    for kept in ("not to substance", "only when the reader voiced it", "stays wrong", "Do not complete a thought"):
        assert kept in SPOKEN_NOTE


def test_a_lesson_never_points_at_a_card_by_a_number_the_reader_cannot_see(fake_cli):
    second = card("map-2", question="Is a map safe for concurrent writes?")
    stream = _lesson_stream([{"title": "Go maps in action", "url": BLOG}], _fetch("call-1", BLOG), disagreements=("В карточке №2 и в card 1 сказано иначе; карточка 7 тут ни при чём.",))
    fake_cli.will_print(stream.replace(" Урок про map. ", "Как сказано в карточке 2, map не потокобезопасен."))

    draft = ClaudeCodeTutor(fake_cli.executable).write_lesson("Go", "map", [MAP_CARD, second])

    assert draft.text == "Как сказано в карточке «Is a map safe for concurrent writes?», map не потокобезопасен."
    assert draft.disagreements == (f"В карточке «Is a map safe for concurrent writes?» и в card «{MAP_CARD.question}» сказано иначе; карточка 7 тут ни при чём.",)
    for prompt in (LESSON_PROMPT, REFRESHER_PROMPT):
        assert "naming the card by the wording of its question" in prompt
        assert "never by its number: the reader sees no numbers" in prompt

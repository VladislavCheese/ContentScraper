from pathlib import Path

import httpx
import pytest
from test_publish_notion import TOKEN, FakeNotion, interview

from content_scraper.models import RegistryRow, SoftAnswer, SoftQuestion, Status, Transcript, TranscriptSegment
from content_scraper.pipeline import soft_questions
from content_scraper.stages.extract import ExtractError
from content_scraper.stages.publish_notion import UnexpectedLayout
from content_scraper.stages.publish_soft import SoftSkillsPublisher
from content_scraper.stages.soft import ANSWERS_PROMPT, MERGE_PROMPT, SoftSkills
from content_scraper.store import Store

PAGE = "Behavioral questions (English)"
GUIDE = [
    "heading_2: How to answer",
    "bulleted_list_item: Situation: where and when it happened, in one or two sentences.",
    "bulleted_list_item: Task: what you were responsible for and what was at stake.",
    "bulleted_list_item: Action: what you did yourself, step by step. Say I, not we.",
    "bulleted_list_item: Result: how it ended, with a number if you have one, and what you took from it.",
]


class FakeModel:
    def __init__(self, *replies: object):
        self._replies = list(replies)
        self.requests: list[tuple[str, str]] = []

    def __call__(self, system_prompt: str, schema: dict, request: str, label: str) -> object:
        self.requests.append((system_prompt, request))
        return self._replies.pop(0)


def transcript(language: str, *lines: str) -> Transcript:
    segments = tuple(TranscriptSegment(float(index), float(index + 1), line) for index, line in enumerate(lines))
    return Transcript(media_id="v1", language=language, segments=segments)


def answer(question: str, text: str = "I talk to the person first.", advice: str | None = None) -> SoftAnswer:
    return SoftAnswer(question=question, answer=text, advice=advice)


def reply_note(question: str, text: str = "I talk to the person first.", advice: str | None = None) -> dict:
    return {"question": question, "answer": text, "advice": advice}


def entry(question: str, sources: list[int], text: str = "I talk to the person first.") -> dict:
    return {"question": question, "answer": text, "advice": None, "sources": sources}


def test_an_interview_gives_its_behavioural_answers():
    model = FakeModel({"notes": [reply_note("How do you handle a conflict?", advice="Name the result.")]})

    answers = SoftSkills(model, "test-model").answers(interview("2026-03-10", "alpha"), (transcript("en", "How do you handle a conflict?"),))

    assert answers == (answer("How do you handle a conflict?", advice="Name the result."),)
    ((system_prompt, request),) = model.requests
    assert system_prompt == ANSWERS_PROMPT
    assert "How do you handle a conflict?" in request


def test_an_interview_that_is_not_in_english_is_not_sent_to_the_model():
    model = FakeModel()

    answers = SoftSkills(model, "test-model").answers(interview("2026-03-10", "alpha"), (transcript("ru", "Расскажите о конфликте."),))

    assert answers == ()
    assert model.requests == []


def test_a_long_recording_goes_in_parts_and_a_repeated_question_is_kept_once():
    lines = tuple(f"line {index:02d} " + "x" * 40 for index in range(8))
    model = FakeModel(
        {"notes": [reply_note("How do you prioritise?")]},
        {"notes": [reply_note("How do you prioritise"), reply_note("How do you give feedback?")]},
    )

    answers = SoftSkills(model, "test-model", part_chars=250, overlap_chars=60).answers(
        interview("2026-03-10", "alpha"), (transcript("en", *lines),)
    )

    assert [item.question for item in answers] == ["How do you prioritise?", "How do you give feedback?"]
    assert "How do you prioritise?" in model.requests[1][1]


def test_the_same_question_from_several_interviews_becomes_one_with_all_of_them():
    model = FakeModel(
        {
            "themes": [
                {"title": "Conflict", "entries": [entry("How do you handle a conflict?", [1, 3])]},
                {"title": "Feedback", "entries": [entry("How do you give feedback?", [2])]},
            ]
        }
    )

    questions = SoftSkills(model, "test-model").merged(
        {
            "alpha": (answer("How do you handle a conflict?"), answer("How do you give feedback?")),
            "beta": (answer("Tell me about a conflict with a colleague."),),
        }
    )

    assert questions == (
        SoftQuestion("Conflict", "How do you handle a conflict?", "I talk to the person first.", None, ("alpha", "beta")),
        SoftQuestion("Feedback", "How do you give feedback?", "I talk to the person first.", None, ("alpha",)),
    )
    ((system_prompt, request),) = model.requests
    assert system_prompt == MERGE_PROMPT
    assert '<note number="3" interview="beta">' in request


@pytest.mark.parametrize("sources", [[[1]], [[1, 2, 2]], [[1, 2, 3]], [[1], [1, 2]]])
def test_a_merge_that_loses_repeats_or_invents_a_note_is_an_error(sources):
    model = FakeModel({"themes": [{"title": "Conflict", "entries": [entry("Q?", numbers) for numbers in sources]}]})

    with pytest.raises(ExtractError):
        SoftSkills(model, "test-model").merged({"alpha": (answer("Q one?"), answer("Q two?"))})


def test_nothing_to_merge_asks_nothing():
    model = FakeModel()

    assert SoftSkills(model, "test-model").merged({}) == ()
    assert model.requests == []


def test_answers_are_taken_once_per_interview_and_kept_between_runs(tmp_path: Path):
    store = Store(tmp_path)
    alpha, beta = interview("2026-03-10", "alpha"), interview("2026-04-01", "beta")
    store.save_transcripts("krasavchik", "alpha", (transcript("en", "How do you handle a conflict?"),))
    store.save_transcripts("krasavchik", "beta", (transcript("en", "What is a goroutine?"),))
    rows = [RegistryRow(alpha, Status.PUBLISHED, 1, 0), RegistryRow(beta, Status.TRANSCRIBED, 1, 0)]
    merge = {"themes": [{"title": "Conflict", "entries": [entry("How do you handle a conflict?", [1])]}]}
    first = FakeModel({"notes": [reply_note("How do you handle a conflict?")]}, {"notes": []}, merge)
    second = FakeModel(merge)

    questions, interviews = soft_questions(rows, SoftSkills(first, "test-model"), store)
    again, _ = soft_questions(rows, SoftSkills(second, "test-model"), store)

    assert [question.asked_at for question in questions] == [("alpha",)]
    assert interviews == {"alpha": alpha}
    assert again == questions
    assert len(second.requests) == 1


def soft_page() -> FakeNotion:
    notion = FakeNotion()
    notion.owner_adds(notion.root, "heading_3", "Важно подготовиться к Behavioral Questions:")
    notion.owner_adds(notion.root, "bulleted_list_item", "Расскажи о себе")
    return notion


def soft_publisher(notion: FakeNotion) -> SoftSkillsPublisher:
    return SoftSkillsPublisher(httpx.Client(transport=notion.transport()), TOKEN, notion.root, sleep=lambda _: None)


def test_questions_go_to_one_page_of_their_own_grouped_by_theme():
    notion = soft_page()
    before = notion.owner_content()
    interviews = {"alpha": interview("2026-03-10", "alpha"), "beta": interview("2026-04-01", "beta")}

    soft_publisher(notion).publish_questions(
        (
            SoftQuestion(
                "Conflict",
                "Tell me about a conflict with a colleague.",
                "Situation: we disagreed on a design.\n\nAction: I proposed a spike.\n\n- one item",
                "Name the result.",
                ("alpha", "beta"),
            ),
            SoftQuestion("Feedback", "How do you give feedback?", "Privately and with examples.", None, ("alpha",)),
            SoftQuestion("Conflict", "What if a manager disagrees with you?", "I bring data.", None, ("beta",)),
        ),
        interviews,
    )

    assert notion.lines(notion.root) == [
        "heading_3: Важно подготовиться к Behavioral Questions:",
        "bulleted_list_item: Расскажи о себе",
        f"child_page: {PAGE}",
    ]
    assert notion.lines(notion.page(PAGE)) == [
        *GUIDE,
        "heading_2: Conflict",
        "toggle: Tell me about a conflict with a colleague.",
        "  paragraph: Situation: we disagreed on a design.",
        "  paragraph: Action: I proposed a spike.",
        "  bulleted_list_item: one item",
        "  paragraph: Tip: Name the result.",
        "  paragraph: Asked at: 2026-04-01, 2026-03-10"
        " -> https://boosty.example/posts/alpha -> https://boosty.example/posts/beta",
        "toggle: What if a manager disagrees with you?",
        "  paragraph: I bring data.",
        "  paragraph: Asked at: 2026-04-01 -> https://boosty.example/posts/beta",
        "heading_2: Feedback",
        "toggle: How do you give feedback?",
        "  paragraph: Privately and with examples.",
        "  paragraph: Asked at: 2026-03-10 -> https://boosty.example/posts/alpha",
    ]
    assert notion.owner_content() == before


def test_publishing_again_replaces_the_page_and_keeps_what_the_owner_wrote_on_it():
    notion = soft_page()
    stage = soft_publisher(notion)
    interviews = {"alpha": interview("2026-03-10", "alpha")}
    stage.publish_questions((SoftQuestion("Conflict", "Old question?", "Old.", None, ("alpha",)),), interviews)
    notion.owner_adds(notion.page(PAGE), "paragraph", "Моя заметка")
    before = notion.owner_content()

    stage.publish_questions((SoftQuestion("Feedback", "New question?", "New.", None, ("alpha",)),), interviews)

    assert notion.lines(notion.page(PAGE)) == [
        "paragraph: Моя заметка",
        *GUIDE,
        "heading_2: Feedback",
        "toggle: New question?",
        "  paragraph: New.",
        "  paragraph: Asked at: 2026-03-10 -> https://boosty.example/posts/alpha",
    ]
    assert notion.owner_content() == before


def test_a_page_with_that_title_made_by_the_owner_is_left_alone():
    notion = soft_page()
    page = notion.owner_adds(notion.root, "child_page", PAGE)
    notion.owner_adds(page, "paragraph", "Мои вопросы")

    with pytest.raises(UnexpectedLayout):
        soft_publisher(notion).publish_questions(
            (SoftQuestion("Conflict", "Q?", "A.", None, ("alpha",)),), {"alpha": interview("2026-03-10", "alpha")}
        )

    assert notion.lines(page) == ["paragraph: Мои вопросы"]

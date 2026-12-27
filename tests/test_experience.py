from datetime import date

import pytest

from content_scraper.models import CatalogEntry, ExperienceCategory, ExperienceNote, Stage, Transcript, TranscriptSegment
from content_scraper.stages.experience import EXPERIENCE_PROMPT, EXPERIENCE_SCHEMA, ExperienceNotes
from content_scraper.stages.extract import ExtractError
from content_scraper.store import Store

ENTRY = CatalogEntry("fake", "alpha", "Screening", date(2026, 3, 10), ("интервью",), "https://example/alpha", "member")


class FakeModel:
    def __init__(self, *replies: object):
        self._replies = list(replies)
        self.requests: list[str] = []

    def __call__(self, system_prompt: str, schema: dict, request: str, label: str) -> object:
        assert (system_prompt, schema) == (EXPERIENCE_PROMPT, EXPERIENCE_SCHEMA)
        self.requests.append(request)
        return self._replies.pop(0)


def transcript(*lines: str) -> Transcript:
    return Transcript("v1", "en", tuple(TranscriptSegment(float(i), float(i + 1), line) for i, line in enumerate(lines)))


def reply_note(question: str, category: str = "experience", theme: str = "project", **fields) -> dict:
    return {
        "category": category,
        "theme": theme,
        "language": "en",
        "question": question,
        "checks": "Whether the candidate owned the work.",
        "strong_answer": ["The scale in numbers", "Your own part"],
        "outline": ["Started with the domain", "Named the part they owned"],
        **fields,
    }


def test_an_interview_gives_its_experience_screening_and_company_questions():
    model = FakeModel(
        {
            "notes": [
                reply_note("What was your part in the last project?"),
                reply_note("What is your notice period?", category="screening", theme="notice_period"),
                reply_note("How is the team organised?", category="to_company", theme="role_and_team", outline=[]),
            ]
        }
    )

    notes = ExperienceNotes(model, "test-model").extract(ENTRY, Stage.RECRUITER, (transcript("What was your part?"),), ())

    assert notes[0] == ExperienceNote(
        category=ExperienceCategory.EXPERIENCE,
        theme="project",
        language="en",
        question="What was your part in the last project?",
        checks="Whether the candidate owned the work.",
        strong_answer=("The scale in numbers", "Your own part"),
        outline=("Started with the domain", "Named the part they owned"),
    )
    assert [note.category for note in notes] == [
        ExperienceCategory.EXPERIENCE,
        ExperienceCategory.SCREENING,
        ExperienceCategory.TO_COMPANY,
    ]
    assert "Stage: recruiter" in model.requests[0]


def test_questions_recorded_by_the_other_passes_are_named_in_the_request():
    model = FakeModel({"notes": []})

    ExperienceNotes(model, "test-model").extract(ENTRY, None, (transcript("Why are you leaving?"),), ("Why are you leaving your job?",))

    assert "<recorded_questions>\n- Why are you leaving your job?\n</recorded_questions>" in model.requests[0]
    assert "Stage:" not in model.requests[0]


def test_a_recording_without_speech_is_not_sent_to_the_model():
    model = FakeModel()

    assert ExperienceNotes(model, "test-model").extract(ENTRY, None, (transcript(),), ()) == ()
    assert model.requests == []


def test_a_long_recording_goes_in_parts_and_a_repeated_question_is_kept_once():
    lines = tuple(f"line {number} " + "x" * 40 for number in range(12))
    model = FakeModel(
        {"notes": [reply_note("What was your part in the last project?")]},
        {"notes": [reply_note("What was your part in the last project"), reply_note("How big was the team?")]},
    )

    notes = ExperienceNotes(model, "test-model", part_chars=400, overlap_chars=60).extract(ENTRY, None, (transcript(*lines),), ())

    assert [note.question for note in notes] == ["What was your part in the last project?", "How big was the team?"]
    assert "- What was your part in the last project?" in model.requests[1]


@pytest.mark.parametrize(
    "fields",
    [
        {"outline": ["Asked for 9k USD a month"]},
        {"strong_answer": ["Say €90 000 a year"]},
        {"question": "Is 120 тыс рублей enough for you?"},
        {"strong_answer": []},
        {"theme": "gossip"},
        {"category": "to_company", "outline": ["Asked it at the end"]},
        {"strong_answer": ["one", "two", "three", "four", "five", "six"]},
    ],
)
def test_a_note_with_an_amount_of_money_or_of_another_shape_is_an_error(fields):
    model = FakeModel({"notes": [{**reply_note("What are your salary expectations?", category="screening"), **fields}]})

    with pytest.raises(ExtractError):
        ExperienceNotes(model, "test-model").extract(ENTRY, None, (transcript("Expectations?"),), ())


def test_years_and_team_sizes_are_not_taken_for_money():
    model = FakeModel({"notes": [reply_note("How big was the team?", outline=["Named 5 years and a team of 12"])]})

    notes = ExperienceNotes(model, "test-model").extract(ENTRY, None, (transcript("Team?"),), ())

    assert notes[0].outline == ("Named 5 years and a team of 12",)


def test_the_prompt_keeps_the_biography_out():
    assert "A note never carries the candidate's biography" in EXPERIENCE_PROMPT
    assert "No salary figure" in EXPERIENCE_PROMPT


def test_the_maker_changes_with_the_prompt(monkeypatch):
    first = ExperienceNotes(FakeModel(), "test-model").maker
    monkeypatch.setattr("content_scraper.stages.experience.EXPERIENCE_PROMPT", EXPERIENCE_PROMPT + " More.")

    assert ExperienceNotes(FakeModel(), "test-model").maker != first
    assert first.model == "test-model"


def test_notes_survive_a_round_trip_through_the_store(tmp_path):
    store = Store(tmp_path)
    notes = (
        ExperienceNote(ExperienceCategory.SCREENING, "notice_period", "en", "What is your notice period?", "Start date.", ("Say it plainly",), ()),
    )

    assert store.has_experience_notes("fake", "alpha") is False
    store.save_experience_notes("fake", "alpha", notes)

    assert store.has_experience_notes("fake", "alpha") is True
    assert store.load_experience_notes("fake", "alpha") == notes

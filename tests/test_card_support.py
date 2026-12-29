import re
from datetime import UTC, date, datetime

from content_scraper.cards import load_cards
from content_scraper.models import (
    CatalogEntry,
    Classification,
    ClassifiedBy,
    ExperienceCategory,
    ExperienceNote,
    FetchedPost,
    Kind,
    Note,
    RegistryRow,
    SoftAnswer,
    Stage,
    Status,
    Transcript,
    TranscriptSegment,
)
from content_scraper.pipeline import build_cards
from content_scraper.stages import card_prompts as prompts
from content_scraper.stages.cards import CardBuilder
from content_scraper.stages.extract import ExtractError
from content_scraper.stages.owner_notes import OwnerPage
from content_scraper.store import Store

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
SOURCE = "fake"
MAP_RU = "Как устроена map в Go?"
MAP_EN = "How is a map implemented in Go?"
NIL_MAP = "What happens when you write to a nil map?"
CHANNEL = "What is a channel in Go?"
CONFLICT = "How do you handle a conflict?"
CONFLICT_AGAIN = "Tell me about a conflict with a colleague."
SAME = {MAP_RU: "map", MAP_EN: "map", CONFLICT: "conflict", CONFLICT_AGAIN: "conflict"}


class FakeModel:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.same = dict(SAME)
        self.facts: dict[str, dict] = {}
        self.follow_ups: dict[str, list[str]] = {}
        self.said: dict[str, tuple[str | None, str | None]] = {}
        self.same_cards: dict[str, str] = {}
        self.fields: dict[str, dict] = {}
        self.owner_fields: dict[str, dict] = {}
        self.advice_fields: dict[str, dict] = {}
        self.repeats: dict[str, str] = {}
        self.senses: dict[str, list[list[int]]] = {}
        self.sum_in_words = "a fixed sum"
        self.own_words: dict[str, str] = {}
        self.mistake_without_correction = False
        self.answers_one_card_of_a_batch = False
        self.fail_on: str | None = None

    def asked(self, prompt: str) -> list[str]:
        return [request for name, request in self.calls if name == prompt]

    def __call__(self, system_prompt: str, schema: dict, request: str, label: str) -> object:
        name = {
            prompts.FACTS_PROMPT: "facts",
            prompts.DETAILS_PROMPT: "details",
            prompts.GROUPS_PROMPT: "groups",
            prompts.SINGLE_PROMPT: "single",
            prompts.MERGED_PROMPT: "merged",
            prompts.BEHAVIOURAL_PROMPT: "behavioural",
            prompts.DUPLICATES_PROMPT: "duplicates",
            prompts.OWNER_PROMPT: "owner",
            prompts.ADVICE_PROMPT: "advice",
            prompts.COMPANY_QUESTIONS_PROMPT: "company",
            prompts.REPEATS_PROMPT: "repeats",
            prompts.SENSES_PROMPT: "senses",
            prompts.NO_SUMS_PROMPT: "no_sums",
            prompts.OWN_WORDS_PROMPT: "own_words",
        }[system_prompt]
        if name == self.fail_on:
            raise ExtractError(f"{label}: the model is down")
        self.calls.append((name, request))
        return getattr(self, f"_{name}")(request)

    def _facts(self, request: str) -> dict:
        posts = []
        for number, title in re.findall(r'<post number="(\d+)">\nTitle: (.*)\n', request):
            told = {"company": None, "stage": "technical", "outcome": "unknown", "candidate": "author"}
            posts.append({"number": int(number), **told, **self.facts.get(title, {})})
        return {"posts": posts}

    def _details(self, request: str) -> dict:
        technical = re.search(r"<technical_questions>\n(.*?)\n?</technical_questions>", request, re.S).group(1)
        return {
            "technical": [
                {"number": int(number), "follow_ups": self.follow_ups.get(question, [])}
                for number, question in re.findall(r"^(\d+)\. (.*)$", technical, re.M)
            ],
            "behavioural": [
                {
                    "number": int(number),
                    "found": True,
                    "answer": self.said.get(question, (f"I said something about: {question}", None))[0],
                    "missing": self.said.get(question, (None, None))[1],
                    "follow_ups": self.follow_ups.get(question, []),
                }
                for number, question in re.findall(r'<question number="(\d+)">\nQuestion: (.*)\n', request)
            ],
        }

    def _groups(self, request: str) -> dict:
        numbers_by_meaning: dict[str, list[int]] = {}
        for number, question in re.findall(r"^(\d+)\. (?:\[.*?\] )?(.*)$", request, re.M):
            numbers_by_meaning.setdefault(self.same.get(question, question), []).append(int(number))
        return {"groups": [numbers for numbers in numbers_by_meaning.values() if len(numbers) > 1]}

    def _duplicates(self, request: str) -> dict:
        numbers_by_meaning: dict[str, list[int]] = {}
        for number, question in re.findall(r'<card number="(\d+)">\nQuestion: (.*)\n', request):
            numbers_by_meaning.setdefault(self.same_cards.get(question, question), []).append(int(number))
        return {"groups": [numbers for numbers in numbers_by_meaning.values() if len(numbers) > 1]}

    def _technical_fields(self, section: str, subtopic: str) -> dict:
        offered = re.search(r"<follow_ups>\n(.*?)\n</follow_ups>", section, re.S)
        has_correction = "\nCorrection: " in section
        question = re.search(r"Question: (.*)", section).group(1)
        return {
            "kind": "theory",
            "subtopic": subtopic,
            "key_points": ["first point", "second point", "third point"],
            "bonus_points": ["a detail for a strong answer"],
            "follow_ups": list(range(1, len(offered.group(1).splitlines()) + 1)) if offered else [],
            "common_mistake": "A wrong belief." if has_correction or self.mistake_without_correction else None,
            "terms": [{"name": "bucket", "explanation": "A group of slots."}],
            **self.fields.get(question, {}),
        }

    def _single(self, request: str) -> dict:
        subtopic = _offered_subtopic(request)
        cards = [
            {"number": int(number), **self._technical_fields(section, subtopic)}
            for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S)
        ]
        return {"cards": cards[:1] if self.answers_one_card_of_a_batch else cards}

    def _merged(self, request: str) -> dict:
        cards = []
        for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S):
            language = re.search(r"Language of the card: (\w+)", section).group(1)
            cards.append(
                {
                    "number": int(number),
                    "question": f"Merged question in {language}?",
                    "answer": "One answer for all the notes.",
                    "contradiction": "The notes disagree on the bucket size." if "DISAGREES" in section else None,
                    **self._technical_fields(section, _offered_subtopic(request)),
                }
            )
        return {"cards": cards}

    def _behavioural(self, request: str) -> dict:
        cards = []
        for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S):
            eligible = re.findall(r'<answer number="(\d+)" candidate="\w+" eligible="yes">', section)
            cards.append(
                {
                    "number": int(number),
                    "question": re.search(r"Question: (.*)", section).group(1),
                    "base": int(eligible[-1]) if eligible else None,
                    "unmet": [],
                    "subtopic": "Conflict and disagreement",
                    "key_points": ["names one real case", "says what they did", "gives the outcome"],
                    "bonus_points": ["gives a figure"],
                    "follow_ups": [],
                    "common_mistake": "No result." if "\nMissing: " in section else None,
                    **self.fields.get(re.search(r"Question: (.*)", section).group(1), {}),
                }
            )
        return {"cards": cards}

    def _advice(self, request: str) -> dict:
        cards = []
        for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S):
            question = re.search(r"Question: (.*)", section).group(1)
            offered = re.search(r"<follow_ups>\n(.*?)\n</follow_ups>", section, re.S)
            cards.append(
                {
                    "number": int(number),
                    "question": question,
                    "answer": "Open with the role, then name the scale, then say why it matters here.",
                    "topic": prompts.BEHAVIOURAL_TOPIC,
                    "subtopic": "Ideal role and career path",
                    "key_points": ["names the current role", "names the scale of the work"],
                    "bonus_points": ["links the answer to the vacancy"],
                    "follow_ups": list(range(1, len(offered.group(1).splitlines()) + 1)) if offered else [],
                    "common_mistake": None,
                    **self.advice_fields.get(question, {}),
                }
            )
        return {"cards": cards}

    def _company(self, request: str) -> dict:
        cards = []
        for number, section in re.findall(r'<card number="(\d+)">\n(.*?)\n</card>', request, re.S):
            theme = re.search(r"Theme: (.*)", section).group(1)
            asked = re.findall(r'<note number="(\d+)" language="\w+">\nQuestion: (.*)', section)
            cards.append(
                {
                    "number": int(number),
                    "question": f"What would you ask the company about {theme}?",
                    "answer": "Ask first what decides whether you join, then listen for vague replies.",
                    "subtopic": "Hiring and feedback",
                    "key_points": [{"question": question, "notes": [int(note)]} for note, question in asked[:2]],
                    "bonus_points": [{"question": question, "notes": [int(note)]} for note, question in asked[2:3]],
                    "common_mistake": None,
                    **self.advice_fields.get(theme, {}),
                }
            )
        return {"cards": cards}

    def _repeats(self, request: str) -> dict:
        held = {question: card_id for card_id, question in re.findall(r'<card id="(q-\d+)">(.*)</card>', request)}
        asked = re.search(r"<questions>\n(.*?)\n</questions>", request, re.S).group(1)
        return {
            "questions": [
                {"number": int(number), "card": held.get(self.repeats.get(question, ""))}
                for number, question in re.findall(r"^(\d+)\. (.*)$", asked, re.M)
            ]
        }

    def _own_words(self, request: str) -> dict:
        return {
            "questions": [
                {"number": int(number), "question": self.own_words.get(question, "What does such a write lead to?")}
                for number, question in re.findall(r'<question number="(\d+)">\nLanguage: \w+\nQuestion: (.*)\n', request)
            ]
        }

    def _no_sums(self, request: str) -> dict:
        return {
            "answers": [
                {"number": int(number), "answer": re.sub(r"[£$]\d[\d,]*", self.sum_in_words, retelling)}
                for number, retelling in re.findall(r'<answer number="(\d+)">\n(.*?)\n</answer>', request, re.S)
            ]
        }

    def _senses(self, request: str) -> dict:
        terms = []
        for number, section in re.findall(r'<term number="(\d+)">\n(.*?)\n</term>', request, re.S):
            name = re.search(r"Term: (.*)", section).group(1)
            explained = [int(found) for found in re.findall(r"^(\d+)\. ", section, re.M)]
            terms.append({"number": int(number), "senses": self.senses.get(name, [explained])})
        return {"terms": terms}

    def _owner(self, request: str) -> dict:
        subtopic = _offered_subtopic(request)
        found = []
        for number, section in re.findall(r'<section number="(\d+)">\n(.*?)\n</section>', request, re.S):
            blocks = re.findall(r'<block number="(\d+)" kind="([^"]*)">\n(.*?)\n</block>', section, re.S)
            asking = [index for index, (_, kind, _) in enumerate(blocks) if kind == "bold line"]
            notes = []
            for place, index in enumerate(asking):
                stop = asking[place + 1] if place + 1 < len(asking) else len(blocks)
                if stop - index > 1:
                    notes.append(self._owner_note(blocks[index][2], index + 1, index + 2, stop, subtopic))
            for index, (_, kind, text) in enumerate(blocks):
                first_line = text.splitlines()[0].removeprefix("- ")
                if kind == "bulleted list item" and (" - " in first_line or "\n" in text):
                    question = first_line.split(" - ")[0]
                    notes.append(self._owner_note(question, index + 1, index + 1, index + 1, subtopic))
            found.append({"number": int(number), "notes": notes})
        return {"sections": found}

    def _owner_note(self, question: str, asked: int, answer_from: int, answer_to: int, subtopic: str) -> dict:
        return {
            "question_block": asked,
            "answer_from": answer_from,
            "answer_to": answer_to,
            "question": question,
            "kind": "theory",
            "subtopic": subtopic,
            "key_points": ["first owner point", "second owner point"],
            "bonus_points": [],
            "terms": [],
            **self.owner_fields.get(question, {}),
        }


def _offered_subtopic(request: str) -> str:
    offered = re.search(r"Subtopics of the topic «.*?»:\n((?:- .*\n?)+)", request).group(1).splitlines()
    return "- Map" in offered and "Map" or offered[0].removeprefix("- ")


class Base:
    def __init__(self, store: Store):
        self.store = store
        self.rows: list[RegistryRow] = []
        self.pages: list[OwnerPage] = []

    def interview(
        self,
        slug: str,
        day: str,
        *,
        title: str | None = None,
        notes: tuple[Note, ...] = (),
        soft: tuple[SoftAnswer, ...] = (),
        told: tuple[ExperienceNote, ...] = (),
        text: str = "A post.",
        speech: str = "speech",
        kind: Kind | None = Kind.INTERVIEW,
        stage: Stage | None = Stage.TECHNICAL,
    ) -> None:
        entry = CatalogEntry(
            source=SOURCE,
            external_id=slug,
            title=title or f"Interview {slug}",
            published_on=date.fromisoformat(day),
            tags=("интервью",),
            url=f"https://example.test/posts/{slug}",
            access_level="member",
        )
        self.store.save_post(
            SOURCE,
            FetchedPost(
                external_id=slug,
                title=entry.title,
                has_access=True,
                text=text,
                media=(),
                signed_query="",
                skipped_block_types=(),
            ),
        )
        self.store.save_transcripts(
            SOURCE, slug, (Transcript(media_id="v", language="en", segments=(TranscriptSegment(0.0, 1.0, speech),)),)
        )
        if notes:
            self.store.save_notes(SOURCE, slug, notes)
        if soft:
            self.store.save_soft_answers(SOURCE, slug, soft)
        if told:
            self.store.save_experience_notes(SOURCE, slug, told)
        self.rows = [row for row in self.rows if row.entry.external_id != slug]
        self.rows.append(
            RegistryRow(
                entry=entry,
                status=Status.PUBLISHED,
                media_count=1,
                text_chars=len(text),
                classification=None if kind is None else Classification(kind, stage, "set in a test", ClassifiedBy.OWNER),
            )
        )

    def build(self, model: FakeModel, *, regroup: bool = False, now: datetime = NOW):
        return build_cards(self.rows, CardBuilder(model, self.store, workers=1), self.store, regroup, now, self.pages)

    def cards(self):
        return {card.question: card for card in load_cards(self.store.cards_path).cards}

    def by_id(self):
        return {card.id: card for card in load_cards(self.store.cards_path).cards}


def note(question: str, topic: str = "Go", answer: str = "The answer.", correction: str | None = None) -> Note:
    return Note(topic=topic, question=question, answer=answer, correction=correction)


def soft(question: str) -> SoftAnswer:
    return SoftAnswer(question=question, answer="A recorded answer.", advice=None)


def told(question: str, category: str = "screening", theme: str = "introduction", language: str = "en") -> ExperienceNote:
    return ExperienceNote(
        category=ExperienceCategory(category),
        theme=theme,
        language=language,
        question=question,
        checks="The interviewer finds out the level and the main stack.",
        strong_answer=("Open with the role.", "Name the scale."),
        outline=("started with the years of experience",),
    )

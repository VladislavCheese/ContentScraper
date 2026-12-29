import hashlib
import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from content_scraper.cards import (
    MAX_BONUS_POINTS,
    MAX_KEY_POINTS,
    MIN_KEY_POINTS,
    Card,
    CardKind,
    Occurrence,
    Origin,
    Outcome,
    Stage,
    Term,
    Verification,
)
from content_scraper.models import (
    CatalogEntry,
    Classification,
    ExperienceCategory,
    ExperienceNote,
    Kind,
    Note,
    SoftAnswer,
    Transcript,
)
from content_scraper.models import Stage as PostStage
from content_scraper.stages import card_prompts as prompts
from content_scraper.stages.experience import MONEY_AMOUNT
from content_scraper.stages.extract import ExtractError, _overlapping_parts, _question_key, _transcript_lines
from content_scraper.stages.owner_notes import (
    OwnerBlock,
    OwnerPage,
    OwnerSection,
    has_content,
    headings,
    note_url,
    rendered,
    sections,
)

TECHNICAL_POOL = "tech"
BEHAVIOURAL_POOL = "soft"
OWNER_POOL = "own"
OWNER_QUESTION_POOL = "ownq"
EXPERIENCE_POOL = "exp"
COMPANY_POOL = "ask"
RUSSIAN = "ru"
ENGLISH = "en"
KEY_DIGEST_CHARS = 12
FACTS_BATCH = 80
SINGLE_BATCH = 8
MERGED_BATCH = 5
BEHAVIOURAL_BATCH = 6
OWNER_BATCH = 6
OWNER_BATCH_CHARS = 14_000
ADVICE_BATCH = 6
COMPANY_BATCH = 1
REPEATS_BATCH = 40
SENSES_BATCH = 20
NO_SUMS_BATCH = 4
OWN_WORDS_BATCH = 10
COPIED_WORDS = 8
MAX_NOTES_OF_A_COMPANY_QUESTION = 3
CODE_IN_TEXT = re.compile(r"```.*?```|`[^`\n]*`", re.S)
STAGE_ON_A_CARD = {
    PostStage.RECRUITER: Stage.HR_SCREENING,
    PostStage.TECHNICAL: Stage.TECHNICAL,
    PostStage.SYSTEM_DESIGN: Stage.SYSTEM_DESIGN,
    PostStage.LIVE_CODING: Stage.TECHNICAL,
    PostStage.BEHAVIOURAL: Stage.BEHAVIOURAL,
    PostStage.HIRING_MANAGER: Stage.HIRING_MANAGER,
    PostStage.FINAL: Stage.FINAL,
}
AUTHOR = "author"
UNKNOWN_CANDIDATE = "unknown"
WORD = re.compile(r"\w+")
FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)
WORDED_KINDS = (CardKind.THEORY, CardKind.EXPERIENCE)
QUESTION_MARK = "?"
QUESTION_END = " \t-–—:?"
DETAILS_PART_CHARS = 150_000
DETAILS_OVERLAP_CHARS = 6_000
CANDIDATE_RANK = {"author": 0, "unknown": 1, "other": 2, "several": 2}
OFFER_MARK = "оффер получен"
PASSED_MARK = "пройден"
CONTRADICTING_OUTCOMES = (Outcome.REJECTED, Outcome.WITHDREW)

Ask = Callable[[str, dict, str, str], object]

logger = logging.getLogger(__name__)


class ReplyCache(Protocol):
    def cached_reply(self, key: str) -> object | None: ...

    def save_reply(self, key: str, reply: object) -> None: ...


@dataclass(frozen=True)
class AskedNote:
    key: str
    post_id: str
    language: str
    note: Note


@dataclass(frozen=True)
class AskedSoft:
    key: str
    post_id: str
    answer: SoftAnswer


@dataclass(frozen=True)
class InterviewFacts:
    company: str | None
    outcome: Outcome
    candidate: str


@dataclass(frozen=True)
class Recording:
    entry: CatalogEntry
    transcripts: tuple[Transcript, ...]
    notes: tuple[AskedNote, ...]
    soft: tuple[AskedSoft, ...]


@dataclass(frozen=True)
class GivenAnswer:
    answer: str | None
    missing: str | None


@dataclass(frozen=True)
class InterviewDetails:
    follow_ups: dict[str, tuple[str, ...]]
    given: dict[str, GivenAnswer]


@dataclass(frozen=True)
class GroupItem:
    key: str
    label: str | None
    question: str


@dataclass(frozen=True)
class TechnicalDraft:
    card_id: str
    notes: tuple[AskedNote, ...]
    candidates: tuple[str, ...]
    follow_ups: tuple[str, ...]
    occurrences: tuple[Occurrence, ...]


@dataclass(frozen=True)
class CandidateAnswer:
    asked: AskedSoft
    candidate: str
    given: GivenAnswer


@dataclass(frozen=True)
class BehaviouralDraft:
    card_id: str
    answers: tuple[CandidateAnswer, ...]
    follow_ups: tuple[str, ...]
    occurrences: tuple[Occurrence, ...]


@dataclass(frozen=True)
class TechnicalCards:
    cards: tuple[Card, ...]
    contradictions: dict[str, str]


@dataclass(frozen=True)
class OwnerNote:
    keys: tuple[str, ...]
    page_id: str
    url: str
    kind: CardKind
    topic: str
    subtopic: str
    language: str
    question: str
    answer: str
    key_points: tuple[str, ...]
    bonus_points: tuple[str, ...]
    terms: tuple[Term, ...]


@dataclass(frozen=True)
class OwnerNotes:
    notes: tuple[OwnerNote, ...]
    skipped_blocks: dict[str, int]


@dataclass(frozen=True)
class AskedExperience:
    key: str
    post_id: str
    note: ExperienceNote
    asked_next: str | None


@dataclass(frozen=True)
class AdviceDraft:
    card_id: str
    notes: tuple[AskedExperience, ...]
    follow_ups: tuple[str, ...]
    occurrences: tuple[Occurrence, ...]


@dataclass(frozen=True)
class CompanyQuestionsDraft:
    card_id: str
    theme: str
    notes: tuple[AskedExperience, ...]
    occurrences: dict[str, Occurrence]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @field_validator("*")
    @classmethod
    def _stripped(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("must not be blank")
            return stripped
        if isinstance(value, list) and any(isinstance(item, str) and not item.strip() for item in value):
            raise ValueError("must not hold blank items")
        if isinstance(value, list):
            return [item.strip() if isinstance(item, str) else item for item in value]
        return value


class _FactsReply(_Strict):
    company: str | None
    stage: str | None
    outcome: Literal["passed", "offer", "rejected", "withdrew", "unknown"]
    candidate: Literal["author", "other", "several", "unknown"]


class _TechnicalDetails(_Strict):
    number: int
    follow_ups: list[str]


class _BehaviouralDetails(_Strict):
    number: int
    found: bool
    answer: str | None
    missing: str | None
    follow_ups: list[str]


class _DetailsReply(_Strict):
    technical: list[_TechnicalDetails]
    behavioural: list[_BehaviouralDetails]


class _GroupsReply(_Strict):
    groups: list[list[int]]


class _TermReply(_Strict):
    name: str
    explanation: str


class _SingleReply(_Strict):
    kind: Literal["theory", "code", "design", "experience"]
    subtopic: str
    key_points: list[str]
    bonus_points: list[str]
    follow_ups: list[int]
    common_mistake: str | None
    terms: list[_TermReply]


class _MergedReply(_SingleReply):
    question: str
    answer: str
    contradiction: str | None


class _BehaviouralReply(_Strict):
    question: str
    base: int | None
    unmet: list[int]
    subtopic: str
    key_points: list[str]
    bonus_points: list[str]
    follow_ups: list[int]
    common_mistake: str | None


class _OwnerNoteReply(_Strict):
    question_block: int
    answer_from: int
    answer_to: int
    question: str
    kind: Literal["theory", "code", "design", "experience", "behavioural"]
    subtopic: str
    key_points: list[str]
    bonus_points: list[str]
    terms: list[_TermReply]


class _OwnerSectionReply(_Strict):
    notes: list[_OwnerNoteReply]


class _AdviceReply(_Strict):
    question: str
    answer: str
    topic: str
    subtopic: str
    key_points: list[str]
    bonus_points: list[str]
    follow_ups: list[int]
    common_mistake: str | None


class _CompanyQuestionReply(_Strict):
    question: str
    notes: list[int]


class _CompanyQuestionsReply(_Strict):
    question: str
    answer: str
    subtopic: str
    key_points: list[_CompanyQuestionReply]
    bonus_points: list[_CompanyQuestionReply]
    common_mistake: str | None


class _RepeatReply(_Strict):
    number: int
    card: str | None


class _RepeatsReply(_Strict):
    questions: list[_RepeatReply]


class _SensesReply(_Strict):
    senses: list[list[int]]


class _RetellingReply(_Strict):
    answer: str


class _QuestionReply(_Strict):
    question: str


def note_key(pool: str, post_id: str, question: str) -> str:
    digest = hashlib.sha256(_question_key(question).encode()).hexdigest()[:KEY_DIGEST_CHARS]
    return f"{pool}:{post_id}:{digest}"


def language_of(text: str) -> str:
    letters = [character for character in CODE_IN_TEXT.sub(" ", text) if character.isalpha()]
    cyrillic = sum(1 for character in letters if "\u0400" <= character <= "\u04ff")
    return RUSSIAN if cyrillic * 5 >= len(letters) and cyrillic > 0 else ENGLISH


def asked_notes(post_id: str, notes: Sequence[Note]) -> tuple[AskedNote, ...]:
    return tuple(
        AskedNote(
            key=note_key(TECHNICAL_POOL, post_id, note.question),
            post_id=post_id,
            language=language_of(note.question),
            note=note,
        )
        for note in notes
    )


def asked_soft(post_id: str, answers: Sequence[SoftAnswer]) -> tuple[AskedSoft, ...]:
    return tuple(
        AskedSoft(key=note_key(BEHAVIOURAL_POOL, post_id, answer.question), post_id=post_id, answer=answer)
        for answer in answers
    )


def asked_experience(post_id: str, notes: Sequence[ExperienceNote]) -> tuple[AskedExperience, ...]:
    asked = []
    for note, following in zip(notes, (*notes[1:], None)):
        to_company = note.category is ExperienceCategory.TO_COMPANY
        digs_further = (
            not to_company
            and following is not None
            and following.category is not ExperienceCategory.TO_COMPANY
            and following.theme == note.theme
        )
        asked.append(
            AskedExperience(
                key=note_key(COMPANY_POOL if to_company else EXPERIENCE_POOL, post_id, note.question),
                post_id=post_id,
                note=note,
                asked_next=following.question if digs_further else None,
            )
        )
    return tuple(asked)


def title_outcome(title: str) -> Outcome | None:
    folded = title.casefold()
    if OFFER_MARK in folded:
        return Outcome.OFFER
    if PASSED_MARK in folded:
        return Outcome.PASSED
    return None


def interview_outcome(title: str, told_in_text: Outcome) -> Outcome:
    marked = title_outcome(title)
    if marked is None or told_in_text in CONTRADICTING_OUTCOMES:
        return told_in_text
    return marked


def card_language(languages_by_post: dict[str, str]) -> str:
    counts = Counter(languages_by_post.values())
    return RUSSIAN if counts[RUSSIAN] > counts[ENGLISH] else ENGLISH


def by_author(candidate: str) -> bool | None:
    if candidate == UNKNOWN_CANDIDATE:
        return None
    return candidate == AUTHOR


def topic_subtopics(pages: Sequence[OwnerPage]) -> dict[str, tuple[str, ...]]:
    known = dict(prompts.SUBTOPICS)
    for page in pages:
        if page.title == page.topic and page.topic not in known:
            own = tuple(heading for heading in headings(page) if heading not in prompts.OWNER_SERVICE_HEADINGS)
            if own:
                known[page.topic] = own
    return known


def with_one_explanation_per_sense(
    cards: Sequence[Card], standing_for: Mapping[tuple[str, str], Mapping[str, str]]
) -> tuple[Card, ...]:
    spelled: dict[tuple[str, str], str] = {}
    for card in sorted(cards, key=lambda card: card.id):
        for term in card.terms:
            spelled.setdefault((card.language, term.name.casefold()), term.name)

    def explained(card: Card, term: Term) -> Term:
        place = (card.language, term.name.casefold())
        senses = standing_for.get(place)
        return Term(name=spelled[place], explanation=term.explanation if senses is None else senses[term.explanation])

    return tuple(
        card.model_copy(update={"terms": tuple(explained(card, term) for term in card.terms)}) for card in cards
    )


def owner_cards(notes: Sequence[OwnerNote], identifiers: Sequence[str]) -> tuple[Card, ...]:
    return tuple(
        Card(
            id=card_id,
            origin=Origin.OWNER_NOTE,
            kind=note.kind,
            topic=note.topic,
            subtopic=note.subtopic,
            language=note.language,
            question=note.question,
            answer=note.answer,
            answer_post_id=None,
            answer_by_author=None,
            key_points=note.key_points,
            bonus_points=note.bonus_points,
            follow_ups=(),
            common_mistake=None,
            terms=note.terms,
            verification=Verification.UNCHECKED,
            verification_note=None,
            verified_on=None,
            sources=(),
            occurrences=(),
            note_url=note.url,
            same_as=None,
        )
        for note, card_id in zip(notes, identifiers, strict=True)
    )


def asked_in(entry: CatalogEntry, classification: Classification | None, facts: InterviewFacts) -> Occurrence:
    if classification is None:
        raise ValueError(f"post {entry.external_id} gave questions but has no kind in the registry: classify it first")
    post = {"post_id": entry.external_id, "asked_on": entry.published_on, "title": entry.title, "url": entry.url}
    if classification.kind is Kind.MOCK:
        return Occurrence(**post, company=facts.company, stage=Stage.MOCK, outcome=facts.outcome)
    if classification.kind is Kind.INTERVIEW:
        stage = None if classification.stage is None else STAGE_ON_A_CARD[classification.stage]
        return Occurrence(**post, company=facts.company, stage=stage, outcome=facts.outcome)
    return Occurrence(**post, company=None, stage=None, outcome=Outcome.UNKNOWN)


class CardBuilder:
    def __init__(self, ask: Ask, cache: ReplyCache, *, workers: int):
        self._ask = ask
        self._cache = cache
        self._workers = workers
        self._counting = threading.Lock()
        self.model_calls = 0

    def facts(self, posts: Sequence[tuple[CatalogEntry, str]]) -> dict[str, InterviewFacts]:
        sections = {entry.external_id: _post_section(entry, text) for entry, text in posts}
        known = self._known(prompts.FACTS_PROMPT, prompts.FACTS_SCHEMA, sections, _FactsReply)
        names = sorted({reply.company for reply in known.values() if reply.company is not None})
        preface = "Company names already in use:\n" + "\n".join(f"- {name}" for name in names) if names else ""
        replies = self._answered(
            prompt=prompts.FACTS_PROMPT,
            schema=prompts.FACTS_SCHEMA,
            list_name="posts",
            tag="post",
            model=_FactsReply,
            sections=sections,
            batch_size=FACTS_BATCH,
            label="interview facts",
            preface=preface,
            check=_check_facts,
        )
        titles = {entry.external_id: entry.title for entry, _ in posts}
        return {
            post_id: InterviewFacts(
                company=reply.company,
                outcome=interview_outcome(titles[post_id], Outcome(reply.outcome)),
                candidate=reply.candidate,
            )
            for post_id, reply in replies.items()
        }

    def details(self, recordings: Sequence[Recording]) -> dict[str, InterviewDetails]:
        jobs: list[Callable[[], _DetailsReply]] = []
        owners: list[Recording] = []
        for recording in recordings:
            lines = _transcript_lines(recording.transcripts)
            if not lines:
                continue
            parts = _overlapping_parts(lines, DETAILS_PART_CHARS, DETAILS_OVERLAP_CHARS)
            for number, part in enumerate(parts, start=1):
                label = f"details of post {recording.entry.external_id} part {number}/{len(parts)}"
                request = _details_request(recording, part, number, len(parts))
                jobs.append(self._details_job(recording, request, label))
                owners.append(recording)
        replies = self._in_parallel(jobs)
        found: dict[str, InterviewDetails] = {
            recording.entry.external_id: InterviewDetails(follow_ups={}, given={}) for recording in recordings
        }
        for recording, reply in zip(owners, replies, strict=True):
            details = found[recording.entry.external_id]
            for item in reply.technical:
                key = recording.notes[item.number - 1].key
                details.follow_ups[key] = _without_repeats((*details.follow_ups.get(key, ()), *item.follow_ups))
            for item in reply.behavioural:
                key = recording.soft[item.number - 1].key
                if not item.found:
                    continue
                details.follow_ups[key] = _without_repeats((*details.follow_ups.get(key, ()), *item.follow_ups))
                details.given.setdefault(key, GivenAnswer(answer=item.answer, missing=item.missing))
        for recording in recordings:
            for asked in recording.soft:
                found[recording.entry.external_id].given.setdefault(asked.key, GivenAnswer(answer=None, missing=None))
        return found

    def groups(self, items: Sequence[GroupItem], known: Sequence[Sequence[str]]) -> list[tuple[str, ...]]:
        by_key = {item.key: item for item in items}
        position = {item.key: index for index, item in enumerate(items)}
        units = [tuple(sorted((key for key in group if key in by_key), key=position.__getitem__)) for group in known]
        units = [unit for unit in units if unit]
        placed = {key for unit in units for key in unit}
        fresh = {item.key for item in items if item.key not in placed}
        units.extend((item.key,) for item in items if item.key in fresh)
        if fresh:
            units = self._merged_within_labels(units, by_key, position, fresh)
            if len({by_key[unit[0]].label for unit in units}) > 1:
                units = self._merged_by_model(units, by_key, position, "groups across topics")
        return sorted(units, key=lambda unit: position[unit[0]])

    def technical(self, drafts: Sequence[TechnicalDraft], subtopics_by_topic: Mapping[str, tuple[str, ...]]) -> TechnicalCards:
        by_id = {draft.card_id: draft for draft in drafts}
        topics = {draft.card_id: _majority([asked.note.topic for asked in draft.notes]) for draft in drafts}
        languages = {
            draft.card_id: card_language({asked.post_id: asked.language for asked in reversed(draft.notes)})
            for draft in drafts
        }
        sections = {
            draft.card_id: _technical_section(draft, topics[draft.card_id], languages[draft.card_id])
            for draft in drafts
        }
        replies: dict[str, _SingleReply] = {}
        for topic in dict.fromkeys(topics.values()):
            subtopics = _subtopics(subtopics_by_topic, topic)
            of_topic = [draft for draft in drafts if topics[draft.card_id] == topic]
            for several, model, prompt, schema, batch_size in (
                (False, _SingleReply, prompts.SINGLE_PROMPT, prompts.single_schema(subtopics), SINGLE_BATCH),
                (True, _MergedReply, prompts.MERGED_PROMPT, prompts.merged_schema(subtopics), MERGED_BATCH),
            ):
                replies.update(
                    self._answered(
                        prompt=prompt,
                        schema=schema,
                        list_name="cards",
                        tag="card",
                        model=model,
                        sections={
                            draft.card_id: sections[draft.card_id]
                            for draft in of_topic
                            if (len(draft.notes) > 1) is several
                        },
                        batch_size=batch_size,
                        label=f"{'merged' if several else 'single'} cards of {topic}",
                        preface=_subtopics_preface(topic, subtopics),
                        check=lambda card_id, reply, subtopics=subtopics: _check_technical(
                            by_id[card_id], reply, subtopics
                        ),
                    )
                )
        cards = []
        contradictions = {}
        for draft in drafts:
            card_id = draft.card_id
            reply = replies[card_id]
            if isinstance(reply, _MergedReply):
                question, answer = reply.question, reply.answer
                answer_post_id, answer_by_author = None, None
                if reply.contradiction is not None:
                    contradictions[card_id] = reply.contradiction
            else:
                question, answer = draft.notes[0].note.question, draft.notes[0].note.answer
                answer_post_id, answer_by_author = draft.notes[0].post_id, by_author(draft.candidates[0])
            cards.append(
                Card(
                    id=card_id,
                    origin=Origin.INTERVIEW,
                    kind=CardKind(reply.kind),
                    topic=topics[card_id],
                    subtopic=reply.subtopic,
                    language=languages[card_id],
                    question=question,
                    answer=answer,
                    answer_post_id=answer_post_id,
                    answer_by_author=answer_by_author,
                    key_points=tuple(reply.key_points),
                    bonus_points=tuple(reply.bonus_points),
                    follow_ups=tuple(draft.follow_ups[number - 1] for number in reply.follow_ups),
                    common_mistake=reply.common_mistake,
                    terms=tuple(Term(name=term.name, explanation=term.explanation) for term in reply.terms),
                    verification=Verification.UNCHECKED,
                    verification_note=None,
                    verified_on=None,
                    sources=(),
                    occurrences=draft.occurrences,
                    note_url=None,
                    same_as=None,
                )
            )
        return TechnicalCards(cards=tuple(cards), contradictions=contradictions)

    def behavioural(self, drafts: Sequence[BehaviouralDraft]) -> tuple[Card, ...]:
        by_id = {draft.card_id: draft for draft in drafts}
        subtopics = prompts.SUBTOPICS[prompts.BEHAVIOURAL_TOPIC]
        replies = self._answered(
            prompt=prompts.BEHAVIOURAL_PROMPT,
            schema=prompts.behavioural_schema(subtopics),
            list_name="cards",
            tag="card",
            model=_BehaviouralReply,
            sections={draft.card_id: _behavioural_section(draft) for draft in drafts},
            batch_size=BEHAVIOURAL_BATCH,
            label="behavioural cards",
            preface=_subtopics_preface(prompts.BEHAVIOURAL_TOPIC, subtopics),
            check=lambda card_id, reply: _check_behavioural(by_id[card_id], reply, subtopics),
        )
        bases = {
            draft.card_id: None if replies[draft.card_id].base is None else draft.answers[replies[draft.card_id].base - 1]
            for draft in drafts
        }
        retold = {card_id: base.given.answer for card_id, base in bases.items() if base is not None}
        retold.update(self._without_sums({card_id: told for card_id, told in retold.items() if MONEY_AMOUNT.search(told)}))
        cards = []
        for draft in drafts:
            reply = replies[draft.card_id]
            base = bases[draft.card_id]
            cards.append(
                Card(
                    id=draft.card_id,
                    origin=Origin.INTERVIEW,
                    kind=CardKind.BEHAVIOURAL,
                    topic=prompts.BEHAVIOURAL_TOPIC,
                    subtopic=reply.subtopic,
                    language=ENGLISH,
                    question=reply.question,
                    answer=prompts.NO_ANSWER_GIVEN if base is None else retold[draft.card_id],
                    answer_post_id=None if base is None else base.asked.post_id,
                    answer_by_author=None if base is None else by_author(base.candidate),
                    key_points=tuple(reply.key_points),
                    bonus_points=tuple(reply.bonus_points),
                    follow_ups=tuple(draft.follow_ups[number - 1] for number in reply.follow_ups),
                    common_mistake=reply.common_mistake,
                    terms=(),
                    verification=Verification.UNCHECKED,
                    verification_note=None,
                    verified_on=None,
                    sources=(),
                    occurrences=draft.occurrences,
                    note_url=None,
                    same_as=None,
                )
            )
        return tuple(cards)

    def advice(self, drafts: Sequence[AdviceDraft], subtopics_by_topic: Mapping[str, tuple[str, ...]]) -> tuple[Card, ...]:
        by_id = {draft.card_id: draft for draft in drafts}
        languages = {draft.card_id: _notes_language(draft.notes) for draft in drafts}
        replies = self._answered(
            prompt=prompts.ADVICE_PROMPT,
            schema=prompts.advice_schema(tuple(subtopics_by_topic)),
            list_name="cards",
            tag="card",
            model=_AdviceReply,
            sections={draft.card_id: _advice_section(draft, languages[draft.card_id]) for draft in drafts},
            batch_size=ADVICE_BATCH,
            label="cards from experience notes",
            preface=_outline_preface(subtopics_by_topic),
            check=lambda card_id, reply: _check_advice(by_id[card_id], reply, languages[card_id], subtopics_by_topic),
        )
        cards = []
        for draft in drafts:
            reply = replies[draft.card_id]
            personal = reply.topic == prompts.BEHAVIOURAL_TOPIC
            cards.append(
                _advice_card(
                    card_id=draft.card_id,
                    kind=CardKind.BEHAVIOURAL if personal else CardKind.EXPERIENCE,
                    topic=reply.topic,
                    subtopic=reply.subtopic,
                    language=languages[draft.card_id],
                    question=reply.question,
                    answer=reply.answer,
                    key_points=reply.key_points,
                    bonus_points=reply.bonus_points,
                    follow_ups=[draft.follow_ups[number - 1] for number in reply.follow_ups],
                    common_mistake=reply.common_mistake,
                    occurrences=draft.occurrences,
                )
            )
        return tuple(cards)

    def company_questions(self, drafts: Sequence[CompanyQuestionsDraft]) -> tuple[Card, ...]:
        by_id = {draft.card_id: draft for draft in drafts}
        languages = {draft.card_id: _notes_language(draft.notes) for draft in drafts}
        subtopics = prompts.SUBTOPICS[prompts.BEHAVIOURAL_TOPIC]
        replies = self._answered(
            prompt=prompts.COMPANY_QUESTIONS_PROMPT,
            schema=prompts.company_questions_schema(subtopics),
            list_name="cards",
            tag="card",
            model=_CompanyQuestionsReply,
            sections={draft.card_id: _company_questions_section(draft, languages[draft.card_id]) for draft in drafts},
            batch_size=COMPANY_BATCH,
            label="cards of questions to the company",
            preface=_subtopics_preface(prompts.BEHAVIOURAL_TOPIC, subtopics),
            check=lambda card_id, reply: _check_company_questions(by_id[card_id], reply, languages[card_id], subtopics),
        )
        cards = []
        for draft in drafts:
            reply = replies[draft.card_id]
            cited = sorted({number for asked in (*reply.key_points, *reply.bonus_points) for number in asked.notes})
            asked_at = dict.fromkeys(draft.notes[number - 1].post_id for number in cited)
            cards.append(
                _advice_card(
                    card_id=draft.card_id,
                    kind=CardKind.BEHAVIOURAL,
                    topic=prompts.BEHAVIOURAL_TOPIC,
                    subtopic=reply.subtopic,
                    language=languages[draft.card_id],
                    question=reply.question,
                    answer=reply.answer,
                    key_points=[asked.question for asked in reply.key_points],
                    bonus_points=[asked.question for asked in reply.bonus_points],
                    follow_ups=[],
                    common_mistake=reply.common_mistake,
                    occurrences=tuple(draft.occurrences[post_id] for post_id in asked_at),
                )
            )
        return tuple(cards)

    def repeated(self, questions: Mapping[str, str], cards: Sequence[Card]) -> dict[str, str | None]:
        if not questions or not cards:
            return dict.fromkeys(questions)
        known = sorted(cards, key=lambda card: card.id)
        listed = "\n".join(f'<card id="{card.id}">{_one_line(card.question)}</card>' for card in known)
        keys = list(questions)
        batches = [keys[start : start + REPEATS_BATCH] for start in range(0, len(keys), REPEATS_BATCH)]
        jobs = [
            (
                lambda number=number, batch=batch: self._repeats(
                    batch, questions, listed, {card.id for card in known}, f"repeated questions, batch {number}/{len(batches)}"
                )
            )
            for number, batch in enumerate(batches, start=1)
        ]
        return {key: card_id for found in self._in_parallel(jobs) for key, card_id in found.items()}

    def _repeats(
        self, batch: Sequence[str], questions: Mapping[str, str], listed: str, known: set[str], label: str
    ) -> dict[str, str | None]:
        numbered = "\n".join(f"{number}. {_one_line(questions[key])}" for number, key in enumerate(batch, start=1))
        request = (
            f"<cards>\n{listed}\n</cards>\n\n<questions>\n{numbered}\n</questions>\n\n"
            f"Return the entries for these {len(batch)} numbers."
        )
        key = _cache_key(prompts.REPEATS_PROMPT, prompts.REPEATS_SCHEMA, request)
        cached = self._cache.cached_reply(key)
        if cached is not None:
            reply = _validated(_RepeatsReply, cached, label)
        else:
            asked = self._asked(prompts.REPEATS_PROMPT, prompts.REPEATS_SCHEMA, request, label)
            reply = _validated(_RepeatsReply, asked, label)
            _check_numbers([entry.number for entry in reply.questions], len(batch), label)
            unknown = sorted({entry.card for entry in reply.questions if entry.card is not None} - known)
            if unknown:
                raise ExtractError(f"{label}: the model named cards that are not in the list: {', '.join(unknown)}")
            self._cache.save_reply(key, reply.model_dump())
        return {batch[entry.number - 1]: entry.card for entry in reply.questions}

    def owner_notes(self, pages: Sequence[OwnerPage], subtopics_by_topic: Mapping[str, tuple[str, ...]]) -> OwnerNotes:
        of_page = {page.page_id: sections(page) for page in pages}
        by_key = {section.key: section for found in of_page.values() for section in found}
        replies: dict[str, _OwnerSectionReply] = {}
        for topic in dict.fromkeys(section.topic for section in by_key.values()):
            subtopics = _subtopics(subtopics_by_topic, topic)
            replies.update(
                self._answered(
                    prompt=prompts.OWNER_PROMPT,
                    schema=prompts.owner_schema(subtopics),
                    list_name="sections",
                    tag="section",
                    model=_OwnerSectionReply,
                    sections={key: _owner_section(section) for key, section in by_key.items() if section.topic == topic},
                    batch_size=OWNER_BATCH,
                    batch_chars=OWNER_BATCH_CHARS,
                    label=f"owner notes of {topic}",
                    preface=_subtopics_preface(topic, subtopics),
                    check=lambda key, reply, subtopics=subtopics: _check_owner(by_key[key], reply, subtopics),
                )
            )
        notes: list[OwnerNote] = []
        skipped: dict[str, int] = {}
        for page in pages:
            used: set[str] = set()
            skipped[page.page_id] = 0
            for section in of_page[page.page_id]:
                worded = _worded(section.blocks)
                taken: set[int] = set()
                for reply in sorted(replies[section.key].notes, key=lambda reply: reply.question_block):
                    question_key = note_key(OWNER_QUESTION_POOL, page.page_id, reply.question)
                    asked = worded[reply.question_block - 1]
                    answer = _owner_answer(worded, reply)
                    notes.append(
                        OwnerNote(
                            keys=(f"{OWNER_POOL}:{asked.id}", *(() if question_key in used else (question_key,))),
                            page_id=page.page_id,
                            url=note_url(page.page_id, asked.id),
                            kind=CardKind(reply.kind),
                            topic=section.topic,
                            subtopic=reply.subtopic,
                            language=language_of(f"{reply.question} {answer}"),
                            question=reply.question,
                            answer=answer,
                            key_points=tuple(reply.key_points),
                            bonus_points=tuple(reply.bonus_points),
                            terms=tuple(Term(name=term.name, explanation=term.explanation) for term in reply.terms),
                        )
                    )
                    used.add(question_key)
                    taken.update(range(reply.question_block, reply.answer_to + 1))
                skipped[page.page_id] += sum(
                    1 for number, block in enumerate(worded, start=1) if number not in taken and has_content(block)
                )
        return OwnerNotes(notes=tuple(notes), skipped_blocks=skipped)

    def in_own_words(self, cards: Sequence[Card], written: Mapping[str, str], spoken: Mapping[str, str]) -> tuple[Card, ...]:
        only_written = {post_id: _runs(text) - _runs(spoken[post_id]) for post_id, text in written.items()}
        copied: dict[str, tuple[Card, set[tuple[str, ...]]]] = {}
        for card in cards:
            if card.origin is not Origin.INTERVIEW:
                continue
            of_its_posts = {run for occurrence in card.occurrences for run in only_written[occurrence.post_id]}
            if _runs(CODE_IN_TEXT.sub(" ", card.question)) & of_its_posts:
                copied[card.id] = (card, of_its_posts)
        replies = self._answered(
            prompt=prompts.OWN_WORDS_PROMPT,
            schema=prompts.OWN_WORDS_SCHEMA,
            list_name="questions",
            tag="question",
            model=_QuestionReply,
            sections={card_id: f"Language: {card.language}\nQuestion: {card.question}" for card_id, (card, _) in copied.items()},
            batch_size=OWN_WORDS_BATCH,
            label="questions copied from post texts",
            preface="",
            check=lambda card_id, reply: _check_own_words(*copied[card_id], reply),
        )
        return tuple(
            card.model_copy(update={"question": replies[card.id].question}) if card.id in replies else card for card in cards
        )

    def _without_sums(self, retold: Mapping[str, str]) -> dict[str, str]:
        replies = self._answered(
            prompt=prompts.NO_SUMS_PROMPT,
            schema=prompts.NO_SUMS_SCHEMA,
            list_name="answers",
            tag="answer",
            model=_RetellingReply,
            sections=dict(retold),
            batch_size=NO_SUMS_BATCH,
            label="retellings without sums",
            preface="",
            check=_check_without_sums,
        )
        return {card_id: reply.answer for card_id, reply in replies.items()}

    def senses(self, cards: Sequence[Card]) -> dict[tuple[str, str], dict[str, str]]:
        given: dict[tuple[str, str], dict[str, tuple[str, str]]] = {}
        for card in sorted(cards, key=lambda card: card.id):
            for term in card.terms:
                explained = given.setdefault((card.language, term.name.casefold()), {})
                explained.setdefault(term.explanation, (term.name, card.question))
        places = {f"{language}:{name}": (language, name) for (language, name), explained in given.items() if len(explained) > 1}
        replies = self._answered(
            prompt=prompts.SENSES_PROMPT,
            schema=prompts.SENSES_SCHEMA,
            list_name="terms",
            tag="term",
            model=_SensesReply,
            sections={key: _term_section(place[0], given[place]) for key, place in places.items()},
            batch_size=SENSES_BATCH,
            label="senses of terms",
            preface="",
            check=lambda key, reply: _check_senses(key, reply, len(given[places[key]])),
        )
        standing_for: dict[tuple[str, str], dict[str, str]] = {}
        for key, reply in replies.items():
            explanations = list(given[places[key]])
            standing_for[places[key]] = {
                explanations[number - 1]: explanations[min(sense) - 1] for sense in reply.senses for number in sense
            }
        return standing_for

    def duplicates(self, cards: Sequence[Card]) -> list[tuple[str, ...]]:
        buckets: dict[tuple[str, str], list[Card]] = {}
        for card in sorted(cards, key=lambda card: card.id):
            buckets.setdefault((card.topic, card.subtopic), []).append(card)
        compared = [
            (place, bucket)
            for place, bucket in buckets.items()
            if len(bucket) > 1 and any(card.origin is Origin.INTERVIEW for card in bucket)
        ]
        jobs = [
            (lambda place=place, bucket=bucket: self._same_cards(bucket, f"duplicates in {place[0]}, {place[1]}"))
            for place, bucket in compared
        ]
        return [group for groups in self._in_parallel(jobs) for group in groups]

    def _same_cards(self, bucket: Sequence[Card], label: str) -> list[tuple[str, ...]]:
        request = _duplicates_request(bucket)
        key = _cache_key(prompts.DUPLICATES_PROMPT, prompts.GROUPS_SCHEMA, request)
        cached = self._cache.cached_reply(key)
        if cached is not None:
            reply = _validated(_GroupsReply, cached, label)
        else:
            asked = self._asked(prompts.DUPLICATES_PROMPT, prompts.GROUPS_SCHEMA, request, label)
            reply = _validated(_GroupsReply, asked, label)
            _check_groups(reply, len(bucket), label)
            self._cache.save_reply(key, reply.model_dump())
        return [tuple(bucket[number - 1].id for number in group) for group in reply.groups]

    def _details_job(self, recording: Recording, request: str, label: str) -> Callable[[], _DetailsReply]:
        def job() -> _DetailsReply:
            key = _cache_key(prompts.DETAILS_PROMPT, prompts.DETAILS_SCHEMA, request)
            cached = self._cache.cached_reply(key)
            if cached is not None:
                return _validated(_DetailsReply, cached, label)
            reply = _validated(_DetailsReply, self._asked(prompts.DETAILS_PROMPT, prompts.DETAILS_SCHEMA, request, label), label)
            _check_numbers([item.number for item in reply.technical], len(recording.notes), label)
            _check_numbers([item.number for item in reply.behavioural], len(recording.soft), label)
            _check_retold(recording, reply, label)
            self._cache.save_reply(key, reply.model_dump())
            return reply

        return job

    def _merged_within_labels(
        self, units: list[tuple[str, ...]], by_key: dict[str, GroupItem], position: dict[str, int], fresh: set[str]
    ) -> list[tuple[str, ...]]:
        by_label: dict[str | None, list[tuple[str, ...]]] = {}
        for unit in units:
            by_label.setdefault(by_key[unit[0]].label, []).append(unit)
        jobs = [
            (lambda of_label=of_label, label=label: self._merged_by_model(of_label, by_key, position, f"groups of {label}"))
            if len(of_label) > 1 and any(unit[0] in fresh for unit in of_label)
            else (lambda of_label=of_label: of_label)
            for label, of_label in by_label.items()
        ]
        return [unit for merged in self._in_parallel(jobs) for unit in merged]

    def _merged_by_model(
        self, units: list[tuple[str, ...]], by_key: dict[str, GroupItem], position: dict[str, int], label: str
    ) -> list[tuple[str, ...]]:
        request = _groups_request([by_key[unit[0]] for unit in units])
        key = _cache_key(prompts.GROUPS_PROMPT, prompts.GROUPS_SCHEMA, request)
        cached = self._cache.cached_reply(key)
        if cached is not None:
            reply = _validated(_GroupsReply, cached, label)
        else:
            reply = _validated(_GroupsReply, self._asked(prompts.GROUPS_PROMPT, prompts.GROUPS_SCHEMA, request, label), label)
            _check_groups(reply, len(units), label)
            self._cache.save_reply(key, reply.model_dump())
        grouped = {number for group in reply.groups for number in group}
        merged = [
            tuple(sorted((key for number in group for key in units[number - 1]), key=position.__getitem__))
            for group in reply.groups
        ]
        merged.extend(unit for number, unit in enumerate(units, start=1) if number not in grouped)
        return merged

    def _known[Item: BaseModel](self, prompt: str, schema: dict, sections: dict[str, str], model: type[Item]) -> dict[str, Item]:
        known = {}
        for key, section in sections.items():
            cached = self._cache.cached_reply(_cache_key(prompt, schema, section))
            if cached is not None:
                known[key] = _validated(model, cached, f"cached reply for {key}")
        return known

    def _answered[Item: BaseModel](
        self,
        *,
        prompt: str,
        schema: dict,
        list_name: str,
        tag: str,
        model: type[Item],
        sections: dict[str, str],
        batch_size: int,
        label: str,
        preface: str,
        check: Callable[[str, Item], None],
        batch_chars: int | None = None,
    ) -> dict[str, Item]:
        answered = self._known(prompt, schema, sections, model)
        batches: list[list[str]] = []
        filled = 0
        for key in sections:
            if key in answered:
                continue
            too_long = batch_chars is not None and filled + len(sections[key]) > batch_chars
            if not batches or len(batches[-1]) == batch_size or too_long:
                batches.append([])
                filled = 0
            batches[-1].append(key)
            filled += len(sections[key])
        problems: list[str] = []

        def ask_batch(number: int, batch: list[str]) -> dict[str, Item]:
            batch_label = f"{label}, batch {number}/{len(batches)}"
            request = "\n\n".join(
                [
                    *([preface] if preface else []),
                    *(f'<{tag} number="{index}">\n{sections[key]}\n</{tag}>' for index, key in enumerate(batch, start=1)),
                    f"Return the entries for these {len(batch)} numbers.",
                ]
            )
            output = self._asked(prompt, schema, request, batch_label)
            if not isinstance(output, dict) or set(output) != {list_name} or not isinstance(output[list_name], list):
                raise ExtractError(f"{batch_label}: the model reply is not an object with the list {list_name!r}")
            entries = output[list_name]
            if any(not isinstance(entry, dict) for entry in entries):
                raise ExtractError(f"{batch_label}: an entry of the model reply is not an object")
            numbers = [entry.get("number") for entry in entries]
            if len(set(numbers)) != len(numbers) or any(number not in range(1, len(batch) + 1) for number in numbers):
                raise ExtractError(f"{batch_label}: expected numbers from 1 to {len(batch)} once each, got {numbers}")
            problems.extend(
                f"{batch_label}, {key}: no entry in the model reply"
                for number, key in enumerate(batch, start=1)
                if number not in numbers
            )
            accepted = {}
            for entry in entries:
                key = batch[entry["number"] - 1]
                body = {name: value for name, value in entry.items() if name != "number"}
                try:
                    item = _validated(model, body, f"{batch_label}, {key}")
                    check(key, item)
                except ExtractError as problem:
                    problems.append(str(problem))
                    continue
                self._cache.save_reply(_cache_key(prompt, schema, sections[key]), body)
                accepted[key] = item
            return accepted

        jobs = [
            (lambda number=number, batch=batch: ask_batch(number, batch)) for number, batch in enumerate(batches, start=1)
        ]
        for accepted in self._in_parallel(jobs):
            answered.update(accepted)
        if problems:
            raise ExtractError(f"{label}: {len(problems)} entries were refused: " + "; ".join(problems))
        return answered

    def _asked(self, prompt: str, schema: dict, request: str, label: str) -> object:
        with self._counting:
            self.model_calls += 1
        logger.info("%s: asking the model", label)
        return self._ask(prompt, schema, request, label)

    def _in_parallel[Result](self, jobs: Sequence[Callable[[], Result]]) -> list[Result]:
        if not jobs:
            return []
        with ThreadPoolExecutor(max_workers=self._workers) as pool:
            futures = [pool.submit(job) for job in jobs]
        return [future.result() for future in futures]


def _cache_key(prompt: str, schema: dict, request: str) -> str:
    content = json.dumps([prompt, schema, request], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def _validated[Item: BaseModel](model: type[Item], payload: object, label: str) -> Item:
    try:
        return model.model_validate(payload)
    except ValidationError as error:
        raise ExtractError(f"{label}: the model reply does not match the schema: {error}") from error


def _runs(text: str) -> set[tuple[str, ...]]:
    words = _words(text)
    return {tuple(words[start : start + COPIED_WORDS]) for start in range(len(words) - COPIED_WORDS + 1)}


def _check_own_words(card: Card, of_its_posts: set[tuple[str, ...]], reply: _QuestionReply) -> None:
    if not reply.question.strip() or language_of(reply.question) != card.language:
        raise ExtractError(f"card {card.id}: the question in other words is empty or in another language")
    if _runs(CODE_IN_TEXT.sub(" ", reply.question)) & of_its_posts:
        raise ExtractError(f"card {card.id}: the question still repeats {COPIED_WORDS} words of the post text in a row")


def _check_without_sums(card_id: str, reply: _RetellingReply) -> None:
    if not reply.answer.strip() or MONEY_AMOUNT.search(reply.answer):
        raise ExtractError(f"card {card_id}: the retelling is empty or still names an amount of money")


def _term_section(language: str, explained: Mapping[str, tuple[str, str]]) -> str:
    name = next(iter(explained.values()))[0]
    lines = [f"Term: {name}", f"Language: {language}"]
    for number, (explanation, (_, question)) in enumerate(explained.items(), start=1):
        lines.append(f"{number}. {_one_line(explanation)}\n   Card: {_one_line(question)}")
    return "\n".join(lines)


def _check_senses(key: str, reply: _SensesReply, explanations: int) -> None:
    _check_numbers([number for sense in reply.senses for number in sense], explanations, f"senses of the term {key}")


def _check_numbers(numbers: list[object], expected: int, label: str) -> None:
    if Counter(numbers) != Counter(range(1, expected + 1)):
        raise ExtractError(f"{label}: expected the numbers 1 to {expected} once each, got {numbers}")


def _check_groups(reply: _GroupsReply, listed: int, label: str) -> None:
    numbers = [number for group in reply.groups for number in group]
    if any(len(group) < 2 for group in reply.groups) or len(numbers) != len(set(numbers)):
        raise ExtractError(f"{label}: a group needs two or more numbers and a number belongs to one group")
    if any(not 1 <= number <= listed for number in numbers):
        raise ExtractError(f"{label}: the model returned a number that is not in the list")


def _words(text: str) -> list[str]:
    return WORD.findall(text.casefold())


def _check_retold(recording: Recording, reply: _DetailsReply, label: str) -> None:
    run = prompts.MAX_SHARED_WORDS + 1
    spoken = _words(" ".join(_transcript_lines(recording.transcripts)))
    said = {tuple(spoken[start : start + run]) for start in range(len(spoken) - run + 1)}
    for item in reply.behavioural:
        retold = _words(item.answer or "")
        if any(tuple(retold[start : start + run]) in said for start in range(len(retold) - run + 1)):
            raise ExtractError(
                f"{label}: the answer to behavioural question {item.number} repeats {run} words of the transcript in a row"
            )


def _check_facts(post_id: str, reply: _FactsReply) -> None:
    if reply.company is not None and language_of(reply.company) == RUSSIAN:
        raise ExtractError(f"post {post_id}: the company name {reply.company!r} is not in Latin letters")
    if reply.stage is not None and reply.stage not in prompts.STAGES:
        raise ExtractError(f"post {post_id}: unknown stage {reply.stage!r}")


def _check_points(card_id: str, subtopic: str, key_points: list[str], bonus_points: list[str], subtopics: tuple[str, ...]) -> None:
    if subtopic not in subtopics:
        raise ExtractError(f"card {card_id}: unknown subtopic {subtopic!r}")
    if not MIN_KEY_POINTS <= len(key_points) <= MAX_KEY_POINTS:
        raise ExtractError(f"card {card_id}: {len(key_points)} key points")
    if len(bonus_points) > MAX_BONUS_POINTS:
        raise ExtractError(f"card {card_id}: {len(bonus_points)} bonus points")
    statements = [_one_line(point).casefold() for point in (*key_points, *bonus_points)]
    if len(set(statements)) != len(statements):
        raise ExtractError(f"card {card_id}: a statement is listed twice among the key and bonus points")


def _check_shared(
    card_id: str,
    subtopic: str,
    key_points: list[str],
    bonus_points: list[str],
    follow_ups: list[int],
    offered: int,
    subtopics: tuple[str, ...],
) -> None:
    _check_points(card_id, subtopic, key_points, bonus_points, subtopics)
    if len(follow_ups) > prompts.MAX_FOLLOW_UPS or len(set(follow_ups)) != len(follow_ups):
        raise ExtractError(f"card {card_id}: too many or repeated follow-ups {follow_ups}")
    if any(not 1 <= number <= offered for number in follow_ups):
        raise ExtractError(f"card {card_id}: follow-ups {follow_ups} are not among the {offered} offered")


def _check_technical(draft: TechnicalDraft, reply: _SingleReply, subtopics: tuple[str, ...]) -> None:
    _check_shared(
        draft.card_id, reply.subtopic, reply.key_points, reply.bonus_points, reply.follow_ups, len(draft.follow_ups), subtopics
    )
    if len(reply.terms) > prompts.MAX_TERMS:
        raise ExtractError(f"card {draft.card_id}: {len(reply.terms)} terms")
    if reply.common_mistake is not None and all(asked.note.correction is None for asked in draft.notes):
        raise ExtractError(f"card {draft.card_id}: a common mistake without a correction to rest on")
    if isinstance(reply, _MergedReply) and CardKind(reply.kind) in WORDED_KINDS:
        words = len(_words(FENCED_CODE.sub("", reply.answer)))
        if words > prompts.ANSWER_WORDS_LIMIT:
            raise ExtractError(f"card {draft.card_id}: the answer written from several notes has {words} words")


def _check_behavioural(draft: BehaviouralDraft, reply: _BehaviouralReply, subtopics: tuple[str, ...]) -> None:
    _check_shared(
        draft.card_id, reply.subtopic, reply.key_points, reply.bonus_points, reply.follow_ups, len(draft.follow_ups), subtopics
    )
    eligible = _eligible(draft.answers)
    if (reply.base is None and eligible) or (reply.base is not None and reply.base not in eligible):
        raise ExtractError(f"card {draft.card_id}: base {reply.base} is not among the eligible answers {sorted(eligible)}")
    if len(set(reply.unmet)) != len(reply.unmet) or any(not 1 <= number <= len(reply.key_points) for number in reply.unmet):
        raise ExtractError(f"card {draft.card_id}: unmet key points {reply.unmet} are not among its {len(reply.key_points)}")
    if reply.unmet and (reply.base is None or reply.common_mistake is None):
        raise ExtractError(f"card {draft.card_id}: the answer misses key points {reply.unmet} and no common mistake says so")


def _check_advice_wording(card_id: str, language: str, question: str, answer: str, texts: Sequence[str], named: Sequence[str]) -> None:
    for text in (question, answer):
        if language_of(text) != language:
            raise ExtractError(f"card {card_id}: the question or the answer is not in the language of the card ({language})")
    words = len(_words(FENCED_CODE.sub("", answer)))
    if words > prompts.ANSWER_WORDS_LIMIT:
        raise ExtractError(f"card {card_id}: the answer has {words} words")
    for text in (question, answer, *texts):
        if MONEY_AMOUNT.search(text):
            raise ExtractError(f"card {card_id}: the card names a sum of money")
        for name in named:
            if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text):
                raise ExtractError(f"card {card_id}: the card names the company {name}")


def _companies(occurrences: Sequence[Occurrence]) -> list[str]:
    return sorted({occurrence.company for occurrence in occurrences if occurrence.company is not None})


def _check_advice(
    draft: AdviceDraft, reply: _AdviceReply, language: str, subtopics_by_topic: Mapping[str, tuple[str, ...]]
) -> None:
    if reply.topic not in subtopics_by_topic:
        raise ExtractError(f"card {draft.card_id}: unknown topic {reply.topic!r}")
    _check_shared(
        draft.card_id,
        reply.subtopic,
        reply.key_points,
        reply.bonus_points,
        reply.follow_ups,
        len(draft.follow_ups),
        subtopics_by_topic[reply.topic],
    )
    texts = [*reply.key_points, *reply.bonus_points, *([] if reply.common_mistake is None else [reply.common_mistake])]
    _check_advice_wording(draft.card_id, language, reply.question, reply.answer, texts, _companies(draft.occurrences))


def _check_company_questions(
    draft: CompanyQuestionsDraft, reply: _CompanyQuestionsReply, language: str, subtopics: tuple[str, ...]
) -> None:
    asked = [*reply.key_points, *reply.bonus_points]
    _check_points(
        draft.card_id,
        reply.subtopic,
        [point.question for point in reply.key_points],
        [point.question for point in reply.bonus_points],
        subtopics,
    )
    for point in asked:
        numbers = point.notes
        if not 1 <= len(numbers) <= MAX_NOTES_OF_A_COMPANY_QUESTION or len(set(numbers)) != len(numbers):
            raise ExtractError(f"card {draft.card_id}: a question to the company cites the notes {numbers}")
        if any(not 1 <= number <= len(draft.notes) for number in numbers):
            raise ExtractError(f"card {draft.card_id}: the notes {numbers} are not among the {len(draft.notes)} given")
    texts = [*(point.question for point in asked), *([] if reply.common_mistake is None else [reply.common_mistake])]
    _check_advice_wording(
        draft.card_id, language, reply.question, reply.answer, texts, _companies(tuple(draft.occurrences.values()))
    )


def _check_owner(section: OwnerSection, reply: _OwnerSectionReply, subtopics: tuple[str, ...]) -> None:
    worded = _worded(section.blocks)
    reached = 0
    for note in sorted(reply.notes, key=lambda note: note.question_block):
        place = f"section {section.key}, note at block {note.question_block}"
        if not reached < note.question_block <= note.answer_from <= note.answer_to <= len(worded):
            raise ExtractError(f"{place}: blocks {note.answer_from}-{note.answer_to} do not follow the notes before it")
        reached = note.answer_to
        _check_points(place, note.subtopic, note.key_points, note.bonus_points, subtopics)
        if len(note.terms) > prompts.MAX_TERMS:
            raise ExtractError(f"{place}: {len(note.terms)} terms")
        if not _owner_answer(worded, note):
            raise ExtractError(f"{place}: the note has no answer")


def _subtopics(subtopics_by_topic: Mapping[str, tuple[str, ...]], topic: str) -> tuple[str, ...]:
    if topic not in subtopics_by_topic:
        raise ExtractError(f"the topic {topic!r} has no list of subtopics: add one to card_prompts.SUBTOPICS")
    return subtopics_by_topic[topic]


def _worded(blocks: Sequence[OwnerBlock]) -> list[OwnerBlock]:
    return [block for block in blocks if rendered((block,))]


def _owner_answer(worded: Sequence[OwnerBlock], note: _OwnerNoteReply) -> str:
    asked = worded[note.question_block - 1]
    after = worded[max(note.answer_from, note.question_block + 1) - 1 : note.answer_to]
    if note.answer_from > note.question_block:
        return rendered(after)
    own_line = _one_line(asked.text)
    question = _one_line(note.question).rstrip(QUESTION_MARK).rstrip()
    said_after_question = own_line[len(question) :].lstrip(QUESTION_END) if own_line.startswith(question) else ""
    return "\n\n".join(part for part in (said_after_question, rendered(asked.children), rendered(after)) if part)


def _eligible(answers: Sequence[CandidateAnswer]) -> set[int]:
    ranks = {
        number: CANDIDATE_RANK[answer.candidate]
        for number, answer in enumerate(answers, start=1)
        if answer.given.answer is not None
    }
    if not ranks:
        return set()
    return {number for number, rank in ranks.items() if rank == min(ranks.values())}


def _majority(values: Sequence[str]) -> str:
    counts = Counter(values)
    most = max(counts.values())
    return next(value for value in values if counts[value] == most)


def _without_repeats(questions: Sequence[str]) -> tuple[str, ...]:
    first_wording: dict[str, str] = {}
    for question in questions:
        first_wording.setdefault(_question_key(question), question)
    return tuple(first_wording.values())


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _post_section(entry: CatalogEntry, text: str) -> str:
    return f"Title: {entry.title}\nTags: {', '.join(entry.tags)}\nText:\n{text.strip()}"


def _details_request(recording: Recording, lines: list[str], part_number: int, part_count: int) -> str:
    entry = recording.entry
    sections = [
        f"<interview>\nTitle: {entry.title}\nPublished: {entry.published_on.isoformat()}\n</interview>",
        f'<transcript part="{part_number}" of="{part_count}">\n' + "\n".join(lines) + "\n</transcript>",
        "<technical_questions>\n"
        + "\n".join(f"{number}. {_one_line(asked.note.question)}" for number, asked in enumerate(recording.notes, start=1))
        + "\n</technical_questions>",
        "<behavioural_questions>\n"
        + "\n\n".join(
            f'<question number="{number}">\nQuestion: {asked.answer.question}\nRecorded answer:\n{asked.answer.answer}\n</question>'
            for number, asked in enumerate(recording.soft, start=1)
        )
        + "\n</behavioural_questions>",
    ]
    if part_count > 1:
        sections.append(
            f"The recording is split into overlapping parts and this is part {part_number} of {part_count}: "
            "the conversation may start and break off mid-sentence, and a question may be asked in another part."
        )
    sections.append(
        f"Return {len(recording.notes)} technical entries and {len(recording.soft)} behavioural entries for this material."
    )
    return "\n\n".join(sections)


def _groups_request(items: Sequence[GroupItem]) -> str:
    lines = [
        f"{number}. " + (f"[{item.label}] " if item.label else "") + _one_line(item.question)
        for number, item in enumerate(items, start=1)
    ]
    return "<questions>\n" + "\n".join(lines) + "\n</questions>\n\nReturn the groups of the same question."


def _subtopics_preface(topic: str, subtopics: tuple[str, ...]) -> str:
    return f"Subtopics of the topic «{topic}»:\n" + "\n".join(f"- {subtopic}" for subtopic in subtopics)


def _duplicates_request(cards: Sequence[Card]) -> str:
    listed = "\n\n".join(
        f'<card number="{number}">\nQuestion: {_one_line(card.question)}\nMust-have points:\n'
        + "\n".join(f"- {_one_line(point)}" for point in card.key_points)
        + "\n</card>"
        for number, card in enumerate(cards, start=1)
    )
    return f"<cards>\n{listed}\n</cards>\n\nReturn the groups of the same question."


def _owner_section(section: OwnerSection) -> str:
    blocks = "\n".join(
        f'<block number="{number}" kind="{_block_kind(block)}">\n{rendered((block,))}\n</block>'
        for number, block in enumerate(_worded(section.blocks), start=1)
    )
    return f"Page: {section.page_title}\nTopic: {section.topic}\n{blocks}"


def _block_kind(block: OwnerBlock) -> str:
    if block.bold:
        return "bold line"
    return block.kind.replace("_", " ")


def _follow_ups_section(follow_ups: Sequence[str]) -> list[str]:
    if not follow_ups:
        return []
    listed = "\n".join(f"{number}. {_one_line(question)}" for number, question in enumerate(follow_ups, start=1))
    return [f"<follow_ups>\n{listed}\n</follow_ups>"]


def _technical_section(draft: TechnicalDraft, topic: str, language: str) -> str:
    notes = []
    for asked in draft.notes:
        correction = "" if asked.note.correction is None else f"\nCorrection: {asked.note.correction}"
        notes.append(
            f'<note language="{asked.language}">\nQuestion: {asked.note.question}\nAnswer:\n{asked.note.answer}{correction}\n</note>'
        )
    return "\n".join([f"Language of the card: {language}", f"Topic: {topic}", *notes, *_follow_ups_section(draft.follow_ups)])


def _behavioural_section(draft: BehaviouralDraft) -> str:
    eligible = _eligible(draft.answers)
    answers = []
    for number, answer in enumerate(draft.answers, start=1):
        given = "No usable answer was given." if answer.given.answer is None else answer.given.answer
        missing = "" if answer.given.missing is None else f"\nMissing: {answer.given.missing}"
        answers.append(
            f'<answer number="{number}" candidate="{answer.candidate}" eligible="{"yes" if number in eligible else "no"}">\n'
            f"Question: {answer.asked.answer.question}\nAnswer:\n{given}{missing}\n</answer>"
        )
    return "\n".join([*answers, *_follow_ups_section(draft.follow_ups)])


def _notes_language(notes: Sequence[AskedExperience]) -> str:
    return card_language({asked.key: asked.note.language for asked in notes})


def _outline_preface(subtopics_by_topic: Mapping[str, tuple[str, ...]]) -> str:
    return "Outline of the base:\n\n" + "\n\n".join(
        _subtopics_preface(topic, subtopics) for topic, subtopics in subtopics_by_topic.items()
    )


def _listed(heading: str, points: Sequence[str]) -> list[str]:
    return [heading, *(f"- {_one_line(point)}" for point in points)] if points else []


def _advice_section(draft: AdviceDraft, language: str) -> str:
    notes = [
        "\n".join(
            [
                f'<note category="{asked.note.category}" theme="{asked.note.theme}" language="{asked.note.language}">',
                f"Question: {_one_line(asked.note.question)}",
                f"The interviewer checks: {_one_line(asked.note.checks)}",
                *_listed("A strong answer:", asked.note.strong_answer),
                *_listed("How a candidate built the answer:", asked.note.outline),
                "</note>",
            ]
        )
        for asked in draft.notes
    ]
    return "\n".join([f"Language of the card: {language}", *notes, *_follow_ups_section(draft.follow_ups)])


def _company_questions_section(draft: CompanyQuestionsDraft, language: str) -> str:
    notes = [
        "\n".join(
            [
                f'<note number="{number}" language="{asked.note.language}">',
                f"Question: {_one_line(asked.note.question)}",
                f"What the reply tells: {_one_line(asked.note.checks)}",
                *_listed("A good reply:", asked.note.strong_answer),
                "</note>",
            ]
        )
        for number, asked in enumerate(draft.notes, start=1)
    ]
    return "\n".join([f"Language of the card: {language}", f"Theme: {draft.theme}", *notes])


def _advice_card(
    *,
    card_id: str,
    kind: CardKind,
    topic: str,
    subtopic: str,
    language: str,
    question: str,
    answer: str,
    key_points: Sequence[str],
    bonus_points: Sequence[str],
    follow_ups: Sequence[str],
    common_mistake: str | None,
    occurrences: tuple[Occurrence, ...],
) -> Card:
    return Card(
        id=card_id,
        origin=Origin.INTERVIEW,
        kind=kind,
        topic=topic,
        subtopic=subtopic,
        language=language,
        question=question,
        answer=answer,
        answer_post_id=None,
        answer_by_author=None,
        key_points=tuple(key_points),
        bonus_points=tuple(bonus_points),
        follow_ups=tuple(follow_ups),
        common_mistake=common_mistake,
        terms=(),
        verification=Verification.UNCHECKED,
        verification_note=None,
        verified_on=None,
        sources=(),
        occurrences=occurrences,
        note_url=None,
        same_as=None,
    )

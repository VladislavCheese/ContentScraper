import hashlib
import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from content_scraper.cards import Card, CardKind, Occurrence, Origin, Outcome, Term, Verification
from content_scraper.models import CatalogEntry, Note, SoftAnswer, Transcript
from content_scraper.stages import card_prompts as prompts
from content_scraper.stages.extract import ExtractError, _overlapping_parts, _question_key, _transcript_lines

TECHNICAL_POOL = "tech"
BEHAVIOURAL_POOL = "soft"
RUSSIAN = "ru"
ENGLISH = "en"
KEY_DIGEST_CHARS = 12
FACTS_BATCH = 80
SINGLE_BATCH = 8
MERGED_BATCH = 5
BEHAVIOURAL_BATCH = 6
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
    stage: str | None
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
    subtopic: str | None
    key_points: list[str]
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
    subtopic: str | None
    key_points: list[str]
    follow_ups: list[int]
    common_mistake: str | None


def note_key(pool: str, post_id: str, question: str) -> str:
    digest = hashlib.sha256(_question_key(question).encode()).hexdigest()[:KEY_DIGEST_CHARS]
    return f"{pool}:{post_id}:{digest}"


def language_of(text: str) -> str:
    letters = [character for character in text if character.isalpha()]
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
                stage=reply.stage,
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

    def technical(self, drafts: Sequence[TechnicalDraft]) -> TechnicalCards:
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
            subtopics = prompts.SUBTOPICS.get(topic, ())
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
                if reply.contradiction is not None:
                    contradictions[card_id] = reply.contradiction
            else:
                question, answer = draft.notes[0].note.question, draft.notes[0].note.answer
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
                    key_points=tuple(reply.key_points),
                    follow_ups=tuple(draft.follow_ups[number - 1] for number in reply.follow_ups),
                    common_mistake=reply.common_mistake,
                    terms=tuple(Term(name=term.name, explanation=term.explanation) for term in reply.terms),
                    verification=Verification.UNCHECKED,
                    sources=(),
                    occurrences=draft.occurrences,
                    note_url=None,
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
        cards = []
        for draft in drafts:
            reply = replies[draft.card_id]
            answer = prompts.NO_ANSWER_GIVEN if reply.base is None else draft.answers[reply.base - 1].given.answer
            cards.append(
                Card(
                    id=draft.card_id,
                    origin=Origin.INTERVIEW,
                    kind=CardKind.BEHAVIOURAL,
                    topic=prompts.BEHAVIOURAL_TOPIC,
                    subtopic=reply.subtopic,
                    language=ENGLISH,
                    question=reply.question,
                    answer=answer,
                    key_points=tuple(reply.key_points),
                    follow_ups=tuple(draft.follow_ups[number - 1] for number in reply.follow_ups),
                    common_mistake=reply.common_mistake,
                    terms=(),
                    verification=Verification.UNCHECKED,
                    sources=(),
                    occurrences=draft.occurrences,
                    note_url=None,
                )
            )
        return tuple(cards)

    def _details_job(self, recording: Recording, request: str, label: str) -> Callable[[], _DetailsReply]:
        def job() -> _DetailsReply:
            key = _cache_key(prompts.DETAILS_PROMPT, prompts.DETAILS_SCHEMA, request)
            cached = self._cache.cached_reply(key)
            if cached is not None:
                return _validated(_DetailsReply, cached, label)
            reply = _validated(_DetailsReply, self._asked(prompts.DETAILS_PROMPT, prompts.DETAILS_SCHEMA, request, label), label)
            _check_numbers([item.number for item in reply.technical], len(recording.notes), label)
            _check_numbers([item.number for item in reply.behavioural], len(recording.soft), label)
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
            numbers = [number for group in reply.groups for number in group]
            if any(len(group) < 2 for group in reply.groups) or len(numbers) != len(set(numbers)):
                raise ExtractError(f"{label}: a group needs two or more numbers and a number belongs to one group")
            if any(not 1 <= number <= len(units) for number in numbers):
                raise ExtractError(f"{label}: the model returned a number that is not in the list")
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
    ) -> dict[str, Item]:
        answered = self._known(prompt, schema, sections, model)
        waiting = [key for key in sections if key not in answered]
        batches = [waiting[start : start + batch_size] for start in range(0, len(waiting), batch_size)]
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


def _check_numbers(numbers: list[object], expected: int, label: str) -> None:
    if Counter(numbers) != Counter(range(1, expected + 1)):
        raise ExtractError(f"{label}: expected the numbers 1 to {expected} once each, got {numbers}")


def _check_facts(post_id: str, reply: _FactsReply) -> None:
    if reply.company is not None and language_of(reply.company) == RUSSIAN:
        raise ExtractError(f"post {post_id}: the company name {reply.company!r} is not in Latin letters")
    if reply.stage is not None and reply.stage not in prompts.STAGES:
        raise ExtractError(f"post {post_id}: unknown stage {reply.stage!r}")


def _check_shared(
    card_id: str,
    subtopic: str | None,
    key_points: list[str],
    follow_ups: list[int],
    offered: int,
    subtopics: tuple[str, ...],
) -> None:
    if subtopic is not None and subtopic not in subtopics:
        raise ExtractError(f"card {card_id}: unknown subtopic {subtopic!r}")
    if not prompts.MIN_KEY_POINTS <= len(key_points) <= prompts.MAX_KEY_POINTS:
        raise ExtractError(f"card {card_id}: {len(key_points)} key points")
    if len(follow_ups) > prompts.MAX_FOLLOW_UPS or len(set(follow_ups)) != len(follow_ups):
        raise ExtractError(f"card {card_id}: too many or repeated follow-ups {follow_ups}")
    if any(not 1 <= number <= offered for number in follow_ups):
        raise ExtractError(f"card {card_id}: follow-ups {follow_ups} are not among the {offered} offered")


def _check_technical(draft: TechnicalDraft, reply: _SingleReply, subtopics: tuple[str, ...]) -> None:
    _check_shared(draft.card_id, reply.subtopic, reply.key_points, reply.follow_ups, len(draft.follow_ups), subtopics)
    if len(reply.terms) > prompts.MAX_TERMS:
        raise ExtractError(f"card {draft.card_id}: {len(reply.terms)} terms")
    if reply.common_mistake is not None and all(asked.note.correction is None for asked in draft.notes):
        raise ExtractError(f"card {draft.card_id}: a common mistake without a correction to rest on")


def _check_behavioural(draft: BehaviouralDraft, reply: _BehaviouralReply, subtopics: tuple[str, ...]) -> None:
    _check_shared(draft.card_id, reply.subtopic, reply.key_points, reply.follow_ups, len(draft.follow_ups), subtopics)
    eligible = _eligible(draft.answers)
    if (reply.base is None and eligible) or (reply.base is not None and reply.base not in eligible):
        raise ExtractError(f"card {draft.card_id}: base {reply.base} is not among the eligible answers {sorted(eligible)}")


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
    if not subtopics:
        return f"The topic «{topic}» has no subtopics: subtopic is null."
    return f"Subtopics of the topic «{topic}»:\n" + "\n".join(f"- {subtopic}" for subtopic in subtopics)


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

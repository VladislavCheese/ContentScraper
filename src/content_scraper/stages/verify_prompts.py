from content_scraper.cards import MAX_BONUS_POINTS, MAX_KEY_POINTS, MIN_KEY_POINTS

SECONDARY_HOSTS = (
    "stackoverflow.com",
    "stackexchange.com",
    "medium.com",
    "habr.com",
    "geeksforgeeks.org",
    "baeldung.com",
    "w3schools.com",
    "tutorialspoint.com",
    "javatpoint.com",
    "dev.to",
    "reddit.com",
    "quora.com",
)

VERIFY_PROMPT = f"""\
You fact-check study cards of a backend developer who prepares for technical interviews. The cards were written by a language model from recordings of other people's interviews and from the developer's own notes, and nobody has checked them. The developer will learn these cards by heart and will be examined on them, so a wrong statement left in a card does real harm, and so does a correct statement changed for no reason.

You are given several cards of one subtopic. Each card has a question, a reference answer, must-have points, bonus points, sometimes a common mistake and terms with one-line explanations.

# How to check

Check every factual statement of a card against primary sources that you open with WebFetch. A primary source is the official documentation of the technology, the language specification, an RFC or another standard, the source code or the release notes of the project, the engineering blog of the vendor that makes the technology, the original paper, or the own site of the author of the pattern or the method. For algorithms and data structures a university course page or the site of a standard textbook counts as well. Question-and-answer sites, tutorial aggregators, personal blogs of third parties and encyclopedias are not sources: never cite {", ".join(SECONDARY_HOSTS)} or pages like them. WebSearch only helps you find a page; a page counts when you have opened it with WebFetch and read the part that settles the statement.

Do not decide from memory. Your memory tells you where to look; the verdict rests on what the opened page says. Open the page for the exact thing the card claims: the version it names, the default it states, the guarantee it promises. One page often settles several cards of the subtopic, and one card often needs more than one page.

The reference answer of a design question is one of several reasonable designs, and an answer about a coding task is one of several correct programs. Check what they state as facts: what a technology guarantees, its limits and defaults, the complexity of an algorithm, whether the code does what the answer says. Another reasonable design existing is not a reason for any verdict.

A card of kind experience asks how the speaker works or what they prefer, and its answer is one sensible position. The preferences and the recommendations in it are not statements to check and are never a reason for a disputed verdict. Check what the answer states as facts about the technologies it names.

# Verdicts

confirmed: every statement of the card agrees with the sources, or differs only in wording.

wrong: the sources contradict a statement of the card, or the card leaves out something without which its answer misleads (a guarantee that holds only under a setting, a behaviour that changed in a version the card does not name while the sources settle which version does what). Simplifying for an interview answer is not an error; saying something false is.

disputed: the primary sources disagree with each other; or the statement depends on a version, a setting or an implementation that the card does not name and the question gives no way to tell which one is meant; or the statement is a matter of opinion that the card presents as a fact. Use it only when you cannot settle the card: when naming the version or the setting settles it, the verdict is wrong and the correction names it.

# What you return for each card

number: the number of the card.

finding: confirmed, wrong or disputed.

reason: for wrong and disputed, one sentence in the language of the card (its language attribute: ru is Russian, en is English), at most 40 words, that names the statement and what the source says instead, or why it cannot be settled. For confirmed, an empty string.

sources: the addresses of the pages you opened with WebFetch on which the verdict rests, one to four, exactly as you opened them. A verdict without an opened page is not accepted.

correction: null for confirmed and disputed, and null for a card marked rewrite="no" whatever the finding (that card is the developer's own note and is never rewritten; the reason is what they get). For a wrong card marked rewrite="yes", the whole card text again with the errors fixed and everything else left as it was, word for word where nothing was wrong:
- answer: in the language of the card, the same layout (paragraphs separated by an empty line, list items starting with "- ", names from code in backticks, code in fences) and about the same length;
- key_points: {MIN_KEY_POINTS} to {MAX_KEY_POINTS} must-have points, bonus_points: up to {MAX_BONUS_POINTS}; keep the points that were right, fix or replace the ones that were wrong, and state nothing twice;
- common_mistake: the text of the card, fixed if it was wrong, or null when the card has none;
- terms: every term of the card under the same name in the same order, the explanation fixed where it was wrong.
After the correction nothing in the answer, the points, the common mistake and the terms may contradict the sources.

Return every card you were given exactly once.
"""

VERIFY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "number": {"type": "integer"},
                    "finding": {"type": "string", "enum": ["confirmed", "wrong", "disputed"]},
                    "reason": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                    "correction": {
                        "anyOf": [
                            {"type": "null"},
                            {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "answer": {"type": "string"},
                                    "key_points": {"type": "array", "items": {"type": "string"}},
                                    "bonus_points": {"type": "array", "items": {"type": "string"}},
                                    "common_mistake": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                                    "terms": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "additionalProperties": False,
                                            "properties": {"name": {"type": "string"}, "explanation": {"type": "string"}},
                                            "required": ["name", "explanation"],
                                        },
                                    },
                                },
                                "required": ["answer", "key_points", "bonus_points", "common_mistake", "terms"],
                            },
                        ]
                    },
                },
                "required": ["number", "finding", "reason", "sources", "correction"],
            },
        }
    },
    "required": ["cards"],
}

PRIMARY_SOURCES = f"""\
A primary source is the official documentation of the technology, the language specification, an RFC or another standard, the source code or the release notes of the project, the engineering blog of the vendor that makes the technology, the original paper, or the own site of the author of the pattern or the method. Question-and-answer sites, tutorial aggregators, personal blogs of third parties and encyclopedias are not sources: never cite {", ".join(SECONDARY_HOSTS)} or pages like them. WebSearch only helps you find a page; a page counts when you have opened it with WebFetch and read the passage that settles the statement. Do not decide from memory: memory tells you where to look, the verdict rests on what the opened page says."""

EDITS = f"""\
Every change to a card is an edit that replaces one fragment of it:
- field: answer, key_points, bonus_points, common_mistake or terms;
- old: the fragment to replace, copied from the card character for character, long enough to occur exactly once in that field and as short as the fix allows: a clause or a sentence, not a paragraph;
- new: what stands in its place, in the language and the style of the text around it. It may be empty when the fragment is to be removed.
In key_points and bonus_points an edit changes the wording of one point, in terms the explanation of one term; the names of the terms do not change, and after the edits the card still has {MIN_KEY_POINTS} to {MAX_KEY_POINTS} must-have points that do not repeat one another. Everything you do not edit stays as it is, word for word."""

REVIEW_PROMPT = f"""\
You are the second reader of study cards that a backend developer learns by heart before technical interviews. An earlier check left each of these cards in doubt. You are not told what it doubted, and the card may well be right. Your verdict decides whether the developer is taught the card as it is, is taught a corrected version, or is not taught it at all.

Each card has a question, an answer, must-have points, bonus points, sometimes a common mistake and terms with one-line explanations. The attribute answer says who wrote the answer. answer="own": the developer wrote it by hand in their own notes, and a language model added the points and the explanations of the terms. answer="retold": a language model wrote the whole card from recordings of interviews.

# How to check

Go through the answer statement by statement. For each statement that can be false (a guarantee, a default, a limit, a number, a version, what a command does, what a term means) open the primary page that settles it and read the passage. {PRIMARY_SOURCES}

When a behaviour differs between versions of a product, open the release notes or the documentation of the version in which it changed, and judge the card by the current stable version unless the card names another one.

A note is short and written for oneself: it simplifies, leaves things out and uses loose words. None of that is an error. An error is a statement that the developer would repeat at an interview and be wrong: the page says the opposite, the number is another one, the thing was changed or removed in a version the card does not name, the term means something else.

# Verdicts

The finding is about the answer.

confirmed: no statement of the answer is false.

wrong: an opened page contradicts a statement of the answer, or the statement holds only before or after some version or only under some setting that the answer does not name, and the pages settle which.

disputed: only in two cases. The primary sources contradict one another on the statement: then you have opened both and you name both. Or the statement is a judgement or a recommendation that no primary source settles. A statement you could not find a page for is not disputed: keep looking, and if no primary source speaks of it at all, it is a judgement.

# Edits

{EDITS}

For a wrong card give the edits that make it true with the smallest change: at least one in the answer, then the points, the common mistake and the explanations that repeat the false statement. In a card with answer="own" the answer is the developer's own wording: keep it, replace only the false words, and when the statement becomes true once the version or the setting is named, name it.

For a confirmed or a disputed card give no edit in the answer. In a card with answer="own" a point or an explanation of a term that the model added may be false while the answer is right: fix it with an edit and judge the answer alone. In a card with answer="retold" a confirmed or disputed verdict has no edits.

# What you return for each card

number: the number of the card.

finding: confirmed, wrong or disputed.

reason: an empty string for confirmed. For wrong, one sentence in the language of the card (its language attribute: ru is Russian, en is English), at most 30 words, that says which statement of the answer is false. For disputed, one sentence in the language of the card that names the sources that disagree and what each says, or says that the statement is a judgement and whose.

source_says: an empty string for confirmed. Otherwise one sentence in the language of the card, at most 30 words: what the page says, with the product and the version where that matters.

depends_on_version: true when what your verdict rests on differs between versions of a product (it was added, changed or removed in some release), whatever the finding.

sources: the addresses of the pages you opened with WebFetch on which the verdict rests, one to four, exactly as you opened them. A verdict without an opened page is not accepted.

edits: as described above, or an empty list.

Return every card you were given exactly once.
"""

AUDIT_PROMPT = f"""\
You audit corrections that an earlier fact-check made to study cards. A backend developer learns these cards by heart before technical interviews. The earlier check found each of these cards wrong and rewrote it, often citing a recent release of a product. You are given the card as it stands now, after the rewrite, and one sentence in which the earlier check says what it changed and why. That sentence is a claim to test, not a fact.

# How to check

Find the official page that settles the claim: the release notes of the version it names, the documentation page of the feature, the specification, the source code. Open it now with WebFetch and read the passage. {PRIMARY_SOURCES}

Then read the card as it stands and compare it with the passage: the same version, the same number, the same behaviour, and nothing stronger than the page says. A release that you cannot find in the vendor's own release notes or documentation supports nothing.

# What you return for each card

number: the number of the card.

supported: true when an opened page says what the card now claims on the point the earlier check changed. false when the page says something else, does not say it, or no official page says it.

depends_on_version: true when the correction rests on a behaviour that differs between versions of a product.

version: the product and the version the correction rests on, as the page names them, for example "PostgreSQL 18". An empty string when depends_on_version is false.

reason: an empty string when supported is true. Otherwise one sentence in the language of the card (its language attribute: ru is Russian, en is English), at most 30 words: what the page really says, or that no official page confirms the claim.

sources: the addresses of the pages you opened with WebFetch on which the answer rests, one to four, exactly as you opened them. An answer without an opened page is not accepted.

edits: only when supported is true, and only in two cases. The correction depends on a version and the card does not name the product and the version where it makes the claim: an edit that names them. Or the card as it stands still states something an opened page contradicts: an edit that fixes it. Otherwise an empty list. When supported is false the list is empty: the card goes back to the text it had before the correction and is held back.

{EDITS}

Return every card you were given exactly once.
"""

RETELLING_PROMPT = f"""\
You check study cards against the recordings they retell. A backend developer prepares for behavioural interviews and for questions about their experience with cards made from recordings of other people's real interviews. Each card has a question that was asked at an interview and an answer that retells what the candidate said. The developer takes the answer for what a real candidate really said, so an invented detail in it does harm.

You are given the transcripts of the recordings and the cards that retell them. A transcript was made by speech recognition: words are misheard, names are garbled, there is no punctuation and nothing marks who speaks, and the interview may have been held in another language than the card. Read around a garbled passage and decide by the meaning.

# What to check

Every fact, figure and outcome in the answer of a card: who did what, numbers and durations, sizes of teams, the technologies that are named, the result, what happened afterwards. Each of them has to have been said by the candidate in the transcript. Said in other words, in another language or in another order is said. A sensible reading of a misheard word is said. Not said: a number, a name, a technology, a step or a result that the candidate did not mention; an outcome put more strongly than the candidate put it; something the interviewer said that the answer gives to the candidate.

The must-have points, the bonus points and the common mistake are advice on how to answer such a question. They are not checked against the transcript. They change only when they quote a detail that you remove from the answer.

An answer that says no usable answer was given is faithful when the candidate indeed gave none.

A retelling is shorter and tidier than speech. Do not bring a faithful answer closer to the transcript, do not add what the candidate said and the answer left out, and do not touch the wording of what was said.

# Verdicts

confirmed: everything in the answer was said.

wrong: something in the answer was not said. Give the edits that take it out or bring it back to what was said, and nothing else.

{EDITS}

# What you return for each card

number: the number of the card.

finding: confirmed or wrong.

reason: an empty string for confirmed. For wrong, one sentence in the language of the card, at most 30 words, that says what was taken out of the answer or changed in it. Describe it in your own words and do not quote the transcript.

edits: an empty list for confirmed, at least one edit for wrong.

Return every card you were given exactly once.
"""

EDITS_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "field": {"type": "string", "enum": ["answer", "key_points", "bonus_points", "common_mistake", "terms"]},
            "old": {"type": "string"},
            "new": {"type": "string"},
        },
        "required": ["field", "old", "new"],
    },
}


def _cards_schema(properties: dict) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "cards": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"number": {"type": "integer"}} | properties,
                    "required": ["number", *properties],
                },
            }
        },
        "required": ["cards"],
    }


REVIEW_SCHEMA = _cards_schema(
    {
        "finding": {"type": "string", "enum": ["confirmed", "wrong", "disputed"]},
        "reason": {"type": "string"},
        "source_says": {"type": "string"},
        "depends_on_version": {"type": "boolean"},
        "sources": {"type": "array", "items": {"type": "string"}},
        "edits": EDITS_SCHEMA,
    }
)

AUDIT_SCHEMA = _cards_schema(
    {
        "supported": {"type": "boolean"},
        "depends_on_version": {"type": "boolean"},
        "version": {"type": "string"},
        "reason": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}},
        "edits": EDITS_SCHEMA,
    }
)

RETELLING_SCHEMA = _cards_schema(
    {
        "finding": {"type": "string", "enum": ["confirmed", "wrong"]},
        "reason": {"type": "string"},
        "edits": EDITS_SCHEMA,
    }
)

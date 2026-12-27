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

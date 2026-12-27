import re

PAST_SITUATION_MARKS = (
    r"\b(tell (me|us) about|describe) (a|an|the)\b",
    r"\ba time\b",
    r"\ban example\b",
    r"\ba (situation|period|project|case|moment) (where|when|in which)\b",
    r"\bhave you (ever|had a)\b",
    r"\bhas there been\b",
    r"\bdid you\b",
    r"\bприведи(те)? пример",
    r"\b(был|была|было|были|бывало|случалось) ли\b",
    r"\bрасскажи(те)? (\w+ )?(про|о|об) (\w+ )?(случа|ситуаци|конфликт|фейл|провал|ошибк)",
    r"\bкотор(ый|ую|ое|ые) (ты|вы) \w+(л|ла|ли)\b",
)
_PAST_SITUATION = re.compile("|".join(PAST_SITUATION_MARKS))


def asks_for_a_past_situation(question: str) -> bool:
    return _PAST_SITUATION.search(" ".join(question.split()).casefold()) is not None

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

ID_PREFIX = "q-"
ID_DIGITS = 4


class LedgerError(Exception):
    pass


@dataclass(frozen=True)
class Ledger:
    next_number: int
    members: dict[str, tuple[str, ...]]
    retired: dict[str, str | None]


EMPTY_LEDGER = Ledger(next_number=1, members={}, retired={})


def card_id(number: int) -> str:
    return f"{ID_PREFIX}{number:0{ID_DIGITS}d}"


def card_number(identifier: str) -> int:
    if not identifier.startswith(ID_PREFIX) or not identifier[len(ID_PREFIX) :].isdigit():
        raise LedgerError(f"{identifier!r} is not a card id")
    return int(identifier[len(ID_PREFIX) :])


def assigned(ledger: Ledger, groups: Sequence[Sequence[str]]) -> tuple[Ledger, tuple[str, ...]]:
    seen = [key for group in groups for key in group]
    if any(not group for group in groups) or len(seen) != len(set(seen)):
        raise LedgerError("every group needs at least one note and a note belongs to one group")
    group_of = {key: index for index, group in enumerate(groups) for key in group}
    won: dict[int, list[str]] = {}
    vanished: list[str] = []
    for identifier, keys in ledger.members.items():
        counts = Counter(group_of[key] for key in keys if key in group_of)
        if not counts:
            vanished.append(identifier)
            continue
        most = max(counts.values())
        largest = {index for index, count in counts.items() if count == most}
        winner = next(group_of[key] for key in keys if group_of.get(key) in largest)
        won.setdefault(winner, []).append(identifier)

    next_number = ledger.next_number
    members: dict[str, tuple[str, ...]] = {}
    successor: dict[str, str | None] = dict.fromkeys(vanished)
    identifiers: list[str] = []
    for index, group in enumerate(groups):
        if index in won:
            kept, *merged = sorted(won[index], key=card_number)
            successor.update(dict.fromkeys(merged, kept))
        else:
            kept = card_id(next_number)
            next_number += 1
        members[kept] = tuple(group)
        identifiers.append(kept)

    retired = {old: successor.get(new, new) if new is not None else None for old, new in ledger.retired.items()}
    retired.update(successor)
    return Ledger(next_number=next_number, members=members, retired=retired), tuple(identifiers)

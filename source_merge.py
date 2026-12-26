"""Three-way merge for editable source lists. No persistent IDs or extra CSV columns."""
from __future__ import annotations

from collections import Counter, defaultdict


class SourceConflict(Exception):
    """The client can resolve just the conflicting rows and retry against this snapshot."""

    def __init__(self, current, rows):
        super().__init__("Choose which changes to keep before saving.")
        self.plan = {"current": current, "rows": rows}


def _key(row, field):
    value = row[field].strip()
    if not value:
        return ("name", row["name"].casefold())
    return (field, value.upper() if field == "id" else value)


def _groups(rows, field, original):
    """Match IDs/URLs first. A unique unchanged name can identify a changed URL or newly resolved ID."""
    keys = {_key(row, field) for row in rows}
    counts = Counter(row["name"].casefold() for row in rows)
    old_names = defaultdict(list)
    for row in original:
        old_names[row["name"].casefold()].append(_key(row, field))
    original_keys = {_key(row, field) for row in original}
    groups = defaultdict(list)
    for row in rows:
        key = _key(row, field)
        name = row["name"].casefold()
        matches = old_names.get(name, [])
        if (key not in original_keys and counts[name] == 1 and len(matches) == 1
                and matches[0] not in keys):
            key = matches[0]
        groups[key].append(row)
    return groups


def _combine(before, mine, saved):
    if mine == before or mine == saved:
        return saved
    if saved == before:
        return mine
    if len(before) == len(mine) == len(saved) == 1:
        # Keep independent changes even when another field requires a choice.
        left, right = mine[0].copy(), saved[0].copy()
        for field, value in before[0].items():
            if left[field] == value:
                left[field] = right[field]
            elif right[field] == value:
                right[field] = left[field]
        if left == right:
            return [left]
        mine, saved = [left], [right]
    # Deletion versus edit, conflicting additions, or ambiguous duplicate identifiers.
    return [{"conflict": True, "name": (before or mine or saved)[0]["name"], "mine": mine, "saved": saved}]


def merge(original, submitted, current, *, field):
    """Called under the settings lock with validated, normalized rows from all three versions."""
    if original == current or submitted == current:
        return submitted
    if original == submitted:
        return current
    base = _groups(original, field, original)
    local = _groups(submitted, field, original)
    remote = _groups(current, field, original)
    result = []
    # Keep the latest order and append local additions. A missing group represents a deletion.
    for key in dict.fromkeys([*remote, *local]):
        result.extend(_combine(base[key], local[key], remote[key]))
    if any(row.get("conflict") for row in result):
        raise SourceConflict(current, result)
    return result

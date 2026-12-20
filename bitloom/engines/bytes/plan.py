"""Language-free planning for the bytes engine: sets as ranges, replacement groups, and
16x16 grids. The engine and both code writers use these."""

from itertools import groupby


def ranges(members):
    """Turn a set of byte values into a list of (first, last) ranges."""
    found = []
    for _, group in groupby(enumerate(sorted(members)), lambda pair: pair[1] - pair[0]):
        values = [v for _, v in group]
        found.append((values[0], values[-1]))
    return found


def replacement_groups(table):
    """Split a replacement table into groups that one instruction each can handle.

    Each group is either "these bytes all become the value c" or "these bytes all have
    d added". Repeatedly takes the largest group left. Unchanged bytes need no group.
    """
    left = {b for b in range(256) if table[b] != b}
    groups = []
    while left:
        options = {}
        for b in left:
            options.setdefault(("become", table[b]), set()).add(b)
            options.setdefault(("add", (table[b] - b) % 256), set()).add(b)
        kind = max(sorted(options), key=lambda k: len(options[k]))
        groups.append((*kind, options[kind]))
        left -= options[kind]
    return groups


def halves(members):
    """The distinct rows of a 16x16 grid of byte values, as {columns: [rows]}."""
    rows = {}
    for high in range(16):
        columns = frozenset(b & 15 for b in members if b >> 4 == high)
        if columns:
            rows.setdefault(columns, []).append(high)
    return rows

"""Byte processing engine: count bytes, count runs of bytes, and replace bytes, in one pass.

Settings: {"outputs": [...]}. Each output has a name and a kind:
  count  how many bytes are in a set                      {"kind": "count", "in": "10"}
  runs   how many unbroken stretches are in a set         {"kind": "runs", "not_in": "9-13 32"}
  map    a same-length copy with bytes replaced, at most one
         {"kind": "map", "changes": [{"in": "65-90", "add": 32}, {"in": "0-8", "become": 63}]}
         The first change that covers a byte applies. Other bytes are copied as they are.
Sets are byte values in decimal, as single numbers and first-last ranges.

What happens to a byte may depend only on that byte. Runs also look at the byte before.

A recipe is a dict:
  loop    plain     one loop, one byte at a time
          separate  one simple loop per output, which compilers often speed up themselves
          table     one byte at a time, answers read from 256-entry tables
          vector    32 or 64 bytes at a time with explicit CPU vector instructions
  level   base, avx2 or avx512: which CPU instructions the version may use
and for vector only:
  unroll  how many blocks each trip round the loop handles
  how     for each output, how to test which bytes are in its set:
          ranges    compare with the ends of each range
          shuffle   look up the byte's two halves in 16-entry tables
          nibbles   (map only) look up the replacement itself
  share   put the lookups of several outputs into one table where they fit
"""

import re

from .. import Engine as Base, JobError
from .generators import cpp, rust
from .plan import halves, ranges, replacement_groups  # noqa: F401  (also used by tests)


def read_set(item):
    """Read "in" or "not_in" into (set of byte values, Rust expression testing b)."""
    key = "in" if "in" in item else "not_in"
    text = item.get(key)
    if ("in" in item) == ("not_in" in item) or not isinstance(text, str) or not text.split():
        raise JobError('give exactly one of "in" and "not_in", such as "48-57 95"')
    members, parts = set(), []
    for part in text.split():
        if not re.fullmatch(r"\d{1,3}(-\d{1,3})?", part):
            raise JobError(f"{part!r} must be a byte value or a range such as 48-57")
        first, last = (list(map(int, part.split("-"))) * 2)[:2]
        if not first <= last <= 255:
            raise JobError(f"{part!r} must run upward and stay within 0-255")
        members |= set(range(first, last + 1))
        parts.append(f"{first}..={last}")
    test = f"matches!(b, {' | '.join(parts)})"
    return (members, test) if key == "in" else (set(range(256)) - members, "!" + test)


def read_changes(changes):
    """Read a map's changes into (table of 256 replacements, Rust expression for b)."""
    table, text, done = list(range(256)), "", set()
    if not isinstance(changes, list) or not changes:
        raise JobError("a map needs a list of changes")
    for change in changes:
        action = set(change) - {"in", "not_in"}
        if action not in ({"add"}, {"become"}) or len(change) != 2:
            raise JobError('each change needs a set, and either "add" or "become"')
        action = action.pop()
        value = change[action]
        if type(value) is not int or not (-255 if action == "add" else 0) <= value <= 255:
            raise JobError(f"{action} needs a whole number that fits in a byte")
        members, test = read_set(change)
        for b in members - done:
            table[b] = (b + value) % 256 if action == "add" else value
        done |= members
        new = f"b.wrapping_add({value % 256})" if action == "add" else str(value)
        text += f"if {test} {{ {new} }} else "
    return table, text + "{ b }"


class Engine(Base):
    entries = ["judged", "judged_in_pieces"]

    def __init__(self, settings, folder, levels):
        super().__init__(settings, folder, levels)
        if not isinstance(settings, dict) or set(settings) != {"outputs"} or not settings["outputs"]:
            raise JobError('settings must be {"outputs": [...]} with at least one output')
        self.counted, self.map = [], None   # counted: (name, kind, set of bytes)
        self.tests = {}                     # Rust expression for each output
        for output in settings["outputs"]:
            name, kind = output.get("name"), output.get("kind")
            if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name) or name in self.tests:
                raise JobError("every output needs its own lowercase name, such as word_count")
            rest = {k: v for k, v in output.items() if k not in ("name", "kind")}
            if kind in ("count", "runs") and len(rest) == 1:
                members, self.tests[name] = read_set(rest)
                self.counted.append((name, kind, members))
            elif kind == "map" and set(rest) == {"changes"} and self.map is None:
                table, self.tests[name] = read_changes(rest["changes"])
                self.map = (name, table)
            else:
                raise JobError(f"{name}: kind must be count, runs, or a single map, with only its own fields")

    def example(self, example):
        """{"text" or "hex": input, and the expected value of every output by name}"""
        key = "text" if "text" in example else "hex"
        if set(example) != {key, *self.tests}:
            raise JobError(f"each example needs text or hex, and {sorted(self.tests)}")
        parts = [f"{n}: {example[n]}" for n, _, _ in self.counted]
        if self.map:
            parts.append(f"{self.map[0]}: {list(example[self.map[0]].encode())}")
        data = example["text"].encode() if key == "text" else bytes.fromhex(example["hex"])
        return data, f"Answer {{ {', '.join(parts)} }}"

    def common(self):
        return rust.Writer(self).common()

    def ordinary(self):
        """Plain loops, also compiled with permission to use this CPU's vector instructions."""
        found = [dict(loop=loop, level=level) for loop in ("plain", "separate") for level in ("base", *self.levels)]
        return found + ([dict(loop="table", level="base")] if len(self.counted) <= 8 else [])

    def starts(self, sample):
        return [dict(loop="vector", level=level, unroll=2, share=True, how=dict.fromkeys(self.tests, how))
                for level in self.levels for how in ("ranges", "shuffle")]

    def mutate(self, recipe, rng):
        """Copy a vector recipe and change one thing about it."""
        new = dict(recipe)
        part = rng.choice(("level", "unroll", "share", "how", "how", "how"))
        if part == "how":
            name = rng.choice(list(self.tests))
            ways = ("ranges", "shuffle") + (("nibbles",) if self.map and name == self.map[0] else ())
            new["how"] = recipe["how"] | {name: rng.choice(ways)}
        else:
            new[part] = rng.choice({"level": self.levels, "unroll": (1, 2, 4), "share": (True, False)}[part])
        return new

    def describe(self, recipe):
        text = f"{recipe['loop']} level={recipe['level']}"
        if recipe["loop"] == "vector":
            how = ",".join(f"{k}:{v}" for k, v in recipe["how"].items())
            text += f" unroll={recipe['unroll']} share={recipe['share']} {how}"
        return text

    def version(self, recipe):
        return rust.Writer(self).version(recipe)

    def module(self, recipe, notes):
        return rust.Writer(self).module(recipe, notes)

    def native_version(self, recipe, tag, language):
        return cpp.Writer(self, language).version(recipe, tag)

    def native_module(self, recipe, notes, name, language):
        return cpp.Writer(self, language).module(recipe, notes, name)

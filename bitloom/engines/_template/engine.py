"""Template engine: counts the bytes of a buffer that belong to one set.

Copy this folder with `python3 -m bitloom new-engine NAME`, then change each part.
This file holds what does not depend on the output language: reading the settings, and
the recipes, which are plain data naming a strategy. generators/rust.py and
generators/cpp.py turn a recipe into code. The judge checks and times every version, so
nothing here decides whether a version is right or fast.

Settings: {"in": "10 13"}: byte values, and first-last ranges, to count.

A recipe is a dict:
  strategy  plain     one byte at a time with a comparison
            table     one byte at a time, the answer read from a 256-entry table
            unrolled  several bytes per trip round the loop, each into its own total
  lanes     unrolled only: how many separate totals, 2 to 16
"""

import re

from bitloom.engines import Engine as Base, JobError

from .generators import cpp, rust


def read_set(text):
    """Turn "48-57 95" into the set of byte values it names. Raises JobError if malformed."""
    if not isinstance(text, str) or not text.split():
        raise JobError('give the bytes as text, such as "48-57 95"')
    members = set()
    for part in text.split():
        if not re.fullmatch(r"\d{1,3}(-\d{1,3})?", part):
            raise JobError(f"{part!r} must be a byte value or a range such as 48-57")
        first, last = (list(map(int, part.split("-"))) * 2)[:2]
        if not first <= last <= 255:
            raise JobError(f"{part!r} must run upward and stay within 0-255")
        members |= set(range(first, last + 1))
    return members


class Engine(Base):
    def __init__(self, settings, folder, levels):
        """Read the settings: {"in": "..."}. levels lists the vector instruction sets
        available (avx2, avx512); this engine does not use them."""
        super().__init__(settings, folder, levels)
        if not isinstance(settings, dict) or set(settings) != {"in"}:
            raise JobError('settings must be {"in": "byte values"}')
        self.members = read_set(settings["in"])

    def example(self, example):
        """An example from the job, {"text" or "hex": input, "count": n}, as
        (input bytes, the Answer written the way Rust prints it)."""
        key = "text" if "text" in example else "hex"
        if set(example) != {key, "count"}:
            raise JobError("each example needs text or hex, and count")
        data = example["text"].encode() if key == "text" else bytes.fromhex(example["hex"])
        return data, f"Answer {{ count: {example['count']} }}"

    def common(self):
        return rust.common(self)

    def ordinary(self):
        """What a good programmer would write first. The search must beat it."""
        return [{"strategy": "plain"}]

    def starts(self, sample):
        """Recipes to begin the search with."""
        return [{"strategy": "table"}] + [{"strategy": "unrolled", "lanes": n} for n in (4, 8)]

    def mutate(self, recipe, rng):
        """A changed copy of a recipe: another strategy, or another number of lanes."""
        if recipe["strategy"] == "unrolled" and rng.random() < 0.7:
            return {"strategy": "unrolled", "lanes": rng.choice((2, 4, 8, 16))}
        return rng.choice(self.starts(b""))

    def describe(self, recipe):
        return recipe["strategy"] + (f" lanes={recipe['lanes']}" if "lanes" in recipe else "")

    def awkward(self, sample, rng):
        """Inputs likely to catch a mistake: every length around an unrolled loop's edge."""
        return [bytes(rng.choice(sorted(self.members)) for _ in range(n)) for n in range(40)]

    def version(self, recipe):
        return rust.version(self, recipe)

    def module(self, recipe, notes):
        return rust.module(self, recipe, notes)

    def native_version(self, recipe, tag, language):
        return cpp.version(self, recipe, tag, language)

    def native_module(self, recipe, notes, name, language):
        return cpp.module(self, recipe, notes, name, language)

"""swar_count: counts the bytes of a buffer that belong to a small set.

Made from the template with `python3 -m bitloom new-engine swar_count`. It adds one
strategy, swar: eight bytes at a time inside an ordinary 64-bit number, which needs no
vector instructions. This file holds what does not depend on the output language: reading the settings, and
the recipes, which are plain data naming a strategy. generators/rust.py and
generators/cpp.py turn a recipe into code. The judge checks and times every version, so
nothing here decides whether a version is right or fast.

Settings: {"in": "10 13"}: byte values, and first-last ranges, to count.

A recipe is a dict:
  strategy  plain     one byte at a time with a comparison
            table     one byte at a time, the answer read from a 256-entry table
            unrolled  several bytes per trip round the loop, each into its own total
            swar      eight bytes per 64-bit word: each set member is XORed into the
                      word, and a standard bit trick marks the bytes that became zero
  lanes     unrolled only: how many separate totals, 2 to 16
  words     swar only: how many 64-bit words per trip round the loop, 1 to 8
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
        """Recipes to begin the search with. swar tests each set member separately, so it is
        only tried for sets of up to eight bytes."""
        found = [{"strategy": "table"}] + [{"strategy": "unrolled", "lanes": n} for n in (4, 8)]
        if len(self.members) <= 8:
            found += [{"strategy": "swar", "words": n} for n in (1, 4)]
        return found

    def mutate(self, recipe, rng):
        """A changed copy of a recipe: another strategy, lanes or words."""
        if recipe["strategy"] == "unrolled" and rng.random() < 0.7:
            return {"strategy": "unrolled", "lanes": rng.choice((2, 4, 8, 16))}
        if recipe["strategy"] == "swar" and rng.random() < 0.7:
            return {"strategy": "swar", "words": rng.choice((1, 2, 4, 8))}
        return rng.choice(self.starts(b""))

    def describe(self, recipe):
        extra = "".join(f" {k}={v}" for k, v in recipe.items() if k != "strategy")
        return recipe["strategy"] + extra

    def awkward(self, sample, rng):
        """Inputs likely to catch a mistake: every length around an unrolled loop's edge."""
        found = [bytes(rng.choice(sorted(self.members)) for _ in range(n)) for n in range(80)]
        # Neighbours of set members, and 0x80 and 0xFF, are where the bit trick could go wrong.
        near = sorted({(b + d) % 256 for b in self.members for d in (-1, 1, 128)} | {0, 127, 128, 255})
        return found + [bytes(rng.choice(near + sorted(self.members)) for _ in range(n)) for n in range(1, 200, 7)]

    def version(self, recipe):
        return rust.version(self, recipe)

    def module(self, recipe, notes):
        return rust.module(self, recipe, notes)

    def native_version(self, recipe, tag, language):
        return cpp.version(self, recipe, tag, language)

    def native_module(self, recipe, notes, name, language):
        return cpp.module(self, recipe, notes, name, language)

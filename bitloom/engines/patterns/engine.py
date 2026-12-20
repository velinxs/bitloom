"""Pattern search engine: find many fixed byte patterns at once.

Settings: {"signatures": "file.ndb"}. Each line of that file is Name:0:*:hex, in ClamAV's
text format, where ?? in the hex matches any byte. Every match is reported.

Every version works in two stages. A quick filter walks the input and stops at places
that might start a match. An exact check then compares the full signature there. A bad
filter wastes time. It cannot cause a wrong match, because the exact check decides.

A recipe is a dict:
  loop     library  the aho-corasick package is the filter (the ordinary way to do this)
           bits     one bit table, indexed by a scramble of the next four bytes
           vector   32 or 64 positions at once, using AND gates on 16-entry lookups
  windows  for each signature, which four-byte stretch of it the filter looks for
and for particular loops:
  automaton  library: "auto" or "dfa", the package's own two settings
  size       bits: the table has 2^size bits
  level      vector: avx2 or avx512
  depth      vector: how many of the four bytes the gates look at (2, 3 or 4)
  groups     vector: 8 or 16 groups of signatures
  group      vector: which group each signature belongs to
  unroll     vector: how many blocks each trip round the loop handles
"""

from collections import Counter
from dataclasses import dataclass

from .. import Engine as Base, JobError
from .generators import native
from .generators.rust import STREAM, bits, common, exact_check, library, vector
from .plan import Signature, fixed_run, read_signatures  # noqa: F401  (Signature is used by tests)



# The judge's two entry points, added to every version in any language. The second feeds
# the input through in tiny pieces, so signatures are cut at many different places. It must
# still give the same answer.
JUDGED = """
pub fn judged(input: &[u8], answer: &mut Answer) { answer.clear(); scan(input, answer); }
pub fn judged_in_pieces(input: &[u8], answer: &mut Answer) {
    answer.clear();
    let piece = 1 + input.len() % 97;
    let read = in_pieces(scan, &mut &input[..], &mut Vec::new(), piece, answer).unwrap();
    assert_eq!(read, input.len());
}"""


def rare_windows(job, sample):
    """For each signature, its four-byte windows ordered from rarest in the sample.

    Rarity is judged from how often each neighbouring pair of bytes occurs.
    """
    pairs = Counter(zip(sample, sample[1:]))
    ranked = []
    for s in job.signatures:
        def commonness(at):
            k = s.key(at)
            product = 1
            for pair in zip(k, k[1:]):
                product *= pairs[pair] + 1
            return product
        ranked.append(sorted(s.windows(), key=commonness)[:8])
    return ranked


def grouped(job, windows, groups):
    """Put signatures whose windows look alike into the same group, in equal shares."""
    order = sorted(range(len(windows)), key=lambda i: job.signatures[i].key(windows[i]))
    group = [0] * len(order)
    for place, i in enumerate(order):
        group[i] = place * groups // len(order)
    return group


class Engine(Base):
    crates = {"aho-corasick": "1"}
    entries = ["judged", "judged_in_pieces"]

    def __init__(self, settings, folder, levels):
        super().__init__(settings, folder, levels)
        if not isinstance(settings, dict) or set(settings) != {"signatures"}:
            raise JobError('settings must be {"signatures": "file.ndb"}')
        self.files = [folder / settings["signatures"]]
        self.signatures = read_signatures(self.files[0])
        self.ranked = [s.windows()[:8] for s in self.signatures]  # replaced once a sample is seen

    def example(self, example):
        """{"text" or "hex": input, "matches": [[name, offset], ...]}"""
        if not isinstance(example, dict) or set(example) not in ({"text", "matches"}, {"hex", "matches"}):
            raise JobError("each example needs matches, and either text or hex")
        number = {s.name: i for i, s in enumerate(self.signatures)}
        for name, _ in example["matches"]:
            if name not in number:
                raise JobError(f"an example names an unknown signature {name}")
        hits = sorted((at, number[name]) for name, at in example["matches"])
        text = ", ".join(f"Hit {{ offset: {at}, signature: {n} }}" for at, n in hits)
        return (example["text"].encode() if "text" in example else bytes.fromhex(example["hex"])), f"[{text}]"

    def common(self):
        return common(self)

    def ordinary(self):
        """What a good programmer would write. In Rust, the aho-corasick package in both its
        settings, given each longest fixed run. C and C++ have no such package at hand, so
        there every position goes to the exact check's table."""
        runs = [max(s.windows(), key=lambda at: len(fixed_run(s, at))) for s in self.signatures]
        if self.language != "rust":
            return [dict(loop="every", windows=runs)]
        return [dict(loop="library", automaton=a, windows=runs) for a in ("auto", "dfa")]

    def starts(self, sample):
        self.ranked = rare_windows(self, sample)
        rare = [r[0] for r in self.ranked]
        return [dict(loop="bits", size=size, windows=rare) for size in (15, 17)] + [
            dict(loop="vector", level=level, depth=depth, groups=groups, unroll=2, windows=rare,
                 group=grouped(self, rare, groups))
            for level in self.levels for depth, groups in ((2, 8), (3, 8), (3, 16), (4, 16))]

    def mutate(self, recipe, rng):
        """Copy a recipe and change one thing about it."""
        new = dict(recipe)
        part = rng.choice(["windows"] + {"bits": ["size"], "vector": [
            "group", "group", "depth", "groups", "unroll", "level"]}[recipe["loop"]])
        count = len(self.signatures)
        some = rng.sample(range(count), max(1, count // rng.choice((4, 10, 30))))
        if part == "windows":
            new["windows"] = list(recipe["windows"])
            for i in some:
                new["windows"][i] = rng.choice(self.ranked[i])
        elif part == "group":
            new["group"] = list(recipe["group"])
            for i in some:
                new["group"][i] = rng.randrange(recipe["groups"])
        elif part == "groups":
            new["groups"] = 24 - recipe["groups"]
            new["group"] = grouped(self, recipe["windows"], new["groups"])
        else:
            new[part] = rng.choice({"depth": (2, 3, 4), "unroll": (1, 2, 4), "level": self.levels,
                                    "size": (15, 16, 17, 18)}[part])
        return new

    def final(self, recipe):
        """One version as an application uses it: the exact check, its filter, and streaming."""
        write = {"library": library, "bits": bits, "vector": vector}[recipe["loop"]]
        return "\n".join([exact_check(self, recipe["windows"]), write(self, recipe), STREAM])

    def version(self, recipe):
        return self.final(recipe) + JUDGED

    def native_version(self, recipe, tag, language):
        return native.Writer(self, language).version(recipe, tag, JUDGED)

    def native_module(self, recipe, notes, name, language):
        return native.Writer(self, language).module(recipe, notes, name)


    def module(self, recipe, notes):
        return "\n".join([*(f"// {line}" for line in notes), "#![allow(dead_code, unused_parens, unused_unsafe)]", "",
                          common(self), "", self.final(recipe), ""])

    def describe(self, recipe):
        keys = {"library": ["automaton"], "bits": ["size"], "every": [],
                "vector": ["level", "depth", "groups", "unroll"]}[recipe["loop"]]
        return " ".join([recipe["loop"], *(f"{k}={recipe[k]}" for k in keys)])

    def awkward(self, sample, rng):
        """Every signature whole, damaged, cut off, next to another, and at every alignment."""
        def noise(size):
            at = rng.randrange(max(1, len(sample) - size))
            return sample[at:at + size]

        def filled(signature):
            return bytearray(rng.randrange(256) if v is None else v for v in signature.values)

        found = []
        for signature in self.signatures:
            good, damaged = filled(signature), filled(signature)
            fixed = [i for i, v in enumerate(signature.values) if v is not None]
            damaged[rng.choice(fixed)] ^= 1 << rng.randrange(8)
            other = filled(rng.choice(self.signatures))
            found.append(noise(rng.randrange(80)) + good + noise(rng.randrange(9)) + damaged
                         + other + good[:rng.randrange(len(good))])
        for shift in range(280):  # longer than the largest block, so every position is used
            good = filled(rng.choice(self.signatures))
            found.append(noise(shift) + good)                 # ends exactly at the end
            found.append(noise(shift) + good + noise(300))
        return [bytes(b) for b in found]

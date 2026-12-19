"""Rewrite a gate circuit so XORs needed by several outputs are computed once.

A circuit here is a list of 42 "parities". Each parity is the XOR of some of the 42
input bits, sometimes flipped. The final answer ANDs parities in pairs and XORs the
results. Today's generator computes every parity separately from the raw inputs.

This file builds the same parities out of shared pieces: pick two signals that appear
together in several parities, compute their XOR once, use the result in all of them,
and repeat until no two signals appear together more than once.
"""

from dataclasses import dataclass
from pathlib import Path
import re
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "neural-gates"))
import pilot

INPUTS = pilot.width


@dataclass
class Target:
    """One circuit as the existing generator defines it."""
    rows: np.ndarray   # one row per parity, one column per input, 1 = input is used
    flips: list        # one 0/1 per parity, 1 = the parity is inverted
    products: list     # pairs of parity numbers that are ANDed together
    today: str         # Rust source the existing generator emits


def read_target(stage):
    """Read circuit 0, 1 or 2 of the fixed design out of its generated source text."""
    scalar = pilot.design(None, 0).sources[stage]
    rows, flips, names = [], [], {}
    for name, text in re.findall(r"let (p\d+) = ([^;]+);", scalar):
        row = np.zeros(INPUTS, dtype=np.int32)
        for index in re.findall(r"planes\[(\d+)\]", text):
            row[int(index)] ^= 1
        names[name] = len(rows)
        rows.append(row)
        flips.append(int("u64::MAX" in text))
    body = scalar.split("    let mut shift")[0]
    products = [(names[a], names[b]) for a, b in re.findall(r"\((p\d+) & (p\d+)\)", body)]
    return Target(np.array(rows), flips, products, pilot.wide.vector_source(scalar))


def share(target, choose):
    """Build a shared circuit. `choose` decides which pair to combine at each step.

    choose(table, counts, a, b, depth) receives every pair that appears together in at
    least two parities, as two lists of signal numbers, and returns a position in them.
    Returns the list of combined pairs and the table of what each parity still needs.
    Signal numbers 0-41 are inputs. Number 42 is the first combined pair, and so on.
    """
    most = INPUTS + 600
    table = np.zeros((len(target.rows), most), dtype=np.int32)
    table[:, :INPUTS] = target.rows
    # counts[x, y] = how many parities currently contain both x and y (only x < y kept).
    counts = np.zeros((most, most), dtype=np.int32)
    counts[:INPUTS, :INPUTS] = np.triu(target.rows.T @ target.rows, 1)
    depth = np.zeros(most, dtype=np.int32)
    steps = []
    while True:
        used = INPUTS + len(steps)
        a, b = np.nonzero(counts[:used, :used] >= 2)
        if not len(a):
            return steps, table[:, :used]
        pick = choose(table[:, :used], counts, a, b, depth)
        x, y = int(a[pick]), int(b[pick])
        # Parities holding both x and y now hold the combined signal instead.
        both = table[:, x] & table[:, y]
        table[:, x] ^= both
        table[:, y] ^= both
        table[:, used] = both
        depth[used] = 1 + max(depth[x], depth[y])
        steps.append((x, y))
        for changed in (x, y, used):
            row = table[:, changed] @ table[:, :used + 1]
            counts[:changed, changed] = row[:changed]
            counts[changed, changed + 1:used + 1] = row[changed + 1:]


def most_common_pair(rng):
    """Simple rule: combine the pair found in the most parities, breaking ties at random."""
    def choose(table, counts, a, b, depth):
        score = counts[a, b]
        return rng.choice(np.flatnonzero(score == score.max()))
    return choose


def xor_count(circuit):
    """Two-input XORs needed to build all parities, not counting inversions."""
    steps, table = circuit
    return len(steps) + int((table.sum(axis=1) - 1).sum())


def check(target, circuit):
    """Prove the shared circuit computes the same parities for every possible input.

    Follows each signal back to the set of inputs it XORs together. XOR of inputs is
    fully described by that set, so equal sets mean equal outputs on all inputs. This
    covers the rewrite only. The compiled code is compared on sample inputs elsewhere.
    """
    steps, table = circuit
    made_of = [1 << i for i in range(INPUTS)]
    for x, y in steps:
        made_of.append(made_of[x] ^ made_of[y])
    for wanted, row in zip(target.rows, table):
        total = 0
        for signal in np.flatnonzero(row):
            total ^= made_of[signal]
        if total != sum(1 << int(i) for i in np.flatnonzero(wanted)):
            raise RuntimeError("A shared circuit does not match its target")


def rust_source(target, circuit):
    """Write the shared circuit as Rust that handles 256 inputs per call.

    Each combined signal is written just before its first use, so fewer intermediate
    values have to be held at once. The surrounding function matches today's generator.
    """
    steps, table = circuit
    lines = ["use std::arch::x86_64::*;", "#[inline(always)]",
             "unsafe fn network(planes: &[[u64; 4]; 64]) -> __m256i {"]
    written = set()

    def signal(number):
        if number < INPUTS:
            return f"_mm256_loadu_si256(planes[{number}].as_ptr().cast())"
        if number not in written:
            x, y = map(signal, steps[number - INPUTS])
            lines.append(f"    let s{number} = _mm256_xor_si256({x}, {y});")
            written.add(number)
        return f"s{number}"

    def parity(number):
        terms = [signal(int(i)) for i in np.flatnonzero(table[number])]
        if target.flips[number]:
            terms.append("_mm256_set1_epi64x(-1)")
        text = terms[0]
        for term in terms[1:]:
            text = f"_mm256_xor_si256({text}, {term})"
        return text

    for k, (i, j) in enumerate(target.products):
        left, right = parity(i), parity(j)
        lines.append(f"    let g{k} = _mm256_and_si256({left}, {right});")
        lines.append(f"    let t{k} = " + (f"_mm256_xor_si256(t{k-1}, g{k});" if k else "g0;"))
    tail = target.today[target.today.index("#[no_mangle]"):]
    return "\n".join([*lines, f"    t{len(target.products) - 1}", "}", tail])

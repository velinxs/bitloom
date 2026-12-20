"""Decide which version of a function to use. Works the same way for every engine.

The judge makes its own test inputs, compares every version with the original code (or
with the plain version, once the examples agree with it), and times versions on real
data. The final timing uses data that the search never saw. Nothing an engine says about
its own versions is taken on trust.
"""

from functools import partial
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess

from .engines import JobError

PER_ROUND, KEEP, MARGIN = 16, 4, 0.98
ORIGINAL = {"original": True}  # stands for the code being replaced


class Machine:
    """A small Cargo project that is rewritten and rebuilt for each batch of versions."""

    def __init__(self, job, directory, cpu):
        self.job, self.directory, self.cpu = job, Path(directory), cpu
        self.source = self.directory / "src"
        self.source.mkdir(parents=True)
        packages = "".join(f'{name} = "{version}"\n' for name, version in job.engine.crates.items())
        (self.directory / "Cargo.toml").write_text(
            '[package]\nname = "harness"\nversion = "0.0.0"\nedition = "2021"\n'
            f"[dependencies]\n{packages}[workspace]\n")
        self.program = self.directory / "target" / "release" / "harness"
        (self.source / "common.rs").write_text(job.engine.common())
        if job.original is not None:
            (self.source / "original.rs").write_text(job.original)
        self.native = []  # compiled C and C++ that is linked into every build
        for i, file in enumerate(job.native):
            self.native.append(self.compile(file.resolve(), f"native{i}.o", JobError))
        self.link(self.native)

    def compile(self, file, name, error, level="-O3"):
        """Compile one C or C++ file into an object file here, and return its path. The
        original code and every version get -O3, as Cargo's release setting gives the Rust
        ones, so that no side is favoured by its compiler settings."""
        target = self.directory / name
        cpp = file.suffix != ".c"
        command = ["c++" if cpp else "cc", level, "-fPIC", "-std=c++17" if cpp else "-std=c11", "-c", file, "-o", target]
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode:
            raise error(f"{file.name} did not compile:\n{done.stderr[-3000:]}")
        return target

    def link(self, objects):
        """Put these object files in one library and have Cargo link it into the program."""
        build = self.directory / "build.rs"
        if not objects:
            build.unlink(missing_ok=True)
            return
        library = self.directory / "libnative.a"
        library.unlink(missing_ok=True)
        subprocess.run(["ar", "rcs", library, *objects], check=True, capture_output=True)
        words = [f"cargo:rustc-link-search=native={self.directory}", "cargo:rustc-link-lib=static=native",
                 "cargo:rustc-link-lib=dylib=stdc++", f"cargo:rerun-if-changed={library}"]
        build.write_text("fn main() {\n" + "".join(f"    println!({json.dumps(w)});\n" for w in words) + "}\n")

    def build(self, recipes):
        """Compile these recipes into one program, without assuming this machine's CPU."""
        engine = self.job.engine
        lines = ["#![allow(warnings)]", "mod common;", "use common::*;"]
        if self.job.original is not None:
            lines.append("mod original;")
        checked, timed, objects = ["common::plain"], [], list(self.native)
        for i, recipe in enumerate(recipes):
            if recipe is ORIGINAL:
                timed.append("original::original")
                continue
            if self.job.language in ("c", "cpp"):
                # The C or C++ is compiled apart and linked in; the Rust beside it only calls it.
                source, rust = engine.native_version(recipe, f"bitloom_v{i}", self.job.language)
                file = self.directory / f"v{i}.{self.job.language}"
                file.write_text(source)
                objects.append(self.compile(file, f"v{i}.o", RuntimeError))
            else:
                rust = engine.version(recipe)
            (self.source / f"v{i}.rs").write_text("use super::common::*;\n" + rust)
            lines.append(f"mod v{i};")
            checked += [f"v{i}::{entry}" for entry in engine.entries]
            timed.append(f"v{i}::{engine.entries[0]}")
        kind = "fn(&[u8], &mut Answer)"
        reference = "original::original" if self.job.original is not None else "common::plain"
        lines += [f"static REFERENCE: {kind} = {reference};",
                  f"static CHECKED: &[{kind}] = &[{', '.join(checked)}];",
                  f"static VERSIONS: &[{kind}] = &[{', '.join(timed)}];"]
        self.link(objects)
        harness = Path(__file__).with_name("harness.rs").read_text()
        (self.source / "main.rs").write_text("\n".join(lines) + "\n" + harness)
        command = ["cargo", "build", "--release", "--quiet"]
        done = subprocess.run([*command, "--offline"], cwd=self.directory, capture_output=True, text=True)
        if done.returncode:  # a needed package may not be downloaded yet
            done = subprocess.run(command, cwd=self.directory, capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError("the versions did not compile:\n" + done.stderr[-3000:])

    def run(self, *words):
        """Run the program on one fixed CPU and return its output lines."""
        pin = partial(os.sched_setaffinity, 0, {self.cpu})
        done = subprocess.run([str(self.program), *map(str, words)], preexec_fn=pin,
                              capture_output=True, text=True, timeout=600)
        if done.returncode:
            raise RuntimeError("a version crashed or disagreed:\n" + done.stderr[-1500:])
        return done.stdout.splitlines()

    def check(self, recipes, buffers, path):
        """Compare every function with the reference. Raises an error naming the first wrong one.

        Inputs are sorted by length, so the one reported is the shortest that fails.
        """
        buffers = sorted(buffers, key=len)
        write_buffers(path, buffers)
        results = self.run("check", path)
        names = ["plain"] + [f"{self.job.engine.describe(r)} ({entry})" for r in recipes
                             if r is not ORIGINAL for entry in self.job.engine.entries]
        for name, result in zip(names, results, strict=True):
            if result == "ok":
                continue
            data = buffers[int(result)]
            shown = repr(data[:120]) + (f" (first 120 of {len(data)} bytes)" if len(data) > 120 else "")
            if name == "plain":
                raise JobError(f"the settings do not describe the original code. They differ on {shown}")
            raise RuntimeError(f"wrong answer from {name} on {shown}")

    def time(self, sample, rounds, seed):
        """Return the middle time of each version in nanoseconds."""
        return [median(map(int, line.split())) for line in self.run("time", sample, rounds, seed)]


def write_buffers(path, buffers):
    path.write_bytes(b"".join(len(b).to_bytes(4, "little") + b for b in buffers))


def read_sample(path, limit=8 << 20):
    """Split real files into two piles: one to search with, one kept for the final timing.

    Takes files in a fixed shuffled order, at most 1 MiB of each, alternating piles,
    until both piles are full. A single file is cut in half instead.
    """
    path = Path(path)
    if path.is_file():
        with path.open("rb") as stream:
            data = stream.read(2 * limit)
        piles = [data[:len(data) // 2], data[len(data) // 2:]]
    else:
        files = sorted(p for p in path.rglob("*") if p.is_file() and not p.is_symlink())
        random.Random(0).shuffle(files)
        piles = [bytearray(), bytearray()]
        for file in files:
            small = min(piles, key=len)
            if len(small) >= limit:
                break
            try:
                with file.open("rb") as stream:
                    small += stream.read(min(1 << 20, limit - len(small)))
            except OSError:
                continue
    if min(map(len, piles)) < 1 << 16:
        raise JobError("the sample needs at least 128 KiB of typical input")
    return [bytes(p) for p in piles]


def hard_inputs(sample, seed):
    """The judge's own test inputs. They do not depend on the engine.

    Covers every length from 0 to 300, every byte value at every position of a 64-byte
    block, every possible pair of neighbouring bytes, long repeats, random bytes, random
    mixes of a few byte values, and real data with random damage.
    """
    rng = random.Random(seed)
    found = [bytes([b]) for b in range(256)]
    for size in range(301):
        at = rng.randrange(len(sample) - size)
        found.append(sample[at:at + size])
    found += [bytes(shift) + bytes(range(256)) for shift in range(64)]
    for _ in range(200):
        found.append(bytes([rng.randrange(256)]) * rng.randrange(1, 400))
        found.append(rng.randbytes(rng.randrange(1, 400)))
        few = [rng.choice(sample) for _ in range(3)] + [rng.randrange(256)]
        found.append(bytes(rng.choices(few, k=rng.randrange(1, 400))))
    # Walk from byte to byte so that each of the 65,536 ordered pairs is used once.
    unused = {a: rng.sample(range(256), 256) for a in range(256)}
    path, walk = [0], []
    while path:
        if unused[path[-1]]:
            path.append(unused[path[-1]].pop())
        else:
            walk.append(path.pop())
    found.append(bytes(reversed(walk)))
    damaged = bytearray(sample[:1 << 16])
    for _ in range(3000):
        damaged[rng.randrange(len(damaged))] = rng.randrange(256)
    return found + [bytes(damaged), sample[-(1 << 16):]]


def check_examples(job, machine, work):
    """Stop if the reference disagrees with an example: the job was misunderstood."""
    write_buffers(work / "examples", [content for content, _ in job.examples])
    for i, ((_, wanted), got) in enumerate(zip(job.examples, machine.run("show", work / "examples")), 1):
        if got != wanted:
            raise JobError(f"example {i} expects {wanted} but the result is {got}")


def check_job(job, work, cpu):
    """Check only that the settings, the examples and the original code agree."""
    machine = Machine(job, work / "cargo", cpu)
    first = job.engine.ordinary()[:1]
    machine.build(first)
    check_examples(job, machine, work)
    text = b"The quick brown fox, 1234 lazy dogs.\r\n\tEnd\n" * 4000
    machine.check(first, hard_inputs(text, 1) + job.engine.awkward(text, random.Random(1)), work / "tests")


def pick(times, ordinary, original, searched):
    """Choose the winner of the final race. Returns its position in `times`.

    `times` holds the ordinary versions first, then the original code if `original`, then
    the search's best version if `searched`. What is already there wins ties and close
    calls: the original, or else the fastest ordinary version. An ordinary version replaces
    the original only when at least 2% faster. The search's version must be 2% faster
    than everything before it.
    """
    best_ordinary = min(range(ordinary), key=times.__getitem__)
    chosen = best_ordinary
    if original and times[best_ordinary] >= MARGIN * times[ordinary]:
        chosen = ordinary
    if searched and times[-1] < MARGIN * min(times[:-1]):
        chosen = len(times) - 1
    return chosen


def search(job, work, sample, budget, seed, cpu, log, remembered=()):
    """Run the whole search. Returns the chosen recipe and a report.

    The choice is ORIGINAL when neither the engine's versions nor the ordinary ways of
    writing the function beat the original code by 2%, on data the search never saw; see
    pick(). `budget` is how many of the engine's own versions may be built, its starting
    ones included. The ordinary versions and the original are always measured on top.
    `remembered` are recipes that won this job before, perhaps on another computer. They
    are tried first, within the budget, and judged like any other.
    """
    engine, rng = job.engine, random.Random(seed)
    piles = read_sample(sample)
    for name, pile in zip(("first", "second"), piles):
        (work / name).write_bytes(pile)
    tests = hard_inputs(piles[0], seed) + engine.awkward(piles[0], rng) + [c for c, _ in job.examples]
    machine = Machine(job, work / "cargo", cpu)
    ordinary = engine.ordinary()

    def measure(recipes, rounds):
        """Build, check and time recipes. Any wrong answer stops the search."""
        machine.build(recipes)
        machine.check(recipes, tests, work / "tests")
        return machine.time(work / "first", rounds, rng.randrange(1 << 40))

    times = measure(ordinary, 9)
    check_examples(job, machine, work)
    anchor = ordinary[times.index(min(times))]  # timed again in each batch, to cancel drift
    size, spent = map(int, machine.run("pace", work / "first")[0].split())
    pace = size / spent  # bytes per nanosecond, the same as GB/s
    scored, seen, tried = [], {repr(r) for r in ordinary}, 0

    def fresh(make, count):
        """Collect up to `count` recipes that have not been tried, giving up after many repeats."""
        found = []
        for _ in range(count * 20):
            if len(found) == count:
                break
            recipe = make()
            if repr(recipe) not in seen:
                seen.add(repr(recipe))
                found.append(recipe)
        return found

    pending = []
    for recipe in [*remembered, *engine.starts(piles[0])]:
        if len(pending) < budget and repr(recipe) not in seen:
            seen.add(repr(recipe))
            pending.append(recipe)
    while pending:
        tried += len(pending)
        times = measure([anchor, *pending], 9)
        scored += zip([t / times[0] for t in times[1:]], pending)
        scored.sort(key=lambda pair: pair[0])
        log(f"{tried:4} versions, best takes {scored[0][0]:.3f} of the ordinary time: "
            f"{engine.describe(scored[0][1])}")
        room = min(PER_ROUND, budget - tried)
        pending = fresh(lambda: engine.mutate(rng.choice(scored[:KEEP])[1], rng), max(0, room))

    finals = list(ordinary)
    # Race the original too, unless it is so slow that doing so would take over 20 seconds.
    if job.original is not None and len(piles[1]) / pace * 42 < 20e9:
        finals.append(ORIGINAL)
    known = len(finals)
    if scored:
        # Settle the pick among the leaders with more rounds, still on the first pile.
        leaders = [recipe for _, recipe in scored[:6]]
        again = measure(leaders, 31)
        finals.append(leaders[again.index(min(again))])
    machine.build(finals)
    times = machine.time(work / "second", 41, seed + 1)
    chosen = finals[pick(times, len(ordinary), ORIGINAL in finals, bool(scored))]
    rate = [len(piles[1]) / t for t in times]
    speeds = {"original" if job.original is not None else "plain":
              rate[len(ordinary)] if ORIGINAL in finals else pace,
              "best ordinary": max(rate[:len(ordinary)])}
    if scored:
        speeds["best found"] = rate[-1]
    return chosen, {
        "versions_tried": tried, "baselines": known, "keep_original": chosen is ORIGINAL,
        "chosen": "original" if chosen is ORIGINAL else engine.describe(chosen),
        "chosen_by_search": bool(scored) and chosen is finals[-1],
        "engine": job.engine_name, "language": job.language,
        "recipe": None if chosen is ORIGINAL else chosen,
        "gigabytes_per_second": {k: round(v, 4) for k, v in speeds.items()}}


def contest(entries, work, sample, seed, cpu, log, rounds=3):
    """Race the winners of several engines' searches. Returns (index of the winner or None, report).

    entries lists (job, chosen recipe) for each engine whose search beat the original. Each
    engine has its own kind of answer, so they cannot share one program. Instead each
    program times its winner and the original code together, on the data the searches never
    saw, and the engines take turns so that both see the same state of the computer. The
    winner saves the largest share of the original's time. It must still be 2% faster.
    """
    piles = read_sample(sample)
    (work / "held-out").write_bytes(piles[1])
    machines = []
    for number, (job, recipe) in enumerate(entries):
        machine = Machine(job, work / f"race{number}", cpu)
        machine.build([recipe, ORIGINAL])
        machines.append(machine)
    ratios = [[] for _ in entries]
    for turn in range(rounds):
        for number, machine in enumerate(machines):
            chosen, original = machine.time(work / "held-out", 15, seed + 100 + turn)
            ratios[number].append(original / chosen)
    speed = [median(r) for r in ratios]
    best = max(range(len(entries)), key=speed.__getitem__) if entries else None
    if best is not None and speed[best] <= 1 / MARGIN:
        best = None
    report = {job.engine_name: round(s, 3) for (job, _), s in zip(entries, speed)}
    log("Times faster than the original, per engine: " + ", ".join(f"{k} {v}x" for k, v in report.items()))
    return best, {"times_faster_than_original": report}

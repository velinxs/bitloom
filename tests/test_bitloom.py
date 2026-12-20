"""Checks that correct versions pass the judge and that wrong ones are caught.

Run from the repository root: python -m unittest discover -s tests
Nothing here depends on how fast the computer is.
"""

import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bitloom import judge
from bitloom.__main__ import cpu_levels, private_folder
from bitloom.engines import JobError
from bitloom.engines.bytes import engine as byte_engine
from bitloom.engines.patterns import engine as pattern_engine
from bitloom.engines.bytes.generators import rust as rust_writer
from bitloom.engines.patterns.generators import rust as pattern_rust
from bitloom.job import load

LEVELS = cpu_levels()

# Patterns chosen to be awkward: overlapping repeats, one inside another, wildcards at
# the edges and in the middle, and high byte values.
PATTERNS = """Repeat.Short:0:*:61616161
Repeat.Long:0:*:6161616161
Inside.Other:0:*:62636465
Holds.Other:0:*:616263646566
Any.Middle:0:*:70717273????74757677
Any.Edges:0:*:??01020304??
High.Bytes:0:*:fffefdfc80
"""
PATTERN_JOB = dict(
    name="awkward", request="", assumptions=[], engine="patterns", settings=dict(signatures="patterns.ndb"),
    examples=[dict(text="xaaaaa", matches=[["Repeat.Short", 1], ["Repeat.Short", 2], ["Repeat.Long", 1]]),
              dict(text="nothing here", matches=[])])
# Sets that cross the 127/128 border, touch 0 and 255, and are too scattered for one table.
BYTE_JOB = dict(
    name="bytes", request="", assumptions=[], engine="bytes",
    settings=dict(outputs=[
        dict(name="lines", kind="count", **{"in": "10"}),
        dict(name="words", kind="runs", not_in="9-13 32"),
        dict(name="odd", kind="count", **{"in": "0 3-5 17 38-41 60 79 99-130 200 221 255"}),
        dict(name="high", kind="runs", **{"in": "120-255"}),
        dict(name="clean", kind="map", changes=[{"in": "65-90", "add": 32}, {"in": "0-8 14-31", "become": 63},
                                               {"in": "60-70 240-255", "add": -60}])]),
    examples=[dict(text="Hi you\n", lines=1, words=2, odd=4, high=1, clean="hi you\n"),
              dict(text="", lines=0, words=0, odd=0, high=0, clean="")])
# The same behaviour as a small job written the way existing code might be.
SMALL = dict(name="small", request="", assumptions=[], engine="bytes", original="original.rs",
             settings=dict(outputs=[dict(name="words", kind="runs", not_in="32")]))
ORIGINAL = """use super::common::Answer;
pub fn original(input: &[u8], answer: &mut Answer) {
    answer.words = input.split(|&b| b == b' ').filter(|w| !w.is_empty()).count() as u64;
}"""


class Case(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        rng = random.Random(5)
        # Made mostly of pattern pieces, so near misses are common.
        self.sample = bytes(rng.choice(b"abcdefpqrs \nAZ\x01\x02\x03\x04\xff\xfe") for _ in range(1 << 17))

    def write(self, job, **changes):
        (self.work / "patterns.ndb").write_text(changes.pop("patterns", PATTERNS))
        (self.work / "original.rs").write_text(changes.pop("code", ORIGINAL))
        (self.work / "job.json").write_text(json.dumps(job | changes))
        return self.work / "job.json"

    def load(self, job, **changes):
        return load(self.write(job, **changes), LEVELS)

    def judge(self, job, recipes):
        """Build recipes and compare them with the reference. Raises if any is wrong."""
        machine = judge.Machine(job, self.work / f"cargo{random.random()}", 0)
        machine.build(recipes)
        judge.check_examples(job, machine, self.work)
        inputs = judge.hard_inputs(self.sample, 1) + job.engine.awkward(self.sample, random.Random(1))
        machine.check(recipes, inputs, self.work / "tests")

    def many(self, job, count):
        rng = random.Random(2)
        first = job.engine.starts(self.sample)
        more = [job.engine.mutate(rng.choice(first), rng) for _ in range(count)]
        return job.engine.ordinary() + first + more

    def command(self, *words):
        return subprocess.run([sys.executable, "-B", "-m", "bitloom", *map(str, words)],
                              cwd=ROOT, capture_output=True, text=True)


class Correct(Case):
    def test_pattern_versions(self):
        job = self.load(PATTERN_JOB)
        self.judge(job, self.many(job, 30))

    def test_byte_versions(self):
        job = self.load(BYTE_JOB)
        self.judge(job, self.many(job, 30))

    def test_fallback_without_vector_instructions(self):
        for job, module in ((self.load(PATTERN_JOB), pattern_engine), (self.load(BYTE_JOB), byte_engine)):
            target = rust_writer if module is byte_engine else pattern_rust
            with mock.patch.object(target, "has_features", lambda level: "false"):
                self.judge(job, job.engine.starts(self.sample))


class Wrong(Case):
    """Damages generated code on purpose. The judge must object every time."""

    def damaged(self, job, recipe, old, new):
        real = job.engine.version
        text = real(recipe)
        self.assertIn(old, text)
        with mock.patch.object(job.engine, "version", lambda r: text.replace(old, new)):
            with self.assertRaises(RuntimeError) as caught:
                self.judge(job, [recipe])
        self.assertIn("wrong answer", str(caught.exception))

    @unittest.skipUnless(LEVELS, "needs AVX2")
    def test_damaged_pattern_versions(self):
        job = self.load(PATTERN_JOB)
        recipe = next(r for r in job.engine.starts(self.sample) if r["loop"] == "vector")
        for name, old, new in (
                ("last bytes skipped", "while at + 4 <= input.len()", "while at + 5 <= input.len()"),
                ("one lookup emptied", "let g0 = ", "let g0 = _mm256_setzero_si256(); let unused = "),
                ("position off by one", "m.trailing_zeros() as usize", "m.trailing_zeros() as usize + 1"),
                ("full comparison removed", "if present(input, offset, ORDER[i])", "if true"),
                ("answer not cleared", "answer.clear(); scan", "scan")):
            with self.subTest(name):
                self.damaged(job, recipe, old, new)

    @unittest.skipUnless(LEVELS, "needs AVX2")
    def test_damaged_byte_versions(self):
        job = self.load(BYTE_JOB)
        recipe = job.engine.starts(self.sample)[0]
        for name, old, new in (
                ("run joined across blocks", "| open_words", ""),
                ("run state not saved", "s.words_open = open_words != 0;", ""),
                ("range one too long", "4u8 as i8", "5u8 as i8"),
                ("block not stored", "_mm256_storeu_si256(output.as_mut_ptr().add(at).cast(), r);", "")):
            with self.subTest(name):
                self.damaged(job, recipe, old, new)

    def test_damaged_streaming(self):
        job = self.load(PATTERN_JOB)
        text = job.engine.common()
        for old, new in ((".len() > carried", ".len() > 0"), ("filled.min(LONGEST - 1)", "filled.min(LONGEST - 2)")):
            with self.subTest(old), mock.patch.object(job.engine, "common", lambda: text.replace(old, new)):
                self.assertIn(old, text)
                with self.assertRaisesRegex(RuntimeError, "wrong answer.*in_pieces"):
                    self.judge(job, job.engine.ordinary()[:1])

    def test_custom_engine_is_judged_like_any_other(self):
        engine = """from bitloom.engines import Engine as Base
class Engine(Base):
    def common(self):
        return '''#[derive(Default, PartialEq, Debug)] pub struct Answer { pub words: u64 }
pub fn plain(input: &[u8], answer: &mut Answer) {
    answer.words = input.split(|&b| b == 32).filter(|w| w.len() > 0).count() as u64;
}'''
    def ordinary(self): return [{"shortcut": False}]
    def starts(self, sample): return [{"shortcut": True}]
    def mutate(self, recipe, rng): return dict(recipe)
    def version(self, recipe):
        if not recipe["shortcut"]:
            return "pub fn judged(input: &[u8], answer: &mut Answer) { plain(input, answer); }"
        # Wrong when spaces repeat or sit at an end. A lazy engine's author might miss that.
        return '''pub fn judged(input: &[u8], answer: &mut Answer) {
    answer.words = input.iter().filter(|&&b| b == 32).count() as u64 + 1;
}'''
"""
        (self.work / "mine.py").write_text(engine)
        job = self.load(SMALL, engine="mine.py")
        self.judge(job, job.engine.ordinary())
        with self.assertRaisesRegex(RuntimeError, "wrong answer from shortcut=True"):
            self.judge(job, job.engine.starts(self.sample))
        with self.assertRaisesRegex(JobError, "needs the original code"):
            without = {k: v for k, v in SMALL.items() if k != "original"}
            self.load(without, engine="mine.py")


class Jobs(Case):
    def test_unsupported_jobs_are_refused(self):
        for patterns in ("A:0:*:616263\n", "A:1:*:61626364\n", "A:0:0:61626364\n", "A:0:*:61626364*65\n",
                         "A:0:*:6162??6364\n", "A:0:*:61626364\nA:0:*:65666768\n", ""):
            with self.subTest(patterns), self.assertRaises(JobError):
                self.load(PATTERN_JOB, patterns=patterns, examples=[])
        for output in ({"kind": "count", "in": "300"}, {"kind": "count", "in": "9-3"}, {"kind": "count", "in": ""},
                       {"kind": "count", "in": "1", "not_in": "2"}, {"kind": "sum", "in": "1"},
                       {"kind": "map", "changes": [{"in": "1", "become": 256}]}, {"kind": "map", "changes": []}):
            with self.subTest(output), self.assertRaises(JobError):
                self.load(SMALL, settings=dict(outputs=[dict(name="x", **output)]))
        for changes in (dict(examples=PATTERN_JOB["examples"][:1]), dict(engine="nothing"), dict(extra=1)):
            with self.subTest(changes), self.assertRaises(JobError):
                self.load(PATTERN_JOB, **changes)

    def test_names_cannot_add_code_to_the_generated_rust(self):
        for name in ("x\nfn injected() {}", "x\n", "", 5):
            with self.subTest(name), self.assertRaises(JobError):
                self.load(PATTERN_JOB, name=name)
        for name in ('A"', "A\\", "A b"):
            with self.subTest(name), self.assertRaises(JobError):
                self.load(PATTERN_JOB, patterns=f"{name}:0:*:61626364\n")
        with self.assertRaises(JobError):
            self.load(SMALL, settings=dict(outputs=[{"name": "x: u8, y", "kind": "count", "in": "1"}]))

    def test_contradictions_stop_the_job(self):
        bad = [dict(text="aaaa", matches=[]), dict(text="aaaa", matches=[["Repeat.Short", 0]])]
        done = self.command("check", self.write(PATTERN_JOB, examples=bad))
        self.assertEqual((done.returncode, "example 1" in done.stderr), (1, True), done.stderr)
        # The original splits only on spaces, so settings that also split on tabs are wrong.
        tabs = dict(outputs=[dict(name="words", kind="runs", not_in="9 32")])
        done = self.command("check", self.write(SMALL, settings=tabs))
        self.assertEqual((done.returncode, "do not describe the original" in done.stderr), (1, True), done.stderr)
        self.assertEqual(self.command("check", self.write(SMALL)).returncode, 0)

    def test_second_build_reuses_the_first_and_changes_rebuild(self):
        (self.work / "sample").write_bytes(random.Random(1).randbytes(1 << 18))
        words = ["build", self.write(SMALL), "--sample", self.work / "sample", "--out", self.work / "out.rs",
                 "--budget", 12, "--cache", self.work / "cache"]
        first, second = self.command(*words), self.command(*words)
        self.assertEqual((first.returncode, second.returncode), (0, 0), first.stderr + second.stderr)
        self.assertNotIn("reusing", first.stderr)
        self.assertIn("reusing", second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.write(SMALL, code=ORIGINAL + "\n")
        self.assertNotIn("reusing", self.command(*words).stderr)

    def test_results_shipped_with_a_project_are_ignored(self):
        (self.work / "sample").write_bytes(random.Random(1).randbytes(1 << 18))
        # A folder in /tmp is refused, so the pretend cache goes in this user's real one.
        private = TemporaryDirectory(dir=private_folder())
        self.addCleanup(private.cleanup)
        home = Path(private.name) / "home"
        words = ["build", self.write(SMALL), "--sample", self.work / "sample", "--out", self.work / "out.rs",
                 "--budget", 12]
        with mock.patch.dict("os.environ", XDG_CACHE_HOME=str(home)):
            first = self.command(*words)
            self.assertEqual(first.returncode, 0, first.stderr)
            # Move the saved result to where a downloaded project could have put one.
            shutil.move(home / "bitloom", self.work / ".bitloom")
            self.assertNotIn("reusing", self.command(*words).stderr)
            (home / "bitloom").chmod(0o777)
            self.assertIn("not be writable by others", self.command(*words).stderr)

    def test_cache_below_a_shared_folder_is_refused(self):
        shared = self.work / "shared"
        (shared / "mine").mkdir(parents=True, mode=0o700)
        shared.chmod(0o1777)  # like /tmp: the sticky bit does not stop others adding files
        with mock.patch.dict("os.environ", XDG_CACHE_HOME=str(shared / "mine")):
            done = self.command("check", self.write(SMALL))
        self.assertEqual((done.returncode, "not be writable by others" in done.stderr), (1, True), done.stderr)

    def test_original_is_kept_when_nothing_beats_it(self):
        job = self.load(SMALL)
        (self.work / "sample").write_bytes(self.sample * 2)
        # Pretend the original is quickest, so the result does not depend on real speed.
        real = judge.Machine.time

        def pretend(machine, sample, rounds, seed):
            times = real(machine, sample, 1, seed)
            return [*times[:-2], 1.0, 2.0] if Path(sample).name == "second" else times
        with mock.patch.object(judge.Machine, "time", pretend):
            chosen, report = judge.search(job, self.work, self.work / "sample", 12, 1, 0, lambda text: None)
        self.assertIs(chosen, judge.ORIGINAL)
        self.assertTrue(report["keep_original"])

    def test_original_code_in_c_and_cpp(self):
        bridge = """use super::common::Answer;
extern "C" { fn words(text: *const u8, length: usize) -> u64; }
pub fn original(input: &[u8], answer: &mut Answer) {
    answer.words = unsafe { words(input.as_ptr(), input.len()) };
}"""
        code = """#include <stddef.h>
#include <stdint.h>
%s uint64_t words(const uint8_t *text, size_t length) {
    uint64_t found = 0;
    for (size_t i = 0; i < length; i++) found += text[i] != %s && (i == 0 || text[i - 1] == %s);
    return found;
}"""
        for name, start in (("count.c", ""), ("count.cpp", 'extern "C"')):
            for separator, right in (("32", True), ("33", False)):
                path = self.write(SMALL, native=[name])
                (path.parent / "original.rs").write_text(bridge)
                (path.parent / name).write_text(code % (start, separator, separator))
                with TemporaryDirectory() as work:
                    if right:
                        judge.check_job(load(path, LEVELS), Path(work), 0)
                    else:
                        with self.assertRaisesRegex(JobError, "do not describe the original"):
                            judge.check_job(load(path, LEVELS), Path(work), 0)


if __name__ == "__main__":
    unittest.main()

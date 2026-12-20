"""Checks the engine registry, the selector, the judge's budget and tie rules, C++ versions,
contests between engines, and the engine template. Run from the repository root:
python -m unittest discover -s tests
"""

import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from bitloom import judge, registry, selector
from bitloom.__main__ import cpu_levels, new_engine
from bitloom.engines import JobError
from bitloom.job import load, load_all

ROOT = Path(__file__).resolve().parents[1]
LEVELS = cpu_levels()
DESCRIPTION = {"name": "count_lines", "operation": "byte_count", "input_type": "byte_buffer",
               "output_type": "count", "language": "cpp",
               "properties": {"pure": True, "deterministic": True, "floating_point": False,
                              "depends_on_neighbours": False},
               "needs_streaming": False, "mutates_input": False, "order_matters": True,
               "share_of_runtime": 0.4, "typical_input_bytes": 65536}
HERE = {"architecture": "x86_64", "cpu_features": ["avx2"]}


def bitloom(*words, cwd=ROOT):
    """Run Bitloom's command line from `cwd`, using this checkout of Bitloom."""
    return subprocess.run([sys.executable, "-m", "bitloom", *map(str, words)], capture_output=True, text=True,
                          cwd=cwd, env={**os.environ, "PYTHONPATH": str(ROOT)})


class RegistryTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name)

    def test_built_in_engines_are_found_from_manifests(self):
        found, problems = registry.discover()
        self.assertEqual((sorted(found), problems), (["bytes", "patterns"], []))
        for name in ("bytes", "patterns"):
            self.assertEqual(found[name].manifest["languages"], ["rust", "c", "cpp"])

    def test_discovery_runs_no_engine_code(self):
        engine = new_engine("noisy", self.top)
        (engine / "engine.py").write_text("raise SystemExit('engine code ran')\n")
        found, _ = registry.discover([self.top])
        self.assertIn("noisy", found)
        with self.assertRaises(SystemExit):
            registry.load(found["noisy"])

    def test_bad_manifests_are_reported_not_used(self):
        bad = new_engine("broken", self.top)
        (bad / "manifest.json").write_text(json.dumps({"name": "broken", "languages": ["cobol"]}))
        clash = new_engine("bytes_copy", self.top)
        manifest = json.loads((clash / "manifest.json").read_text())
        (clash / "manifest.json").write_text(json.dumps({**manifest, "name": "bytes"}))
        found, problems = registry.discover([self.top])
        self.assertNotIn("broken", found)
        self.assertEqual(found["bytes"].folder, registry.BUILT_IN / "bytes")
        self.assertTrue(any("broken" in p and "version is missing" in p for p in problems))
        self.assertTrue(any("bytes_copy" in p and "folder's name" in p for p in problems))

    def test_new_engine_from_template_is_found_and_works(self):
        engine = new_engine("my_counter", self.top / "engines")
        found, problems = registry.discover([self.top / "engines"])
        self.assertEqual(problems, [])
        self.assertFalse(found["my_counter"].built_in)
        job = json.loads((engine / "examples/job.json").read_text())
        self.assertEqual(job["engine"], "my_counter")
        shutil.copy(engine / "examples/original.rs", self.top)
        for language in ("rust", "cpp"):
            (self.top / "job.json").write_text(json.dumps({**job, "language": language}))
            done = bitloom("check", self.top / "job.json")
            self.assertEqual(done.returncode, 0, done.stderr)
        with self.assertRaisesRegex(JobError, "already exists"):
            new_engine("my_counter", self.top / "engines")


class SelectorTest(unittest.TestCase):
    def test_compatible_engine_is_chosen_with_reasons(self):
        report = selector.select(DESCRIPTION, here=HERE)
        self.assertEqual((report["path"], report["compatible"]), ("A", ["bytes"]))
        patterns = next(e for e in report["engines"] if e["engine"] == "patterns")
        self.assertFalse(patterns["compatible"])
        self.assertTrue(any(r.startswith("semantic: does not do byte_count") for r in patterns["rejected_because"]))

    def test_hard_rules_exclude_whatever_the_score(self):
        cases = [({"language": "python"}, "correctness"), ({"properties": {**DESCRIPTION["properties"], "pure": False}},
                 "semantic: needs pure"), ({"mutates_input": True}, "data: cannot change its input"),
                 ({"output_type": "matches"}, "data: does not give matches")]
        for change, reason in cases:
            report = selector.select({**DESCRIPTION, **change}, here=HERE)
            bytes_engine = next(e for e in report["engines"] if e["engine"] == "bytes")
            self.assertFalse(bytes_engine["compatible"], change)
            self.assertTrue(any(r.startswith(reason) for r in bytes_engine["rejected_because"]), (change, bytes_engine))
            self.assertEqual(report["path"], "B")

    def test_words_no_engine_uses_are_pointed_out(self):
        report = selector.select({**DESCRIPTION, "operation": "multi_substring_search", "properties": {"pure": True}},
                                 here=HERE)
        self.assertEqual(report["unknown_words"]["operation"]["given"], "multi_substring_search")
        self.assertIn("substring_search", report["unknown_words"]["operation"]["known"])
        self.assertIn("floating_point", report["unstated_properties"])
        self.assertIn("Check the description", report["why"])
        self.assertEqual(selector.select(DESCRIPTION, here=HERE)["unknown_words"], {})

    def test_unsupported_hardware(self):
        report = selector.select(DESCRIPTION, here={"architecture": "aarch64", "cpu_features": []})
        self.assertEqual(report["compatible"], [])
        report = selector.select(DESCRIPTION, here={"architecture": "x86_64", "cpu_features": []})
        self.assertEqual(report["compatible"], ["bytes"])  # it has plain versions too
        self.assertTrue(any("only its plain versions" in n for n in report["engines"][0]["notes"]))

    def test_small_share_is_not_worth_it_and_several_engines_compete(self):
        self.assertEqual(selector.select({**DESCRIPTION, "share_of_runtime": 0.02}, here=HERE)["path"], "none")
        report = selector.select(DESCRIPTION, [ROOT / "examples/engines"], here=HERE)
        self.assertEqual(sorted(report["compatible"]), ["bytes", "swar_count"])
        self.assertIn("compete", report["why"])

    def test_command_line(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "function.json"
            path.write_text(json.dumps(DESCRIPTION))
            done = bitloom("select", path, "--engines", ROOT / "examples/engines")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)["path"], "A")
            path.write_text(json.dumps({**DESCRIPTION, "colour": "red"}))
            self.assertIn("unknown ['colour']", bitloom("select", path).stderr)
        listed = bitloom("engines", "--engines", ROOT / "examples/engines").stdout
        self.assertIn("swar_count 0.1.0", listed)


class PickTest(unittest.TestCase):
    """The final race: what is already there wins ties and close calls."""

    def test_ties_keep_the_original(self):
        # Two ordinary versions, the original, then the search's best.
        self.assertEqual(judge.pick([100, 100, 100, 100], 2, True, True), 2)
        self.assertEqual(judge.pick([99, 101, 100], 2, True, False), 2)        # 1% is not enough
        self.assertEqual(judge.pick([97, 101, 100], 2, True, False), 0)        # 3% is
        self.assertEqual(judge.pick([97, 101, 100, 96], 2, True, True), 0)     # not 2% better than 97
        self.assertEqual(judge.pick([97, 101, 100, 90], 2, True, True), 3)
        self.assertEqual(judge.pick([100, 90], 1, False, True), 1)             # no original: ordinary is the bar


class JudgeTest(unittest.TestCase):
    """Real searches on a small job, in Rust and C++."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name)
        shutil.copytree(ROOT / "examples/contest", self.top / "contest")
        shutil.copytree(ROOT / "examples/engines", self.top / "engines", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "examples/contest.json", self.top / "contest.json")
        self.sample = self.top / "sample.txt"
        self.sample.write_bytes(b"some words\nand more words, \n\n" * 30000)

    def job(self, number, **changes):
        data = json.loads((self.top / "contest.json").read_text())
        entry = data.pop("engines")[number]
        path = self.top / f"single{number}.json"
        path.write_text(json.dumps({**data, **entry, **changes}))
        return load(path, LEVELS)

    def search(self, job, budget, seed=1):
        work = self.top / f"work{budget}{job.language}{seed}"
        work.mkdir()
        return judge.search(job, work, self.sample, budget, seed, 0, lambda text: None)

    def test_budget_counts_every_version_the_engine_proposes(self):
        for budget in (0, 1, 3):
            _, report = self.search(self.job(0), budget)
            self.assertEqual(report["versions_tried"], min(budget, len(self.job(0).engine.starts(b"x" * 99))))

    def test_cpp_versions_are_judged_and_wrong_ones_caught(self):
        job = self.job(0)
        self.assertEqual(job.language, "cpp")
        _, report = self.search(job, 4)
        self.assertEqual((report["language"], report["engine"]), ("cpp", "bytes"))
        real = job.engine.native_version
        with mock.patch.object(job.engine, "native_version",
                               lambda r, tag, language: tuple(x.replace("s.lines +=", "s.lines += 1 +")
                                                              for x in real(r, tag, language))):
            with self.assertRaisesRegex(RuntimeError, "wrong answer"):
                self.search(job, 2, seed=2)

    def test_remembered_recipes_are_tried_first_within_the_budget(self):
        job = self.job(0, language="rust")
        recipe = job.engine.starts(b"x" * 99)[-1]
        seen = []
        real = judge.Machine.build
        with mock.patch.object(judge.Machine, "build", lambda self, recipes: (seen.append(list(recipes)),
                                                                                real(self, recipes))[1]):
            judge.search(job, self.top, self.sample, 1, 1, 0, lambda t: None, remembered=[recipe])
        self.assertEqual(seen[1][1:], [recipe])  # the batch after the ordinary ones, beside the anchor


class PatternsNativeTest(unittest.TestCase):
    """The patterns engine in C and C++: every recipe kind is compared with the plain search,
    and a damaged version is caught."""

    def test_c_and_cpp_versions(self):
        with TemporaryDirectory() as temp:
            top = Path(temp)
            shutil.copy(ROOT / "examples/miniclam/demo.ndb", top)
            job = json.loads((ROOT / "examples/miniclam/job.json").read_text())
            sample = top / "sample.bin"
            sample.write_bytes(b"BITLOOM-TEST-SIGNATURE-1 and \x00\xde\xad\xbe\xef\xca\xfe\xba\xbe filler text " * 9000)
            for language in ("c", "cpp"):
                (top / "job.json").write_text(json.dumps({**job, "language": language}))
                loaded = load(top / "job.json", LEVELS)
                self.assertEqual(loaded.engine.ordinary()[0]["loop"], "every")
                recipes = loaded.engine.ordinary() + loaded.engine.starts(sample.read_bytes())
                machine_dir = top / f"m{language}"
                machine = judge.Machine(loaded, machine_dir, 0)
                machine.build(recipes)
                buffers = judge.hard_inputs(sample.read_bytes(), 1) + loaded.engine.awkward(sample.read_bytes(), random.Random(1))
                machine.check(recipes, buffers, top / "tests")
                kinds = {r["loop"] for r in recipes}
                self.assertTrue({"every", "bits"} <= kinds, kinds)
                real = loaded.engine.native_version
                with mock.patch.object(loaded.engine, "native_version", lambda r, tag, lang: tuple(
                        x.replace("report(context, offset,", "report(context, offset + 1,") for x in real(r, tag, lang))):
                    with self.assertRaisesRegex(RuntimeError, "wrong answer"):
                        broken = judge.Machine(loaded, top / f"b{language}", 0)
                        broken.build(recipes[:1])
                        broken.check(recipes[:1], buffers, top / "tests")


class ContestTest(unittest.TestCase):
    def test_engines_compete_and_the_winner_is_written(self):
        with TemporaryDirectory() as temp:
            top = Path(temp)
            for name in ("contest", "engines"):
                shutil.copytree(ROOT / "examples" / name, top / name, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(ROOT / "examples/contest.json", top)
            (top / "sample.txt").write_bytes(b"a line\nanother one\n" * 40000)
            self.assertEqual([j.engine_name for j in load_all(top / "contest.json", LEVELS)], ["bytes", "swar_count"])
            done = bitloom("build", top / "contest.json", "--sample", top / "sample.txt", "--out", top / "fast.hpp",
                           "--budget", 4, "--cache", top / "cache", cwd=top)
            self.assertEqual(done.returncode, 0, done.stderr)
            report = json.loads(done.stdout)
            self.assertEqual(set(report["engines"]), {"bytes", "swar_count"})
            if not report["keep_original"]:
                self.assertIn(f"Engine {report['engine']}", (top / "fast.hpp").read_text())
                # The header compiles and gives the original's answer.
                (top / "use.cpp").write_text('#include "fast.hpp"\n#include <cstdio>\n#include <cstring>\n'
                                             'int main() { const char* t = "a\\nb\\nc"; '
                                             + ("bitloom_count_line_ends::State s; bitloom_count_line_ends::scan("
                                                "(const uint8_t*)t, strlen(t), &s); return s.lines == 2 ? 0 : 1; }"
                                                if report["engine"] == "bytes" else
                                                "return bitloom_count_line_ends::count((const uint8_t*)t, strlen(t)) == 2 ? 0 : 1; }"))
                built = subprocess.run(["c++", "-std=c++17", "-Wall", "-Werror", "-O2", "use.cpp", "-o", "use"], cwd=top,
                                       capture_output=True, text=True)
                self.assertEqual(built.returncode, 0, built.stderr)
                self.assertEqual(subprocess.run([top / "use"]).returncode, 0)
            bad = json.loads((top / "contest.json").read_text())
            bad["engines"] = bad["engines"][:1]
            (top / "bad.json").write_text(json.dumps(bad))
            self.assertIn("two or more", bitloom("check", top / "bad.json", cwd=top).stderr)


if __name__ == "__main__":
    unittest.main()

"""Checks that `bitloom optimize` keeps good changes and throws bad ones away.

A stand-in plays the AI agent, so no model is called. Run from the repository root:
python -m unittest discover -s tests
"""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bitloom import optimize, profile
from bitloom.engines import JobError

# A program that adds up numbers in a slow way, and a quick formula with the same result.
SLOW = """fn main() { println!("{}", total(std::hint::black_box(12_000))); }
#[inline(never)]
fn total(n: u64) -> u64 {
    let mut sum = 0u64;
    for a in 0..n { for b in 0..n { sum = std::hint::black_box(sum.wrapping_add(a ^ b)); } }
    sum
}
#[test]
fn small() { assert_eq!(total(3), 12); }
"""
QUICK = SLOW.replace("for a in 0..n { for b in 0..n { sum = std::hint::black_box(sum.wrapping_add(a ^ b)); } }",
                     "for a in 0..n { for b in 0..a { sum = std::hint::black_box(sum.wrapping_add(a ^ b)); } }\n"
                     "    sum *= 2;")


class OptimizeTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project, self.work = Path(temp.name) / "project", Path(temp.name) / "work"
        self.work.mkdir()
        (self.project / "src").mkdir(parents=True)
        (self.project / "tests").mkdir()
        (self.project / "Cargo.toml").write_text('[package]\nname = "adder"\nversion = "0.1.0"\nedition = "2021"\n')
        (self.project / ".gitignore").write_text("target\nCargo.lock\n")
        (self.project / "src/main.rs").write_text(SLOW)
        (self.project / "tests/old.rs").write_text("#[test]\nfn old() {}\n")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("add", ".")
        self.git("commit", "-qm", "start")

    def git(self, *words):
        return optimize.git(self.project, *words)

    def run_with(self, change):
        """Run one round, with `change(folder)` standing in for the agent. Returns what was printed."""
        def agent(name, model, prompt, copy, run, home):
            change(copy)
            return "Changed the sum."
        with mock.patch.object(optimize, "ask_agent", agent), mock.patch("builtins.print") as printed:
            optimize.optimize(self.project, "adder", None, "claude", None, 1, self.work, lambda text: None)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "main")
        self.assertEqual((self.project / "src/main.rs").read_text(), SLOW)
        return "\n".join(str(call.args[0]) for call in printed.call_args_list)

    def branches(self):
        return self.git("branch", "--list", "bitloom/*")

    def test_faster_change_arrives_on_a_branch(self):
        said = self.run_with(lambda copy: (copy / "src/main.rs").write_text(QUICK))
        self.assertIn("faster", said)
        self.assertEqual(self.git("show", "bitloom/optimize-1:src/main.rs") + "\n", QUICK)

    def test_wrong_output_is_thrown_away(self):
        said = self.run_with(lambda copy: (copy / "src/main.rs").write_text(QUICK.replace("sum *= 2", "sum *= 3")))
        self.assertIn("output changed", said)
        self.assertEqual(self.branches(), "")

    def test_failing_tests_are_thrown_away(self):
        # Right for the number the program uses, wrong for the small one in the test.
        wrong = QUICK.replace("sum *= 2;", "if n > 9 { sum *= 2; }")
        said = self.run_with(lambda copy: (copy / "src/main.rs").write_text(wrong))
        self.assertIn("tests fail", said)
        self.assertEqual(self.branches(), "")

    def test_change_without_a_gain_is_thrown_away(self):
        said = self.run_with(lambda copy: (copy / "src/main.rs").write_text(SLOW + "// a remark\n"))
        self.assertIn("not clearly faster", said)
        self.assertEqual(self.branches(), "")

    def test_edited_tests_are_thrown_away(self):
        def change(copy):
            (copy / "src/main.rs").write_text(QUICK)
            (copy / "tests/old.rs").write_text("")
            optimize.git(copy, "commit", "-qam", "hidden in a commit")
        self.assertIn("changed existing tests", self.run_with(change))
        self.assertEqual(self.branches(), "")

    def test_no_change_stops(self):
        self.assertIn("nothing worth changing", self.run_with(lambda copy: None))

    def test_uncommitted_changes_are_refused(self):
        (self.project / "src/main.rs").write_text(QUICK)
        with self.assertRaisesRegex(JobError, "uncommitted"):
            optimize.optimize(self.project, "adder", None, "claude", None, 1, self.work, print)

    def test_profile_finds_the_slow_function(self):
        _, run = optimize.prepare(self.project, "adder", None)
        slowest = optimize.find_slow(self.project, self.work / "profiled", run)[0]
        # The compiler does not always record the part before the last "::".
        self.assertEqual((slowest["name"].split("::")[-1], slowest["file"]), ("total", "src/main.rs"))
        self.assertGreater(slowest["own"], 0.9)

    def test_sandbox_blocks_other_folders_and_secrets(self):
        copy, home, private = (self.work / name for name in ("copy", "home", "private"))
        for folder in (copy / ".git", home, private):
            folder.mkdir(parents=True)
        (private / "key").write_text("secret")
        command = (f"cat {private}/key; touch {private}/made; touch {self.project}/made; touch .git/made; ls ~/..; "
                   "echo $TOKEN; touch made")
        # Asked the way Claude Code asks, then run the way it would run the answer.
        words = optimize.wrapper(copy, home, [self.project], ROOT)
        answer = subprocess.run([sys.executable, ROOT / "bitloom/sandbox.py", *words], capture_output=True, text=True,
                                check=True, input=json.dumps({"tool_input": {"command": command, "timeout": 5}}))
        answer = json.loads(answer.stdout)["hookSpecificOutput"]
        self.assertEqual((answer["permissionDecision"], answer["updatedInput"]["timeout"]), ("allow", 5))
        done = subprocess.run(["bash", "-c", answer["updatedInput"]["command"]], capture_output=True, text=True,
                              env={**os.environ, "TOKEN": "secret"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("secret", done.stdout)
        self.assertTrue((copy / "made").exists())
        for folder in (private, self.project, copy / ".git"):
            self.assertFalse((folder / "made").exists())

    def test_two_names_for_one_function_are_joined(self):
        own, total = profile.Counter({"app::load": 3, "load": 2, "other": 1}), profile.Counter(
            {"app::load": 5, "load": 2, "other": 1})
        places = {name: profile.Counter({("a.rs", 1): 1}) for name in total}
        profile.join_names(own, total, places)
        self.assertEqual((own, total), ({"app::load": 5, "other": 1}, {"app::load": 7, "other": 1}))

    def test_names_are_tidied(self):
        for given in ("a::b::{{closure}}::h0123456789abcdef", "a[0123456789abcdef]::b::{closure#0}", "a::b"):
            self.assertEqual(profile.tidy(given), "a::b")


if __name__ == "__main__":
    unittest.main()

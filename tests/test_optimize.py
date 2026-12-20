"""Checks that `bitloom optimize` keeps good changes and throws bad ones away.

A stand-in plays the AI agent, so no model is called. Run from the repository root:
python -m unittest discover -s tests
"""

import json
import os
from pathlib import Path
import shutil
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
        def agent(name, model, prompt, copy, run, home, api_url):
            change(copy)
            decide(copy)
            return "Changed the sum."
        with mock.patch.object(optimize, "ask_agent", agent), mock.patch("builtins.print") as printed:
            optimize.optimize(self.project, "adder", None, None, None, "claude", None, 1, self.work, lambda text: None)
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

    def test_changed_git_settings_are_thrown_away(self):
        def settings(copy):
            (copy / "src/main.rs").write_text(QUICK)
            optimize.git(copy, "config", "diff.external", "false")
        def nested(copy):
            (copy / "src/main.rs").write_text(QUICK)
            optimize.git(copy, "init", "-q", "src")
        for change in (settings, nested):
            self.assertIn("changed git's own files", self.run_with(change))
            self.assertEqual(self.branches(), "")
            shutil.rmtree(self.work)
            self.work.mkdir()

    def test_no_change_stops(self):
        self.assertIn("nothing worth changing", self.run_with(lambda copy: None))

    def test_change_without_engine_decision_is_thrown_away(self):
        for record, reason in ((None, "no engine decision was recorded"), ({"path": "D"}, "a path of A, B or C")):
            def agent(name, model, prompt, copy, run, home, api_url, record=record):
                (copy / "src/main.rs").write_text(QUICK)
                if record:
                    decide(copy, record)
                return "Changed the sum."
            with mock.patch.object(optimize, "ask_agent", agent), mock.patch("builtins.print") as printed:
                optimize.optimize(self.project, "adder", None, None, None, "claude", None, 1, self.work, lambda t: None)
            self.assertIn(reason, str(printed.call_args_list))
            self.assertEqual(self.git("branch", "--list", "bitloom/*"), "")
            shutil.rmtree(self.work)
            self.work.mkdir()

    def test_uncommitted_changes_are_refused(self):
        (self.project / "src/main.rs").write_text(QUICK)
        with self.assertRaisesRegex(JobError, "uncommitted"):
            optimize.optimize(self.project, "adder", None, None, None, "claude", None, 1, self.work, print)

    def test_profile_finds_the_slow_function(self):
        top, project = optimize.prepare(self.project, "adder", None)
        slowest = optimize.find_slow(project, top, self.work / "profiled").functions[0]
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

    def test_table_indents_called_functions(self):
        tree = profile.Called(100, calls={"main": profile.Called(100, "a.c:9", {
            "small": profile.Called(20, "a.c:1"), "big": profile.Called(79, "a.c:5", {"lib::go": profile.Called(50)}),
            "tiny": profile.Called(0)})})
        self.assertEqual(profile.table(profile.Profile([], tree, 2.0)).splitlines(), [
            " seconds  share  function",
            "   2.000 100.0%  main  (a.c:9)",
            "   1.580  79.0%    big  (a.c:5)",
            "   1.000  50.0%      lib::go",
            "   0.400  20.0%    small  (a.c:1)"])

    def test_long_rows_of_library_functions_are_cut_short(self):
        path = [("start", False), ("main", True), ("lib1", False), ("lib2", False), ("lib3", False), ("ours", True), ("lib4", False)]
        self.assertEqual(profile.shown(path), ["main", "lib1", "lib3", "ours", "lib4"])
        self.assertEqual(profile.shown([("a", True), ("b", True), ("a", True), ("c", True)]), ["a", "c"])

    def test_names_are_tidied(self):
        for given in ("a::b(int, char const*)", "a::b(std::function<int (int)>) const", "a::b::{{closure}}::h0123456789abcdef", "a[0123456789abcdef]::b::{closure#0}", "a::b"):
            self.assertEqual(profile.tidy(given), "a::b")


def decide(copy, record=None):
    """Write the engine decision a real agent must leave: path C, a direct rewrite."""
    folder = copy / "optimized/total"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "decision.json").write_text(json.dumps(record or {
        "function": "total", "path": "C", "engines_considered": ["bytes", "patterns"],
        "reason": "arithmetic, which no engine does"}))


# The same kind of program in C++: adds up numbers in a slow way. `limit` guards the table.
SLOW_CPP = """#include <cstdio>
#include <cstdlib>
namespace sums {
static int table[16];
__attribute__((noinline)) unsigned long total(int rounds) {
    unsigned long sum = 0;
    for (int r = 0; r < rounds; r++)
        for (int i = 0; i < 16; i++) { volatile int slow = table[i]; sum += slow; sum ^= r; sum ^= r; }
    return sum;
}
}
int main(int count, char **words) {
    for (int i = 0; i < 16; i++) sums::table[i] = i;
    std::printf("%lu\\n", sums::total(count > 1 ? std::atoi(words[1]) : 20000000));
}
"""
LOOP = """    for (int r = 0; r < rounds; r++)
        for (int i = 0; i < 16; i++) { volatile int slow = table[i]; sum += slow; sum ^= r; sum ^= r; }
"""
QUICK_CPP = SLOW_CPP.replace(LOOP, "    for (int i = 0; i < 16; i++) sum += table[i];\n    sum *= rounds;\n")
# Right answer, but reads one place past the end of the table.
OVERRUN_CPP = QUICK_CPP.replace("    sum *= rounds;", "    volatile int extra = table[(int)sum - 104];\n    sum *= rounds;")
MAKEFILE = """adder: adder.cpp
\t$(CXX) -O2 -o adder adder.cpp
test: adder
\ttest "$$(./adder 2)" = 240
"""


class NativeTest(unittest.TestCase):
    """The same checks for a C++ project built with Make, whose build files are not ignored by git."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project, self.work = Path(temp.name) / "project", Path(temp.name) / "work"
        self.work.mkdir()
        self.project.mkdir()
        (self.project / "adder.cpp").write_text(SLOW_CPP)
        (self.project / "Makefile").write_text(MAKEFILE)
        for words in (("init", "-q", "-b", "main"), ("config", "user.name", "Test"),
                      ("config", "user.email", "test@example.com"), ("add", "."), ("commit", "-qm", "start")):
            optimize.git(self.project, *words)

    def run_with(self, text):
        """Run one round in which the stand-in agent writes this text and leaves a build behind."""
        def agent(name, model, prompt, copy, run, home, api_url):
            (copy / "adder.cpp").write_text(text)
            decide(copy)
            subprocess.run(["make", "-s"], cwd=copy, check=True, capture_output=True)
            return "Changed the sum."
        with mock.patch.object(optimize, "ask_agent", agent), mock.patch("builtins.print") as printed:
            optimize.optimize(self.project, "./adder", None, None, "make test", "claude", None, 1, self.work,
                              lambda text: None)
        self.assertEqual(optimize.git(self.project, "status", "--porcelain"), "")
        return "\n".join(str(call.args[0]) for call in printed.call_args_list)

    def test_faster_change_arrives_without_build_files(self):
        self.assertIn("No memory errors were found", self.run_with(QUICK_CPP))
        # The change, and the agent's record of why it took that path. No build files.
        self.assertEqual(optimize.git(self.project, "diff", "--name-only", "main", "bitloom/optimize-1"),
                         "adder.cpp\noptimized/total/decision.json")

    def test_bad_changes_are_thrown_away(self):
        for text, reason in ((QUICK_CPP.replace("sum *= rounds", "sum *= 3"), "output changed"),
                             (QUICK_CPP.replace("sum *= rounds", "if (rounds > 9) sum *= rounds"), "tests fail"),
                             (OVERRUN_CPP, "memory errors")):
            self.assertIn(reason, self.run_with(text))
            self.assertEqual(optimize.git(self.project, "branch", "--list", "bitloom/*"), "")
            shutil.rmtree(self.work)
            self.work.mkdir()

    def test_profile_names_rust_parts(self):
        (self.project / "part").mkdir()
        (self.project / "part/Cargo.toml").write_text('[package]\nname = "part"\nversion = "0.0.0"\nedition = "2021"\n'
                                                      '[lib]\ncrate-type = ["staticlib"]\n')
        (self.project / "part/lib.rs").write_text("")
        (self.project / "part/src").mkdir()
        (self.project / "part/src/lib.rs").write_text("""#[no_mangle]
pub extern "C" fn rust_total(rounds: u64) -> u64 {
    (0..rounds).fold(0, |sum, i| std::hint::black_box(sum ^ i))
}
""")
        (self.project / "mix.c").write_text("""#include <stdio.h>
unsigned long rust_total(unsigned long);
int main(void) { printf("%lu\\n", rust_total(300000000)); }
""")
        build = ("cargo build --release --manifest-path part/Cargo.toml && "
                 "cc -O2 -o mix mix.c part/target/release/libpart.a -lpthread -ldl -lm")
        top, project = optimize.prepare(self.project, "./mix", None, build)
        # Cargo ignores RUSTFLAGS when CARGO_ENCODED_RUSTFLAGS is set. Then the Rust part used
        # to lose its frame pointers, and the profile lost the C function that called it.
        for variable in ({}, {"CARGO_ENCODED_RUSTFLAGS": "-Copt-level=3"}):
            with mock.patch.dict(os.environ, variable):
                found = optimize.find_slow(project, top, self.work / f"profiled{len(variable)}")
            self.assertEqual((found.functions[0]["name"], found.functions[0]["file"]), ("rust_total", "part/src/lib.rs"))
            self.assertRegex(profile.table(found), r"main  \(mix.c:\d+\)\n +[\d.]+ +[\d.]+%    rust_total  \(part/src/lib.rs")
            self.assertEqual(list(found.tree.calls), ["main"])  # no sample lost its caller

    def test_profile_finds_the_slow_function(self):
        top, project = optimize.prepare(self.project, "./adder", None)
        slowest = optimize.find_slow(project, top, self.work / "profiled").functions[0]
        self.assertEqual((slowest["name"].split("::")[-1], slowest["file"]), ("total", "adder.cpp"))
        self.assertGreater(slowest["own"], 0.9)


if __name__ == "__main__":
    unittest.main()

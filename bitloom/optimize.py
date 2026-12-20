"""Speed up a whole Rust project: find its slow functions, have an AI agent fix them, and
keep a change only if the program still gives the same output, passes its tests and is faster.

All work happens in a copy. The project's own files are never changed. Accepted changes
arrive in the project as a new git branch, which nobody is switched to.
"""

from dataclasses import dataclass
from importlib import import_module
import json
import os
from pathlib import Path
import shlex
from statistics import median
import subprocess
import sys
import time

from . import profile as profiler
from .engines import BUILT_IN, JobError
from .sandbox import wrapper

PACKAGE = Path(__file__).resolve().parents[1]
LEAST_SHARE = 0.10  # functions using less time than this are not worth the risk of a change
FASTER = 0.98       # a change must cut the time to this share or less
PROMPT = """Make this Rust program faster by following the Bitloom skill below.

You are in a copy of the project, so you may edit it freely. Nobody can answer questions:
decide for yourself and say what you assumed.

The program is run as `{command}` from the folder {folder}{stdin}.
That folder is the user's own. Read the input data there, but change nothing in it.

Where the time goes now (own = in the function and the library code it calls, total = also
in the project functions it calls):

{table}

Work on the function with the largest own share that can be made faster. One function is
enough: the program is measured again after you finish, and you are asked again if it helped.
{notes}
Rules:
- Run Bitloom as `python3 -m bitloom`, from here. Put each job in `optimized/NAME/` and keep it there.
- Output must stay identical, byte for byte, for every input and not only for this one.
- Do not change existing tests. Add one that compares the new code with the old.
- Do not commit. Do not touch files outside this folder.
- If nothing is worth changing, change no files and say why.

End with at most five plain sentences: what you changed, which engine you used or why none,
and anything the user should check.

--- The Bitloom skill ---

{skill}
"""


@dataclass
class Run:
    """The command that shows what the program does, as given by the user."""
    program: str        # the name of the binary
    words: list         # its arguments
    folder: Path        # where to run it: the user's project folder
    stdin: Path | None  # a file to feed it, if any

    def command(self, target):
        """The full command for the copy of the program built in `target`."""
        return [str(target / "release" / self.program), *self.words]

    def once(self, target):
        """Run it. Returns (seconds, exit code, everything it printed as output)."""
        with open(self.stdin or os.devnull, "rb") as given:
            start = time.perf_counter()
            done = subprocess.run(self.command(target), cwd=self.folder, stdin=given,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return time.perf_counter() - start, done.returncode, done.stdout


def git(folder, *words):
    """Run git in a folder and return what it printed."""
    done = subprocess.run(["git", "-C", str(folder), *words], capture_output=True, text=True)
    if done.returncode:
        raise JobError(f"git {words[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def cargo(project, target, *words, settings=None):
    """Run cargo on a project, keeping build files in `target`. Returns its error text, or None."""
    done = subprocess.run(["cargo", *words], cwd=project, capture_output=True, text=True,
                          env={**os.environ, "CARGO_TARGET_DIR": str(target), **(settings or {})})
    return (done.stdout[-1500:] + done.stderr[-2500:]) if done.returncode else None


def compile_program(project, target, run, for_profile=False):
    """Build the program the way a release is built. Stops with the compiler's message on failure."""
    words = ["build", "--release", "--workspace", "--bin", run.program]
    problem = cargo(project, target, *words, *(profiler.FLAGS if for_profile else []),
                    settings=profiler.SETTINGS if for_profile else None)
    if problem:
        raise JobError(f"the project does not build:\n{problem}")


def find_slow(project, target, run):
    """Build the program for measuring and return its functions, slowest first."""
    compile_program(project, target, run, for_profile=True)
    return profiler.profile(run.command(target), run.folder, run.stdin, project)


def compare(run, before, after, pairs=15, limit=60):
    """Time two builds in turn, swapping which goes first, for `pairs` turns or `limit` seconds.

    At least five turns are always taken. Returns (middle time before, middle time after,
    share of turns that the new one won).
    """
    old, new, start = [], [], time.perf_counter()
    while len(old) < pairs and (len(old) < 5 or time.perf_counter() - start < limit):
        for target, times in ((before, old), (after, new))[::1 if len(old) % 2 else -1]:
            times.append(run.once(target)[0])
    return median(old), median(new), sum(n < o for o, n in zip(old, new)) / len(old)


def agent_home(project, work):
    """Make a folder for the agent's own downloads and Bitloom results, and fill it with the
    packages that the project and the engines need.

    Sharing the user's folders would let the agent leave changed packages or false results
    behind for later builds.
    """
    home = work / "agent"
    needs = home / "needs"
    (needs / "src").mkdir(parents=True)
    (needs / "src/lib.rs").write_text("")
    crates = {}
    for name in BUILT_IN:
        crates.update(import_module(f"bitloom.engines.{name}").Engine.crates)
    (needs / "Cargo.toml").write_text('[package]\nname = "needs"\nversion = "0.0.0"\nedition = "2021"\n[workspace]\n'
                                      "[dependencies]\n" + "".join(f'{n} = "{v}"\n' for n, v in crates.items()))
    for folder in (project, needs):
        problem = cargo(folder, home / "target", "fetch", settings={"CARGO_HOME": str(home / "cargo")})
        if problem:
            raise JobError(f"the needed packages could not be downloaded:\n{problem}")
    return home


def ask_agent(agent, model, prompt, copy, run, home):
    """Let Claude Code or Codex work in the copy. Returns the last thing it said.

    Shell commands run in a sandbox that can write only to the copy, `home` and temporary
    folders: sandbox.py for Claude Code, its own for Codex, which also has no network. This
    covers what the agent does, not the builds and tests Bitloom runs afterwards.
    """
    chosen = ["--model", model] if model else []
    if agent == "claude":
        # What the agent may read: the project, and the files or folders the command names.
        # A folder that holds the user's whole home is left out.
        named = [(run.folder / word).resolve() for word in run.words] + ([run.stdin] if run.stdin else [])
        readable = [run.folder] + [p for p in named if p.exists() and not Path.home().is_relative_to(p)]
        wrapped = [sys.executable, str(PACKAGE / "bitloom/sandbox.py"), *wrapper(copy, home, readable, PACKAGE)]
        if subprocess.run([*wrapped[2:], "true"], capture_output=True).returncode:
            raise JobError("the sandbox for the agent could not start. It needs the package bubblewrap")
        hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": shlex.join(wrapped)}]}
        allowed = [f"Read(/{p}/**)" if p.is_dir() else f"Read(/{p})" for p in (*readable, PACKAGE)]
        # Only these tools, and none of the user's connected services.
        command = ["claude", "-p", *chosen, "--settings", json.dumps({"hooks": {"PreToolUse": [hook]}}),
                   "--tools", "Bash,Read,Edit,Write,Glob,Grep", "--strict-mcp-config",
                   "--permission-mode", "acceptEdits", "--allowedTools", *allowed]
    else:
        command = ["codex", "exec", *chosen, "--sandbox", "workspace-write", "--add-dir", str(home), "-"]
    # PYTHONSAFEPATH stops a folder named bitloom inside the project from being run instead.
    environment = {**os.environ, "PYTHONPATH": str(PACKAGE), "PYTHONSAFEPATH": "1",
                   "CARGO_HOME": str(home / "cargo"), "XDG_CACHE_HOME": str(home)}
    environment.pop("CLAUDECODE", None)  # set when Bitloom is itself started by Claude Code
    try:
        done = subprocess.run(command, cwd=copy, env=environment, input=prompt, capture_output=True,
                              text=True, timeout=3600)
    except FileNotFoundError:
        raise JobError(f"the program `{agent}` is not installed") from None
    except subprocess.TimeoutExpired:
        raise JobError(f"{agent} did not finish within an hour") from None
    if done.returncode:
        raise JobError(f"{agent} stopped with an error:\n{(done.stdout + done.stderr)[-1500:]}")
    return done.stdout.strip()


def judge_change(project, work, run, expected, base):
    """Decide whether the agent's change may stay. Returns (None, times) or (the reason not, None)."""
    old_tests = [name for name in git(project, "diff", "--name-only", "--no-renames", "--diff-filter=MD",
                                      base).splitlines() if "tests" in Path(name).parts]
    if old_tests:
        return f"it changed existing tests: {', '.join(old_tests)}", None
    try:
        compile_program(project, work / "after", run)
    except JobError as exc:
        return str(exc), None
    if run.once(work / "after")[1:] != expected:
        return "the program's output changed", None
    problem = cargo(project, work / "tests", "test", "--workspace")
    if problem:
        return f"the tests fail:\n{problem}", None
    before, after, won = compare(run, work / "before", work / "after")
    if after > before * FASTER or won < 0.75:
        return f"it is not clearly faster: {before * 1000:.0f} ms before, {after * 1000:.0f} ms after", None
    return None, (before, after)


def prepare(folder, command, stdin):
    """Check the project and the command. Returns (top folder of the git project, Run)."""
    folder = Path(folder).resolve()
    if not (folder / "Cargo.toml").is_file():
        raise JobError(f"{folder} has no Cargo.toml. Only Rust projects are supported so far")
    words = shlex.split(command)
    if not words or "/" in words[0]:
        raise JobError('start --run with the name of the program, as in --run "mytool input.txt"')
    if stdin and not stdin.is_file():
        raise JobError(f"{stdin} is not a file")
    return Path(git(folder, "rev-parse", "--show-toplevel")), Run(words[0], words[1:], folder,
                                                                  stdin.resolve() if stdin else None)


def make_copy(top, work):
    """Copy the project's last commit into `work`. The copy does not know where it came from,
    so nothing done in it can push back."""
    if git(top, "status", "--porcelain", "--untracked-files=no"):
        raise JobError("the project has uncommitted changes. Commit or stash them first")
    who = [git(top, "var", "GIT_AUTHOR_IDENT").rsplit(" ", 2)[0].rstrip(">").rsplit(" <", 1)][0]
    copy = work / "project"
    git(work, "clone", "--quiet", "--no-hardlinks", str(top), str(copy))
    git(copy, "remote", "remove", "origin")
    git(copy, "config", "user.name", who[0])
    git(copy, "config", "user.email", who[1])
    return copy


def show_profile(folder, command, stdin, work):
    """Print where a project's program spends its time, changing nothing."""
    top, run = prepare(folder, command, stdin)
    # Built from the project as it is now, with the build files kept elsewhere.
    print(profiler.table(find_slow(run.folder, work / "profiled", run)))


def optimize(folder, command, stdin, agent, model, rounds, work, log):
    """The whole process. Prints a report and leaves accepted changes on a new branch."""
    top, run = prepare(folder, command, stdin)
    copy = make_copy(top, work)
    project = copy / run.folder.relative_to(top)
    log("Building the project and running its tests as they are")
    compile_program(project, work / "before", run)
    _, *expected = run.once(work / "before")
    if run.once(work / "before")[1:] != tuple(expected):
        raise JobError("the program prints something different each time, so changes could not be checked. "
                       "Choose a command whose output is always the same")
    problem = cargo(project, work / "tests", "test", "--workspace")
    if problem:
        raise JobError(f"the tests fail before any change was made:\n{problem}")
    os.rename(work / "before", work / "first")  # kept for the comparison at the end
    (work / "before").symlink_to(work / "first")

    home = agent_home(project, work)
    taken = git(top, "branch", "--list", "--format=%(refname:short)", "bitloom/*").splitlines()
    branch = next(b for b in (f"bitloom/optimize-{n}" for n in range(1, 10000)) if b not in taken)
    skill, notes, accepted = (PACKAGE / "skills/bitloom/SKILL.md").read_text(), "", []
    stopped = f"all {rounds} rounds were used"
    for number in range(1, rounds + 1):
        functions = find_slow(project, work / "profiled", run)
        log(f"Round {number}. Where the time goes:\n{profiler.table(functions)}")
        if not functions or functions[0]["own"] < LEAST_SHARE:
            stopped = f"no function uses {LEAST_SHARE:.0%} of the time"
            break
        base = git(copy, "rev-parse", "HEAD")
        log(f"{agent} is working on it. This can take many minutes")
        said = ask_agent(agent, model, PROMPT.format(
            command=command, folder=run.folder, table=profiler.table(functions), notes=notes, skill=skill,
            stdin=f", with {run.stdin} as its input" if run.stdin else ""), copy, run, home)
        log(said)
        git(copy, "reset", "--quiet", "--soft", base)  # in case the agent committed anyway
        git(copy, "add", "--all")
        if not git(copy, "diff", "--cached", "--name-only"):
            stopped = "the agent found nothing worth changing"
            break
        log("Checking the change: output, tests, then speed")
        reason, times = judge_change(project, work, run, tuple(expected), base)
        if reason:
            stopped = f"the last change was thrown away because {reason}"
            break
        result = f"{times[0] * 1000:.1f} ms before, {times[1] * 1000:.1f} ms after"
        git(copy, "commit", "--quiet", "--no-verify", "-m",
            f"Speed up {run.program}: {times[0] / times[1]:.1f}x faster\n\n{result}, for: {command}\n\n{said}")
        git(top, "fetch", "--quiet", "--no-tags", str(copy), f"+HEAD:refs/heads/{branch}")
        accepted.append(result)
        log(f"Kept: {result}")
        notes = f"\n{len(accepted)} earlier change(s) were kept. `git log` describes them.\n"
        # The version just accepted becomes the one the next change has to beat.
        (work / "before").unlink()
        os.rename(work / "after", work / f"kept{number}")
        (work / "before").symlink_to(work / f"kept{number}")

    print(f"Stopped because {stopped}.")
    if not accepted:
        print("Nothing was changed.")
        return
    before, after, _ = compare(run, work / "first", work / "before")
    print(f"{command}\n  before: {before * 1000:.1f} ms\n  after:  {after * 1000:.1f} ms "
          f"({before / after:.1f}x faster)\n  Output is identical for this command, and the tests pass.\n"
          f"The changes are on the branch {branch}. Review them before merging:\n  git diff HEAD...{branch}")

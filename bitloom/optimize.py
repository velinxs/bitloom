"""Speed up a whole Rust, C or C++ project: find its slow functions, have an AI agent fix them, and
keep a change only if the program still gives the same output, passes its tests and is faster.

All work happens in a copy. The project's own files are never changed. Accepted changes
arrive in the project as a new git branch, which nobody is switched to.
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shlex
from statistics import median
import shutil
import subprocess
import sys
import time

from . import profile as profiler
from .agent import OPENAI, work as use_own_agent
from .engines import JobError
from .registry import discover, load
from .projects import choose, git
from .sandbox import wrapper

PACKAGE = Path(__file__).resolve().parents[1]
LEAST_SHARE = 0.10  # functions using less time than this are not worth the risk of a change
FASTER = 0.98       # a change must cut the time to this share or less
VERIFY_BUDGET = 48  # versions each engine may try when Bitloom runs the agent's jobs again
# Takes the place of Claude Code's own, much longer instructions, which are sent again at every step.
SYSTEM_PROMPT = ("You make programs faster without changing what they do. You work alone, through the given tools, in a "
                 "copy of a project. Measure instead of guessing. Read only the code you need. Change as little as "
                 "possible, keep the style of the code around it, and comment what is not obvious. Run independent "
                 "commands at the same time, but nothing else while you time something. Say truthfully what you "
                 "tested and what you did not.")
PROMPT = """Make this {language} program faster by following the Bitloom skill below.

You are in a copy of the project, so you may edit it freely. Nobody can answer questions:
decide for yourself and say what you assumed.

The program is run as `{command}` from the folder {folder}{stdin}.
That folder is the user's own. Read the input data there, but change nothing in it.

Where the time goes now. Each line includes the functions below it that are indented further,
which it calls. Lines without a file are library functions:

{table}

The project's functions with most time of their own, counting the library functions they call:

{slowest}

Work on the function with most time of its own that can be made faster. One function is
enough: the program is measured again after you finish, and you are asked again if it helped.
{notes}
Every speed-up must come from an engine, as the skill's section 2 describes. You do not
rewrite the slow function by hand: you describe the problem to an engine, and the engine
writes and the judge picks the code. A better algorithm you know becomes a strategy inside
an engine, where it competes with the others.
1. Run `python3 -m bitloom engines` and read the ENGINE.md of any that might fit.
2. Describe the function in `optimized/NAME/function.json` and run
   `python3 -m bitloom select optimized/NAME/function.json`.
3. Take path A (an engine fits: use it, and let several compete) or B (none fits: make one
   with `python3 -m bitloom new-engine NAME`, which goes in optimized/engines/, and put your
   ideas in it as strategies). If neither is worth it, change nothing and say why.
4. Write the job in `optimized/NAME/job.json`, with two more fields: "sample", typical input
   (a path relative to the job, or in {folder}), and "integrate", the project file the
   generated code goes into, relative to the top of this copy. Run `bitloom check` and
   `bitloom build`, put the generated file there, and change the program to call it.
5. Write `optimized/NAME/decision.json`:
   {{"function": "...", "path": "A", "engines_considered": ["..."], "reason": "..."}}

After you finish, Bitloom runs each job again itself and writes the generated file to its
"integrate" place, replacing yours. It also times the program with the engine's plainest
version there instead. A change is kept only if the job's search beat the original and
the program is clearly faster with the engine's choice than with its plainest version.

Rules:
- Run Bitloom as `python3 -m bitloom`, from here. Put each job in `optimized/NAME/` and keep it there.
- Output must stay identical, byte for byte, for every input and not only for this one.
- Do not change existing tests. Add one that compares the new code with the old.
{rules}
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
    program: str        # the name of the binary, or its path for C and C++
    words: list         # its arguments
    folder: Path        # where to run it: the user's project folder
    stdin: Path | None  # a file to feed it, if any

    def once(self, program, limit=None, settings=None):
        """Run this copy of the program. Returns (seconds, exit code, everything it printed as output)."""
        with open(self.stdin or os.devnull, "rb") as given:
            start = time.perf_counter()
            done = subprocess.run([str(program), *self.words], cwd=self.folder, stdin=given, timeout=limit,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env={**os.environ, **(settings or {})})
            return time.perf_counter() - start, done.returncode, done.stdout


def find_slow(project, source, place):
    """Build the program for measuring and return a Profile of where its time goes."""
    project.build(source, place, "profiled")
    run = project.run
    return profiler.profile([str(project.program(place)), *run.words], run.folder, run.stdin,
                            project.code(source, place))


def memory_problem(project, source, place, expected):
    """Build a C or C++ program so that it stops at memory errors and undefined behaviour, then
    run the command and the tests. Returns what went wrong, or None."""
    try:
        project.build(source, place, "checked")
        done = project.run.once(project.program(place), 1200, {"ASAN_OPTIONS": "detect_leaks=0"})
    except (JobError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    if done[1:] != expected:
        return "the command stopped or printed something else"
    return project.test(source, place, "checked")


def compare(run, before, after, pairs=15, limit=60):
    """Time two copies of the program in turn, swapping which goes first, for `pairs` turns or `limit` seconds.

    At least five turns are always taken. Returns (middle time before, middle time after,
    share of turns that the new one won).
    """
    old, new, start = [], [], time.perf_counter()
    while len(old) < pairs and (len(old) < 5 or time.perf_counter() - start < limit):
        for program, times in ((before, old), (after, new))[::1 if len(old) % 2 else -1]:
            times.append(run.once(program)[0])
    return median(old), median(new), sum(n < o for o, n in zip(old, new)) / len(old)


def agent_home(folder, work):
    """Make a folder for the agent's own downloads and Bitloom results, and fill it with the Rust
    packages that the project in `folder` and the engines need. Without Cargo it stays empty.

    Sharing the user's folders would let the agent leave changed packages or false results
    behind for later builds.
    """
    home = work / "agent"
    needs = home / "needs"
    (needs / "src").mkdir(parents=True)
    (needs / "src/lib.rs").write_text("")
    crates = {}
    for entry in discover()[0].values():
        crates.update(load(entry).crates)
    (needs / "Cargo.toml").write_text('[package]\nname = "needs"\nversion = "0.0.0"\nedition = "2021"\n[workspace]\n'
                                      "[dependencies]\n" + "".join(f'{n} = "{v}"\n' for n, v in crates.items()))
    for place in (folder, needs):
        if not shutil.which("cargo") or not (place / "Cargo.toml").is_file():
            continue
        done = subprocess.run(["cargo", "fetch"], cwd=place, capture_output=True, text=True, env={
            **os.environ, "CARGO_HOME": str(home / "cargo"), "CARGO_TARGET_DIR": str(home / "target")})
        if done.returncode:
            raise JobError(f"the needed packages could not be downloaded:\n{done.stderr[-2500:]}")
    return home


def ask_agent(agent, model, prompt, copy, run, home, api_url=None):
    """Let an AI agent work in the copy. Returns the last thing it said.

    agent is "api" for the one in agent.py, which talks to the service at api_url, or the name
    of a program: "claude" or "codex". Shell commands run in a sandbox that can write only to
    the copy, `home` and temporary folders: sandbox.py, or for Codex its own, which also has no
    network. This covers what the agent does, not the builds and tests Bitloom runs afterwards.
    """
    chosen = ["--model", model] if model else []
    if agent != "codex":
        # What the agent may read: the project, and the files or folders the command names.
        # A folder that holds the user's whole home is left out.
        named = [(run.folder / word).resolve() for word in run.words] + ([run.stdin] if run.stdin else [])
        readable = [run.folder] + [p for p in named if p.exists() and not Path.home().is_relative_to(p)]
        inside = wrapper(copy, home, readable, PACKAGE)
        if not shutil.which("bwrap") or subprocess.run([*inside, "true"], capture_output=True).returncode:
            raise JobError("the sandbox for the agent could not start. It needs the package bubblewrap")
    if agent == "api":
        # OpenAI's own key is only ever sent to OpenAI.
        key = os.environ.get("BITLOOM_API_KEY") or (os.environ.get("OPENAI_API_KEY") if api_url.rstrip("/") == OPENAI else None)
        return use_own_agent(api_url, key, model, SYSTEM_PROMPT, prompt, inside)
    if agent == "claude":
        wrapped = [sys.executable, str(PACKAGE / "bitloom/sandbox.py"), *inside]
        hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": shlex.join(wrapped)}]}
        allowed = [f"Read(/{p}/**)" if p.is_dir() else f"Read(/{p})" for p in (*readable, PACKAGE)]
        # Only these tools, and none of the user's connected services. No settings are loaded: those
        # inside the copy could start programs outside the sandbox, and the user's own add
        # instructions and plugins that are not about this task. The user's login still works.
        # The work is not saved as a session, so it does not fill up the user's list of them.
        command = ["claude", "-p", *chosen, "--settings", json.dumps({"hooks": {"PreToolUse": [hook]}}),
                   "--tools", "Bash,Read,Edit,Write,Glob,Grep", "--strict-mcp-config", "--setting-sources", "",
                   "--system-prompt", SYSTEM_PROMPT, "--disable-slash-commands", "--no-session-persistence",
                   "--permission-mode", "acceptEdits", "--allowedTools", *allowed]
    else:
        command = ["codex", "exec", "--ephemeral", *chosen, "--sandbox", "workspace-write", "--add-dir", str(home), "-"]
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


def tampered(copy, settings):
    """Whether the agent touched git itself: changed the copy's git settings, or made another
    repository inside it. Either could hide changes, or run a program outside the sandbox."""
    if (copy / ".git/config").read_bytes() != settings:
        return True
    return any(".git" in folders + files for place, folders, files in os.walk(copy)
               if Path(place) != copy and ".git" not in Path(place).relative_to(copy).parts)


def changed(copy, base):
    """The files the agent added or changed since `base`, staged in the copy."""
    return git(copy, "diff", "--cached", "--name-only", base).splitlines()


def engine_jobs(copy, base):
    """The engine jobs the agent wrote or changed: optimized/NAME/job.json, not inside an engine."""
    return [name for name in changed(copy, base) if Path(name).name == "job.json" and Path(name).parts[0] == "optimized"
            and "engines" not in Path(name).parts]


def inside(path, places):
    """Whether `path`, made absolute, is one of `places` or below one of them."""
    return any(Path(os.path.abspath(path)).is_relative_to(place) for place in places)


def plain_path(path, top):
    """Whether `path` lies inside `top` with no symbolic link anywhere on the way, so that
    reading or writing it outside the sandbox cannot be sent elsewhere by the agent."""
    absolute = Path(os.path.abspath(path))
    return absolute.is_relative_to(Path(os.path.realpath(top))) and os.path.realpath(absolute) == str(absolute)


def write_plain(path, data):
    """Write bytes to a file, refusing to follow a symbolic link at the last step. Callers
    check the folders on the way with plain_path() first."""
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(handle, "wb") as file:
        file.write(data)


def verify_engines(copy, run, work, log, budget=None):
    """Run every engine job the agent wrote, again, in the sandbox and with a fresh cache, so
    that nothing the agent left behind is reused. Each job's search must beat the original.
    Bitloom's own result is written to the job's "integrate" place, replacing the agent's
    file, and its report to optimized/NAME/evidence.json.

    Returns (list of (job file, integrate path, summary), None) or (None, reason to refuse).
    """
    found, budget = [], budget or VERIFY_BUDGET
    for name in engine_jobs(copy, git(copy, "rev-parse", "HEAD")):
        job_file = copy / name
        if not plain_path(job_file, copy):
            return None, f"{name}: refusing a job reached through a symbolic link"
        try:
            data = json.loads(job_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return None, f"{name} is not valid JSON: {exc}"
        target, sample = data.get("integrate"), data.get("sample")
        if not (isinstance(target, str) and isinstance(sample, str)):
            return None, f'{name} needs "integrate", the project file to write, and "sample", typical input'
        target_path = copy / target
        if (Path(target).is_absolute() or not plain_path(target_path, copy)
                or Path(target).parts[0] in ("optimized", ".git")):
            return None, f"{name}: integrate must be a project file inside the copy, outside optimized/, not a link"
        sample_path = Path(os.path.abspath(job_file.parent / sample))
        if not inside(sample_path, [copy, run.folder]) or not sample_path.exists():
            return None, f"{name}: the sample must exist inside the project"
        fresh = work / f"verify{len(found)}"
        (fresh / "home").mkdir(parents=True)
        inside_sandbox = wrapper(copy, fresh / "home", [run.folder], PACKAGE)
        done = subprocess.run([*inside_sandbox, "python3", "-m", "bitloom", "build", str(job_file), "--sample",
                               str(sample_path), "--out", str(target_path), "--budget", str(budget), "--cache",
                               str(fresh / "home" / "cache")], capture_output=True, text=True, timeout=3600)
        if done.returncode:
            return None, f"Bitloom's own run of {name} failed:\n{(done.stdout + done.stderr)[-1500:]}"
        try:
            report = json.loads(done.stdout)
        except ValueError:
            return None, f"Bitloom's own run of {name} gave no report"
        if report["keep_original"]:
            return None, f"in Bitloom's own run of {name}, no engine version beat the original code"
        evidence = job_file.parent / "evidence.json"
        if not plain_path(evidence, copy):
            return None, f"{name}: refusing to write evidence through a symbolic link"
        write_plain(evidence, (json.dumps({"job": name, "written_to": target, "budget": budget, "report": report},
                                          indent=2) + "\n").encode())
        engine = report.get("engine")
        detail = report["engines"][engine] if "engines" in report else report
        speeds = ", ".join(f"{k} {v} GB/s" for k, v in detail["gigabytes_per_second"].items())
        summary = (f"Engine {engine} ({detail['versions_tried']} versions searched beside {detail['baselines']} "
                   f"baselines) chose {detail['chosen']}: {speeds}")
        log(f"{name}: {summary}")
        found.append((job_file, target, summary, engine if "engines" in report else None))
    if not found:
        return None, "no engine job was run: every change must come from an engine (optimized/NAME/job.json)"
    return found, None


def attribution(project, copy, after, expected, jobs, work, check_memory=False):
    """Check that the engines, not other edits, made the program faster. Builds the program
    with each job's engine writing its plainest version into the same place, and compares it
    with the program as changed. Returns None, or the reason the gain is not the engines'."""
    run, kept = project.run, {}
    try:
        for job_file, target, _, engine in jobs:
            if not plain_path(copy / target, copy):
                return f"{target} became a symbolic link"
            kept[target] = (copy / target).read_bytes()
            plain = wrapper(copy, work / "verify0" / "home", [run.folder], PACKAGE)
            done = subprocess.run([*plain, "python3", "-m", "bitloom", "emit", str(job_file), "--out", str(copy / target),
                                   *(["--engine", engine] if engine else [])], capture_output=True, text=True)
            if done.returncode:
                return f"the engine's plainest version could not be written:\n{done.stderr[-1000:]}"
        place = work / "plain"
        try:
            project.build(copy, place)
        except JobError as exc:
            return f"the program does not build with the engine's plainest version: {exc}"
        if run.once(project.program(place))[1:] != expected:
            return "the program's output changes with the engine's plainest version"
        plain_time, engine_time, won = compare(run, project.program(place), project.program(after))
        if engine_time > plain_time * FASTER or won < 0.75:
            return (f"the engine's choice is not clearly faster than its plainest version in the program: "
                    f"{plain_time * 1000:.0f} ms with the plainest, {engine_time * 1000:.0f} ms with the choice")
        return None
    finally:
        for target, content in kept.items():
            if plain_path(copy / target, copy):  # the build could have swapped in a link
                write_plain(copy / target, content)


def decision(copy, base):
    """The agent's record of which path it took, from the decision.json files it added or
    changed since `base`. Returns (summary text, None) or (None, reason it is missing or wrong)."""
    changed = [name for name in git(copy, "diff", "--cached", "--name-only", base).splitlines()
               if Path(name).name == "decision.json" and Path(name).parts[0] == "optimized"]
    if not changed:
        return None, "no engine decision was recorded in optimized/NAME/decision.json"
    lines = []
    for name in changed:
        try:
            record = json.loads((copy / name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return None, f"{name} is not valid JSON: {exc}"
        if not isinstance(record, dict) or record.get("path") not in ("A", "B") or not record.get("reason"):
            return None, f"{name} needs a path of A or B, and a reason. Hand-written rewrites are not accepted"
        considered = ", ".join(map(str, record.get("engines_considered") or [])) or "none"
        lines.append(f"Path {record['path']} for {record.get('function', '?')} (engines considered: {considered}): "
                     f"{record['reason']}")
    return "\n".join(lines), None


def judge_change(project, copy, before, after, expected, base, check_memory):
    """Decide whether the agent's change may stay. `before` and `after` are build folders.
    Returns (None, times) or (the reason not, None)."""
    run = project.run
    old_tests = [name for name in git(copy, "diff", "--name-only", "--no-renames", "--diff-filter=MD",
                                      base).splitlines() if {"test", "tests"} & set(Path(name).parts)]
    if old_tests:
        return f"it changed existing tests: {', '.join(old_tests)}", None
    try:
        project.build(copy, after)
    except JobError as exc:
        return str(exc), None
    if run.once(project.program(after))[1:] != expected:
        return "the program's output changed", None
    problem = project.test(copy, after)
    if problem:
        return f"the tests fail:\n{problem}", None
    if check_memory:
        problem = memory_problem(project, copy, after.parent / "checked", expected)
        if problem:
            return f"it fails with checks for memory errors switched on:\n{problem}", None
    before, after, won = compare(run, project.program(before), project.program(after))
    if after > before * FASTER or won < 0.75:
        return f"it is not clearly faster: {before * 1000:.0f} ms before, {after * 1000:.0f} ms after", None
    return None, (before, after)


def prepare(folder, command, stdin, build=None, test=None):
    """Check the project and the command. Returns (top folder of the git checkout, project)."""
    folder = Path(folder).resolve()
    words = shlex.split(command)
    if not words or words[0].startswith("/"):
        raise JobError("--run must start with the program as the project builds it, not one installed elsewhere")
    if stdin and not stdin.is_file():
        raise JobError(f"{stdin} is not a file")
    top = Path(git(folder, "rev-parse", "--show-toplevel"))
    run = Run(words[0], words[1:], folder, stdin.resolve() if stdin else None)
    return top, choose(run, folder.relative_to(top), folder, build, test)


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


def show_profile(folder, command, stdin, build, work):
    """Print where a project's program spends its time, changing nothing."""
    top, project = prepare(folder, command, stdin, build)
    # Built from the project as it is now, with the build files kept elsewhere.
    print(profiler.table(find_slow(project, top, work / "profiled")))


def optimize(folder, command, stdin, build, test, agent, model, rounds, work, log, api_url=None):
    """The whole process. Prints a report and leaves accepted changes on a new branch."""
    top, project = prepare(folder, command, stdin, build, test)
    run, copy = project.run, make_copy(top, work)
    log("Building the project and running its tests as they are")
    first = before = work / "version0"
    project.build(copy, first)
    _, *expected = run.once(project.program(first))
    expected = tuple(expected)
    if run.once(project.program(first))[1:] != expected:
        raise JobError("the program prints something different each time, so changes could not be checked. "
                       "Choose a command whose output is always the same")
    problem = project.test(copy, first)
    if problem:
        raise JobError(f"the tests fail before any change was made:\n{problem}")
    check_memory = False
    if project.can_check:
        # Keep files that a build makes out of the changes, should the agent build in the copy.
        with (copy / ".git/info/exclude").open("a") as ignored:
            ignored.writelines(f"/{name}\n" for name in project.leftovers(first))
        problem = memory_problem(project, copy, work / "checked", expected)
        check_memory = problem is None
        if problem:
            log("Changes will not be checked for memory errors, because the project as it is does not "
                f"pass that check:\n{problem[-800:]}")
        if not project.test_command:
            log("No --test command was given, so changes are judged by the program's output alone")

    home, settings = agent_home(copy / project.inside, work), (copy / ".git/config").read_bytes()
    taken = git(top, "branch", "--list", "--format=%(refname:short)", "bitloom/*").splitlines()
    branch = next(b for b in (f"bitloom/optimize-{n}" for n in range(1, 10000)) if b not in taken)
    skill, notes, accepted = (PACKAGE / "skills/bitloom/SKILL.md").read_text(), "", []
    stopped = f"all {rounds} rounds were used"
    for number in range(1, rounds + 1):
        found = find_slow(project, copy, work / "profiled")
        log(f"Round {number}. Where the time goes:\n{profiler.table(found)}")
        if found.functions[0]["own"] < LEAST_SHARE:
            stopped = f"no function uses {LEAST_SHARE:.0%} of the time"
            break
        base = git(copy, "rev-parse", "HEAD")
        log(f"{model or agent} is working on it. This can take many minutes")
        said = ask_agent(agent, model, PROMPT.format(
            language=project.language, rules=project.rules(), command=command, folder=run.folder,
            table=profiler.table(found), slowest=profiler.slowest(found), notes=notes, skill=skill,
            stdin=f", with {run.stdin} as its input" if run.stdin else ""), copy, run, home, api_url)
        log(said)
        if tampered(copy, settings):
            stopped = "the agent changed git's own files, so its work was thrown away"
            break
        git(copy, "reset", "--quiet", "--soft", base)  # in case the agent committed anyway
        git(copy, "add", "--all")
        # The agent's notes about its choice do not count as a change to the program.
        notes_only = {"decision.json", "function.json", "evidence.json"}
        if all(Path(name).parts[0] == "optimized" and Path(name).name in notes_only
               for name in git(copy, "diff", "--cached", "--name-only").splitlines()):
            stopped = "the agent found nothing worth changing"
            chosen_path, _ = decision(copy, base)
            if chosen_path:
                log(chosen_path)
            break
        chosen_path, missing = decision(copy, base)
        if missing:
            stopped = f"the last change was thrown away because {missing}"
            break
        log(chosen_path)
        log("Running the agent's engine jobs again, in the sandbox, with a fresh cache")
        jobs, missing = verify_engines(copy, run, work / f"round{number}", log)
        if missing:
            stopped = f"the last change was thrown away because {missing}"
            break
        git(copy, "add", "--all")  # Bitloom's own generated files and evidence
        log("Checking the change: output, tests, then speed")
        reason, times = judge_change(project, copy, before, work / f"version{number}", expected, base, check_memory)
        if not reason:
            log("Checking that the engines made the difference: the program with their plainest versions")
            reason = attribution(project, copy, work / f"version{number}", expected, jobs, work / f"round{number}")
        if reason:
            stopped = f"the last change was thrown away because {reason}"
            break
        chosen_path += "\n" + "\n".join(summary for _, _, summary, _ in jobs)
        result = f"{times[0] * 1000:.1f} ms before, {times[1] * 1000:.1f} ms after"
        git(copy, "commit", "--quiet", "--no-verify", "-m",
            f"Speed up {Path(run.program).name}: {times[0] / times[1]:.1f}x faster\n\n{result}, for: {command}\n\n"
            f"{chosen_path}\n\n{said}")
        git(top, "fetch", "--quiet", "--no-tags", str(copy), f"+HEAD:refs/heads/{branch}")
        accepted.append(result)
        log(f"Kept: {result}")
        notes = f"\n{len(accepted)} earlier change(s) were kept. `git log` describes them.\n"
        before = work / f"version{number}"  # what the next change has to beat

    print(f"Stopped because {stopped}.")
    if not accepted:
        print("Nothing was changed.")
        return
    tested = "the tests pass" if getattr(project, "test_command", True) else "there were no tests to run"
    memory = " No memory errors were found." if check_memory else ""
    before, after, _ = compare(run, project.program(first), project.program(before))
    print(f"{command}\n  before: {before * 1000:.1f} ms\n  after:  {after * 1000:.1f} ms "
          f"({before / after:.1f}x faster)\n  Output is identical for this command, and {tested}.{memory}\n"
          f"The changes are on the branch {branch}. Review them before merging:\n  git diff HEAD...{branch}")

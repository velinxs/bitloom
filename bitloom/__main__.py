"""Command line: list and choose engines, check or build one job, or profile or optimize a whole project."""

import argparse
import grp
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import pwd
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import judge, optimize, registry, selector
from .engines import JobError
from .job import load_all

EXTENSIONS = {"rust": (".rs",), "c": (".h",), "cpp": (".h", ".hh", ".hpp", ".hxx")}


def cpu_levels():
    """Which of the vector instruction sets this computer has, read from Linux."""
    try:
        words = set(Path("/proc/cpuinfo").read_text().split())
    except OSError:
        words = set()
    if platform.machine() != "x86_64" or not {"avx2", "popcnt", "bmi1", "bmi2"} <= words:
        return []
    return ["avx2"] + (["avx512"] if {"avx512f", "avx512bw"} <= words else [])


def others_can_write(details):
    """Whether someone other than this user or root could add files to a folder.

    Many Linux systems give each user a group of their own and let it write. That is
    accepted only when the group has the user's name and nobody else belongs to it.
    """
    if details.st_uid not in (0, os.getuid()) or details.st_mode & 0o002:
        return True
    if not details.st_mode & 0o020 or details.st_gid == 0:
        return False
    try:
        me, group = pwd.getpwuid(os.getuid()), grp.getgrgid(details.st_gid)
    except KeyError:
        return True
    return not (details.st_gid == me.pw_gid and group.gr_name == me.pw_name
                and set(group.gr_mem) <= {me.pw_name})


def private_folder():
    """The folder for saved results and build files: ~/.cache/bitloom, for this user only.

    Results are not kept beside the job, because a downloaded project could then bring its
    own "already checked" result. Builds do not run in /tmp, because Cargo obeys settings
    files in the folders above a project, and on a shared computer anyone can write to /tmp.
    """
    base = Path(os.environ.get("XDG_CACHE_HOME", ""))
    if not base.is_absolute():  # the standard says to ignore a relative path here
        base = Path.home() / ".cache"
    folder = base / "bitloom"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = folder.resolve()
    for place in (folder, *folder.parents):
        if others_can_write(place.stat()):
            raise JobError(f"{place} must not be writable by others, since builds run inside {folder}")
    return folder


def fingerprint(jobs, args, levels):
    """A short code that changes whenever anything that affects the result changes: the jobs
    and everything they read, the processor, the compilers, Bitloom itself and the sample."""
    model = [line for line in Path("/proc/cpuinfo").read_text().splitlines() if "model name" in line][:1]
    parts = [job.source + job.language.encode() for job in jobs]
    parts += [repr((args.budget, args.seed, levels, model)).encode(),
              subprocess.check_output(["rustc", "--version", "--verbose"])]
    if any(job.language == "cpp" for job in jobs):
        parts.append(subprocess.check_output(["c++", "--version"]))
    if any(job.language == "c" for job in jobs):
        parts.append(subprocess.check_output(["cc", "--version"]))
    parts += [p.read_bytes() for p in sorted(Path(__file__).parent.rglob("*")) if p.suffix in (".py", ".rs", ".json")]
    parts += judge.read_sample(args.sample)
    return sha256(b"".join(sha256(p).digest() for p in parts)).hexdigest()[:16]


def place(path, text):
    """Write a file under a temporary name, then rename it, so no half-written file is left."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def recipe_key(job):
    """Names a job's behaviour and engine, but not the computer: recipes that won under this
    key may be tried again elsewhere, and are then judged again."""
    version = job.engine.manifest.get("version", "")
    return sha256(job.source + f"{job.engine_name} {version} {job.language}".encode()).hexdigest()[:16]


def remembered(cache, job):
    """Recipes that won this job before, newest first, from the cache's recipes.jsonl."""
    found, key = [], recipe_key(job)
    try:
        lines = (cache / "recipes.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("key") == key and isinstance(entry.get("recipe"), dict) and entry["recipe"] not in found:
            found.append(entry["recipe"])
    return found[:4]


def build(jobs, args, work, levels, cpu, log):
    """Search with each engine, let several race, or reuse an earlier result for exactly the
    same jobs on this computer. Then write the file in the job's language."""
    language = jobs[0].language
    if args.out.suffix not in EXTENSIONS[language]:
        raise JobError(f"for {language}, --out must end in one of {', '.join(EXTENSIONS[language])}")
    saved = args.cache / fingerprint(jobs, args, levels)
    if (saved / "report.json").exists():
        log("Nothing changed since an earlier build, reusing its result")
    else:
        results = []
        for job in jobs:
            log(f"Searching with the engine {job.engine_name}")
            (work / job.engine_name).mkdir()
            results.append(judge.search(job, work / job.engine_name, args.sample, args.budget, args.seed, cpu, log,
                                        remembered(args.cache, job)))
        winner = None if results[0][1]["keep_original"] else 0
        report = results[0][1]
        if len(jobs) > 1:
            racing = [i for i, (_, r) in enumerate(results) if not r["keep_original"]]
            pick, race = judge.contest([(jobs[i], results[i][0]) for i in racing], work, args.sample, args.seed, cpu, log)
            winner = None if pick is None else racing[pick]
            report = {"keep_original": winner is None, "engine": None if winner is None else jobs[winner].engine_name,
                      "engines": {job.engine_name: r for job, (_, r) in zip(jobs, results)}, **race}
        if winner is not None:
            job, recipe = jobs[winner], results[winner][0]
            place(saved / "module", finished(job, recipe, f"selected: {results[winner][1]['chosen']}"))
        place(saved / "report.json", json.dumps(report, indent=2) + "\n")
        with (args.cache / "history.jsonl").open("a", encoding="utf-8") as history:
            # One line per finished search, so later jobs can see what worked before.
            for job, (recipe, result) in zip(jobs, results):
                history.write(json.dumps({"job": job.name, **result}) + "\n")
        with (args.cache / "recipes.jsonl").open("a", encoding="utf-8") as kept:
            # Recipes that won, apart from this computer's timings, for other computers to try first.
            for job, (recipe, result) in zip(jobs, results):
                if result["chosen_by_search"]:
                    kept.write(json.dumps({"key": recipe_key(job), "engine": job.engine_name, "recipe": recipe}) + "\n")
    report = json.loads((saved / "report.json").read_text())
    if report["keep_original"]:
        log(f"Nothing beat the original code. Keep it. {args.out} was not written")
    else:
        place(args.out, (saved / "module").read_text(encoding="utf-8"))
    print(json.dumps(report, indent=2))


def finished(job, recipe, why):
    """The file an application uses: one recipe written in the job's language, with notes on
    top. C and C++ names start with, or sit in a namespace called, bitloom_JOBNAME."""
    notes = [f"Generated by Bitloom for the job {job.name}. Do not edit by hand.", f"Engine {job.engine_name}, {why}."]
    name = "bitloom_" + job.name.replace("-", "_").replace(".", "_")
    text = job.engine.emit(recipe, job.language, notes, *((name,) if job.language != "rust" else ()))
    needs = [f'{n} = "{v}"' for n, v in job.engine.crates.items() if n.replace("-", "_") in text]
    if needs and job.language == "rust":
        text = f"// Needs these packages in Cargo.toml: {', '.join(needs)}\n" + text
    return text


def emit_plain(jobs, engine, out):
    """Write the engine's plainest version (its first ordinary recipe) to `out`, without any
    search. `bitloom optimize` uses it to see how much of a gain the search itself brought."""
    chosen = [job for job in jobs if job.engine_name == engine] if engine else jobs
    if len(chosen) != 1:
        raise JobError("name one of the job's engines with --engine")
    job = chosen[0]
    place(out, finished(job, job.engine.ordinary()[0], "its plainest version, for comparison"))


def new_engine(name, into):
    """Copy the engine template to into/name and give the copy its name. Returns its folder."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name):
        raise JobError("an engine's name is lowercase letters, digits and _, starting with a letter")
    target = into / name
    if target.exists():
        raise JobError(f"{target} already exists")
    shutil.copytree(registry.BUILT_IN / "_template", target, ignore=shutil.ignore_patterns("__pycache__"))
    for file, old, new in (("manifest.json", '"_template"', f'"{name}"'), ("ENGINE.md", "# Engine: _template", f"# Engine: {name}"),
                           ("examples/job.json", '"_template"', f'"{name}"')):
        path = target / file
        path.write_text(path.read_text().replace(old, new))
    return target


def list_engines(folders):
    """Print each engine found: name, version, where it is, languages and what it does."""
    found, problems = registry.discover(folders)
    for name, entry in sorted(found.items()):
        m = entry.manifest
        print(f"{name} {m['version']} ({'built in' if entry.built_in else entry.folder})\n"
              f"  {m['description']}\n  languages: {', '.join(m['languages'])}; operations: {', '.join(m['operations'])}; "
              f"input: {', '.join(m['input_types'])}; output: {', '.join(m['output_types'])}\n"
              f"  requires: {json.dumps(m['requires'])}; guide: {entry.folder / 'ENGINE.md'}")
    for problem in problems:
        print(f"skipped: {problem}")


def main():
    parser = argparse.ArgumentParser(prog="bitloom", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action, about in (("engines", "list the engines that are available"),
                          ("select", "say which engines fit a function description"),
                          ("new-engine", "start a new engine from the template")):
        command = commands.add_parser(action, help=about)
        if action == "select":
            command.add_argument("description", type=Path, help="the function description, a JSON file")
        if action == "new-engine":
            command.add_argument("name")
            command.add_argument("--into", type=Path, default=registry.LOCAL, help="normally optimized/engines")
        else:
            command.add_argument("--engines", type=Path, action="append", default=[],
                                 help="another folder of engines; optimized/engines is used when it exists")
    for action in ("check", "build", "emit"):
        command = commands.add_parser(action)
        command.add_argument("job", type=Path)
        if action == "emit":
            command.add_argument("--out", type=Path, required=True, help="where to write the engine's plainest version")
            command.add_argument("--engine", help="which engine, when the job names several")
        if action == "build":
            command.add_argument("--sample", type=Path, required=True,
                                 help="a file or folder of typical input")
            command.add_argument("--out", type=Path, required=True,
                                 help="the file to write: .rs for Rust, .h or .hpp for C++")
            command.add_argument("--budget", type=int, default=128,
                                 help="how many of each engine's versions to try, beyond the ordinary ones")
            command.add_argument("--seed", type=int, default=1)
            command.add_argument("--cache", type=Path,
                                 help="where results are kept: ~/.cache/bitloom, or "
                                      "$XDG_CACHE_HOME/bitloom when that variable is an absolute path. "
                                      "Only use a folder whose contents you trust")
    for action in ("profile", "optimize"):
        command = commands.add_parser(action)
        command.add_argument("project", type=Path, help="a Rust, C or C++ project inside a git checkout")
        command.add_argument("--run", required=True, metavar="COMMAND",
                             help="typical use, starting with the program: \"mytool input.txt\". For "
                                  "C and C++ give its path: \"build/mytool input.txt\". It runs many times, from the project folder")
        command.add_argument("--stdin", type=Path, help="a file to feed the program")
        command.add_argument("--build", metavar="COMMAND", help="how to build a C or C++ project, from its folder. "
                             "Worked out for CMake and Make when left out")
        if action == "optimize":
            command.add_argument("--test", metavar="COMMAND", help="how to test a C or C++ project, after a build")
            command.add_argument("--agent", choices=("api", "claude", "codex"),
                                 help="api is Bitloom's own agent, and is used when --api-url is given. "
                                      "claude and codex are programs you have installed. Normally claude")
            command.add_argument("--model", help="the name of the AI model to use")
            command.add_argument("--api-url", metavar="URL", help="use any service with OpenAI's chat format, such as "
                                 "http://localhost:11434/v1 for Ollama. Needs --model. A key goes in the environment "
                                 "variable BITLOOM_API_KEY. --agent api without a URL means OpenAI")
            command.add_argument("--rounds", type=int, default=3, help="how many changes to try, at most")
    args = parser.parse_args()
    if args.action == "optimize":
        args.agent = args.agent or ("api" if args.api_url else "claude")
        if args.api_url and args.agent != "api":
            parser.error("--api-url is for --agent api")
        if args.agent == "api":
            args.api_url = args.api_url or optimize.OPENAI
            if not args.model:
                parser.error("--agent api needs --model, the name of a model the service offers")

    def log(text):
        print(text, file=sys.stderr, flush=True)

    try:
        if args.action in ("engines", "select"):
            folders = [*args.engines, *registry.default_folders()]
            if args.action == "engines":
                list_engines(folders)
            else:
                print(json.dumps(selector.select(selector.read_description(args.description), folders), indent=2))
            return
        if args.action == "new-engine":
            print(f"Made {new_engine(args.name, args.into)}. Read its ENGINE.md, then change engine.py, generators/, "
                  "manifest.json and examples/")
            return
        private = private_folder()
        if args.action in ("profile", "optimize"):
            with TemporaryDirectory(prefix="project-", dir=private) as temp:
                if args.action == "profile":
                    optimize.show_profile(args.project, args.run, args.stdin, args.build, Path(temp))
                else:
                    optimize.optimize(args.project, args.run, args.stdin, args.build, args.test, args.agent,
                                      args.model, args.rounds, Path(temp), log, args.api_url)
            return
        if args.action == "build" and args.cache is None:
            args.cache = private
        levels = cpu_levels()
        jobs = load_all(args.job, levels)
        cpu = max(os.sched_getaffinity(0))
        with TemporaryDirectory(prefix="build-", dir=private) as temp:
            if args.action == "emit":
                emit_plain(jobs, args.engine, args.out)
            elif args.action == "check":
                for job in jobs:
                    (Path(temp) / job.engine_name).mkdir()
                    judge.check_job(job, Path(temp) / job.engine_name, cpu)
                    against = "the original code" if job.original is not None else "the plain version"
                    print(f"{job.engine_name}: the settings, {len(job.examples)} examples and {against} agree, "
                          f"in {job.language}")
            else:
                build(jobs, args, Path(temp), levels, cpu, log)
    except (JobError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"bitloom: {exc}\n")


if __name__ == "__main__":
    main()

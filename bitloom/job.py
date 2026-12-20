"""Read a job file: what is wanted, which engine or engines to use, and what counts as correct.

A job names one engine with "engine" and "settings", or several with "engines": a list of
{"engine", "settings", "original"}. Several engines compete with equal budgets against the
same behaviour, each through its own small bridge file to the same original code.
"language" is "rust" (the default), "c" or "cpp", the language of the code to produce.
"""

from dataclasses import dataclass
import json
from pathlib import Path
import re

from .engines import Engine, JobError, find

FIELDS = {"name", "request", "assumptions"}
# sample and integrate are read by `bitloom optimize`: the typical input, and the project
# file the generated code goes into.
OPTIONAL = {"engine", "settings", "engines", "examples", "original", "native", "language", "sample", "integrate"}


@dataclass
class Job:
    name: str
    engine: Engine
    examples: list        # pairs: input bytes, expected Answer as text
    original: str | None  # Rust holding the code being replaced, if there is any
    source: bytes         # everything that was read, used to recognise a repeat build
    native: list          # C or C++ files that the original code calls
    language: str = "rust"  # what the versions are written in, and the finished file
    engine_name: str = ""   # the engine's name, for reports and the saved recipes


def load_all(path, levels):
    """Read a job and return one Job per engine it names. Raises JobError saying what to fix."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise JobError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not FIELDS <= set(data) <= FIELDS | OPTIONAL:
        raise JobError(f"the job needs {sorted(FIELDS)}, and may have {sorted(OPTIONAL)}")
    if ("engines" in data) == ("engine" in data) or ("engine" in data) != ("settings" in data):
        raise JobError('give "engine" with "settings", or "engines" as a list, not both')
    if "engine" in data:
        return [load_one(path, data, levels)]
    entries = data["engines"]
    if (not isinstance(entries, list) or len(entries) < 2 or "original" in data
            or not all(isinstance(e, dict) and set(e) == {"engine", "settings", "original"} for e in entries)):
        raise JobError('"engines" lists two or more of {"engine", "settings", "original"}, each with its own '
                       "bridge to the original code, which is then not given at the top")
    if len({e["engine"] for e in entries}) != len(entries):
        raise JobError("each engine may appear only once in a contest")
    shared = {k: v for k, v in data.items() if k != "engines"}
    return [load_one(path, {**shared, **entry}, levels) for entry in entries]


def load(path, levels):
    """Read a job that names one engine."""
    jobs = load_all(path, levels)
    if len(jobs) != 1:
        raise JobError("this job names several engines")
    return jobs[0]


def load_one(path, data, levels):
    """Read the part of a job for one engine. Raises JobError saying what to fix.

    Correct behaviour comes from the original code, from examples, or both. An engine
    that does not ship with Bitloom is trusted less, so it may only be used with original code.
    """
    # This name is copied into a comment in the generated Rust, so it must stay on one line.
    if not isinstance(data["name"], str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", data["name"]):
        raise JobError("the job's name may hold only letters, digits and . _ -")
    language = data.get("language", "rust")
    kind, custom = find(data["engine"], path.parent)
    if language not in kind.manifest["languages"]:
        raise JobError(f"the engine {data['engine']} writes {', '.join(kind.manifest['languages'])}, not {language}")
    kind.language = language  # read by engines whose ordinary versions differ between languages
    engine = kind(data["settings"], path.parent, levels)
    files = [path, *engine.files, *([custom] if custom else [])]
    original = None
    if "original" in data:
        files.append(path.parent / data["original"])
        original = files[-1].read_text(encoding="utf-8")
        if not re.search(r"\bpub fn original\b", original):
            raise JobError("the original file must contain: pub fn original(input: &[u8], answer: &mut Answer)")
    elif custom:
        raise JobError("an engine written for this job needs the original code to be judged against")
    # C or C++ being replaced. `original` then only passes the input on to it.
    native = [path.parent / name for name in data.get("native", [])]
    if native and original is None:
        raise JobError("native files are called from the original file, so that is needed too")
    if any(f.suffix not in (".c", ".cc", ".cpp", ".cxx") for f in native):
        raise JobError("native files must be C or C++ source files")
    files += native
    examples = [engine.example(e) for e in data.get("examples", [])]
    if original is None and len(examples) < 2:
        raise JobError("without original code, give at least two examples")
    return Job(data["name"], engine, examples, original, b"".join(f.read_bytes() for f in files), native,
               language, data["engine"])

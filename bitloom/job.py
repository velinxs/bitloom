"""Read a job file: what is wanted, which engine to use, and what counts as correct."""

from dataclasses import dataclass
import json
from pathlib import Path
import re

from .engines import Engine, JobError, find

FIELDS = {"name", "request", "assumptions", "engine", "settings"}


@dataclass
class Job:
    name: str
    engine: Engine
    examples: list        # pairs: input bytes, expected Answer as text
    original: str | None  # Rust holding the code being replaced, if there is any
    source: bytes         # everything that was read, used to recognise a repeat build
    native: list          # C or C++ files that the original code calls


def load(path, levels):
    """Read a job. Raises JobError saying what to fix.

    Correct behaviour comes from the original code, from examples, or both. An engine
    written for one job is trusted less, so it may only be used with original code.
    """
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise JobError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not FIELDS <= set(data) <= FIELDS | {"examples", "original", "native"}:
        raise JobError(f"the job needs {sorted(FIELDS)}, and may have examples, original and native")
    # This name is copied into a comment in the generated Rust, so it must stay on one line.
    if not isinstance(data["name"], str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", data["name"]):
        raise JobError("the job's name may hold only letters, digits and . _ -")
    kind, custom = find(data["engine"], path.parent)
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
    return Job(data["name"], engine, examples, original, b"".join(f.read_bytes() for f in files), native)

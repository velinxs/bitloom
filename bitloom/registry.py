"""Find the engines that exist, by reading their manifest files.

An engine is a folder holding manifest.json (what it can do), ENGINE.md (how to use it)
and engine.py (its code). Built-in engines live in bitloom/engines/. Engines made for one
project live in that project's folder, normally optimized/engines/, and are found when
that folder is given.

Discovery reads JSON only. An engine's code is imported by load(), after it was chosen.
"""

from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
import re
import sys
from types import ModuleType

from .engines import Engine, JobError

BUILT_IN = Path(__file__).with_name("engines")
LOCAL = Path("optimized/engines")  # where an agent puts engines it made for one project
LANGUAGES = {"rust", "c", "cpp"}

# Each field of a manifest, the kind of value it holds, and for lists, the kind of item.
FIELDS = {"name": str, "version": str, "description": str, "languages": list, "operations": list,
          "input_types": list, "output_types": list, "requires": dict, "architectures": list,
          "optional_cpu_features": list, "scalar_fallback": bool, "supports_streaming": bool,
          "supports_mutable_input": bool, "preserves_order": bool, "strategies": list,
          "min_useful_input_bytes": int}


@dataclass
class Found:
    """One engine that was found: its manifest, its folder, and whether it ships with Bitloom."""
    manifest: dict
    folder: Path
    built_in: bool


def check_manifest(manifest, folder):
    """Return the problems with one manifest, as sentences. An empty list means none."""
    if not isinstance(manifest, dict):
        return ["it is not a JSON object"]
    problems = [f"{key} is missing" for key in FIELDS if key not in manifest]
    problems += [f"{key} is not known" for key in manifest if key not in FIELDS]
    for key, kind in FIELDS.items():
        value = manifest.get(key)
        if key not in manifest:
            continue
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            problems.append(f"{key} must be a {kind.__name__}")
        elif kind is list and not all(isinstance(item, str) for item in value):
            problems.append(f"{key} must list words")
    if problems:
        return problems
    if manifest["name"] != folder.name or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", manifest["name"]):
        problems.append("name must be the folder's name, in lowercase letters, digits and _")
    if not re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"]):
        problems.append("version must look like 1.0.0")
    if not manifest["languages"] or not set(manifest["languages"]) <= LANGUAGES:
        problems.append(f"languages must be some of {sorted(LANGUAGES)}")
    if not all(isinstance(v, bool) for v in manifest["requires"].values()):
        problems.append("requires must map each property to true or false")
    if not (folder / "engine.py").is_file():
        problems.append("engine.py is missing")
    return problems


def discover(folders=()):
    """Find every engine. Returns ({name: Found}, [problem sentences]).

    Built-in engines come first. An engine in one of `folders` may not take a built-in
    engine's name. Folders whose names start with _ (such as the template) are skipped.
    """
    found, problems = {}, []
    places = [(BUILT_IN, True)] + [(Path(f), False) for f in folders]
    for place, built_in in places:
        for path in sorted(place.glob("*/manifest.json")):
            folder = path.parent
            if folder.name.startswith("_"):
                continue
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                problems.append(f"{path}: cannot be read: {exc}")
                continue
            wrong = check_manifest(manifest, folder)
            if wrong:
                problems.append(f"{path}: " + "; ".join(wrong))
            elif manifest["name"] in found:
                problems.append(f"{path}: an engine named {manifest['name']} already exists")
            else:
                found[manifest["name"]] = Found(manifest, folder, built_in)
    return found, problems


def default_folders():
    """The project-local engine folder, if the current folder has one."""
    return [LOCAL] if LOCAL.is_dir() else []


def load(entry):
    """Import a found engine's code and return its Engine class."""
    if entry.built_in:
        module = import_module(f"bitloom.engines.{entry.folder.name}.engine")
    else:
        # The folder becomes a package of its own, so that engine.py can import its
        # generators with "from .generators import rust".
        package = f"bitloom_local_engine_{entry.folder.name}"
        if package not in sys.modules:
            holder = ModuleType(package)
            holder.__path__ = [str(entry.folder)]
            sys.modules[package] = holder
        module = import_module(f"{package}.engine")
    kind = getattr(module, "Engine", None)
    if not (isinstance(kind, type) and issubclass(kind, Engine)):
        raise JobError(f"{entry.folder / 'engine.py'} must define a class Engine based on bitloom.engines.Engine")
    kind.manifest = entry.manifest
    return kind


def find(name, folders=()):
    """The engine with this name: (Engine class, its Found record). Raises JobError if none."""
    found, problems = discover(folders)
    if name not in found:
        hint = f" Problems seen: {'; '.join(problems)}" if problems else ""
        raise JobError(f"there is no engine named {name}. Known: {', '.join(sorted(found))}.{hint}")
    return load(found[name]), found[name]

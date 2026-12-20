"""Decide which engines can take on a function, from its description and the manifests.

The agent describes the function in a small JSON file, the "function description":

    {"name": "count_lines", "operation": "byte_count", "input_type": "byte_buffer",
     "output_type": "count", "language": "cpp",
     "properties": {"pure": true, "deterministic": true, "floating_point": false,
                    "depends_on_neighbours": false},
     "needs_streaming": false, "mutates_input": false, "order_matters": true,
     "share_of_runtime": 0.31, "typical_input_bytes": 65536}

Every engine is held against five tests. The first four are hard rules: failing one
excludes the engine, however fast it might be. The fifth only ranks those that remain.

  semantic     the engine lists the operation, and the function has every property the
               engine requires
  data         it takes the input type and gives the output type, and can work on pieces,
               change its input or keep order if the function needs that
  hardware     it runs on this processor, with its vector instructions or without them
  correctness  it can write the language the project uses
  performance  how much time there is to save, and whether inputs are large enough to gain

The same description always gives the same answer. No engine code is run.
"""

import json
import platform
from pathlib import Path

from .engines import JobError
from .registry import discover

KEYS = {"name": str, "operation": str, "input_type": str, "output_type": str, "language": str,
        "properties": dict, "needs_streaming": bool, "mutates_input": bool, "order_matters": bool,
        "share_of_runtime": (int, float), "typical_input_bytes": int}
WORTH = 0.10  # below this share of the run time, no change is worth the risk


def read_description(path):
    """Read and check a function description. Raises JobError saying what is wrong."""
    try:
        spec = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JobError(f"{path} cannot be read as JSON: {exc}") from None
    if not isinstance(spec, dict):
        raise JobError("the function description must be a JSON object")
    missing = [key for key in KEYS if key not in spec]
    unknown = [key for key in spec if key not in KEYS]
    wrong = [key for key, kind in KEYS.items() if key in spec and
             (not isinstance(spec[key], kind) or (kind is not bool and isinstance(spec[key], bool)))]
    if missing or unknown or wrong:
        raise JobError(f"the function description has missing {missing}, unknown {unknown}, wrongly typed {wrong}")
    if spec["language"] not in ("rust", "c", "cpp"):
        raise JobError("language must be rust, c or cpp")
    return spec


def machine():
    """This computer's processor: its architecture and the vector features Bitloom uses."""
    try:
        words = set(Path("/proc/cpuinfo").read_text().split())
    except OSError:
        words = set()
    return {"architecture": platform.machine(), "cpu_features": sorted(words & {"avx2", "avx512f", "avx512bw"})}


def assess(manifest, spec, here):
    """Hold one engine against the five tests. Returns (passed, [failed reasons], [notes], score)."""
    failed, notes = [], []
    # Semantic: the computation and the facts it depends on.
    if spec["operation"] not in manifest["operations"]:
        failed.append(f"semantic: does not do {spec['operation']} (does {', '.join(manifest['operations'])})")
    for fact, needed in manifest["requires"].items():
        if spec["properties"].get(fact) is not needed:
            failed.append(f"semantic: needs {fact} to be {str(needed).lower()}, "
                          f"the function has {json.dumps(spec['properties'].get(fact, 'unknown'))}")
    # Data: what goes in and out, and how it is passed.
    if spec["input_type"] not in manifest["input_types"]:
        failed.append(f"data: does not take {spec['input_type']}")
    if spec["output_type"] not in manifest["output_types"]:
        failed.append(f"data: does not give {spec['output_type']}")
    for need, offer, words in (("needs_streaming", "supports_streaming", "work on pieces of a stream"),
                               ("mutates_input", "supports_mutable_input", "change its input"),
                               ("order_matters", "preserves_order", "keep results in order")):
        if spec[need] and not manifest[offer]:
            failed.append(f"data: cannot {words}")
    # Hardware: this processor.
    if here["architecture"] not in manifest["architectures"]:
        failed.append(f"hardware: not written for {here['architecture']}")
    usable = sorted(set(manifest["optional_cpu_features"]) & set(here["cpu_features"]))
    if manifest["optional_cpu_features"] and not usable:
        if manifest["scalar_fallback"]:
            notes.append("hardware: no vector instructions here, only its plain versions apply")
        else:
            failed.append("hardware: needs vector instructions this processor lacks")
    # Correctness: the language the result must be in. C can call C++ through C functions.
    language = "cpp" if spec["language"] == "c" else spec["language"]
    if language not in manifest["languages"]:
        failed.append(f"correctness: does not write {spec['language']} (writes {', '.join(manifest['languages'])})")
    # Performance: a ranking only.
    small = spec["typical_input_bytes"] < manifest["min_useful_input_bytes"]
    if small:
        notes.append(f"performance: inputs of {spec['typical_input_bytes']} bytes are below the "
                     f"{manifest['min_useful_input_bytes']} it needs to gain much")
    score = spec["share_of_runtime"] * (0.3 if small else 1.0) * (1.0 if usable else 0.5)
    return not failed, failed, notes, round(score, 4)


def select(spec, folders=(), here=None):
    """Assess every engine for one function. Returns a report as a dict, best engines first.

    path is "A" when an existing engine fits, otherwise "B or C": make a reusable engine
    from the template, or rewrite the function directly. The report says which and why.
    """
    here = here or machine()
    found, problems = discover(folders)
    engines = []
    for name, entry in sorted(found.items()):
        passed, failed, notes, score = assess(entry.manifest, spec, here)
        engines.append({"engine": name, "version": entry.manifest["version"], "compatible": passed,
                        "rejected_because": failed, "notes": notes, "score": score if passed else 0,
                        "built_in": entry.built_in})
    engines.sort(key=lambda e: (not e["compatible"], -e["score"], e["engine"]))
    fits = [e["engine"] for e in engines if e["compatible"]]
    if spec["share_of_runtime"] < WORTH:
        path, why = "none", (f"the function takes {spec['share_of_runtime']:.0%} of the run time, "
                             f"under {WORTH:.0%}: leave it")
    elif fits:
        path = "A"
        why = (f"{fits[0]} fits" if len(fits) == 1 else
               f"{len(fits)} engines fit ({', '.join(fits)}): let them compete with equal budgets")
    else:
        path, why = "B or C", ("no engine fits. Make a reusable engine from the template if this kind of "
                               "problem will come up again (B), otherwise rewrite the function directly (C)")
    # A word that no engine uses is probably a different word for one that some engine does:
    # it would exclude engines without anyone noticing, so it is reported with the known words.
    unknown = {}
    for key, field in (("operation", "operations"), ("input_type", "input_types"), ("output_type", "output_types")):
        known = sorted({word for entry in found.values() for word in entry.manifest[field]})
        if spec[key] not in known:
            unknown[key] = {"given": spec[key], "known": known}
    known_facts = sorted({fact for entry in found.values() for fact in entry.manifest["requires"]})
    missing = [fact for fact in known_facts if fact not in spec["properties"]]
    if unknown or missing:
        why += (". Check the description: " + "; ".join(f"no engine uses the {k} {v['given']!r}"
                                                       for k, v in unknown.items())
                + ("; " if unknown and missing else "") + (f"properties not stated: {', '.join(missing)}" if missing else ""))
    return {"function": spec["name"], "machine": here, "path": path, "why": why,
            "compatible": fits, "engines": engines, "unknown_words": unknown, "unstated_properties": missing,
            "manifest_problems": problems}

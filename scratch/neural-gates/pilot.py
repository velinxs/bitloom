"""Offline design search for the full-support phase benchmark. See PLAN.md."""

import ctypes as ct
from dataclasses import dataclass
import importlib.util
import json
from pathlib import Path
import platform
import random
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from neural_interference import CostModel, compile_plan, run_plan


def load(folder):
    spec = importlib.util.spec_from_file_location(folder, HERE.parent / folder / "benchmark.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wide = load("wide-gates")
gate = load("gate-comparison")
sliced = load("bitslice-comparison")
data = json.loads((ROOT / "interference_example.json").read_text())
width = data["n"]
linear = data["linear"]
circuits = [
    sorted(tuple(sorted(((x + offset) % width, (y + offset) % width)))
           for x, y in data["edges"])
    for offset in (0, 5, 17)
]
baseline = [compile_plan(width, edges, 1) for edges in circuits]
magnitude = 1 << (width // 2)


@dataclass
class Design:
    sources: list[str]
    features: list[float]


def design(rng, changes):
    sources = []
    lengths = []
    for edges, original in zip(circuits, baseline):
        # Reordering the pivot list changes the parity equations and their costs.
        if changes:
            order = [bit for x, y, _, _ in original[0] for bit in (x, y)]
            for _ in range(changes):
                i, j = rng.sample(range(width), 2)
                order[i], order[j] = order[j], order[i]
            priority = [order.index(i) for i in range(width)]
            plan = compile_plan(width, edges, 1, priority)
        else:
            plan = original
        if plan[1]:
            raise ValueError("A sign bit alone cannot represent a zero result")
        source, count, products = gate.gate_source(width, plan, linear)
        scalar = sliced.bitsliced_source(source, magnitude)
        terms = re.findall(r"let p\d+ = ([^;]+);", scalar)
        if len(terms) != count or products != width // 2:
            raise ValueError("Unexpected gate structure")
        lengths.append([term.count("^") for term in terms])
        sources.append(scalar)
    costs = np.array(lengths)
    # AND and final parity counts are fixed. XOR count varies with the order.
    return Design(sources, [int(costs.sum()), int(costs.max()), float(costs.std()),
                            int((costs == 0).sum()), int(costs.sum(axis=1).max())])


def make_pool(seed):
    rng = random.Random(seed)
    pool = [design(rng, 0)]
    seen = {tuple(pool[0].sources)}
    while len(pool) < 48:
        candidate = design(rng, rng.choice([1, 2, 3, 5, 10, 20, 50]))
        key = tuple(candidate.sources)
        if key not in seen:
            pool.append(candidate)
            seen.add(key)
    return pool


class Compiler:
    def __init__(self, rustc, directory):
        self.rustc = rustc
        self.directory = directory
        self.builds = 0
        self.functions = {}

    def compile(self, code):
        self.builds += 1
        path = self.directory / f"batch{self.builds}.rs"
        path.write_text(code)
        library = path.with_suffix(".so")
        subprocess.run([self.rustc, "--edition=2021", "--crate-type=cdylib",
                        "-C", "opt-level=3", "-C", "target-cpu=native",
                        "-C", "panic=abort", str(path), "-o", str(library)], check=True)
        return ct.CDLL(str(library))

    def build(self, pool, selected):
        new = sorted(set(selected).difference(self.functions))
        if not new:
            return
        modules = []
        for index in new:
            for stage, source in enumerate(pool[index].sources):
                label = f"design_{index}_{stage}"
                rust = wide.vector_source(source).replace("wide_eval", label)
                modules.append(f"mod {label}_module {{\n{rust}\n}}")
        library = self.compile("\n".join(modules))
        for index in new:
            self.functions[index] = [
                wide.bind(library, f"design_{index}_{stage}") for stage in range(3)
            ]


class Workload:
    def __init__(self, helpers, seed):
        self.pack = wide.bind(helpers, "pack_vector")
        self.expand = helpers.expand_signs
        self.expand.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t, ct.c_int64]
        self.expand.restype = None
        self.inputs = np.random.default_rng(seed).integers(0, 1 << width, 100_000, dtype=np.uint64)
        self.inputs[:3] = [0, 1, (1 << width) - 1]
        blocks = (len(self.inputs) + 255) // 256
        self.planes = np.empty((blocks, 64, 4), dtype=np.uint64)
        self.signs = np.empty((3, blocks * 4), dtype=np.uint64)
        self.outputs = np.empty((3, len(self.inputs)), dtype=np.int64)
        self.sign_ptrs = [a.ctypes.data for a in self.signs]
        self.out_ptrs = [a.ctypes.data for a in self.outputs]
        masks = self.inputs.tolist()
        self.reference = np.array([[run_plan(width, plan, x ^ linear) for x in masks]
                                   for plan in baseline], dtype=np.int64)

    def measure(self, functions):
        start = perf_counter_ns()
        self.pack(self.inputs.ctypes.data, self.planes.ctypes.data, len(self.inputs))
        for function, signs in zip(functions, self.sign_ptrs):
            function(self.planes.ctypes.data, signs, len(self.planes))
        for signs, output in zip(self.sign_ptrs, self.out_ptrs):
            self.expand(signs, output, len(self.inputs), magnitude)
        return perf_counter_ns() - start

    def check(self, functions):
        self.outputs.fill(0)
        self.measure(functions)
        if not np.array_equal(self.outputs, self.reference):
            raise RuntimeError("An output differs from the exact reference")


def race(workload, functions, indices, rounds, rng):
    order = sorted(set(indices))
    samples = {i: [] for i in order}
    for i in order:
        workload.check(functions[i])
    for _ in range(rounds):
        rng.shuffle(order)
        for i in order:
            samples[i].append(workload.measure(functions[i]))
    return samples


def experiment(seed, compiler, train):
    rng = random.Random(seed)
    pool = make_pool(seed)
    features = np.array([d.features for d in pool])
    initial = list(range(8))
    rest = list(range(8, len(pool)))
    arms = {"neural": initial.copy(), "random": initial.copy(), "fewest_xors": initial.copy()}
    draws = rng.sample(rest, 4)
    cheap = sorted(rest, key=lambda i: features[i, 0])[:4]
    compiler.build(pool, initial)
    scores = race(train, compiler.functions, initial, 11, rng)
    for start in (0, 2):
        observed = arms["neural"]
        times = np.array([[median(scores[i])] for i in observed])
        model = CostModel().fit(features[observed], times)
        available = [i for i in rest if i not in observed]
        prediction = model.predict(features[available])[:, 0]
        observed.extend(available[i] for i in prediction.argsort()[:2])
        arms["random"].extend(draws[start:start+2])
        arms["fewest_xors"].extend(cheap[start:start+2])
        selected = set().union(*arms.values())
        compiler.build(pool, selected)
        scores.update(race(train, compiler.functions, selected.difference(scores), 11, rng))
    # Retest each arm's shortlist together to reduce bias from compile-time drift.
    finalists = {name: sorted(ids, key=lambda i: median(scores[i]))[:3]
                 for name, ids in arms.items()}
    repeats = race(train, compiler.functions, set().union(*finalists.values()), 17, rng)
    winners = {name: min(ids, key=lambda i: median(repeats[i])) for name, ids in finalists.items()}
    winners["fixed"] = 0
    print("Seed", seed, "frozen choices", winners, flush=True)
    return {"seed": seed, "tested": arms, "xor_counts": features[:, 0].astype(int).tolist(),
            "training_ns": scores, "shortlist_ns": repeats, "winners": winners}


def main():
    if platform.machine() != "x86_64" or "avx2" not in Path("/proc/cpuinfo").read_text().split():
        sys.exit("This pilot needs x86-64 Linux with AVX2")
    rustc = sys.argv[1]
    report = {"rustc": subprocess.check_output([rustc, "--version"], text=True).strip(),
              "cpu": next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                          if line.startswith("model name")), "runs": []}
    with TemporaryDirectory(dir=HERE) as temp:
        directory = Path(temp)
        compiler = Compiler(rustc, directory)
        helpers = compiler.compile(design(None, 0).sources[0] + "\nuse std::arch::x86_64::*;\n" + wide.PACKERS)
        train = Workload(helpers, 17019)
        for seed in (101, 202, 303):
            compiler.functions = {}
            run = experiment(seed, compiler, train)
            winners = run["winners"]
            test = Workload(helpers, seed + 9000)
            trials = race(test, compiler.functions, winners.values(), 30, random.Random(seed + 1000))
            run["held_out_ns"] = trials
            run["median_ms"] = {k: median(trials[i]) / 1e6 for k, i in winners.items()}
            neural = trials[winners["neural"]]
            run["neural_savings_pct"] = {
                k: median(100 * (1 - a / b) for a, b in zip(neural, trials[i]))
                for k, i in winners.items() if k != "neural"
            }
            print("Median ms", run["median_ms"], "savings %", run["neural_savings_pct"], flush=True)
            report["runs"].append(run)
    report["wins"] = sum(min(run["neural_savings_pct"][k] for k in ("fixed", "random")) >= 5
                         for run in report["runs"])
    print("Passed paired 5% threshold in", report["wins"], "of 3 runs")
    (HERE / "results.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()

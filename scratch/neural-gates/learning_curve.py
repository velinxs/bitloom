"""Test whether additional native timing labels help the pilot rank unseen designs."""

import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

import pilot

SIZES = (8, 32, 128)
TEST_SIZE = 64
SEED = 41523
DRAWS = 20
BUDGET = 4


def designs():
    rng = random.Random(SEED)
    pool = [pilot.design(None, 0)]
    seen = {tuple(pool[0].sources)}
    while len(pool) < max(SIZES) + TEST_SIZE:
        d = pilot.design(rng, rng.choice([1, 2, 3, 5, 10, 20, 50]))
        key = tuple(d.sources)
        if key not in seen:
            pool.append(d)
            seen.add(key)
    return pool


def ranks(values):
    # Average ranks for ties, including designs with identical XOR counts.
    x = np.asarray(values)
    delta = x[:, None] - x
    return (delta > 0).sum(1) + 0.5 * (delta == 0).sum(1)


def rho(a, b):
    return float(np.corrcoef(ranks(a), ranks(b))[0, 1])


def predict(features, train, test):
    rng = random.Random(SEED + 1)
    runs = []
    for _ in range(DRAWS):
        order = [0] + rng.sample(list(range(1, max(SIZES))), max(SIZES) - 1)
        scores = {"xor": features[test, 0].tolist(),
                  "random": [rng.random() for i in test]}
        for n in SIZES:
            ids = order[:n]
            times = np.array([[median(train[i])] for i in ids])
            model = pilot.CostModel().fit(features[ids], times)
            scores[str(n)] = model.predict(features[test])[:, 0].tolist()
        shortlists = {k: sorted(test, key=dict(zip(test, v)).get)[:BUDGET]
                      for k, v in scores.items()}
        runs.append(dict(order=order, predictions=scores, shortlists=shortlists))
    return runs


def summarize(test, runs, selection, confirmation):
    observed = [median(selection[i]) for i in test]
    repeatability = rho(*[[median(selection[i][j::2]) for i in test] for j in (0, 1)])
    print("Split-half timing rank correlation", round(repeatability, 3))
    print("Fixed order ms", median(confirmation[0]) / 1e6)
    metrics = {}
    for key in runs[0]["predictions"]:
        winners = [run["winners"][key] for run in runs]
        correlations = [rho(run["predictions"][key], observed) for run in runs]
        savings = [median(100 * (1 - a/b) for a, b in zip(confirmation[i], confirmation[0]))
                   for i in winners]
        metrics[key] = dict(median_rho=median(correlations),
                            median_ms=median(median(confirmation[i]) for i in winners) / 1e6,
                            median_paired_savings_pct=median(savings),
                            distinct_winners=len(set(winners)))
        print(key, metrics[key])
    return dict(split_half_rho=repeatability, fixed_ms=median(confirmation[0]) / 1e6,
                methods=metrics)


def main(rustc):
    cpu = Path("/proc/cpuinfo").read_text()
    if "avx2" not in cpu.split():
        sys.exit("Requires x86-64 Linux with AVX2")
    pool = designs()
    features = np.array([d.features for d in pool])
    test = list(range(max(SIZES), len(pool)))
    report = dict(seed=SEED, features=features.tolist(), test=test,
                  cpu=next(s.split(":", 1)[1].strip() for s in cpu.splitlines()
                           if s.startswith("model name")),
                  rustc=subprocess.check_output([rustc, "--version"], text=True).strip())
    with TemporaryDirectory(dir=pilot.HERE) as temp:
        compiler = pilot.Compiler(rustc, Path(temp))
        helpers = compiler.compile(pool[0].sources[0] + "\nuse std::arch::x86_64::*;\n" + pilot.wide.PACKERS)
        for start in range(0, len(pool), 8):
            compiler.build(pool, range(start, start + 8))
            print("Compiled", len(compiler.functions), "designs", flush=True)

        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
        def measure(ids, seed, rounds):
            work = pilot.Workload(helpers, seed)
            return pilot.race(work, compiler.functions, ids, rounds, random.Random(seed))

        train = measure(range(max(SIZES)), 91001, 31)
        runs = predict(features, train, test)
        print("Shortlists frozen", flush=True)
        selection = measure(test, 91002, 41)
        finalists = {0}
        for run in runs:
            run["winners"] = {k: min(ids, key=lambda i: median(selection[i]))
                              for k, ids in run["shortlists"].items()}
            finalists.update(run["winners"].values())
        confirmation = measure(finalists, 91003, 101)
        report.update(training_ns=train, selection_ns=selection, confirmation_ns=confirmation,
                      runs=runs, summary=summarize(test, runs, selection, confirmation))
        (pilot.HERE / "learning_curve.json").write_text(json.dumps(report, allow_nan=False) + "\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "rustc")

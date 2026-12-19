"""Per-program search using timings on the target machine."""

from dataclasses import dataclass
from itertools import product
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

from .language import Interpreter, PaceError
from .native import Generator


@dataclass(frozen=True)
class Variant:
    tables: bool = False
    level: int = 3
    unroll: bool = False
    vector: bool = True
    inline: bool = True

    def flags(self):
        flags = [f"-O{self.level}", "-march=native"]
        if self.unroll:
            flags.append("-funroll-loops")
        if not self.vector:
            flags.append("-fno-tree-vectorize")
        if not self.inline:
            flags.append("-fno-inline")
        return flags

    def features(self):
        return [self.tables, self.level, self.unroll, self.vector, self.inline]

    def __str__(self):
        mode = "lookup" if self.tables else "direct"
        return " ".join([mode, *self.flags()])


def compile_c(source, variant, destination):
    subprocess.run(["cc", "-std=c11", *variant.flags(), "-x", "c", "-", "-o", str(destination)],
                   input=source.encode(), check=True)


def measure(path, stream, expected):
    stream.seek(0)
    start = perf_counter_ns()
    result = subprocess.run([str(path)], stdin=stream, stdout=subprocess.PIPE, check=True, timeout=30)
    elapsed = perf_counter_ns() - start
    if result.stdout != expected:
        raise PaceError(f"{path.name} disagrees with reference output")
    return elapsed


def rank_candidates(measured, pending):
    import numpy as np
    from neural_interference import CostModel

    features = np.array([v.features() for v in measured], dtype=float)
    runtimes = np.array(list(measured.values())).reshape(-1, 1)
    model = CostModel().fit(features, runtimes)
    predictions = model.predict(np.array([v.features() for v in pending], dtype=float))
    return [pending[i] for i in predictions[:, 0].argsort()]


def tune(program, sample, directory):
    direct = Generator(program, False).generate()
    lookup = Generator(program, True).generate()
    sources = {False: direct}
    if lookup != direct:
        sources[True] = lookup
    candidates = [Variant(*settings) for settings in
                  product(sources, [2, 3], [False, True], [False, True], [False, True])]
    baseline = Variant()
    # Cover both lowering choices and balance the initial compiler settings.
    initial = [baseline]
    for tables in sources:
        for level, unroll, vector, inline in [
            (3, False, True, True), (2, True, False, True),
            (3, True, True, False), (2, False, False, False),
        ]:
            option = Variant(tables, level, unroll, vector, inline)
            if option not in initial:
                initial.append(option)
    pending = [v for v in candidates if v not in initial]
    paths = {}
    measured = {}
    # Keep a stable snapshot so every variant sees the same bytes.
    data = sample.read_bytes()
    snapshot = directory / "sample"
    snapshot.write_bytes(data)
    probe = data[:4096]
    reference = Interpreter(program, probe).run()
    expected = None
    with snapshot.open("rb") as stream:
        def try_variant(variant, origin):
            nonlocal expected
            path = directory / f"candidate-{len(paths)}"
            compile_c(sources[variant.tables], variant, path)
            paths[variant] = path
            check = subprocess.check_output([str(path)], input=probe, timeout=30)
            if check != reference:
                raise PaceError(f"{variant} disagrees with interpreter")
            if expected is None:
                stream.seek(0)
                expected = subprocess.check_output([str(path)], stdin=stream, timeout=30)
            measure(path, stream, expected)
            ns = median(measure(path, stream, expected) for _ in range(5))
            measured[variant] = ns
            print(f"{origin:8} {ns/1e6:8.3f} ms  {variant}", file=sys.stderr)

        for variant in initial:
            try_variant(variant, "seed")
        for _ in range(min(4, len(pending))):
            choice = rank_candidates(measured, pending)[0]
            try_variant(choice, "neural")
            pending.remove(choice)

        # Repeat the two fastest alternatives against the baseline in rotation.
        finalists = [baseline] + sorted(
            (v for v in measured if v != baseline), key=measured.get
        )[:2]
        samples = {v: [] for v in finalists}
        for trial in range(15):
            offset = trial % len(finalists)
            for variant in finalists[offset:] + finalists[:offset]:
                samples[variant].append(measure(paths[variant], stream, expected))
    times = {v: median(samples[v]) for v in finalists}
    best = min(times, key=times.get)
    if times[best] >= times[baseline] * 0.98:
        best = baseline
    print(f"Baseline {times[baseline]/1e6:.3f} ms, selected {times[best]/1e6:.3f} ms "
          f"({times[baseline]/times[best]:.2f}x). Selected {best}", file=sys.stderr)
    return paths[best]

"""Learn a CPU cost model for exact sums of quadratic phase paths."""

import argparse
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from random import Random
from statistics import median
from tempfile import NamedTemporaryFile
from time import perf_counter_ns
import json

import numpy as np


STRATEGIES = ("first pair", "low-degree pair", "high-degree pair")


def bits(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def enumerate_paths(n, edges, linear):
    edge_masks = [(1 << x) | (1 << y) for x, y in edges]
    total = 0
    for path in range(1 << n):
        parity = (path & linear).bit_count()
        parity += sum((path & edge) == edge for edge in edge_masks)
        total += 1 - 2 * (parity & 1)
    return total


def eliminate(n, edges, linear, strategy, *, priority=None, steps=None):
    rows = [0] * n
    for x, y in edges:
        rows[x] ^= 1 << y
        rows[y] ^= 1 << x

    remaining = (1 << n) - 1
    factor = 1
    while True:
        linked = [x for x in bits(remaining) if rows[x]]
        if not linked:
            return 0 if linear & remaining else factor << remaining.bit_count()

        x = linked[0]
        if priority is not None:
            x = min(linked, key=priority.__getitem__)
        elif strategy == 1:
            x = min(linked, key=lambda i: rows[i].bit_count())
        elif strategy == 2:
            x = max(linked, key=lambda i: rows[i].bit_count())
        y = next(bits(rows[x]))
        pair = (1 << x) | (1 << y)
        a, b = rows[x] & ~pair, rows[y] & ~pair
        ax, by = (linear >> x) & 1, (linear >> y) & 1
        if steps is not None:
            steps.append((x, y, a, b))

        # Summing over x and y in (-1)^(xy+xA+yB) yields 2*(-1)^(AB).
        factor *= -2 if ax and by else 2
        linear &= ~pair
        if ax:
            linear ^= b
        if by:
            linear ^= a
        linear ^= a & b  # On binary inputs z*z equals z.
        for i in bits(a | b):
            rows[i] &= ~pair
        for i in bits(a):
            for j in bits(b & ~(1 << i)):
                rows[i] ^= 1 << j
                rows[j] ^= 1 << i
        remaining &= ~pair


def circuits(seed, count):
    rng = Random(seed)
    for _ in range(count):
        n = rng.randint(6, 44)
        density = rng.choice((0.04, 0.1, 0.25, 0.5, 0.85))
        edges = [(x, y) for x, y in combinations(range(n), 2)
                 if rng.random() < density]
        yield n, edges, rng.randrange(1 << n)


def features(n, edges):
    degrees = np.bincount(np.asarray(edges, dtype=int).ravel(), minlength=n)
    return [n, len(edges) / n, degrees.max(), degrees.std(), np.mean(degrees == 0)]


def benchmark(case, repeats=5):
    durations = [[] for _ in STRATEGIES]
    results = set()
    for repeat in range(repeats):
        for offset in range(len(STRATEGIES)):
            strategy = (repeat + offset) % len(STRATEGIES)
            start = perf_counter_ns()
            value = eliminate(*case, strategy)
            durations[strategy].append(perf_counter_ns() - start)
            results.add(value)
    if len(results) != 1:
        raise RuntimeError("Elimination orders disagree")
    return [median(samples) for samples in durations]


class CostModel:
    """One hidden layer predicts each strategy's log runtime."""

    def fit(self, inputs, runtimes):
        self.center = inputs.mean(axis=0)
        self.scale = np.maximum(inputs.std(axis=0), 1e-8)
        x = (inputs - self.center) / self.scale
        log_times = np.log(runtimes)
        self.target = log_times.mean(axis=0)
        y = log_times - self.target
        rng = np.random.default_rng(2026)
        self.weights = rng.normal(0, 0.3, (x.shape[1], 16))
        self.bias = np.zeros(16)
        self.output = rng.normal(0, 0.15, (16, y.shape[1]))
        for _ in range(600):
            hidden = np.tanh(x @ self.weights + self.bias)
            error = (hidden @ self.output - y) / len(x)
            gradient = (error @ self.output.T) * (1 - hidden**2)
            self.output -= 0.07 * (hidden.T @ error)
            self.weights -= 0.07 * (x.T @ gradient)
            self.bias -= 0.07 * gradient.sum(axis=0)
        return self

    def predict(self, inputs):
        x = (inputs - self.center) / self.scale
        return np.tanh(x @ self.weights + self.bias) @ self.output + self.target


def verify():
    rng = Random(3)
    for n in range(1, 10):
        for _ in range(20):
            edges = [(x, y) for x, y in combinations(range(n), 2)
                     if rng.random() < 0.45]
            linear = rng.randrange(1 << n)
            expected = enumerate_paths(n, edges, linear)
            for strategy in range(len(STRATEGIES)):
                if eliminate(n, edges, linear, strategy) != expected:
                    raise RuntimeError(f"Explicit path sum mismatch at {n} bits")
                if run_plan(n, compile_plan(n, edges, strategy), linear) != expected:
                    raise RuntimeError(f"Compiled path sum mismatch at {n} bits")


def compile_plan(n, edges, strategy, priority=None):
    steps = []
    eliminate(n, edges, 0, strategy, priority=priority, steps=steps)
    remaining = (1 << n) - 1
    for x, y, _, _ in steps:
        remaining ^= (1 << x) | (1 << y)
    return steps, remaining


def run_plan(n, plan, linear):
    steps, remaining = plan
    negative = 0
    for x, y, a, b in steps:
        ax, by = (linear >> x) & 1, (linear >> y) & 1
        negative ^= ax & by
        linear ^= a & b
        if ax:
            linear ^= b
        if by:
            linear ^= a
    if linear & remaining:
        return 0
    magnitude = 1 << (n - len(steps))
    return -magnitude if negative else magnitude


def run_batch(n, plan, masks):
    """Evaluate a batch of unsigned phase masks on one compiled circuit."""
    steps, remaining = plan
    linear = masks.copy()
    negative = np.zeros_like(linear)
    for x, y, a, b in steps:
        ax = (linear >> x) & 1
        by = (linear >> y) & 1
        negative ^= ax & by
        linear ^= (a & b) ^ (ax * b) ^ (by * a)
    magnitude = 1 << (n - len(steps))
    return np.where(
        linear & remaining, 0, np.where(negative, -magnitude, magnitude)
    )


def benchmark_batch(n, plan, linear, size):
    rng = np.random.default_rng(2026)
    masks = rng.integers(0, 1 << n, size=size, dtype=np.uint64)
    masks[0] = linear
    scalar_times, batch_times = [], []
    for _ in range(5):
        start = perf_counter_ns()
        expected = np.fromiter(
            (run_plan(n, plan, int(mask)) for mask in masks),
            dtype=np.int64, count=size,
        )
        scalar_times.append(perf_counter_ns() - start)
        start = perf_counter_ns()
        actual = run_batch(n, plan, masks)
        batch_times.append(perf_counter_ns() - start)
        if not np.array_equal(actual, expected):
            raise RuntimeError("NumPy batch changed the exact results")
    scalar_ms = median(scalar_times) / 1e6
    batch_ms = median(batch_times) / 1e6
    print(f"{size:,} phase masks matched exactly")
    print(f"Scalar batch: {scalar_ms:.3f} ms")
    print(f"NumPy batch:  {batch_ms:.3f} ms ({scalar_ms / batch_ms:.2f}x speedup)")


def plan_cache_file(n, edges, cache_dir):
    key = sha256(json.dumps([1, n, sorted(edges)]).encode()).hexdigest()
    return cache_dir / f"{key}.json"


def tune(n, edges, linear, seconds, cache_dir, batch_size=None):
    # The exact same plan works for every phase mask on the same graph.
    edges = sorted(edges)
    cache_file = plan_cache_file(n, edges, cache_dir)
    baseline = compile_plan(n, edges, 1)
    best, best_strategy, best_priority = baseline, 1, None
    cache_hit = cache_file.exists()
    if cache_hit:
        best_strategy, best_priority = json.loads(cache_file.read_text())
        best = compile_plan(n, edges, best_strategy, best_priority)
    reference = eliminate(n, edges, linear, 1)
    rng = Random()
    probe_rng = Random(2026)
    probes = [0] + [probe_rng.randrange(1 << n) for _ in range(31)]
    expected = [run_plan(n, baseline, probe) for probe in probes]

    def checkpoint(strategy, priority):
        cache_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=cache_dir, delete=False) as file:
            json.dump([strategy, priority], file)
        Path(file.name).replace(cache_file)

    def batch_time(plan):
        start = perf_counter_ns()
        for probe in probes:
            run_plan(n, plan, probe)
        return perf_counter_ns() - start

    started = perf_counter_ns()
    deadline = started + int(seconds * 1e9)
    next_report = started + 30_000_000_000
    candidates = 0
    improvements = 0
    if seconds > 0:
        if not cache_hit:
            checkpoint(best_strategy, best_priority)
        print(f"Tuning for up to {seconds:g} seconds. Checkpoint {cache_file}", flush=True)
    while perf_counter_ns() < deadline:
        now = perf_counter_ns()
        if now >= next_report:
            print(
                f"{(now - started) / 1e9:.0f}s elapsed, "
                f"{candidates:,} candidates, {improvements:,} improvements",
                flush=True,
            )
            next_report = now + 30_000_000_000
        strategy = candidates if candidates < len(STRATEGIES) else 1
        priority = None
        if candidates >= len(STRATEGIES):
            priority = list(range(n)) if best_priority is None else best_priority.copy()
            if rng.randrange(4) == 0:
                rng.shuffle(priority)
            elif n > 1:
                x, y = rng.sample(range(n), 2)
                priority[x], priority[y] = priority[y], priority[x]
        candidates += 1
        candidate = compile_plan(n, edges, strategy, priority)
        if candidate == best:
            continue
        if [run_plan(n, candidate, probe) for probe in probes] != expected:
            raise RuntimeError("Tuning candidate changed the exact result")
        ratios = []
        for trial in range(5):
            if trial % 2:
                incumbent_time, candidate_time = batch_time(best), batch_time(candidate)
            else:
                candidate_time, incumbent_time = batch_time(candidate), batch_time(best)
            ratios.append(candidate_time / incumbent_time)
        if median(ratios) < 0.98:
            checkpoint(strategy, priority)
            best, best_strategy, best_priority = candidate, strategy, priority
            improvements += 1

    answer = run_plan(n, best, linear)
    if answer != reference:
        raise RuntimeError("Compiled plan changed the exact result")
    print(
        f"Cache {'hit' if cache_hit else 'miss'}; searched {candidates:,} candidates "
        f"and saved {improvements:,} improvements"
    )
    print(f"Exact amplitude: {answer}/{1 << n}")
    print(f"Low-degree compiled plan: {median(batch_time(baseline) for _ in range(9)) / len(probes) / 1000:.2f} µs per solve")
    print(f"Selected compiled plan:   {median(batch_time(best) for _ in range(9)) / len(probes) / 1000:.2f} µs per solve")
    if batch_size is not None:
        benchmark_batch(n, best, linear, batch_size)


def dataset(seed, count):
    cases = list(circuits(seed, count))
    return (
        np.array([features(n, edges) for n, edges, _ in cases]),
        np.array([benchmark(case) for case in cases]),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--circuit", type=Path,
        help='JSON containing n, edges, and linear (an integer parity mask)',
    )
    parser.add_argument("--tune", type=float, metavar="SECONDS",
                        help="search offline; zero uses the cached or baseline plan")
    parser.add_argument("--cache-dir", type=Path, default=Path(".interference-cache"))
    parser.add_argument("--batch-size", type=int,
                        help="compare scalar and NumPy solves for this many masks")
    args = parser.parse_args()
    custom_case = None
    if args.circuit:
        try:
            data = json.loads(args.circuit.read_text())
            n, edges, linear = data["n"], data["edges"], data["linear"]
            if type(n) is not int or not 1 <= n <= 44:
                raise ValueError("n must be an integer from 1 to 44")
            if type(linear) is not int or not 0 <= linear < 1 << n:
                raise ValueError("linear must be an unsigned n-bit mask")
            edges = [tuple(edge) for edge in edges]
            if any(type(x) is not int or type(y) is not int or
                   not 0 <= x < y < n for x, y in edges):
                raise ValueError("each edge must contain integers 0 <= x < y < n")
            if len(set(edges)) != len(edges):
                raise ValueError("edges must be unique")
            custom_case = (n, edges, linear)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            parser.error(str(exc))

    if args.batch_size is not None and (args.tune is None or args.batch_size < 1):
        parser.error("--batch-size requires --tune and a positive batch size")

    if args.tune is not None:
        if custom_case is None or not 0 <= args.tune < float("inf"):
            parser.error("--tune requires --circuit and a finite nonnegative budget")
        try:
            tune(*custom_case, args.tune, args.cache_dir, args.batch_size)
        except KeyboardInterrupt:
            parser.exit(130, "\nTuning interrupted. Reuse the last completed checkpoint with --tune 0.\n")
        return

    verify()
    train_x, train_times = dataset(400, 360)
    test_cases = list(circuits(401, 120))
    test_times = np.array([benchmark(case) for case in test_cases])
    model = CostModel().fit(train_x, train_times)
    selection_samples = []
    for _ in range(5):
        start = perf_counter_ns()
        test_x = np.array([features(n, edges) for n, edges, _ in test_cases])
        choices = model.predict(test_x).argmin(axis=1)
        selection_samples.append(perf_counter_ns() - start)
    selection_ns = median(selection_samples)
    rows = np.arange(len(test_cases))
    selected = test_times[rows, choices].sum()
    fastest = test_times.min(axis=1)
    print("All three strategies matched explicit sums on 180 small cases.")
    print(f"Fastest choice on {sum(test_times[rows, choices] == fastest)}/{len(rows)} held-out cases")
    for strategy, total in zip(STRATEGIES, test_times.sum(axis=0)):
        print(f"Always use {strategy:16s} {total / 1e6:8.3f} ms")
    print(f"Neural selection, solve only     {selected / 1e6:8.3f} ms")
    print(f"Best measured order per circuit  {fastest.sum() / 1e6:8.3f} ms")
    print(f"Features and batched inference   {selection_ns / 1e6:8.3f} ms")
    print(f"Neural solve plus selection      {(selected + selection_ns) / 1e6:8.3f} ms")

    if custom_case:
        n, edges, linear = custom_case
        start = perf_counter_ns()
        strategy = int(model.predict(np.array([features(n, edges)])).argmin())
        numerator = eliminate(n, edges, linear, strategy)
        elapsed = perf_counter_ns() - start
        print(f"Selected {STRATEGIES[strategy]} in {elapsed / 1e3:.1f} µs including solve")
        print(f"Exact amplitude: {numerator}/{1 << n}")


if __name__ == "__main__":
    main()

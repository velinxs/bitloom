"""Time the same 192 gate designs three ways and repeat the learning-curve test on each.

In:  nothing but a Rust compiler. The designs come from learning_curve.designs().
Out: printed tables and gates_only.json. learning_curve.json is not touched.

The three ways of timing one design (one design = three circuits):
  full   pack the inputs, run the gates, expand the answers to integers.
         This is what learning_curve.py timed.
  gates  run only the gates on all 100,000 inputs, already packed.
  small  run only the gates on the first 2,048 inputs, 300 times in a row, so
         the packed inputs (16 KiB) stay in the CPU's fastest cache.

If two halves of one design's timings do not rank the designs alike, the timings
carry no ranking for a model to learn, however many designs it is given.
"""

from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
import json
import os
from pathlib import Path
import random
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import learning_curve as curve
import pilot

SMALL_BLOCKS = 8     # 8 blocks of 256 inputs = 2,048 inputs
REPEATS = 300
CPU = 5              # every timing runs on this one logical CPU
MODES = ("full", "gates", "small")

# Calls one compiled circuit `times` times in a row from inside Rust, so the cost
# of crossing from Python into native code is paid once, not once per call.
REPEAT_CALLS = """
type Kernel = unsafe extern "C" fn(*const [[u64; 4]; 64], *mut [u64; 4], usize);
#[no_mangle]
pub unsafe extern "C" fn repeat_calls(
    kernel: Kernel, input: *const [[u64; 4]; 64], output: *mut [u64; 4],
    count: usize, times: usize,
) {
    for _ in 0..times { kernel(input, output, count); }
}
"""


def compile_all(rustc, pool, directory):
    """Compile every design, eight per library, at most eight compilers at once.

    Returns a table from design number to its three native circuit functions.
    """
    def one_chunk(start):
        folder = directory / f"chunk{start}"
        folder.mkdir()
        compiler = pilot.Compiler(rustc, folder)
        compiler.build(pool, range(start, min(start + 8, len(pool))))
        return compiler.functions

    functions = {}
    with ThreadPoolExecutor(8) as workers:
        for built in workers.map(one_chunk, range(0, len(pool), 8)):
            functions.update(built)
    return functions


def time_once(mode, work, repeat_calls, functions):
    """Return the nanoseconds one design takes in one mode."""
    planes = work.planes.ctypes.data
    if mode == "full":
        return work.measure(functions)
    if mode == "gates":
        # One untimed pass first, so the timed pass finds code and data loaded.
        for function, signs in zip(functions, work.sign_ptrs):
            function(planes, signs, len(work.planes))
        start = perf_counter_ns()
        for function, signs in zip(functions, work.sign_ptrs):
            function(planes, signs, len(work.planes))
        return perf_counter_ns() - start
    start = perf_counter_ns()
    for function, signs in zip(functions, work.sign_ptrs):
        repeat_calls(function, planes, signs, SMALL_BLOCKS, REPEATS)
    return perf_counter_ns() - start


def collect(mode, helpers, functions, ids, seed, rounds):
    """Time the listed designs `rounds` times each, in a fresh shuffled order per round.

    Fresh inputs are drawn from `seed`. Before timing, every design's 300,000
    answers are compared with the exact solver, and a mismatch stops the run.
    """
    work = pilot.Workload(helpers, seed)  # also leaves room for packed inputs
    order = sorted(set(ids))
    for i in order:
        work.check(functions[i])          # this pass also packs the inputs
    rng = random.Random(seed)
    samples = {i: [] for i in order}
    for _ in range(rounds):
        rng.shuffle(order)
        for i in order:
            samples[i].append(time_once(mode, work, helpers.repeat_calls, functions[i]))
    return samples


def run_mode(mode, helpers, functions, features, test):
    """Repeat the learning-curve protocol, with the same round counts, in one mode.

    1. Time the 128 training designs and fit the model on 8, 32 or 128 of them.
    2. Each method names four of the 64 unseen designs without seeing their times.
    3. Time the unseen designs and keep the fastest of each method's four.
    4. Time those winners again on new inputs, next to the fixed design 0.
    The design that was fastest of all 64 in step 3 is also retimed, to show how
    much a perfect pick could have saved.
    """
    train = collect(mode, helpers, functions, range(max(curve.SIZES)), 91001, 31)
    runs = curve.predict(features, train, test)
    selection = collect(mode, helpers, functions, test, 91002, 41)
    fastest = min(test, key=lambda i: median(selection[i]))
    finalists = {0, fastest}
    for run in runs:
        run["winners"] = {k: min(ids, key=lambda i: median(selection[i]))
                          for k, ids in run["shortlists"].items()}
        finalists.update(run["winners"].values())
    confirmation = collect(mode, helpers, functions, finalists, 91003, 101)
    print(f"\n=== {mode}")
    summary = curve.summarize(test, runs, selection, confirmation)
    times = sorted(median(selection[i]) for i in test)
    # Gap between the slowest and fastest unseen design, as a share of the middle one.
    summary["spread_pct"] = 100 * (times[-1] - times[0]) / median(times)
    summary["fastest_design"] = fastest
    summary["fastest_savings_pct"] = median(
        100 * (1 - a / b) for a, b in zip(confirmation[fastest], confirmation[0]))
    print("Slowest-to-fastest spread %", round(summary["spread_pct"], 2))
    print("Fastest of all 64, saved vs fixed %", round(summary["fastest_savings_pct"], 2))
    return dict(summary=summary, training_ns=train, selection_ns=selection,
                confirmation_ns=confirmation)


def main(rustc):
    pool = curve.designs()
    features = curve.np.array([d.features for d in pool])
    test = list(range(max(curve.SIZES), len(pool)))
    with TemporaryDirectory(dir=pilot.HERE) as temp:
        directory = Path(temp)
        helpers = pilot.Compiler(rustc, directory).compile(
            pool[0].sources[0] + "\nuse std::arch::x86_64::*;\n"
            + pilot.wide.PACKERS + REPEAT_CALLS)
        helpers.repeat_calls.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_void_p,
                                         ct.c_size_t, ct.c_size_t]
        helpers.repeat_calls.restype = None
        functions = compile_all(rustc, pool, directory)
        print("Compiled", len(functions), "designs", flush=True)
        os.sched_setaffinity(0, {CPU})  # all compiling is finished by this point
        report = {mode: run_mode(mode, helpers, functions, features, test) for mode in MODES}
    # Do the modes agree on which unseen designs are fast?
    middle = {m: [median(report[m]["selection_ns"][i]) for i in test] for m in MODES}
    report["agreement"] = {f"{a}-{b}": curve.rho(middle[a], middle[b])
                           for a, b in (("full", "gates"), ("full", "small"), ("gates", "small"))}
    print("\nRank agreement between modes", report["agreement"])
    (pilot.HERE / "gates_only.json").write_text(json.dumps(report) + "\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "rustc")

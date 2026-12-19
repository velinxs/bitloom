import ctypes as ct
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

import numpy as np

from neural_interference import compile_plan, run_plan
from phase_language import emit_c

directory = Path(__file__).resolve().parent
circuit = json.loads(Path("interference_example.json").read_text())
n, edges, linear = circuit["n"], circuit["edges"], circuit["linear"]
plan = compile_plan(n, edges, 1)
steps, remaining = plan
assert not remaining, "This comparison targets the original full-rank circuit"

c_source = directory / "specialized.c"
c_code = emit_c(n, plan, linear, [])
if "--inline-c" in sys.argv:
    c_code = c_code.replace("int64_t phase_numerator(",
                            "static inline __attribute__((always_inline)) int64_t phase_numerator(")
c_source.write_text(c_code)
c_lib = directory / "specialized_c.so"
subprocess.run(["cc", "-O3", "-march=native", "-DPHASE_LIBRARY", "-fno-semantic-interposition", "-shared",
                "-fPIC", str(c_source), "-o", str(c_lib)], check=True)

rust_lines = [
    "#[allow(unused_assignments)]",
    "#[inline]",
    "fn phase_numerator(outcome: u64) -> i64 {",
    f"    let mut mask = outcome ^ {linear}u64;",
    "    let mut negative = 0u64;",
]
for index, (x, y, a, b) in enumerate(steps):
    rust_lines.extend([
        f"    let ax_{index} = (mask >> {x}) & 1;",
        f"    let by_{index} = (mask >> {y}) & 1;",
        f"    negative ^= ax_{index} & by_{index};",
        f"    mask ^= {a & b}u64 ^ (ax_{index} * {b}u64) ^ (by_{index} * {a}u64);",
    ])
rust_lines.extend([
    f"    let magnitude = {1 << (n - len(steps))}i64;",
    "    if negative != 0 { -magnitude } else { magnitude }",
    "}",
    "",
    "#[no_mangle]",
    "pub unsafe extern \"C\" fn phase_batch(input: *const u64, output: *mut i64, count: usize) {",
    "    let input = std::slice::from_raw_parts(input, count);",
    "    let output = std::slice::from_raw_parts_mut(output, count);",
    "    for (outcome, result) in input.iter().zip(output.iter_mut()) {",
    "        *result = phase_numerator(*outcome);",
    "    }",
    "}",
])
rust_source = directory / "specialized.rs"
rust_source.write_text("\n".join(rust_lines) + "\n")
rust_lib = directory / "specialized_rust.so"
subprocess.run([sys.argv[1], "--edition=2021", "--crate-type=cdylib",
                "-C", "opt-level=3", "-C", "target-cpu=native",
                "-C", "panic=abort", str(rust_source), "-o", str(rust_lib)], check=True)

masks = np.random.default_rng(17019).integers(0, 1 << n, 100_000, dtype=np.uint64)
reference = np.fromiter((run_plan(n, plan, int(mask) ^ linear) for mask in masks),
                        dtype=np.int64, count=len(masks))
functions = []
outputs = []
for library in (c_lib, rust_lib):
    fn = ct.CDLL(str(library)).phase_batch
    fn.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t]
    fn.restype = None
    functions.append(fn)
    outputs.append(np.empty_like(reference))
times = [[], []]
for trial in range(36):
    for index in (trial % 2, 1 - trial % 2):
        start = perf_counter_ns()
        functions[index](masks.ctypes.data, outputs[index].ctypes.data, len(masks))
        elapsed = perf_counter_ns() - start
        if trial >= 4:
            times[index].append(elapsed)
    if any(not np.array_equal(output, reference) for output in outputs):
        raise RuntimeError("Native output disagrees with the exact solver")
print(f"{n} bits, {len(masks):,} queries, 32 paired trials; all outputs matched")
for name, samples in zip(("Generated C", "Specialized Rust"), times):
    ordered = sorted(samples)
    print(f"{name}: {median(samples)/1e6:.3f} ms median "
          f"(middle half {ordered[8]/1e6:.3f}–{ordered[23]/1e6:.3f} ms)")
print(f"Paired C/Rust runtime ratio: {median(a/b for a, b in zip(*times)):.3f}")

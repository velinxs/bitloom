"""Compare a flattened parity gate network with sequential elimination in Rust."""

import ctypes
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

import numpy as np

from neural_interference import bits, compile_plan, run_plan


def gate_source(n, plan, linear):
    steps, remaining = plan
    forms = [(1 << i) | (((linear >> i) & 1) << n) for i in range(n)]
    products = set()
    for x, y, a, b in steps:
        product = tuple(sorted((forms[x], forms[y])))
        products.symmetric_difference_update([product])
        for i in bits(a):
            forms[i] ^= forms[y]
        for i in bits(b):
            forms[i] ^= forms[x]
        for i in bits(a & b):
            forms[i] ^= 1 << n
    support = [forms[i] for i in bits(remaining)]
    used = sorted(set(support) | {term for pair in products for term in pair})
    lines = ["#[inline(always)]", "fn numerator(input: u64) -> i64 {"]
    for form in used:
        mask, constant = form & ((1 << n) - 1), form >> n
        lines.append(f"    let p{form} = ((input & {mask}u64).count_ones() & 1) ^ {constant};")
    if support:
        checks = " | ".join(f"p{form}" for form in support)
        lines.append(f"    if ({checks}) != 0 {{ return 0; }}")
    sign = " ^ ".join(f"(p{a} & p{b})" for a, b in sorted(products)) or "0"
    magnitude = 1 << (n - len(steps))
    lines.extend([
        f"    if ({sign}) != 0 {{ -{magnitude} }} else {{ {magnitude} }}",
        "}",
        "#[no_mangle]",
        'pub unsafe extern "C" fn phase_batch(input: *const u64, output: *mut i64, count: usize) {',
        "    let input = std::slice::from_raw_parts(input, count);",
        "    let output = std::slice::from_raw_parts_mut(output, count);",
        "    for (outcome, result) in input.iter().zip(output.iter_mut()) {",
        "        *result = numerator(*outcome);",
        "    }",
        "}",
    ])
    return "\n".join(lines) + "\n", len(used), len(products)


def main():
    directory = Path(__file__).resolve().parent
    circuit = json.loads(Path("interference_example.json").read_text())
    n, edges, linear = circuit["n"], circuit["edges"], circuit["linear"]
    plan = compile_plan(n, edges, 1)
    source, parity_count, product_count = gate_source(n, plan, linear)
    gates = directory / "gates.rs"
    gates.write_text(source)
    baseline = directory.parent / "rust-comparison" / "specialized.rs"
    functions = []
    for source_file in (baseline, gates):
        output = directory / (source_file.stem + ".so")
        subprocess.run([sys.argv[1], "--edition=2021", "--crate-type=cdylib",
                        "-C", "opt-level=3", "-C", "target-cpu=native",
                        "-C", "panic=abort", str(source_file), "-o", str(output)], check=True)
        batch = ctypes.CDLL(str(output)).phase_batch
        batch.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        batch.restype = None
        functions.append(batch)

    masks = np.random.default_rng(17019).integers(0, 1 << n, 100_000, dtype=np.uint64)
    reference = np.fromiter((run_plan(n, plan, int(mask) ^ linear) for mask in masks),
                            dtype=np.int64, count=len(masks))
    outputs = [np.empty_like(reference) for _ in functions]
    times = [[], []]
    for rep in range(36):
        for index in (rep % 2, 1 - rep % 2):
            start = perf_counter_ns()
            functions[index](masks.ctypes.data, outputs[index].ctypes.data, len(masks))
            duration = perf_counter_ns() - start
            if rep >= 4:
                times[index].append(duration)
        if any(not np.array_equal(values, reference) for values in outputs):
            raise RuntimeError("Result differs from the exact solver")
    print(f"{n} bits, {len(masks):,} queries, {len(times[0])} paired trials; every answer matched")
    print(f"Network: {parity_count} parity expressions, {product_count} AND terms")
    for name, samples in zip(("Sequential Rust", "Gate-network Rust"), times):
        print(f"{name}: {median(samples)/1e6:.3f} ms")
    print(f"Paired speedup: {median(a/b for a, b in zip(*times)):.3f}x")


if __name__ == "__main__":
    main()

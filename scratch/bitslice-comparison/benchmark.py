"""Measure packing and evaluation for a 64-query bitsliced Rust kernel."""

import ctypes as ct
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

import numpy as np

from neural_interference import bits, compile_plan, run_plan

DIRECTORY = Path(__file__).resolve().parent
GATES = DIRECTORY.parent / "gate-comparison" / "gates.rs"


def bitsliced_source(source, magnitude):
    body = source.split('    if (')[0]
    expressions = re.findall(
        r"    let (p\d+) = \(\(input & (\d+)u64\).count_ones\(\) & 1\) \^ ([01]);",
        body,
    )
    sign = re.search(r"if \((.*)\) != 0 \{ -\d+ \}", source)[1]
    gate_lines = []
    for name, mask, constant in expressions:
        terms = [f"planes[{i}]" for i in bits(int(mask))]
        if constant == "1":
            terms.append("u64::MAX")
        gate_lines.append(f"    let {name} = {' ^ '.join(terms) or '0'};")
    gates = "\n".join(gate_lines)
    return f"""
#[inline(always)]
fn network(planes: &[u64; 64]) -> u64 {{
{gates}
    {sign}
}}

#[inline(always)]
fn transpose(words: &mut [u64; 64]) {{
    let mut shift = 32;
    let mut mask = 0x0000_0000_ffff_ffffu64;
    while shift != 0 {{
        for block in (0..64).step_by(2 * shift) {{
            for offset in 0..shift {{
                let lo = block + offset;
                let hi = lo + shift;
                let bits = ((words[lo] >> shift) ^ words[hi]) & mask;
                words[lo] ^= bits << shift;
                words[hi] ^= bits;
            }}
        }}
        shift >>= 1;
        mask ^= mask << shift;
    }}
}}

#[no_mangle]
pub unsafe extern "C" fn pack(input: *const u64, packed: *mut [u64; 64], count: usize) {{
    let input = std::slice::from_raw_parts(input, count);
    let packed = std::slice::from_raw_parts_mut(packed, count.div_ceil(64));
    for (queries, planes) in input.chunks(64).zip(packed) {{
        planes.fill(0);
        planes[..queries.len()].copy_from_slice(queries);
        transpose(planes);
    }}
}}

#[no_mangle]
pub unsafe extern "C" fn packed_eval(packed: *const [u64; 64], output: *mut u64, blocks: usize) {{
    let packed = std::slice::from_raw_parts(packed, blocks);
    let output = std::slice::from_raw_parts_mut(output, blocks);
    for (planes, signs) in packed.iter().zip(output) {{
        *signs = network(planes);
    }}
}}

#[no_mangle]
pub unsafe extern "C" fn phase_batch(input: *const u64, output: *mut i64, count: usize) {{
    let input = std::slice::from_raw_parts(input, count);
    let output = std::slice::from_raw_parts_mut(output, count);
    for (queries, results) in input.chunks(64).zip(output.chunks_mut(64)) {{
        let mut planes = [0; 64];
        planes[..queries.len()].copy_from_slice(queries);
        transpose(&mut planes);
        let signs = network(&planes);
        for (bit, result) in results.iter_mut().enumerate() {{
            *result = {magnitude}i64 - (((signs >> bit) & 1) as i64) * {2 * magnitude}i64;
        }}
    }}
}}
"""


def main():
    circuit = json.loads(Path("interference_example.json").read_text())
    n, edges, linear = circuit["n"], circuit["edges"], circuit["linear"]
    plan = compile_plan(n, edges, 1)
    assert not plan[1], "This benchmark targets the original full-rank circuit."
    magnitude = 1 << (n - len(plan[0]))
    side = DIRECTORY / "bitsliced.rs"
    side.write_text(bitsliced_source(GATES.read_text(), magnitude))
    libs = []
    for src in (GATES, side):
        name = DIRECTORY / (src.stem + ".so")
        subprocess.run([sys.argv[1], "--edition=2021", "--crate-type=cdylib",
                        "-C", "opt-level=3", "-C", "target-cpu=native",
                        "-C", "panic=abort", str(src), "-o", str(name)], check=True)
        libs.append(ct.CDLL(str(name)))

    def bind(lib, name):
        fn = getattr(lib, name)
        fn.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t]
        fn.restype = None
        return fn

    count = 100_000
    masks = np.random.default_rng(17019).integers(0, 1 << n, count, dtype=np.uint64)
    reference = np.fromiter((run_plan(n, plan, int(mask) ^ linear) for mask in masks),
                            dtype=np.int64, count=count)
    blocks = (count + 63) // 64
    packed = np.empty((blocks, 64), dtype=np.uint64)
    signs = np.empty(blocks, dtype=np.uint64)
    pack = bind(libs[1], "pack")
    pack(masks.ctypes.data, packed.ctypes.data, count)
    outputs = [np.empty_like(reference) for _ in libs]
    functions = [bind(lib, "phase_batch") for lib in libs]
    packed_eval = bind(libs[1], "packed_eval")
    actions = [
        lambda: functions[0](masks.ctypes.data, outputs[0].ctypes.data, count),
        lambda: functions[1](masks.ctypes.data, outputs[1].ctypes.data, count),
        lambda: pack(masks.ctypes.data, packed.ctypes.data, count),
        lambda: packed_eval(packed.ctypes.data, signs.ctypes.data, blocks),
    ]
    timings = [[] for _ in actions]
    for rep in range(36):
        for offset in range(len(actions)):
            index = (offset + rep) % len(actions)
            start = perf_counter_ns()
            actions[index]()
            elapsed = perf_counter_ns() - start
            if rep >= 4:
                timings[index].append(elapsed)
        if any(not np.array_equal(output, reference) for output in outputs):
            raise RuntimeError("Batch disagrees with the exact solver")
        decoded = np.unpackbits(signs.view(np.uint8), bitorder="little")[:count]
        if not np.array_equal(decoded, reference < 0):
            raise RuntimeError("Packed output disagrees with the exact solver")
    for label, samples in zip(
        ("Existing gates", "Bitsliced end-to-end", "Packing only", "Packed evaluation only"),
        timings,
    ):
        print(f"{label}: {median(samples) / 1e6:.3f} ms")
    print("All 100,000 results matched exactly across 32 timed trials.")


if __name__ == "__main__":
    main()

"""Benchmark AVX2 gate evaluation and one-time packing across three circuits."""

import ctypes as ct
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

import numpy as np

from neural_interference import bits, compile_plan, run_plan

PACKERS = """
#[no_mangle]
pub unsafe extern "C" fn expand_signs(
    signs: *const u64, output: *mut i64, count: usize, magnitude: i64,
) {
    let signs = std::slice::from_raw_parts(signs, count.div_ceil(64));
    let output = std::slice::from_raw_parts_mut(output, count);
    for (&word, chunk) in signs.iter().zip(output.chunks_mut(64)) {
        for (bit, value) in chunk.iter_mut().enumerate() {
            *value = magnitude - (((word >> bit) & 1) as i64) * (2 * magnitude);
        }
    }
}

#[no_mangle]
pub unsafe extern "C" fn pack_direct(input: *const u64, packed: *mut [[u64; 4]; 64], count: usize) {
    let input = std::slice::from_raw_parts(input, count);
    let packed = std::slice::from_raw_parts_mut(packed, count.div_ceil(256));
    for (queries, target) in input.chunks(256).zip(packed) {
        let mut rows = [[0u64; 64]; 4];
        for (block, lane) in queries.chunks(64).zip(&mut rows) {
            lane[..block.len()].copy_from_slice(block);
            transpose(lane);
        }
        for i in 0..64 {
            target[i] = [rows[0][i], rows[1][i], rows[2][i], rows[3][i]];
        }
    }
}

#[no_mangle]
pub unsafe extern "C" fn pack_vector(input: *const u64, packed: *mut [[u64; 4]; 64], count: usize) {
    let input = std::slice::from_raw_parts(input, count);
    let packed = std::slice::from_raw_parts_mut(packed, count.div_ceil(256));
    for (queries, target) in input.chunks(256).zip(packed) {
        let mut padded = [0u64; 256];
        let queries = if queries.len() == 256 {
            queries
        } else {
            padded[..queries.len()].copy_from_slice(queries);
            &padded
        };
        let mut rows = [_mm256_setzero_si256(); 64];
        for i in 0..64 {
            rows[i] = _mm256_set_epi64x(queries[192+i] as i64, queries[128+i] as i64,
                                       queries[64+i] as i64, queries[i] as i64);
        }
        let mut mask = 0x0000_0000_ffff_ffffu64;
        for shift in [32, 16, 8, 4, 2, 1] {
            let bitmask = _mm256_set1_epi64x(mask as i64);
            let shift_count = _mm_cvtsi32_si128(shift as i32);
            for block in (0..64).step_by(2*shift) {
                for i in block..(block+shift) {
                    let j = i + shift;
                    let diff = _mm256_and_si256(
                        _mm256_xor_si256(_mm256_srl_epi64(rows[i], shift_count), rows[j]),
                        bitmask,
                    );
                    rows[i] = _mm256_xor_si256(rows[i], _mm256_sll_epi64(diff, shift_count));
                    rows[j] = _mm256_xor_si256(rows[j], diff);
                }
            }
            mask ^= mask << (shift >> 1);
        }
        for (plane, row) in target.iter_mut().zip(rows) {
            _mm256_storeu_si256(plane.as_mut_ptr().cast(), row);
        }
    }
}
"""


def load_script(path, name):
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def vector_source(scalar):
    lines = ["use std::arch::x86_64::*;", "#[inline(always)]",
             "unsafe fn network(planes: &[[u64; 4]; 64]) -> __m256i {"]
    for name, expr in re.findall(r"let (p\d+) = ([^;]+);", scalar):
        terms = [
            "_mm256_set1_epi64x(-1)" if term == "u64::MAX" else
            f"_mm256_loadu_si256({term}.as_ptr().cast())"
            for term in expr.split(" ^ ") if term != "0"
        ]
        folded = terms[0] if terms else "_mm256_setzero_si256()"
        for term in terms[1:]:
            folded = f"_mm256_xor_si256({folded}, {term})"
        lines.append(f"    let {name} = {folded};")
    terms = re.findall(r"\((p\d+) & (p\d+)\)", scalar.split("    let mut shift")[0])
    products = [f"_mm256_and_si256({a}, {b})" for a, b in terms]
    combined = products[0]
    for product in products[1:]:
        combined = f"_mm256_xor_si256({combined}, {product})"
    return "\n".join([*lines, f"    {combined}", "}", """
#[no_mangle]
pub unsafe extern "C" fn wide_eval(input: *const [[u64; 4]; 64], output: *mut [u64; 4], count: usize) {
    let input = std::slice::from_raw_parts(input, count);
    let output = std::slice::from_raw_parts_mut(output, count);
    for (planes, signs) in input.iter().zip(output) {
        _mm256_storeu_si256(signs.as_mut_ptr().cast(), network(planes));
    }
}
"""])


def bind(lib, name):
    function = getattr(lib, name)
    function.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t]
    function.restype = None
    return function


def main():
    directory = Path(__file__).resolve().parent
    gate = load_script(directory.parent / "gate-comparison" / "benchmark.py", "gate")
    sliced = load_script(directory.parent / "bitslice-comparison" / "benchmark.py", "sliced")
    data = json.loads(Path("interference_example.json").read_text())
    n, linear = data["n"], data["linear"]
    masks = np.random.default_rng(17019).integers(0, 1 << n, 100_000, dtype=np.uint64)
    blocks = 4 * ((len(masks) + 255) // 256)
    packed = np.zeros((blocks, 64), dtype=np.uint64)
    wide = np.empty((blocks // 4, 64, 4), dtype=np.uint64)
    plans, kernels = [], []
    for offset in (0, 5, 17):
        edges = sorted(tuple(sorted(((x+offset) % n, (y+offset) % n))) for x,y in data["edges"])
        plan = compile_plan(n, edges, 1)
        assert not plan[1], "Benchmark circuits must have full support"
        plans.append(plan)
        source, _, _ = gate.gate_source(n, plan, linear)
        scalar = sliced.bitsliced_source(source, 1 << (n - len(plan[0])))
        path = directory / f"stage_{offset}.rs"
        path.write_text(scalar + "\n" + vector_source(scalar).replace("fn network", "fn wide_network").replace("network(planes)", "wide_network(planes)") + PACKERS)
        output = path.with_suffix(".so")
        subprocess.run([sys.argv[1], "--edition=2021", "--crate-type=cdylib",
                        "-C", "opt-level=3", "-C", "target-cpu=native", "-C", "panic=abort",
                        str(path), "-o", str(output)], check=True)
        kernels.append(ct.CDLL(str(output)))
    pack = bind(kernels[0], "pack")
    direct = bind(kernels[0], "pack_direct")
    vector_pack = bind(kernels[0], "pack_vector")
    expand = kernels[0].expand_signs
    expand.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t, ct.c_int64]
    expand.restype = None
    direct_wide = np.empty_like(wide)
    vector_wide = np.empty_like(wide)
    scalar = [bind(lib, "packed_eval") for lib in kernels]
    vector = [bind(lib, "wide_eval") for lib in kernels]
    unpacked = [bind(lib, "phase_batch") for lib in kernels]
    signs64 = [np.zeros(blocks, dtype=np.uint64) for _ in plans]
    signs256 = [np.zeros(blocks, dtype=np.uint64) for _ in plans]
    full_results = [np.empty(len(masks), dtype=np.int64) for _ in plans]
    expanded_u64 = [np.empty_like(result) for result in full_results]
    expanded_avx2 = [np.empty_like(result) for result in full_results]

    def fill_packed():
        pack(masks.ctypes.data, packed.ctypes.data, len(masks))

    def convert_layout():
        np.copyto(wide, packed.reshape(-1, 4, 64).transpose(0, 2, 1))

    def evaluate(functions, input_buffer, outputs, count):
        for function, output in zip(functions, outputs):
            function(input_buffer.ctypes.data, output.ctypes.data, count)

    fill_packed()
    convert_layout()
    direct(masks.ctypes.data, direct_wide.ctypes.data, len(masks))
    vector_pack(masks.ctypes.data, vector_wide.ctypes.data, len(masks))
    assert np.array_equal(wide, direct_wide)
    assert np.array_equal(wide, vector_wide)
    actual_blocks = (len(masks) + 63) // 64
    direct_signs = [np.zeros(blocks, dtype=np.uint64) for _ in plans]
    vector_signs = [np.zeros(blocks, dtype=np.uint64) for _ in plans]

    def pipeline(kind):
        if kind == "two-step":
            fill_packed()
            convert_layout()
            evaluate(vector, wide, signs256, len(wide))
        elif kind == "u64":
            fill_packed()
            evaluate(scalar, packed, signs64, actual_blocks)
        elif kind == "direct":
            direct(masks.ctypes.data, direct_wide.ctypes.data, len(masks))
            evaluate(vector, direct_wide, direct_signs, len(wide))
        else:
            vector_pack(masks.ctypes.data, vector_wide.ctypes.data, len(masks))
            evaluate(vector, vector_wide, vector_signs, len(wide))

    def expand_results(sign_buffers, results):
        for signs, output, plan in zip(sign_buffers, results, plans):
            expand(signs.ctypes.data, output.ctypes.data, len(masks),
                   1 << (n - len(plan[0])))

    def complete(kind, signs, results):
        pipeline(kind)
        expand_results(signs, results)

    actions = [
        ("Three independent calls, full outputs",
         lambda: evaluate(unpacked, masks, full_results, len(masks))),
        ("One pack", fill_packed),
        ("AVX2 layout conversion", convert_layout),
        ("Three packed u64 kernels",
         lambda: evaluate(scalar, packed, signs64, actual_blocks)),
        ("Three packed AVX2 kernels",
         lambda: evaluate(vector, wide, signs256, len(wide))),
        ("Pack and evaluate three: u64", lambda: pipeline("u64")),
        ("Pack and evaluate three: two-step AVX2", lambda: pipeline("two-step")),
        ("Pack and evaluate three: direct AVX2 layout", lambda: pipeline("direct")),
        ("Pack and evaluate three: AVX2 transpose", lambda: pipeline("vector")),
        ("Expand three outputs in Rust", lambda: expand_results(vector_signs, expanded_avx2)),
        ("Full u64 pipeline", lambda: complete("u64", signs64, expanded_u64)),
        ("Full direct AVX2 pipeline", lambda: complete("vector", vector_signs, expanded_avx2)),
    ]
    samples = [[] for _ in actions]
    for trial in range(36):
        for j in range(len(actions)):
            i = (j + trial) % len(actions)
            start = perf_counter_ns()
            actions[i][1]()
            elapsed = perf_counter_ns() - start
            if trial >= 4:
                samples[i].append(elapsed)
    start = perf_counter_ns()
    for _ in range(32):
        for signed, output in zip(signs64, full_results):
            negative = np.unpackbits(signed.view(np.uint8), bitorder="little")[:len(masks)]
            np.multiply(negative, -(1 << (n + 1 - len(plans[0][0]))), out=output, dtype=np.int64)
            output += 1 << (n - len(plans[0][0]))
    decode_ms = (perf_counter_ns() - start) / 32e6
    for plan, exact, a, b, c, d, expanded_a, expanded_b in zip(
        plans, full_results, signs64, signs256, direct_signs, vector_signs,
        expanded_u64, expanded_avx2,
    ):
        reference = np.fromiter((run_plan(n, plan, int(x) ^ linear) for x in masks),
                                dtype=np.int64, count=len(masks))
        assert np.array_equal(exact, reference)
        assert np.array_equal(a[:actual_blocks], b[:actual_blocks])
        assert np.array_equal(a[:actual_blocks], c[:actual_blocks])
        assert np.array_equal(a[:actual_blocks], d[:actual_blocks])
        assert np.array_equal(expanded_a, reference)
        assert np.array_equal(expanded_b, reference)
    for (label, _), times in zip(actions, samples):
        print(f"{label}: {median(times)/1e6:.3f} ms")
    print(f"Expand three packed outputs with NumPy: {decode_ms:.3f} ms")
    print("300,000 exact results matched.")


if __name__ == "__main__":
    main()

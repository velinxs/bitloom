# Engine: bytes

## What it solves

One pass over a byte buffer that produces any of: how many bytes are in a set, how many
unbroken runs of such bytes start, and a same-length copy with bytes replaced by a table.
Line counts, word counts, character class counts, case conversion, cleaning control bytes.

## When to use it, and when not

Use it when what happens to a byte depends on that byte alone, or for runs, also on the
byte before. Do not use it for multi-byte patterns (`patterns`), for anything that depends
on more context (quotes, escapes, UTF-8 sequences), or when output length differs from input.

## Operations and data

- Operations: `byte_count`, `run_count`, `byte_map`. Input: `byte_buffer`. Output: `count`, `counts` or `byte_buffer`.
- Requires a pure, deterministic function without floating point. For `run_count`, set
  `depends_on_neighbours` to false in the description: a run depends only on the previous byte.
- Works on a stream: the same `State` carries totals and an open run from one piece to the next.

## Strategies and search space

`loop`: `plain`, `separate` (one simple loop per output), `table` (256-entry tables) or
`vector` (32 or 64 bytes at a time). Vector recipes also choose `level` (avx2, avx512),
`unroll` (1, 2, 4), `share` (put several outputs' lookups in one table) and, per output,
`how` (`ranges`, `shuffle`, and for the map `nibbles`).

## Hardware and compilers

x86-64. AVX2 or AVX-512 versions check the processor while running and fall back to the
plain loop. Rust through Cargo; C++17 through `c++` (GCC or Clang), using target attributes.

## Limits

At most one map. A replacement must be one byte for one byte.

## Settings

`{"outputs": [{"name": "lines", "kind": "count", "in": "10"},
              {"name": "words", "kind": "runs", "not_in": "9-13 32"},
              {"name": "lower", "kind": "map", "changes": [{"in": "65-90", "add": 32}]}]}`

## Output

Rust: `scan(input, [output,] &mut State)`. C++ (`"language": "cpp"`, `--out file.hpp`): a
header with `namespace bitloom_JOB { struct State; void scan(const uint8_t*, [uint8_t*,] size_t, State*); }`.

## Correctness

The judge checks every version, in either language, against the original code on its own
inputs: all lengths to 300, every byte at every block position, and the same input fed in
uneven pieces to check that streaming works.

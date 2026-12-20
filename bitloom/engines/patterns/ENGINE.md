# Engine: patterns

## What it solves

Finding every occurrence of many fixed byte patterns at once, such as virus signatures,
keyword lists or markers, where `??` stands for any one byte.

## When to use it, and when not

Use it when the result is the list of matches (pattern and offset) of a fixed list of
patterns. Do not use it for regular expressions with repetition or classes, for ignoring
case, or when the patterns change while the program runs.

## Operations and data

- Operations: `pattern_matching`, `substring_search`, `signature_scanning`.
- Input: `byte_buffer` or `byte_stream`. Output: `matches`, sorted by offset and then pattern.
- Requires a pure, deterministic function without floating point.

## Strategies and search space

A quick filter finds places that might start a match; an exact check decides. `loop`:
`library` (the aho-corasick package, the ordinary way), `bits` (one bit table indexed by a
scramble of four bytes) or `vector` (AND gates on 16-entry lookups, 32 or 64 positions at a
time). Recipes also choose which four-byte window of each pattern the filter looks for,
and for vectors the level, depth, number of groups, grouping and unrolling.

## Hardware and compilers

x86-64. Vector versions check the processor while running. Rust only for now.

## Limits

Each pattern needs four fixed bytes in a row within its first 256 bytes. No C++ output yet.

## Settings

`{"signatures": "patterns.ndb"}`, one pattern per line as `Name:0:*:hex`.

## Correctness

The judge checks every version against the original code on its own inputs, plus every
pattern whole, damaged, cut off, next to another and at every alignment, and with the input
fed through in pieces so patterns are cut at every place.

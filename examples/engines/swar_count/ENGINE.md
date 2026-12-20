# Engine: swar_count

Made from the template, as the example of a project-local engine.

## What it solves

Counts how many bytes of a buffer belong to a small set of byte values, such as line ends.

## When to use it, and when not

Use it when the result is one count, and whether a byte counts depends on that byte alone.
Do not use it when a byte's meaning depends on its neighbours (use `bytes` for runs), when
several counts are needed in one pass (use `bytes`), or for multi-byte patterns (`patterns`).

## Operations and data

- Operation: `byte_count`. Input: `byte_buffer`. Output: `count`.
- The function must be pure and deterministic, without floating point, and must not depend on neighbouring bytes.

## Strategies and search space

A recipe is `{"strategy": "plain" | "table" | "unrolled" | "swar", "lanes": 2-16, "words": 1-8}`.
`swar` reads eight bytes as one 64-bit number and marks set members with a bit trick that
cannot carry between bytes; it is tried for sets of up to eight bytes.
`plain` compares each byte. `table` reads a 256-entry table. `unrolled` keeps several
totals so the processor can work on several bytes at once. `mutate` changes the strategy
or the number of lanes.

## Hardware and compilers

Plain code only, so any processor. Rust through Cargo, C++17 through `c++`.

## Limits

One set and one count. No streaming: the whole buffer must be given at once.

## Settings

`{"in": "10 13"}`: byte values, and first-last ranges.

## Example

`examples/job.json` counts line ends. `examples/contest.json` in the repository lets it race
the built-in `bytes` engine on the same job.

## Correctness

The judge compares every version with `plain` and with the original code, on its own
inputs and on `awkward` ones. An engine never approves its own versions, and there is no
benchmark file here on purpose: all timing happens in the judge, the same for every engine.

## Making the C++ side

`generators/cpp.py` returns, for each version, C++ with `extern "C"` functions named after
a tag, and Rust that declares those functions and defines `judged`. The judge links them,
so C++ versions are checked against the same original as Rust ones.

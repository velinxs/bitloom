---
name: bitloom
description: Use when a Rust, C or C++ function that works through bytes or text is too slow, or when writing a new one where speed matters, such as scanners, filters, parsers, counters, cleaners and checksums. Picks or builds an optimization engine for the problem, then keeps a faster version only if it matches the original and beats it on real data.
---

# Bitloom

You decide what kind of problem the code is and describe it to an engine. The engine writes
many versions. A separate judge compares each with the original code, times them, and keeps
the original if nothing beats it. Never edit the generated file, and never weaken the judge.

## 1. Find out whether it matters

Time the whole program on realistic input and find the share spent in the function. For a
Rust, C or C++ program in a git checkout, `python3 -m bitloom profile PROJECT --run "PROGRAM ARGUMENTS"`
lists every function's share of processor time, measured on the files as they are now. For C and C++,
PROGRAM is its path after the build, and `--build "COMMAND"` says how to build it if that is not
plain Make or CMake. If it is
20% of the time, making it infinitely fast saves 20%. Below about 10%, say so and stop.

Start with the largest share. After each fix, time everything again: once the slowest part
is fast, parts that were too small to matter may be most of what is left.

## 2. Choose an engine

Read what the function computes, not what it is called.

| The result depends on | Engine |
|---|---|
| Where any of a fixed list of byte patterns occur | `patterns` |
| Each byte alone, or whether a run of some kind of byte starts: counts, word counts, replacements | `bytes` |
| Something else, and a better algorithm or a well-known package exists | None. Use that |
| Something else, the function takes bytes, is pure, and is worth real effort | Write an engine |

**"None" is a good answer.** Sorting, hash maps, parsing with nested structure, waiting on
disk or network, and code that is slow because of its algorithm do not fit. Fix those the
ordinary way, and check the new code against the old one on many inputs.
Do not bend a function to fit an engine. If part of it fits, split it and do only that part.

`~/.cache/bitloom/history.jsonl` records what worked for earlier jobs, if the file is
there. When `XDG_CACHE_HOME` is an absolute path, the file is `$XDG_CACHE_HOME/bitloom/history.jsonl`.

## 3. Write the job

Put these beside each other in a folder. All paths are relative to the job file.

`job.json`:
```json
{
  "name": "short_name",
  "request": "what was asked for, in the user's words",
  "assumptions": ["anything you decided for them"],
  "engine": "bytes",
  "settings": {},
  "original": "original.rs",
  "examples": []
}
```

`original.rs` holds the existing code, copied unchanged, and a small bridge to the engine's
`Answer`. Replacing existing code always needs this, because it defines what is correct:
```rust
use super::common::Answer;
pub fn original(input: &[u8], answer: &mut Answer) {
    let (lines, words) = count(input);   // the existing function
    *answer = Answer { lines: lines as u64, words: words as u64 };
}
fn count(text: &[u8]) -> (usize, usize) { /* pasted as it was */ }
```
Bring along any constants the function needs. Keep the original in the project too, for
example in its tests, so that the finished program can be compared with it.

For new code with no original, leave that field out and give at least two examples. Work
the answers out from the request, not by running the tool. Include a near miss. In JSON,
write control characters as `\u000b`, or use `"hex"`.

### Engine `patterns`

`"settings": {"signatures": "patterns.ndb"}`, one pattern per line as `Name:0:*:hex`. Names
use letters, digits and `. _ - /`. Make hex with `printf '%s' 'TEXT' | xxd -p | tr -d '\n'`.
`??` matches any one byte. Each pattern needs four fixed bytes in a row within its first
256 bytes. Blank lines and lines starting with `#` are skipped. Every name is unique. No
character classes and no ignoring case: search for the fixed part and check the rest after.
- `Answer` is `Vec<Hit>`, every match, sorted by `offset` and then `signature` (line number
  among the patterns, from 0). If the original numbers its patterns, keep the same order:
  ```rust
  use super::common::{Answer, Hit};
  pub fn original(input: &[u8], answer: &mut Answer) {
      *answer = find(input).into_iter()
          .map(|(at, i)| Hit { offset: at, signature: i as u32 }).collect();
  }
  ```
- Example: `{"text": "xxABCD", "matches": [["Name", 2]]}`. `"hex"` may replace `"text"`.
- Use: empty `hits` first, then `signatures::scan(&bytes, &mut hits)`, or
  `scan_stream(&mut file, &mut buffer, &mut hits)?` for files. Both append, then sort the
  matches they added. Names are in `SIGNATURES[hit.signature as usize].name`.

### Engine `bytes`

Sets of bytes are decimal values and ranges, such as `"48-57 95"`. Take them from the code,
not from habit: "whitespace" differs between programs. An output's name is lowercase and
starts with a letter, such as `word_count`. Where `changes` overlap, the first one that
covers a byte applies. `add` wraps inside one byte. `become` replaces the byte.
```json
"settings": {"outputs": [
  {"name": "lines", "kind": "count", "in": "10"},
  {"name": "words", "kind": "runs", "not_in": "9-13 32"},
  {"name": "clean", "kind": "map", "changes": [{"in": "65-90", "add": 32}, {"in": "0-8", "become": 63}]}
]}
```
- `Answer` has a `u64` per count or runs, and a `Vec<u8>` for the map, by these names.
- Example: `{"text": "Hi\n", "lines": 1, "words": 1, "clean": "hi\n"}`.
- Use: `let mut state = State::default(); scan(&input, &mut output, &mut state);` with
  `output` the same length as `input`, and no `output` if there is no map. Read the totals
  from `state`. For a stream, call again with the same `state`.

### C and C++

Keep the project in its own language. Translating working code adds mistakes, not speed.

First look for an ordinary fix, written in C or C++: a better algorithm, a hash map, less
copying and allocating, data laid out so that it is read in order, a missing `-O2`, or a
library the project already uses. Most slow functions need this and no engine.

Use an engine when the function fits one and the patterns or rules are fixed when the program
is built. Patterns loaded while running do not fit. The engine's output is Rust, so the
project then needs `rustc` to build. Say so in your report, and weigh that cost: if plain C is
nearly as fast, prefer it.
1. Put the C function in `original.c` (or `.cpp`), copied unchanged, and name it in the job:
   `"native": ["original.c"]`. In C++, put `extern "C"` before the function.
2. `original.rs` only passes the input on:
   ```rust
   use super::common::Answer;
   extern "C" { fn count_words(text: *const u8, length: usize) -> u64; }
   pub fn original(input: &[u8], answer: &mut Answer) {
       answer.words = unsafe { count_words(input.as_ptr(), input.len()) };
   }
   ```
3. Beside the generated `fast.rs`, write a small `bridge.rs` with `mod fast;` and one
   `#[no_mangle] pub unsafe extern "C" fn` with the C function's name and arguments. A null
   pointer with length 0 is not a valid slice: return early. Give memory back the way C expects.
4. Have the project's own build make a library from it and link it:
   `rustc --edition 2021 -O -C panic=abort --crate-type=staticlib bridge.rs -o libfast.a`.

Whichever way, keep the old function in a test and compare the two on many inputs: empty,
short, every length up to 300, random, and real. Build that test with
`-fsanitize=address,undefined` as well. Never read past the end of a buffer, even when the
answer would not change. Functions with special instructions need
`__attribute__((target("avx2")))`, a check with `__builtin_cpu_supports`, and a plain version.

### Your own engine

Read `bitloom/engines/__init__.py`, which explains every method, and `bytes.py` as a model.
Put a class `Engine` in a `.py` file beside the job and name that file in `"engine"`. List
the ordinary good ways of writing the function in `ordinary()`, so that yours has to beat
them. A custom engine must have `original`. If the judge reports a wrong answer, the engine
is wrong.

## 4. Run it

Run from the plugin's root folder, or from anywhere if `PYTHONPATH` already holds it.

```sh
python3 -m bitloom check path/to/job.json
python3 -m bitloom build path/to/job.json --sample DATA --out path/to/src/fast.rs
```
`check` confirms the settings, examples and original agree. If not, find out which is wrong.
DATA is a file or folder of real typical input, at least 128 KiB and better 16 MiB. Do not
invent it. A build takes 10 to 90 seconds. Let nothing else run meanwhile. Results are kept
in `~/.cache/bitloom`, or in `$XDG_CACHE_HOME/bitloom` when that variable is an absolute path.
Never point `--cache` at a folder that came with a project. Build on the kind of CPU that will run the
program. Elsewhere the result stays correct but slower.

## 5. Put it in and measure again

The generated file is a module named after the file: `src/fast.rs` needs `mod fast;` and is
called as `fast::scan`. Add packages named at its top, if any. Totals are `u64`.

Run the project's own tests. Then write one that compares the new function with the kept
original on many inputs: empty, short, random, real, and with invalid text. Compare the whole program's output and time before and after, and against an obvious tool if there is
one. When timing, send output through a pipe, since some tools stop early if it is discarded.
Do not read whole files into memory first, and reuse one output buffer. Creating large
buffers can cost more than the work.

## Report

Say which engine you chose and why, the speeds of `original`, `best ordinary` and `best
found`, and the whole program's time before and after. If `chosen_by_search` is false, say
that ordinary code won. Versions are tested on many inputs, not proven correct.

Needs Linux, Python 3.11+, and Rust with Cargo.

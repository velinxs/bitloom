---
name: bitloom
description: Use when a Rust, C or C++ function is too slow, or when writing a new one where speed matters, especially code that works through bytes or text, such as scanners, filters, parsers, counters, cleaners and checksums. Checks the available optimization engines first, uses or builds one when it fits, otherwise rewrites directly, and keeps a faster version only if it matches the original and beats it on real data.
---

# Bitloom

You work out what the code computes. The registry lists the engines that exist, the selector
says which fit, an engine writes many versions in Rust or C++, and a separate judge compares
each with the original code, times them, and keeps the original if nothing beats it by 2%.
Never edit a generated file, never weaken the judge, and never let an engine approve itself.

## 1. Find out whether it matters

Time the whole program on realistic input and find the share spent in the function. For a
Rust, C or C++ program in a git checkout, `python3 -m bitloom profile PROJECT --run "PROGRAM ARGUMENTS"`
lists every function's share of processor time, measured on the files as they are now. For C and C++,
PROGRAM is its path after the build, and `--build "COMMAND"` says how to build it if that is not
plain Make or CMake. If it is
20% of the time, making it infinitely fast saves 20%. Below about 10%, say so and stop.

Start with the largest share. After each fix, time everything again: once the slowest part
is fast, parts that were too small to matter may be most of what is left.

## 2. Check the engines first

Read what the function computes, not what it is called. Then, before rewriting anything:

1. `python3 -m bitloom engines` lists every engine with its operations, inputs, outputs,
   languages and requirements. Read the `ENGINE.md` of any that might fit. Engines made for
   this project live in `optimized/engines/` and are listed too.
2. Describe the function in `optimized/NAME/function.json`:
   ```json
   {"name": "count_lines", "operation": "byte_count", "input_type": "byte_buffer",
    "output_type": "count", "language": "cpp",
    "properties": {"pure": true, "deterministic": true, "floating_point": false,
                   "depends_on_neighbours": false},
    "needs_streaming": false, "mutates_input": false, "order_matters": true,
    "share_of_runtime": 0.31, "typical_input_bytes": 65536}
   ```
   Use the operation and type words the engines list. Every property an engine requires
   must be stated; one left out counts as not having it. Take the share from the profile.
   If the report lists `unknown_words` or `unstated_properties`, fix the description and run
   it again: a word of your own excludes every engine without saying so.
3. `python3 -m bitloom select optimized/NAME/function.json` holds every engine against the
   semantic, data, hardware and correctness rules, which exclude, and ranks the rest by
   performance potential. It gives a reason for each engine and a suggested path.
4. Choose a path and write `optimized/NAME/decision.json`:
   `{"function": "...", "path": "A", "engines_considered": ["bytes", "patterns"], "reason": "..."}`.
   Paths are A or B; anything else is refused.

| Path | When | What to do |
|---|---|---|
| A | An engine fits | Write a job for it (section 3). If several fit, list them all so they compete |
| B | None fits | `python3 -m bitloom new-engine NAME`, then section "A new engine" |
| none | Nothing is worth it, or the time is not in this code | Change nothing, and say why |

**Every speed-up comes from an engine.** Do not rewrite the slow function by hand, even when
you know a better algorithm: put that algorithm in an engine as a strategy, next to the
plain way and other ideas, and let the judge measure them all. That is what makes the result
reusable and measured on this processor rather than guessed. When an existing engine is
close but lacks your idea, add the idea to it as a strategy, or make a new engine.

`bitloom optimize` enforces this. It runs each job again itself, in the sandbox with an
empty cache, writes the generated file to the job's `"integrate"` place, keeps the report
in `optimized/NAME/evidence.json`, and then builds the program with the engine's plainest
version in that place. A change stays only if the search beat the original and the program
is clearly faster with the engine's choice than with its plainest version. So the rest of
your change must only connect the generated code: call it, pass it buffers, keep a test.

Do not pick an engine when the problem does not fit it; bending a function to fit would
change what it does. If part of a function fits, split it and give only that part to the engine.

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
  "language": "rust",
  "original": "original.rs",
  "examples": []
}
```
`language` is `rust`, `c` or `cpp`, the language of the file to produce; leave it out for Rust.
Inside `bitloom optimize`, the job also needs `"sample"`, typical input (a path relative to
the job), and `"integrate"`, the project file the generated code goes into (relative to the
top of the project).
An engine that does not list that language in its manifest cannot be used for it.

Several engines compete when the job lists them instead of `engine`, each with its own
settings and its own bridge to the same original code:
```json
"engines": [
  {"engine": "bytes", "settings": {...}, "original": "original_bytes.rs"},
  {"engine": "swar_count", "settings": {...}, "original": "original_swar.rs"}
]
```
Each searches with the same budget. Their winners then race on data no search saw, and the
original stays unless one is at least 2% faster. `examples/contest.json` is a full example.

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

Both built-in engines write C and C++ themselves: set `"language": "c"` or `"cpp"` and
`--out fast.h`. The judge compiles every version at -O3, as it does the original code,
links it into its test program, and compares it with the original as it does Rust versions.
The result is a header: in C++ everything sits in namespace `bitloom_JOBNAME`, in C every
name starts with `bitloom_JOBNAME_`. Vector instructions are used only after checking the
processor while running.
- `bytes`: `State` and `scan(input, [output,] n, &state)`. In C, start a state with `= {0}`.
- `patterns`: `scan(input, n, context, report)` calls `report(context, offset, signature)`
  for every match, in no particular order; names are in `SIGNATURES[signature].name`.
  For a stream, carry the last `LONGEST - 1` bytes into the next piece.

1. Put the existing C or C++ function in `original.c` (or `.cpp`), copied unchanged, and name
   it in the job: `"native": ["original.c"]`. In C++, put `extern "C"` before the function.
2. `original.rs` only passes the input on:
   ```rust
   use super::common::Answer;
   extern "C" { fn count_words(text: *const u8, length: usize) -> u64; }
   pub fn original(input: &[u8], answer: &mut Answer) {
       answer.words = unsafe { count_words(input.as_ptr(), input.len()) };
   }
   ```
3. Include the generated header, call it, and keep the old function in a test.

When only an engine that writes Rust fits, the project would need `rustc` to build. Say so,
and consider adding C output to that engine instead. To use Rust anyway: beside the generated
`fast.rs`, write `bridge.rs` with `mod fast;` and one `#[no_mangle] pub unsafe extern "C" fn`
with the C function's name and arguments (a null pointer with length 0 is not a valid slice:
return early), and build it with
`rustc --edition 2021 -O -C panic=abort --crate-type=staticlib bridge.rs -o libfast.a`.

Whichever way, compare old and new on many inputs: empty, short, every length up to 300,
random, and real, also built with `-fsanitize=address,undefined`. Never read past the end of
a buffer, even when the answer would not change. Functions with special instructions need
`__attribute__((target("avx2")))`, a check with `__builtin_cpu_supports`, and a plain version.

### A new engine

Make one when no engine fits. Put each way of solving the problem you can think of in it as
a strategy, including the better algorithm you would otherwise have written by hand. The
search and the judge then decide, on this processor, which wins.

1. `python3 -m bitloom new-engine NAME` copies `bitloom/engines/_template` to
   `optimized/engines/NAME`: a small working engine with `manifest.json`, `ENGINE.md`,
   `engine.py` (settings and recipes, no code writing) and `generators/rust.py` and
   `generators/cpp.py`, which turn a recipe into each language.
2. Change all of them. A recipe is plain data naming a strategy; the generators write it.
   List the ordinary good ways of writing the function in `ordinary()`, so that yours has to
   beat them, and inputs likely to break versions in `awkward()`.
3. In `manifest.json`, claim only what is implemented and tested. Run the engine's own test:
   `python3 -m unittest discover -s optimized/engines/NAME/tests`.
4. Use it through a job like any engine. An engine that does not ship with Bitloom must have
   `original`. If the judge reports a wrong answer, the engine is wrong.

Keep project details out of an engine, so it could later be moved into `bitloom/engines/`
for other projects. It stays project-local until it has been checked there.
`examples/engines/swar_count` was made this way.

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

A generated Rust file is a module named after the file: `src/fast.rs` needs `mod fast;` and is
called as `fast::scan`. Add packages named at its top, if any. Totals are `u64`. A generated
C++ header is included and called as `bitloom_JOBNAME::scan`.

Run the project's own tests. Then write one that compares the new function with the kept
original on many inputs: empty, short, random, real, and with invalid text. Compare the whole program's output and time before and after, and against an obvious tool if there is
one. When timing, send output through a pipe, since some tools stop early if it is discarded.
Do not read whole files into memory first, and reuse one output buffer. Creating large
buffers can cost more than the work.

## Report

Say which path you took and why (A or B), which engines were considered and what the selector said,
the speeds of `original`, `best ordinary` and `best found` for each engine, which won a
contest, and the whole program's time before and after. If `chosen_by_search` is false, say
that ordinary code won. Versions are tested on many inputs, not proven correct.

Needs Linux, Python 3.11+, Rust with Cargo, and for C++ output a C++17 compiler.

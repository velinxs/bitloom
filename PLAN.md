# Neural gate optimizer implementation plan

## Engine-first architecture, 20 December 2026

This section replaces the plan below where they differ. No neural networks or learned selection.

### What existed at commit 3e6f52f

| Asked for | State | Where |
|---|---|---|
| Profile, baseline, accept by 2% and 75% of pairs, reprofile | Done | `optimize.py`, `profile.py` |
| Independent judge: own inputs, held-out timing, interleaved rounds | Done | `judge.py`, `harness.rs` |
| Engine interface: ordinary, starts, mutate, version, describe, awkward | Done, Rust only | `engines/__init__.py` |
| Two engines, `bytes` and `patterns` | Done, Rust only | `engines/` |
| Cache with a fingerprint of everything read | Done | `__main__.py` |
| Sandboxed agent, any OpenAI-style API | Done | `sandbox.py`, `agent.py` |
| Engine-first skill | Missing: the skill said to try an ordinary fix first | `skills/bitloom/SKILL.md` |
| Manifests, discovery, template, selection with reasons | Missing | |
| Several engines competing | Missing: one engine per job | |
| C++ output | Missing: engines wrote Rust only | |
| `--budget 1` built 11 versions | Bug: starting recipes ignored the budget | `judge.search` |
| A tie could replace the original | Bug: an ordinary version listed first won ties | `judge.search` |

### Plan (all done, 20 December 2026; see the results below)

1. Fix the two judge bugs, and harden the mixed C and Rust profile.
2. Each engine becomes a folder with `manifest.json`, `ENGINE.md` and `engine.py`. `registry.py` reads manifests only, never engine code. `engines/_template/` is the starting point for new ones.
3. `selector.py` compares a function description, written by the agent, with every manifest. Hard requirements exclude; the rest only ranks. Every engine gets a stated reason.
4. A recipe stays language-free. `emit(recipe, language)` turns it into Rust or C++. The `bytes` engine gets a C++ generator that shares its vector plan with the Rust one; the judge links C++ versions into its harness through C functions.
5. A job may list several engines. Each searches with the same budget against the same original; the winners race on held-out data, and the original stays unless beaten by 2%.
6. Recipes that won are kept apart from CPU-specific results and are tried again first on other machines, still judged.
7. The skill and `optimize` make the agent check engines first and record path A or B with reasons. (Path C, a hand-written rewrite, was removed on review: every accepted change now comes from an engine, and `optimize` checks that itself.)
8. Tests for each part, a new engine made from the template, and a contest between two engines.

### Results

- `bitloom engines` and `bitloom select` read manifests only; a test puts `raise SystemExit`
  in an engine's code and shows that listing and selecting never run it.
- `--budget N` now builds at most N of the engine's versions; the ordinary versions and the
  original are measured on top and reported as `baselines`. A tie, or a gain under 2%,
  keeps the original (`judge.pick`, tested on exact ties and close calls).
- The `bytes` engine writes C++ as well as Rust, from the same recipes and the same vector
  plan. On 8.3 MB of text, C++ code counting lines and words and lower-casing ran at
  0.445 GB/s; the best ordinary C++ version at 1.17 GB/s; the C++ version the search found
  (AVX-512) at 14.9 to 15.7 GB/s over two runs. Its header gave the same answers as the
  original C++ function when fed in two pieces.
- `swar_count` was made with `bitloom new-engine` and races `bytes` in
  `examples/contest.json`. On line counting in C++: `bytes` 6.4x faster than the original;
  `swar_count` lost (3.4 GB/s against 3.9 for the original, which the compiler already
  vectorizes), and the tie rule kept the original for it.
- The mixed C and Rust profile could lose the C caller when `CARGO_ENCODED_RUSTFLAGS` was
  set, because Cargo then ignores `RUSTFLAGS` and the Rust code had no frame pointers (seen in
  the disassembly). Fixed and tested. The reviewer's failure could not be reproduced here, so
  this is the likely cause, not a proven one.

- Engine-only test against a hand rewrite (20 December, evening). The C++ log tool (written
  to be slow, for testing) spends 91% of its time finding 150 fixed phrases. Same program,
  input, model (Claude Sonnet) and one round each; five alternating runs:

  | Version | Time | Speed-up |
  |---|---:|---:|
  | Original | 11.03 s | – |
  | Claude's hand rewrite, old rules (bucket phrases by first byte) | 0.73 s | 15x |
  | Engine-only rules: Claude chose `patterns`, Bitloom searched 48 versions | 0.40 s | 27.6x |

  All three outputs are identical. In Bitloom's own rerun the search went from 0.0022 GB/s
  (original) and 0.32 GB/s (best ordinary) to 1.55 GB/s (AVX-512 filter, 16 groups). The
  attribution test confirmed the engine's choice, not Claude's other edits, made the
  difference. Claude's edits were connection code: calling the header, sorting the matches
  into the original order, and a test comparing old and new.

### Limits

- Both built-in engines now write Rust, C and C++ (December 20, later). Patterns in C: 0.61
  GB/s for the ordinary version, 16.9 GB/s for the one found; in C++ 0.62 and 14.4. Bytes in
  C: 0.42 for the original C++ code, 11.4 for the version found. All headers were used from
  real C and C++ programs built with every warning as an error, with the expected answers.
- `optimize` no longer accepts hand-written rewrites. It runs every engine job again itself, in
  the sandbox with an empty cache, writes the result in place of the agent's copy with an
  evidence file, and requires the program to be clearly faster with the engine's choice than
  with the engine's plainest version. Limit: engine code runs in the same Python process as
  the judge, so an engine written to cheat could still fake a result; the sandbox limits what
  it can reach, not what it can claim.
- Engines compete only when the job lists them, each with its own bridge to the original.
  Their winners are compared through each one's speed-up over the original in its own test
  program, timed in turns, since their answer types differ.
- The function description is written by the agent; the selector trusts it. A wrong
  description can only exclude an engine wrongly or include one that then fails the judge.
- Remembered recipes are tried first on another computer but always judged again there.
- x86-64 only for vector code; other processors get the plain versions.

## Status, 19 December 2026

This section replaces the plan below where they differ. The rest is kept as a record.

- **The network is out.** More training designs did not help (learning curve), and in nine equal-budget contests the network did not beat simple mutation: 22.2% against 22.4% faster gates. See `scratch/shared-xors/results.json`.
- **Gates were a small part of that job.** Packing and expanding took over 80% of the time, so a 21% gain on gates gave about 3% overall. Measure the whole job first.
- **The workflow is built**, and replaces product tasks 1 to 3 below. An LLM following `skills/bitloom/SKILL.md` chooses an engine, `bitloom/engines/` holds the engines, and `bitloom/judge.py` checks and times every version the same way.
- **Goal:** point it at a repository and get back a branch with its slow functions replaced.
- **`bitloom optimize` does that for Rust, C and C++ projects** (`bitloom/optimize.py`, `bitloom/projects.py`): profile, let an agent change a copy, check output, tests and speed, repeat.
- **Open:** other languages (Python next), engines for logic, numbers and memory layout, proofs of correctness (Rattle is a candidate), and CPUs other than x86-64.

> **For agentic workers:** Use Superpowers executing-plans or subagent-driven-development for the product tasks after design review. The separate research experiment can run first.

**Goal** — Turn a plain-language request or existing function into tested native code, using neural guidance only when it improves measured performance.

**Architecture** — A plugin skill teaches the coding agent to capture intent as a reference function and examples. A local engine profiles the workload, predicts which gate designs to try, compiles them and checks the results. The deployed function runs directly on the CPU.

**Tech stack** — Agent Skills, Python, NumPy and Rust. Start on x86-64 Linux with a portable scalar fallback and optional AVX2.

**Spec** — The product contract and experiment protocol below define the first milestone. The working example uses the existing phase calculations solely as a benchmark fixture.

## Product contract

An author can ask for a program in English, paste pseudocode or supply existing source. The agent writes an ordinary implementation in the project language, records the expected outputs and resolves ambiguities with the author. The engine accepts a pure, fixed-width batch function, a reference evaluator, representative inputs and a search budget. Only supported computations enter the optimizer. The rest of the application keeps its original implementation.

```text
English or pseudocode → agent + SKILL.md → reference function and examples
                                                ↓
                                 profiler and eligibility check
                                                ↓
                        ┌──→ neural ranking of candidate recipes
                        │                       ↓
                        │          build exact AND/XOR networks
                        │                       ↓
                        │           bitslice → SIMD → compile
                        │                       ↓
                        └── timings ← compare with reference and time
                                                ↓
                                keep baseline or cache faster build
                                                ↓
                             app calls native code on fresh inputs
```

The first neural model ranks choices in a bounded search. It receives structural features of proposed designs and timing feedback. The generator owns legal rewrites. The model never decides correctness. The full pipeline must include a reference path for unsupported operations and machines.

### Approaches

- **Chosen** — A reusable local optimizer plus a skill. This keeps model calls at build time and gives different agents the same benchmark and verification rules.
- **Skill alone** — Easy to distribute, but repeated timing, target checks and artifact management would rely on each agent implementing them consistently.
- **New language** — Gives the compiler direct control over semantics at the cost of a separate front end and ecosystem. The existing Pace draft is outside this milestone.

## Global constraints

- Optimize end-to-end native latency for a declared batch size, including all required input and output conversions. Report build and search cost separately.
- Support fixed-width bitwise operations first. Preserve byte order, signedness, overflow rules and the public interface. Route side effects and unsupported control flow through the reference path.
- Use exact comparisons for integer outputs. Label finite test evidence as sampled. Require checked rewrite identities or exhaustive equivalence before automatically replacing a function.
- Use CPU features detected on the deployment target. Choose a compatible cached binary or a portable implementation. No inference at runtime.
- Keep generated source, build flags, measured results and the original implementation together. Publish only after checks pass.

## Review focus

1. Ambiguous English can produce a consistent implementation of the wrong task.
2. A sign-only representation loses valid zero outputs on circuits with partial support.
3. A partial SIMD block can corrupt results or expose padding.
4. Timing noise and reused evaluation data can promote a slower implementation.
5. A stale binary can require unsupported CPU instructions or implement old semantics.

## Quick experiment

**Question** — Can the existing 16-unit MLP choose better gate designs than a fixed low-degree order and an equal-budget random search?

Use the original three related 42-bit circuits, with bit labels rotated by 0, 5 and 17. Each candidate selects elimination priorities, which change the parity expressions feeding the AND/XOR network. Keep the Rust compiler flags, direct AVX2 packing and full integer decoding identical. Each batch contains 100,000 inputs shared across three circuits. A single trial returns 300,000 signed integers.

- [x] Rebuild the fixed baseline. Check all timed candidates against the exact solver on a tuning batch.
- [x] For each of three seeds, share eight starting designs including the baseline. Let the MLP choose four further designs in two rounds, retraining with new native timings. Give random search four draws from the same pool. Also measure a simple low gate-count ranking for the same budget.
- [x] Freeze the fastest observed choice in each arm before using fresh inputs. Interleave 30 timed trials after warm-up. Compare every finalist with the reference.
- [x] Count a promising signal only if the MLP beats both the fixed order and random search by at least 5% in median paired time in at least two of three runs. Compare with gate count before investing in the model. Treat this as a pilot on one CPU and one circuit family.

### Decision from the pilot

**Keep neural ranking experimental.** It cleared the threshold in **0 of 3 runs**. Every design selected by the neural search was already in the eight shared starting options. Its four additional proposals never displaced a starter. This suggests measuring a small fixed set first, then testing whether a model trained across different workloads can improve on it.

| Seed | Fixed | Random search | Fewest XORs | Neural search | Neural time saved vs random, paired |
|---|---:|---:|---:|---:|---:|
| 101 | 0.467 ms | 0.375 ms | 0.398 ms | 0.375 ms | 0.0% |
| 202 | 0.402 ms | 0.471 ms | 0.382 ms | 0.471 ms | 0.0% |
| 303 | 0.402 ms | 0.359 ms | 0.381 ms | 0.381 ms | 1.0% |

The four runtime columns show separate medians. The last column takes the median of per-trial percentage savings, which can differ in direction when timings fluctuate. When two searches choose the same design, both use the same timing samples. All selected implementations matched the exact solver on 300,000 outputs per run. The first three inputs in each batch are repeated edge cases, followed by fresh random queries.

The pilot generated 48 recipes per seed. The MLP used five features of the parity expressions, including total XOR count and maximum expression length. It predicted log runtime and ranked which designs to compile. Each method got 12 measured candidates, 11 timing rounds per candidate and a 17-round retest of its top three. Overlapping candidates shared measurements. The test budget counts designs. Wall time for training and compilation was outside the timing comparison.

Reproduce on x86-64 Linux with AVX2, Python, NumPy and Rust, from the workspace root. The script imports the prior scratch generators, builds temporary libraries and refreshes the [raw trials](scratch/neural-gates/results.json). This run used a Xeon Platinum 8573C with rustc 1.100.1 and native CPU flags.

```sh
python -B scratch/neural-gates/pilot.py rustc
```

Another machine can pass its own path to rustc. The [pilot](scratch/neural-gates/pilot.py) exercises the search loop only. The plugin and automatic deployment remain proposed.

## Product tasks after review

### 1. Capture the reference

- [ ] In `tests/test_contract.py`, add `test_missing_width` and `test_reference_examples`. Require a clarification when width is unspecified and exact outputs for supplied examples. Run `python -m unittest tests.test_contract` to see both fail.
- [ ] Add `skills/native-optimizer/SKILL.md` and `optimizer/contract.py`. Define `validate(spec: dict) -> None` for input/output widths, operation list, reference, examples and target workload. Require explicit assumptions and a passing ordinary implementation before tuning.
- [ ] Rerun both tests and check that an unsupported operation keeps the ordinary function available.

### 2. Generate and verify native candidates

- [ ] In `tests/test_gates.py`, test XOR cancellation, zero outputs, and lengths 0, 1, 63, 64, 65, 255, 256 and 257. Run `python -m unittest tests.test_gates` and confirm missing implementations fail.
- [ ] Create `optimizer/gates.py` with `lower(spec: dict, recipe: dict) -> list` for typed input, AND, XOR and constant nodes. Replace prototype source-text extraction with explicit node references. Reject unsupported outputs and preserve the reference.
- [ ] Create `optimizer/rust.py` with `emit(nodes: list, target: str) -> str` for scalar, packed u64 and AVX2 implementations. Mask the final partial block and return exactly the requested number of answers.
- [ ] Run the gate tests and exhaustively compare small functions against their reference.

### 3. Choose, publish and reuse

- [ ] In `tests/test_search.py`, introduce wrong-output, timing-tie, stale-source and incompatible-CPU fixtures. Run `python -m unittest tests.test_search` and check that the missing engine fails.
- [ ] Create `optimizer/search.py` with `select(spec: dict, budget: int) -> dict`. Profile the baseline first, reject mismatches, enforce a candidate limit and hold out fresh inputs. Keep the baseline on a tie. Enable the MLP by default only after a repeatable advantage over cheap search.
- [ ] In `optimizer/cache.py`, implement `publish(result: dict) -> Path` and `lookup(spec: dict) -> Path | None`. Key by source and contract digest, generator and compiler versions, flags, target CPU features and workload profile. Publish atomically.
- [ ] Run `python -m unittest discover -s tests`. Confirm a second invocation loads the winning artifact without training and a changed target falls back safely. Measure an unrelated byte-processing workload before claiming generality.

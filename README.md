# Bitloom

Give Bitloom a slow Rust function that works through bytes or text. An LLM decides what kind of problem it is and picks an engine, or writes one. The engine produces many versions, and a separate judge keeps the fastest one that matches the original.

```text
slow function, or a request in English
   -> an LLM following skills/bitloom/SKILL.md picks an engine, writes one, or says none fits
   -> the engine writes many versions and changes the fastest ones again and again
   -> the judge compares each with the original code on inputs the judge makes itself
   -> the judge times them, finishing on data the search has not seen
   -> the winner becomes one Rust file, or the original stays if nothing beats it
```

| Engine | For |
|---|---|
| [patterns](bitloom/engines/patterns.py) | Finding many fixed byte patterns: scanners, secret detectors, filters |
| [bytes](bitloom/engines/bytes.py) | Counting bytes, counting runs such as words, and replacing bytes, in one pass |
| your own | Any pure function of bytes. Start from [the engine guide](bitloom/engines/__init__.py) |

The engine that writes a version never grades it. An engine written for one job can only be used with the original code to compare against.

## Try it

Needs Linux, Python 3.11 or newer, and Rust with Cargo. Run from this folder.

```sh
python3 -m bitloom check examples/miniclam/job.json
python3 -m bitloom build examples/miniclam/job.json --sample /usr/bin --out examples/miniclam/src/signatures.rs
cd examples/miniclam && cargo build --release
./target/release/miniclam -r /some/folder
```

[examples/miniclam](examples/miniclam/src/main.rs) is a small scanner in the style of clamscan. It is a demonstration, not an antivirus: it does not unpack archives and ships with harmless test patterns.

## Measured

### Choosing an engine

A fresh LLM agent was given a deliberately slow log tool and asked only to make it fast without changing the output. It was not told which engines might fit.

| Section | Its choice | Before | After |
|---|---|---:|---:|
| Counts and a cleaned copy | `bytes` | 94 ms | 8 ms |
| Find 150 phrases | `patterns` | 6,191 ms | 12 ms |
| CRC-32 checksum | none, wrote a known faster method | 40 ms | 9 ms |
| Ten most common names | none, used a hash map | 48 ms | 18 ms |

Most of that gain is from replacing naive code. Against the best ordinary versions the judge tried, the search code was 6.7 times faster for `bytes` and 2.7 times for `patterns`.

### A small virus scanner

Real ClamAV signatures, 134 MB of ordinary system files that were not used for tuning, one core of a Xeon Gold 6226, files already in memory. None of the programs found anything in these clean files. On a separate set with harmless planted patterns, all three found the same ones.

| Signatures | Search code: library | Search code: Bitloom | App with library | App with Bitloom | clamscan |
|---:|---:|---:|---:|---:|---:|
| 50 | 2.29 GB/s | 9.73 GB/s | 106 ms | 53 ms | 2,000 ms |
| 200 | 0.48 GB/s | 1.98 GB/s | 371 ms | 99 ms | 2,017 ms |
| 1,000 | 0.31 GB/s | 1.24 GB/s | 579 ms | 167 ms | 2,180 ms |

The library is the Rust `aho-corasick` package in the faster of its two settings. Comparing with clamscan is not like for like: it does more work on every file, even with archive and document parsing turned off as it was here.

With four patterns and one 21 MB log, the same app took 6 ms, ripgrep 12 ms and grep 23 ms. The first two figures are close enough that a one-off search does not need Bitloom. Ripgrep and grep also printed line numbers, which the app does not.

Versions are tested on many inputs. They are not proven correct.

## Security

Building a job can compile and run code from it, and there is no sandbox. Read [SECURITY.md](SECURITY.md) before using a job or repository you do not trust.

## Tests

```sh
python3 -m unittest discover -s tests
```

## Earlier experiments

Bitloom began by asking whether a small neural network could choose faster logic circuits. It did not beat simple mutation, so the engine uses mutation. See the [plan](PLAN.md), the [gate timing test](scratch/neural-gates/gates_only.py), the [shared XOR contest](scratch/shared-xors/experiment.py) and the original [learning curve](scratch/neural-gates/learning_curve.py). `pace/` and `phase_language.py` are earlier prototypes and are not part of the engine.

```sh
python -B -c 'from neural_interference import verify; verify()'
python -B scratch/neural-gates/check_curve.py
```

## License

[Apache License 2.0](LICENSE)

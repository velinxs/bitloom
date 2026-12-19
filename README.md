# Bitloom

**Bitloom makes slow code faster without changing what it does.**

You give it a slow piece of code. It writes many new versions, throws out any that give a wrong answer, and hands you the fastest one that's left.

![Slow code goes in. Bitloom writes many versions. A judge rejects the wrong and slow ones. The fastest correct version comes out.](docs/how-it-works.svg)

Think of a cooking contest. Many cooks try to make your recipe faster. A judge tastes every dish, rejects any that taste different, and picks the quickest cook. If nobody beats you, you keep your own recipe.

## Does it work?

We gave an AI agent a slow log tool, built to be slow for this test, and said only "make it fast, keep the output the same."

| | Time |
|---|---:|
| Before | 6.35 seconds |
| After | **0.07 seconds** |

The output was identical on every file we compared.

To be fair, most of that came from replacing badly written code. Compared with good, ordinary code, the parts Bitloom wrote were **2.7 and 6.7 times faster**. The agent fixed two of the four slow parts without Bitloom, because an ordinary fix was better.

## What can it speed up?

Today, code written in **Rust** that reads through text or raw data:

- **Finding things**, such as virus signatures, leaked passwords or keywords in logs
- **Counting things**, such as lines, words or digits
- **Cleaning things up**, such as lowercasing text or removing odd characters

It won't help code that is slow because it waits for a website, a disk or a database.

## Who does what?

- **The AI** (Claude Code or a similar assistant) reads your code, works out what kind of problem it is, and picks an *engine*.
- **The engine** writes the versions. There is one for [finding patterns](bitloom/engines/patterns.py) and one for [counting and cleaning](bitloom/engines/bytes.py). The AI can also [write a new one](bitloom/engines/__init__.py).
- **The judge** compares every version with your original on more than a thousand tricky inputs, then times them. The engine never grades its own work.

The AI is only used while building. Your finished program is plain Rust with no AI inside.

## Try it

You need Linux, Python 3.11 or newer, and [Rust](https://rustup.rs). This builds a small virus scanner:

```sh
git clone https://github.com/velinxs/bitloom
cd bitloom
python3 -m bitloom build examples/miniclam/job.json --sample /usr/bin --out examples/miniclam/src/signatures.rs
cd examples/miniclam
cargo build --release
./target/release/miniclam -r /some/folder
```

It is a demo, not a real antivirus. It only looks for harmless test patterns.

### Use it on your own code

With [Claude Code](https://claude.com/claude-code), start it in your project with Bitloom loaded:

```sh
claude --plugin-dir /path/to/bitloom
```

Then say something like "make `count_words` faster." Claude follows [these instructions](skills/bitloom/SKILL.md). Other AI assistants can follow the same file.

## Stay safe

- **Only use it on code you trust.** Bitloom runs the code it is given, and nothing walls that code off from your computer. Read [SECURITY.md](SECURITY.md).
- **Tested does not mean proven.** Every version is checked on many inputs, but a rare mistake could slip through. Keep your own tests.

This is an early research project.

## More numbers

<details>
<summary>The virus scanner, compared with other tools</summary>

Real ClamAV signatures, 134 MB of ordinary system files not used for tuning, one core of a Xeon Gold 6226, files already in memory.

| Signatures | App using a standard library | App using Bitloom | clamscan |
|---:|---:|---:|---:|
| 50 | 106 ms | **53 ms** | 2,000 ms |
| 200 | 371 ms | **99 ms** | 2,017 ms |
| 1,000 | 579 ms | **167 ms** | 2,180 ms |

The library is Rust's `aho-corasick` in the faster of its two settings. Comparing with clamscan is not like for like, because it does more work on every file. None of the programs found anything in these clean files. On a separate set with harmless planted patterns, all three found the same ones.

</details>

<details>
<summary>The log tool, part by part</summary>

| Part | What the agent chose | Before | After |
|---|---|---:|---:|
| Counts and a cleaned copy | Bitloom's `bytes` engine | 94 ms | 8 ms |
| Find 150 phrases | Bitloom's `patterns` engine | 6,191 ms | 12 ms |
| Checksum | a known faster method | 40 ms | 9 ms |
| Ten most common names | a hash map | 48 ms | 18 ms |

</details>

<details>
<summary>Where the idea came from, and running the tests</summary>

Bitloom began by asking whether a small neural network could design faster logic circuits. Making small random changes to the best circuits worked just as well, so that is what Bitloom does now. The experiments are in `scratch/`, and the [plan](PLAN.md) tells the story. `pace/`, `phase_language.py` and the other files at the top level are early prototypes.

```sh
python3 -m unittest discover -s tests
```

</details>

## License

[Apache License 2.0](LICENSE)

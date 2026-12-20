# Bitloom

**Bitloom makes slow code faster without changing what it does.**

You give it a slow piece of code. It writes many new versions, checks that each one gives the same answers as yours, and hands you the fastest.

[![Animation: how Bitloom works, from logic gates to the finished result](docs/explainer.gif)](docs/explainer.mp4)

*74 seconds, no sound. Click it for the [sharper video](docs/explainer.mp4).*

## The short version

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

Compared with **Python**, on the same 17 MB log and one CPU core:

| Job | Simple Python loop | Python's fast built-ins | Bitloom |
|---|---:|---:|---:|
| Count and clean up text | 2,347 ms | 552 ms | **8 ms** |
| Find 150 phrases | not tried | 1,097 ms | **11 ms** |

Much of that gap is Rust being faster than Python. Any good Rust code would close a lot of it.

## Wait, what are logic gates doing here?

Say you want to find the word "virus" in a big file.

1. **The simple way** looks at one letter, then the next, then the next.
2. **The fast way** grabs 64 letters and asks all of them at the same moment: "Are you a *v*?" Every letter answers 1 for yes or 0 for no.
3. It asks again: "Is the letter after you an *i*?" and "Is the one after that an *r*?"
4. An **AND gate** combines the answers. It says yes only where *every* answer was yes. Almost every spot drops out at once, and only the few left get a full check.

**Low-level code** means spelling out those steps for the chip, one instruction at a time. It is fast, but fiddly and easy to get wrong.

**Why time everything?** Chips are hard to predict. In one of our tests, a version with about half the steps was only 9% faster. So Bitloom doesn't guess. It runs each version many times on real data and goes by the stopwatch.

## What can it speed up?

`bitloom optimize` works on whole programs written in **Rust, C or C++**. Bitloom's own engines help with code that reads through text or raw data:

- **Finding things**, such as virus signatures, leaked passwords or keywords in logs
- **Counting things**, such as lines, words or digits
- **Cleaning things up**, such as lowercasing text or removing odd characters

It won't help code that is slow because it waits for a website, a disk or a database.

## Who does what?

- **The AI** (Claude Code or a similar assistant) reads your code and works out what it computes.
- **The engines** each know one kind of problem, and write many versions of a function in Rust or C++. There is one for [finding patterns](bitloom/engines/patterns/ENGINE.md) and one for [counting and cleaning](bitloom/engines/bytes/ENGINE.md). Each says what it can do in a small `manifest.json`.
- **The selector** compares the AI's description of the function with every manifest, and says which engines fit and why the others don't. When none fits, the AI [makes a new engine from the template](bitloom/engines/_template/ENGINE.md), with its ideas as strategies in it. It never rewrites the function by hand: `bitloom optimize` runs every engine job again itself and keeps a change only when the engine's choice, not other edits, made the program faster. When several engines fit, they compete.
- **The judge** compares every version with your original on more than a thousand tricky inputs, then times them. The engine never grades its own work. If any version gives a wrong answer, the build stops, because that means the engine has a bug.

The AI is only used while building. Your finished program is plain Rust or C++ with no AI inside.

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

### Speed up a whole project

```sh
python3 -m bitloom optimize path/to/project --run "mytool input.txt"
```

`--run` is a typical use of your program, starting with its name. Bitloom runs that command many times, from the project folder. The project has to be a git checkout with no uncommitted changes, and its tests have to pass already. The command has to print the same output, and exit with the same code, every time. Add `--stdin some-file` when the program reads its input that way.

Bitloom then:

1. **Copies** the last commit. Your files stay as they are. Untracked files are not in the copy.
2. **Finds** the functions where the time goes. It stops when no function spends 10% or more of the time on its own.
3. **Asks an AI** to speed up the slowest one that can be made faster, with Bitloom or with an ordinary fix. Each attempt stops after an hour.
4. **Checks** the change. The command's printed output and exit code must be identical. The tests must pass, and files already in a `tests` folder must not be edited or deleted. The program must be clearly faster: at least 2% faster, and faster on at least three quarters of the repeated runs. Otherwise that change is thrown away and Bitloom stops. Text on the error stream, and files the program writes, are not compared.
5. **Repeats** after each change it keeps, up to 3 times (`--rounds`). Accepted changes land on a new branch, `bitloom/optimize-1` or the next free number. The branch you are on stays as it is.

On the log tool above, it went from **6.38 seconds to 0.06 seconds** without any help. That took 16 minutes and four changes (`--rounds 4`; the normal limit is 3). Two used Bitloom, one a hash map and one a well-known package. That tool was written to be slow, so expect less from code that is already good.

It needs git, gcc, binutils and bubblewrap, and an AI to write the changes. To only see where the time goes, without any AI, use `profile` in place of `optimize`. `profile` needs git, gcc and binutils, and it measures the files as they are now, including uncommitted edits.

Pick a command that uses most of the program, and have good tests.

#### Choose the AI

Any service with OpenAI's chat format works, including models on your own computer. Give its address and a model name. The model has to support tool calls.

```sh
export BITLOOM_API_KEY=...        # leave out if the service needs none
python3 -m bitloom optimize path/to/project --run "mytool input.txt" \
  --api-url http://localhost:11434/v1 --model MODEL
```

`--agent api --model MODEL` without an address means OpenAI itself, with the key in `OPENAI_API_KEY`.

Without these options, Bitloom uses your [Claude Code](https://claude.com/claude-code) account, and `--model` picks the Claude model. `--agent codex` uses Codex, which has not been tried on a real project yet. Codex's sandbox has no network.

#### C and C++

```sh
python3 -m bitloom optimize path/to/project --run "build/mytool input.txt"
```

Start `--run` with the program's path, as your build makes it. CMake and Make projects are recognized. For others, or to choose the tests, say how:

```sh
python3 -m bitloom optimize path/to/project --run "./mytool input.txt" \
  --build "./configure && make" --test "make check"
```

Your code stays in C or C++, and only slow functions change. There is one more check: C and C++ can give the right answer while reading memory they should not, so Bitloom also runs your command and tests with the compiler's memory checks on. If your project does not pass those to begin with, Bitloom says so and skips them.

On a C++ version of the log tool, the program went from **11.1 seconds to 0.15 seconds** in 14 minutes. All four changes were ordinary C++, with no Bitloom engine. It has not yet been tried on a large C or C++ project.

#### See the engines

```sh
python3 -m bitloom engines                      # what each engine does
python3 -m bitloom select function.json         # which fit this function, and why
python3 -m bitloom new-engine my_engine         # start a new one in optimized/engines/
```

`examples/contest.json` makes two engines race on the same C++ job: the built-in `bytes`, and `swar_count`, made from the template. On this computer, `bytes` won with a version 6.4 times faster than the original C++; `swar_count`'s best was slower than the original, so the original stayed for it.

### Use it on one function

With [Claude Code](https://claude.com/claude-code), start it in your project with Bitloom loaded:

```sh
claude --plugin-dir /path/to/bitloom
```

Then say something like "make `count_words` faster." Claude follows [these instructions](skills/bitloom/SKILL.md). Other AI assistants can follow the same file.

## Stay safe

- **Only use it on code you trust.** Bitloom runs the code it is given, and only the AI's own commands are walled off from the rest of your computer. Read [SECURITY.md](SECURITY.md).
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

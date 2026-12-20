# Security

Bitloom is a research tool. It has not had a security audit.

**Running a job can run code.** Only build jobs you trust, or use a container or virtual machine without your credentials in it.

- `original.rs`, and any C or C++ files named under `native`, are compiled and run.
- `--build` and `--test` commands run as you, without a sandbox, and so does everything a C or C++ project's build files start.
- An engine given as a `.py` file, or found in a job's `engines/` folder or in `optimized/engines/`, is loaded and run as soon as a job names it, by `check` as well as `build`. Listing engines and `select` only read their `manifest.json`.
- Cargo may download and build the packages an engine names.
- A job can point to any file you can read, and error messages may quote parts of it.

- Saved results are reused without being checked again. They are kept in `~/.cache/bitloom`, or in `$XDG_CACHE_HOME/bitloom` when that variable is an absolute path. Do not point `--cache` at a folder you did not create.

**`bitloom optimize` lets an AI agent change and run code.** Only use it on projects you trust.

- It works in a copy of the last commit. Accepted changes arrive as a git branch, and nothing is merged. You stay on the branch you were on.
- The agent's shell commands run in a sandbox.
  - With Bitloom's own agent (`--agent api`, or `--api-url`) and with Claude Code, Bitloom uses bubblewrap. The command starts with an empty environment. It can read system directories, the Rust toolchain, Bitloom, the original project folder, and the files named in the command. It can write to the copy, to a private folder Bitloom makes for the agent's downloads and cache, and to a private `/tmp`. The copy's `.git` directory is read-only. The rest of your home folder is not visible. The network stays on, so Cargo can download packages.
  - Codex uses its own sandbox, and that sandbox has no network. Bitloom downloads the packages the project and the built-in engines need before the agent starts.
- Bitloom's own agent edits files inside that same sandbox. Your API key comes from `BITLOOM_API_KEY` and is sent only to the address you give. `OPENAI_API_KEY` is used only for OpenAI itself. Commands the agent runs cannot see either.
- Claude Code starts without any settings files, yours or the project's, and a change that touches git's own files is thrown away.
- The sandbox does not cover what follows. Bitloom builds the changed project, runs its tests and runs the program as you, without a sandbox, before you have reviewed anything.
- The code and the output of commands are sent to the AI provider you use.
- A change may add a package from crates.io. Check `Cargo.toml` when reviewing.

`check`, `build` and `profile` have no sandbox at all. Comparing a version with the original shows whether it gives the same answers. It does not show that either of them is safe.

**Generated code uses `unsafe` Rust** for vector instructions. Every version is tested on inputs of many lengths and contents, but it is not proven correct or memory safe. Review it, and fuzz it, before using it on hostile input.

**An LLM following the skill reads the code it is optimizing.** Text in an untrusted repository may try to give it instructions. Review its changes before merging them.

**`examples/miniclam` is a demonstration.** It does not protect a computer from malware.

Please report problems privately through the repository's Security tab if reporting is enabled there. Otherwise open an issue that does not include the details.

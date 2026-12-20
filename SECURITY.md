# Security

Bitloom is a research tool. It has not had a security audit.

**Running a job can run code.** Only build jobs you trust, or use a container or virtual machine without your credentials in it.

- `original.rs`, and any C or C++ files named under `native`, are compiled and run.
- `--build` and `--test` commands run as you, without a sandbox, and so does everything a C or C++ project's build files start.
- An engine given as a `.py` file is loaded and run as soon as the job is read, by `check` as well as `build`.
- Cargo may download and build the packages an engine names.
- A job can point to any file you can read, and error messages may quote parts of it.

- Saved results are reused without being checked again. They are kept in `~/.cache/bitloom`. Do not point `--cache` at a folder you did not create.

**`bitloom optimize` lets an AI agent change and run code.** Only use it on projects you trust.

- It works in a copy. Accepted changes arrive as a git branch, and nothing is merged.
- The agent's shell commands run in a sandbox. With Claude Code, Bitloom uses bubblewrap: commands cannot see your home folder or environment variables, and can write only to the copy. They can use the network, to download Rust packages. Codex uses its own sandbox.
- Claude Code does not load settings from the project being changed, and a change that touches git's own files is thrown away.
- The sandbox does not cover what follows. Bitloom builds the changed project, runs its tests and runs the program as you, without a sandbox, before you have reviewed anything.
- The code and the output of commands are sent to the AI provider you use.
- A change may add a package from crates.io. Check `Cargo.toml` when reviewing.

`check`, `build` and `profile` have no sandbox at all. Comparing a version with the original shows whether it gives the same answers. It does not show that either of them is safe.

**Generated code uses `unsafe` Rust** for vector instructions. Every version is tested on inputs of many lengths and contents, but it is not proven correct or memory safe. Review it, and fuzz it, before using it on hostile input.

**An LLM following the skill reads the code it is optimizing.** Text in an untrusted repository may try to give it instructions. Review its changes before merging them.

**`examples/miniclam` is a demonstration.** It does not protect a computer from malware.

Please report problems privately through the repository's Security tab if reporting is enabled there. Otherwise open an issue that does not include the details.

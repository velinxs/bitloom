# Security

Bitloom is a research tool. It has not had a security audit.

**Running a job can run code.** Only build jobs you trust, or use a container or virtual machine without your credentials in it.

- `original.rs` is compiled and run.
- An engine given as a `.py` file is loaded and run as soon as the job is read, by `check` as well as `build`.
- Cargo may download and build the packages an engine names.
- A job can point to any file you can read, and error messages may quote parts of it.

- Saved results are reused without being checked again. They are kept in `~/.cache/bitloom`. Do not point `--cache` at a folder you did not create.

There is no sandbox. Comparing a version with the original shows whether it gives the same answers. It does not show that either of them is safe.

**Generated code uses `unsafe` Rust** for vector instructions. Every version is tested on inputs of many lengths and contents, but it is not proven correct or memory safe. Review it, and fuzz it, before using it on hostile input.

**An LLM following the skill reads the code it is optimizing.** Text in an untrusted repository may try to give it instructions. Review its changes before merging them.

**`examples/miniclam` is a demonstration.** It does not protect a computer from malware.

Please report problems privately through the repository's Security tab if reporting is enabled there. Otherwise open an issue that does not include the details.

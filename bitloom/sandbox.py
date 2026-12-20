"""Make every shell command Claude Code runs for `bitloom optimize` run inside a sandbox.

Claude Code starts this file before each shell command, as a "hook", and passes the command
in as JSON. The answer approves a changed command: the same one, started through bwrap (the
bubblewrap program). Inside, only the folders listed below exist. The user's home folder and
other drives are absent, and only the project copy and the agent's own folder can be written.

The approval and the change travel together. If this file fails to run, the command has no
approval, so it is refused instead of running without the sandbox.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import sys

SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/run/systemd/resolve")


def wrapper(copy, home, readable, package):
    """The bwrap command, as a list of words, that a shell command is added to the end of.

    copy and home can be written. readable (a list) and package can only be read. The copy's
    .git folder is read-only as well, since its settings could make git run something later,
    outside the sandbox. The network stays on, so that Rust packages can be downloaded.
    """
    cargo = Path(shutil.which("cargo") or "/usr/bin/cargo").parent  # C projects may not have it
    rustup = os.environ.get("RUSTUP_HOME") or Path.home() / ".rustup"
    words = ["bwrap", "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
             "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for folder in (*SYSTEM, cargo, rustup, package, *readable):
        words += ["--ro-bind-try", folder, folder]
    words += ["--bind", copy, copy, "--bind", home, home, "--ro-bind-try", f"{copy}/.git", f"{copy}/.git"]
    # Start with no environment variables, since they often hold passwords and keys.
    settings = {"PATH": f"{cargo}:/usr/local/bin:/usr/bin:/bin", "HOME": home, "LANG": "C.UTF-8",
                "RUSTUP_HOME": rustup, "CARGO_HOME": f"{home}/cargo", "XDG_CACHE_HOME": home,
                "PYTHONPATH": package, "PYTHONSAFEPATH": "1"}
    words += ["--clearenv"]
    for name, value in settings.items():
        words += ["--setenv", name, value]
    return [str(word) for word in (*words, "--chdir", copy)]


def main():
    """Read the command Claude Code wants to run and answer with the wrapped one.

    The words of the wrapper are this program's arguments, worked out once by optimize.py.
    """
    asked = json.load(sys.stdin)["tool_input"]
    asked["command"] = shlex.join([*sys.argv[1:], "bash", "-c", asked["command"]])
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                             "updatedInput": asked}}))


if __name__ == "__main__":
    main()

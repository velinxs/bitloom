"""How to build, test and find the program of a project: Rust with Cargo, or C and C++ with
whatever commands the project uses.

Both kinds offer the same methods, so optimize.py treats them alike:
    build(source, place, purpose)   compile the files in `source`, leaving the result in `place`
    program(place)                  the finished program, after a build
    test(source, place)             run the project's tests; returns what went wrong, or None
    code(source, place)             the folder whose files the compiled program refers to
`source` is always the top folder of a git checkout. `purpose` is "plain" for the program as
it is released, "profiled" to have it say which function is which, or "checked" to have it
stop at memory errors (C and C++ only).
"""

import os
from pathlib import Path
import shlex
import shutil
import subprocess

from . import profile as profiler
from .engines import JobError

COMPILERS = ("cc", "c++", "gcc", "g++", "clang", "clang++")
# What is added to every compiler command, for each purpose.
EXTRA = {"profiled": "-g -fno-omit-frame-pointer",
         "checked": "-g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=undefined"}


def git(folder, *words):
    """Run git in a folder and return what it printed. Helper programs that a repository's
    own settings could name are switched off."""
    done = subprocess.run(["git", "-C", str(folder), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                           *words], capture_output=True, text=True)
    if done.returncode:
        raise JobError(f"git {words[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


class Rust:
    """A project with a Cargo.toml. Cargo builds from `source` and keeps its files in `place`."""

    language = "Rust"
    can_check = False  # no separate check for memory errors

    def __init__(self, run, inside):
        """run is the command to measure. inside is the project's path below the top folder."""
        self.run, self.inside = run, inside

    def cargo(self, source, target, *words, settings=None):
        """Run cargo, keeping build files in `target`. Returns its error text, or None."""
        done = subprocess.run(["cargo", *words], cwd=source / self.inside, capture_output=True, text=True,
                              env={**os.environ, "CARGO_TARGET_DIR": str(target), **(settings or {})})
        return (done.stdout[-1500:] + done.stderr[-2500:]) if done.returncode else None

    def build(self, source, place, purpose="plain"):
        marked = purpose == "profiled"
        problem = self.cargo(source, place, "build", "--release", "--workspace", "--bin", self.run.program,
                             *(profiler.FLAGS if marked else []), settings=profiler.SETTINGS if marked else None)
        if problem:
            raise JobError(f"the project does not build:\n{problem}")

    def program(self, place):
        return place / "release" / self.run.program

    def code(self, source, place):
        return source / self.inside

    def test(self, source, place):
        # One shared folder for all rounds, so that unchanged packages are not compiled again.
        return self.cargo(source, place.parent / "tests", "test", "--workspace")

    def rules(self):
        """What the agent is told about this kind of project."""
        return "- The project is built and tested with Cargo."


class Native:
    """A C or C++ project. Each build happens in a fresh copy of the files, in `place`, since
    such projects usually leave their build files among the source."""

    language = "C or C++"
    can_check = True

    def __init__(self, run, inside, build, test):
        self.run, self.inside, self.build_command, self.test_command = run, inside, build, test

    def shell(self, place, command, purpose, limit=3600):
        """Run one of the user's commands in the copy. Returns its output if it failed, or None.

        For a special purpose, stand-ins named cc, g++ and so on come first in the search
        path. Each starts the real compiler with a few more options. This works for any
        build tool that calls the compiler by name.
        """
        environment = dict(os.environ)
        if purpose in EXTRA:
            stand_ins = place.parent / f"compilers-{purpose}"
            stand_ins.mkdir(exist_ok=True)
            for name in COMPILERS:
                if real := shutil.which(name):
                    (stand_ins / name).write_text(f'#!/bin/sh\nexec {shlex.quote(real)} "$@" {EXTRA[purpose]}\n')
                    (stand_ins / name).chmod(0o755)
            environment["PATH"] = f"{stand_ins}:{environment['PATH']}"
            for setting in ("CC", "CXX"):  # a full path here would go past the stand-ins
                if setting in environment:
                    environment[setting] = Path(environment[setting]).name
        if purpose == "profiled":
            # C projects can contain Rust parts. Cargo reads these settings, so the Rust functions
            # can be told apart too.
            environment.update(profiler.SETTINGS)
            # The profiler follows frame pointers. Rust gets them through a stand-in for rustc
            # that Cargo starts in front of every compile, adding the option at the end. Unlike
            # RUSTFLAGS, which several other settings can replace, nothing overrides that.
            wrapper = place.parent / "compilers-profiled" / "rustc-frames"
            earlier = environment.get("RUSTC_WRAPPER", "")
            wrapper.write_text("#!/bin/sh\n" + (f'exec {shlex.quote(earlier)} "$@" ' if earlier else 'exec "$@" ')
                               + profiler.FRAMES + "\n")
            wrapper.chmod(0o755)
            environment["RUSTC_WRAPPER"] = str(wrapper)
        if purpose == "checked":
            environment["ASAN_OPTIONS"] = "detect_leaks=0"
        try:
            done = subprocess.run(["bash", "-c", command], cwd=place / self.inside, env=environment, text=True,
                                  errors="replace", stdin=subprocess.DEVNULL, timeout=limit,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired:
            return f"`{command}` did not finish within {limit // 60} minutes"
        return (done.stdout[-4000:] or f"`{command}` failed") if done.returncode else None

    def build(self, source, place, purpose="plain"):
        if place.exists():
            shutil.rmtree(place)
        # Some projects ask git for their version while building, so the copy is a checkout too.
        git(source, "clone", "--quiet", "--shared", "--no-checkout", str(source), str(place))
        git(place, "reset", "--quiet")
        names = git(source, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
        for name in filter(None, names):
            if (source / name).is_symlink() or (source / name).is_file():
                (place / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source / name, place / name, follow_symlinks=False)
        problem = self.shell(place, self.build_command, purpose)
        if problem:
            raise JobError(f"the project does not build:\n{problem}")
        if not self.program(place).is_file():
            raise JobError(f"the build did not make {self.run.program}. Start --run with the program's path, "
                           'as seen from the project folder, such as "build/mytool input.txt"')

    def program(self, place):
        return place / self.inside / self.run.program

    def code(self, source, place):
        return place / self.inside

    def test(self, source, place, purpose="plain"):
        return self.shell(place, self.test_command, purpose) if self.test_command else None

    def leftovers(self, place):
        """Files that building and testing added and the project does not already ignore."""
        found = git(place, "status", "--porcelain", "-z").split("\0")
        return [entry[3:] for entry in found if entry.startswith("?? ")]

    def rules(self):
        tested = f"tested with `{self.test_command}`" if self.test_command else "it has no test command"
        return (f"- The project is built with `{self.build_command}`, and {tested}, from the folder "
                f"`{self.inside}` of this copy. Build in a copy under /tmp, so that no build files are left here.\n"
                "- Keep the code in its own language. See the part of the skill about C and C++.\n"
                "- Add no options that change results or tie the program to one processor, such as -ffast-math "
                "or -march=native. Code for special instructions must check for them while running.\n"
                "- Bitloom also builds the program with checks for memory errors and undefined behaviour, and "
                "runs the command and the tests that way. Do the same before you finish.")


def choose(run, inside, folder, build, test):
    """Pick the kind of project. Commands given by the user win; otherwise look at the files."""
    if not build and (folder / "Cargo.toml").is_file():
        if "/" in run.program:
            raise JobError('start --run with the name of the program, as in --run "mytool input.txt"')
        return Rust(run, inside)
    jobs = len(os.sched_getaffinity(0))
    if not build:
        if (folder / "CMakeLists.txt").is_file():
            build = f"cmake -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j{jobs}"
            test = test or "ctest --test-dir build --output-on-failure"
        elif any((folder / name).is_file() for name in ("Makefile", "makefile", "GNUmakefile")):
            build = f"make -j{jobs}"
        else:
            raise JobError(f'{folder} has no Cargo.toml, CMakeLists.txt or Makefile. Say how to build it, as in '
                           '--build "./configure && make"')
    return Native(run, inside, build, test)

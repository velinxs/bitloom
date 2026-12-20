"""Find which of a project's own functions its program spends its time in.

sampler.c notes, about a thousand times per second, where the program is. This file turns
those notes into function names and counts them. Time spent inside the language's library or a
package is charged to the project function that called it, since that is the code that can
be changed.
"""

from collections import Counter
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .engines import JobError

ENOUGH, MOST_RUNS = 2000, 20  # stop after this many notes, or this many runs
# Makes the compiler record line numbers and keep the chain of callers that sampler.c follows.
SETTINGS = {"CARGO_PROFILE_RELEASE_DEBUG": "line-tables-only", "CARGO_PROFILE_RELEASE_STRIP": "none"}
FLAGS = ["--config", 'build.rustflags=["-Cforce-frame-pointers=yes"]']


def tidy(name):
    """Remove the parts of a function's name that the compiler added, and fold a closure
    into the function it was written in."""
    name = re.sub(r"::h[0-9a-f]{16}$", "", name)
    if name.endswith((")", ") const")):  # C++ adds the kinds of the arguments: cut them off
        depth, at = 0, name.rindex(")")
        while at >= 0:
            depth += {")": 1, "(": -1}.get(name[at], 0)
            if depth == 0:
                break
            at -= 1
        name = name[:at] if at > 0 else name
    name = re.sub(r"(::\{(\{closure\}\}|closure#\d+\}|closure\}))+", "", name)
    return re.sub(r"\[[0-9a-f]{8,16}\]", "", name)


def look_up(file, addresses):
    """Map each address in one program or library to its functions, innermost first.

    One address can belong to several functions, because the compiler often copies a small
    function into its caller. Each function is a (name, source file, line) triple.
    """
    done = subprocess.run(["addr2line", "-a", "-i", "-f", "-C", "-e", file], capture_output=True, text=True,
                          errors="replace", input="".join(f"{a:x}\n" for a in addresses))
    found, current, lines = {}, [], iter(done.stdout.splitlines())
    for line in lines:
        if re.fullmatch(r"0x[0-9a-f]+", line):
            current = found.setdefault(int(line, 16), [])
            continue
        source, _, number = next(lines, "??:0").partition(" (")[0].rpartition(":")
        current.append((tidy(line), source, int(number) if number.isdigit() else 0))
    return found


def read_notes(paths, inside):
    """Count samples per project function. `inside(source file)` says what is the project's.

    Returns (samples in total, own, total, places). `own` counts a sample once, for the
    innermost project function. `total` counts it for every project function on the way.
    """
    def locate(address):
        """Which program or library an address is in, and where in that file. None if neither."""
        for moved, start, end, file in modules:
            if start <= address < end:
                return file, address - moved

    stacks, wanted = [], {}
    for path in paths:
        modules = []
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith("module "):
                _, moved, start, end, file = line.split(" ", 4)
                modules.append((int(moved, 16), int(start, 16), int(end, 16), file))
                continue
            here, top, *callers = (int(word, 16) for word in line.split())
            # The program is listed first. The value on top of the stack is a return address
            # only when a library function that keeps no frame was running.
            if not (locate(here) and locate(here)[0] != modules[0][3]):
                top = 0
            stack = [spot for spot in map(locate, (here, top, *callers)) if spot]
            for file, address in stack:
                wanted.setdefault(file, set()).add(address)
            stacks.append(stack)
    known = {file: look_up(file, sorted(addresses)) for file, addresses in wanted.items() if Path(file).is_file()}
    own, total, places = Counter(), Counter(), {}
    for stack in stacks:
        names = []
        for file, address in stack:
            for name, source, line in known.get(file, {}).get(address, []):
                if inside(source):
                    names.append(name)
                    spot = places.setdefault(name, Counter())
                    spot[source, line] += 1
        # A copied-in closure is listed without saying whose it is, so charge it to the function
        # around it, unless there is none.
        names = [n for n in names if not n.startswith("{")] or names
        if names:
            own[names[0]] += 1
            total.update(set(names))
    join_names(own, total, places)
    return len(stacks), own, total, places


def join_names(own, total, places):
    """Merge the two names one function can have: `app::load` normally, but only `load` where
    the compiler copied it into its caller. Done when one long name in the same file fits.

    A sample that contains both is then counted twice in `total`, so that is kept within the
    number of samples when it is shown.
    """
    files = {name: {source for source, _ in spots} for name, spots in places.items()}
    for short in [name for name in total if "::" not in name]:
        fits = [name for name in total if name.endswith("::" + short) and files[name] & files[short]]
        if len(fits) == 1:
            for counts in (own, total):
                counts[fits[0]] += counts.pop(short, 0)
            places[fits[0]].update(places.pop(short))


def profile(command, folder, stdin, root):
    """Run a program built with SETTINGS and FLAGS until there are enough samples.

    command is a list of words, folder is where to run it, stdin is a file or None, and
    root is the folder holding the project's source. Returns a list of functions, the one
    using most time first, as dicts with name, file, line (the busiest one), own and total.
    The last two are shares of all processor time, from 0 to 1.
    """
    root = Path(root).resolve()

    def inside(source):
        path = Path(os.path.normpath(root / source))
        return path.is_relative_to(root) and path.is_file() and path.relative_to(root).parts[0] != "vendor"

    with TemporaryDirectory() as temp:
        library, notes = Path(temp) / "sampler.so", Path(temp) / "notes"
        notes.mkdir()
        try:
            subprocess.run(["cc", "-O2", "-shared", "-fPIC", "-o", library, Path(__file__).with_name("sampler.c")],
                           check=True, capture_output=True, text=True)
            subprocess.run(["addr2line", "--version"], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise JobError("finding slow functions needs a C compiler and addr2line (the packages gcc "
                           "and binutils) on 64-bit Intel or AMD Linux") from exc
        environment = {**os.environ, "LD_PRELOAD": str(library), "BITLOOM_SAMPLES": str(notes)}
        for _ in range(MOST_RUNS):
            with open(stdin or os.devnull, "rb") as given:
                subprocess.run(command, cwd=folder, env=environment, stdin=given,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            files = list(notes.iterdir())
            if sum(f.read_bytes().count(b"\n") for f in files) >= ENOUGH:
                break
        count, own, total, places = read_notes(files, inside)
    if count < 100:
        raise JobError(f"only {count} samples were collected. Give a command that keeps the processor busy for "
                       "longer. A program that mostly waits has nothing for Bitloom to speed up")
    if not total:
        raise JobError("none of the time could be matched to the project's own functions. Either it is all spent in "
                       "libraries, or the build removes function names (look for -s or strip in it)")
    found = []
    for name in total:
        (source, line), _ = places[name].most_common(1)[0]
        found.append({"name": name, "file": os.path.relpath(root / source, root), "line": line,
                      "own": own[name] / count, "total": min(1, total[name] / count)})
    return sorted(found, key=lambda f: (-f["own"], -f["total"]))


def table(functions, least=0.01):
    """The functions as lines of text, leaving out those below `least` of the time."""
    rows = [f"{'own':>6} {'total':>6}  function"]
    rows += [f"{f['own']:6.1%} {f['total']:6.1%}  {f['name']}  ({f['file']}:{f['line']})"
             for f in functions if max(f["own"], f["total"]) >= least]
    return "\n".join(rows)

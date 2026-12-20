"""Find which of a project's own functions its program spends its time in.

sampler.c notes, about a thousand times per second, where the program is. This file turns
those notes into function names and counts them. Time spent inside the language's library or a
package is charged to the project function that called it, since that is the code that can
be changed.
"""

from collections import Counter
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import resource
import subprocess
from tempfile import TemporaryDirectory

from .engines import JobError

LONGEST_NAME = 70
ENOUGH, MOST_RUNS = 2000, 20  # stop after this many notes, or this many runs
# Makes the compiler record line numbers and keep the chain of callers that sampler.c follows.
SETTINGS = {"CARGO_PROFILE_RELEASE_DEBUG": "line-tables-only", "CARGO_PROFILE_RELEASE_STRIP": "none"}
FRAMES = "-Cforce-frame-pointers=yes"
FLAGS = ["--config", f'build.rustflags=["{FRAMES}"]']

# Source files of the languages' own libraries: their small helpers are left out of the table.
STANDARD = ("/rustc/", "/usr/include/", "/usr/lib/gcc/", "/usr/lib/llvm")


@dataclass
class Called:
    """One line of the table: a function, reached through the functions above it."""
    count: int = 0                             # samples taken here or in anything called from here
    place: str = ""                            # source file and line, for the project's own functions
    calls: dict = field(default_factory=dict)  # name of each function called from here: its Called


@dataclass
class Profile:
    """Where a program spends its time."""
    functions: list  # the project's functions as dicts, most own time first; see profile()
    tree: Called     # the same samples, arranged by who called whom
    seconds: float   # processor time of one run
    orphaned: float = 0.0  # share of samples whose outermost project function is not main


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

    Returns (samples in total, own, total, places, tree). `own` counts a sample once, for the
    innermost project function. `total` counts it for every project function on the way.
    `tree` arranges the samples by which function called which, libraries included.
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
    own, total, places, tree = Counter(), Counter(), {}, Called(len(stacks))
    for stack in stacks:
        names, path = [], []
        for file, address in stack:
            for name, source, line in known.get(file, {}).get(address, []):
                ours = inside(source)
                if not name.startswith(("{", "?")) and not source.startswith(STANDARD):
                    path.append((name, ours))
                if ours:
                    names.append(name)
                    spot = places.setdefault(name, Counter())
                    spot[source, line] += 1
        # A copied-in closure is listed without saying whose it is, so charge it to the function
        # around it, unless there is none.
        names = [n for n in names if not n.startswith("{")] or names
        if names:
            own[names[0]] += 1
            total.update(set(names))
        here = tree
        for name in shown(path[::-1]):
            here = here.calls.setdefault(name, Called())
            here.count += 1
    join_names(own, total, places)
    return len(stacks), own, total, places, tree


def shown(path):
    """Choose which functions of one sample the table shows. path lists (name, whether it is the
    project's), outermost first.

    All of the project's functions are kept, and no library function above the first. Of a row of library functions calling each other,
    only the first, which the project called, and the last, where the time was spent, are kept.
    A function that ends up calling itself is shown once, without what came in between.
    """
    # What runs before the project's first function only starts the program.
    path = path[next((at for at, (_, ours) in enumerate(path) if ours), 0):]
    kept = []
    for at, (name, ours) in enumerate(path):
        first = at == 0 or path[at - 1][1]
        last = at + 1 == len(path) or path[at + 1][1]
        if ours or first or last:
            if name in kept:
                del kept[kept.index(name) + 1:]
            else:
                kept.append(name)
    return kept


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
    root is the folder holding the project's source. Returns a Profile. Its functions are dicts
    with name, file, line (the busiest one), own and total. The last two are shares of all
    processor time, from 0 to 1. Time in libraries counts as the caller's own.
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
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        for runs in range(1, MOST_RUNS + 1):
            with open(stdin or os.devnull, "rb") as given:
                subprocess.run(command, cwd=folder, env=environment, stdin=given,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            files = list(notes.iterdir())
            if sum(f.read_bytes().count(b"\n") for f in files) >= ENOUGH:
                break
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        seconds = (after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime) / runs
        count, own, total, places, tree = read_notes(files, inside)
    if count < 100:
        raise JobError(f"only {count} samples were collected. Give a command that keeps the processor busy for "
                       "longer. A program that mostly waits has nothing for Bitloom to speed up")
    if not total:
        raise JobError("none of the time could be matched to the project's own functions. Either it is all spent in "
                       "libraries, or the build removes function names (look for -s or strip in it)")
    found, spots = [], {}
    for name in total:
        (source, line), _ = places[name].most_common(1)[0]
        file = os.path.relpath(root / source, root)
        spots[name] = f"{file}:{line}"
        found.append({"name": name, "file": file, "line": line,
                      "own": own[name] / count, "total": min(1, total[name] / count)})

    def add_places(called):
        for name, inner in called.calls.items():
            inner.place = spots.get(name, "")
            add_places(inner)

    add_places(tree)
    # Every call chain should start at main. One that starts elsewhere lost its callers,
    # usually because part of the program was built without frame pointers.
    mains = sum(inner.count for name, inner in tree.calls.items() if name == "main" or name.endswith("::main"))
    orphaned = 1 - mains / max(1, sum(inner.count for inner in tree.calls.values()))
    return Profile(sorted(found, key=lambda f: (-f["own"], -f["total"])), tree, seconds, orphaned)


def table(result, least=0.01):
    """A Profile as lines of text: for each function the seconds and the share of the time spent
    in it and in what it calls. Called functions are indented below their caller, slowest first.
    Those below `least` of the time are left out."""
    rows, everything = [f"{'seconds':>8} {'share':>6}  function"], max(1, result.tree.count)

    def add(called, depth):
        for name, inner in sorted(called.calls.items(), key=lambda item: -item[1].count):
            share = inner.count / everything
            if share >= least:
                place = f"  ({inner.place})" if inner.place else ""
                # Library names can list every kind of data they work with, far past the screen's edge.
                shown_name = name if len(name) <= LONGEST_NAME else name[:LONGEST_NAME - 3] + "..."
                rows.append(f"{share * result.seconds:8.3f} {share:6.1%}  {'  ' * depth}{shown_name}{place}")
                add(inner, depth + 1)

    add(result.tree, 0)
    if result.orphaned > 0.05:
        rows.append(f"Note: {result.orphaned:.0%} of the samples lost the functions that called them, so totals "
                    "near the top are too low. Part of the program was probably built without frame pointers.")
    return "\n".join(rows)


def slowest(result, most=5):
    """The functions with most time of their own, libraries included, as lines of text. Each
    says how much faster the whole program could become at most, were that time to vanish."""
    def at_most(share):
        return f"{1 / (1 - share):.2f}x" if share < 1 else "unlimited"
    return "\n".join(f"{f['own'] * result.seconds:8.3f} {f['own']:6.1%}  {f['name']}  ({f['file']}:{f['line']}), "
                     f"whole program at most {at_most(f['own'])} faster" for f in result.functions[:most])

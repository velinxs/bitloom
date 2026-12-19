"""Byte processing engine: count bytes, count runs of bytes, and replace bytes, in one pass.

Settings: {"outputs": [...]}. Each output has a name and a kind:
  count  how many bytes are in a set                      {"kind": "count", "in": "10"}
  runs   how many unbroken stretches are in a set         {"kind": "runs", "not_in": "9-13 32"}
  map    a same-length copy with bytes replaced, at most one
         {"kind": "map", "changes": [{"in": "65-90", "add": 32}, {"in": "0-8", "become": 63}]}
         The first change that covers a byte applies. Other bytes are copied as they are.
Sets are byte values in decimal, as single numbers and first-last ranges.

What happens to a byte may depend only on that byte. Runs also look at the byte before.

A recipe is a dict:
  loop    plain     one loop, one byte at a time
          separate  one simple loop per output, which compilers often speed up themselves
          table     one byte at a time, answers read from 256-entry tables
          vector    32 or 64 bytes at a time with explicit CPU vector instructions
  level   base, avx2 or avx512: which CPU instructions the version may use
and for vector only:
  unroll  how many blocks each trip round the loop handles
  how     for each output, how to test which bytes are in its set:
          ranges    compare with the ends of each range
          shuffle   look up the byte's two halves in 16-entry tables
          nibbles   (map only) look up the replacement itself
  share   put the lookups of several outputs into one table where they fit
"""

from itertools import groupby
import re

from . import FEATURES, WIDTH, Engine as Base, JobError, has_features


def read_set(item):
    """Read "in" or "not_in" into (set of byte values, Rust expression testing b)."""
    key = "in" if "in" in item else "not_in"
    text = item.get(key)
    if ("in" in item) == ("not_in" in item) or not isinstance(text, str) or not text.split():
        raise JobError('give exactly one of "in" and "not_in", such as "48-57 95"')
    members, parts = set(), []
    for part in text.split():
        if not re.fullmatch(r"\d{1,3}(-\d{1,3})?", part):
            raise JobError(f"{part!r} must be a byte value or a range such as 48-57")
        first, last = (list(map(int, part.split("-"))) * 2)[:2]
        if not first <= last <= 255:
            raise JobError(f"{part!r} must run upward and stay within 0-255")
        members |= set(range(first, last + 1))
        parts.append(f"{first}..={last}")
    test = f"matches!(b, {' | '.join(parts)})"
    return (members, test) if key == "in" else (set(range(256)) - members, "!" + test)


def read_changes(changes):
    """Read a map's changes into (table of 256 replacements, Rust expression for b)."""
    table, text, done = list(range(256)), "", set()
    if not isinstance(changes, list) or not changes:
        raise JobError("a map needs a list of changes")
    for change in changes:
        action = set(change) - {"in", "not_in"}
        if action not in ({"add"}, {"become"}) or len(change) != 2:
            raise JobError('each change needs a set, and either "add" or "become"')
        action = action.pop()
        value = change[action]
        if type(value) is not int or not (-255 if action == "add" else 0) <= value <= 255:
            raise JobError(f"{action} needs a whole number that fits in a byte")
        members, test = read_set(change)
        for b in members - done:
            table[b] = (b + value) % 256 if action == "add" else value
        done |= members
        new = f"b.wrapping_add({value % 256})" if action == "add" else str(value)
        text += f"if {test} {{ {new} }} else "
    return table, text + "{ b }"


def ranges(members):
    """Turn a set of byte values into a list of (first, last) ranges."""
    found = []
    for _, group in groupby(enumerate(sorted(members)), lambda pair: pair[1] - pair[0]):
        values = [v for _, v in group]
        found.append((values[0], values[-1]))
    return found


def replacement_groups(table):
    """Split a replacement table into groups that one instruction each can handle.

    Each group is either "these bytes all become the value c" or "these bytes all have
    d added". Repeatedly takes the largest group left. Unchanged bytes need no group.
    """
    left = {b for b in range(256) if table[b] != b}
    groups = []
    while left:
        options = {}
        for b in left:
            options.setdefault(("become", table[b]), set()).add(b)
            options.setdefault(("add", (table[b] - b) % 256), set()).add(b)
        kind = max(sorted(options), key=lambda k: len(options[k]))
        groups.append((*kind, options[kind]))
        left -= options[kind]
    return groups


def halves(members):
    """The distinct rows of a 16x16 grid of byte values, as {columns: [rows]}."""
    rows = {}
    for high in range(16):
        columns = frozenset(b & 15 for b in members if b >> 4 == high)
        if columns:
            rows.setdefault(columns, []).append(high)
    return rows


class Block:
    """Writes the code for one block of 32 or 64 bytes held in the variable v."""

    def __init__(self, level, share):
        self.share = share
        self.bits = 256 if level == "avx2" else 512
        self.whole = f"si{self.bits}"
        self.tables = []   # each: low-half table, high-half table, bits already taken

    def op(self, name, *args):
        return f"_mm{self.bits}_{name}({', '.join(args)})"

    def all(self, value):
        """A vector with the same byte in every position."""
        return self.op("set1_epi8", f"{value}u8 as i8")

    def both(self, a, b):
        return self.op(f"and_{self.whole}", a, b)

    def lookup(self, values):
        """A 16-entry table repeated across the whole vector."""
        data = ", ".join(str(v) for v in values)
        repeat = "broadcastsi128_si256" if self.bits == 256 else "broadcast_i32x4"
        return self.op(repeat, f"std::mem::transmute::<[u8; 16], __m128i>([{data}])")

    def member(self, members, how):
        """An expression marking which of the block's bytes belong to a set.

        AVX2 marks them with all-ones bytes in a vector, AVX-512 with one bit each.
        """
        narrow = self.bits == 256
        rows = halves(members)
        if how == "shuffle" and 0 < len(rows) <= 8:
            return self.member_by_lookup(rows)
        # Test whichever is simpler: the set, or everything outside it.
        inside, outside = ranges(members), ranges(set(range(256)) - members)
        flip = len(outside) < len(inside)
        tests = []
        for first, last in (outside if flip else inside):
            if first == last:
                tests.append(self.op("cmpeq_epi8" if narrow else "cmpeq_epi8_mask", "v", self.all(first)))
                continue
            # Subtracting the start leaves in-range bytes between 0 and the range's length.
            moved = self.op("sub_epi8", "v", self.all(first)) if first else "v"
            span = self.all(last - first)
            tests.append(self.op("cmpeq_epi8", self.op("min_epu8", moved, span), moved) if narrow
                         else self.op("cmple_epu8_mask", moved, span))
        if narrow:
            text = tests[0] if tests else self.op("setzero_si256")
            for test in tests[1:]:
                text = self.op("or_si256", text, test)
            return self.op("xor_si256", text, self.all(255)) if flip else text
        text = "(" + (" | ".join(tests) or "0u64") + ")"
        return f"(!{text})" if flip else text

    def member_by_lookup(self, rows):
        """Give each distinct grid row one bit. A byte is a member when the bit stored
        for its low half and the bit stored for its high half agree."""
        table = next((t for t in self.tables if self.share and t[2] + len(rows) <= 8), None)
        if table is None:
            table = [[0] * 16, [0] * 16, 0]
            self.tables.append(table)
            table.append(len(self.tables) - 1)
        mine = 0
        for columns, highs in rows.items():
            bit = 1 << table[2]
            table[2] += 1
            mine |= bit
            for low in columns:
                table[0][low] |= bit
            for high in highs:
                table[1][high] |= bit
        found = f"t{table[3]}"
        if self.bits == 512:
            return self.op("test_epi8_mask", found, self.all(mine))
        empty = self.op("cmpeq_epi8", self.both(found, self.all(mine)), self.op("setzero_si256"))
        return self.op("xor_si256", empty, self.all(255))

    def replace(self, table, how):
        """Lines that leave the replaced block in the variable r."""
        if how == "nibbles":
            # One 16-entry table per high half. Keep each table's answers only where
            # the byte really has that high half, then merge the sixteen.
            lines = [f"let mut r = {self.op(f'setzero_{self.whole}')};"]
            for high in range(16):
                part = self.op("shuffle_epi8", self.lookup(table[high * 16:high * 16 + 16]), "low")
                here = self.all(high)
                if self.bits == 256:
                    part = self.both(part, self.op("cmpeq_epi8", "high", here))
                    lines.append(f"r = {self.op('or_si256', 'r', part)};")
                else:
                    test = self.op("cmpeq_epi8_mask", "high", here)
                    lines.append(f"r = {self.op('mask_mov_epi8', 'r', test, part)};")
            return lines
        lines = ["let mut r = v;"]
        for kind, value, members in replacement_groups(table):
            new = self.all(value) if kind == "become" else self.op("add_epi8", "v", self.all(value))
            mark = self.member(members, how)
            lines.append(f"r = {self.op('blendv_epi8', 'r', new, mark)};" if self.bits == 256
                         else f"r = {self.op('mask_mov_epi8', 'r', mark, new)};")
        return lines


class Engine(Base):
    entries = ["judged", "judged_in_pieces"]

    def __init__(self, settings, folder, levels):
        super().__init__(settings, folder, levels)
        if not isinstance(settings, dict) or set(settings) != {"outputs"} or not settings["outputs"]:
            raise JobError('settings must be {"outputs": [...]} with at least one output')
        self.counted, self.map = [], None   # counted: (name, kind, set of bytes)
        self.tests = {}                     # Rust expression for each output
        for output in settings["outputs"]:
            name, kind = output.get("name"), output.get("kind")
            if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name) or name in self.tests:
                raise JobError("every output needs its own lowercase name, such as word_count")
            rest = {k: v for k, v in output.items() if k not in ("name", "kind")}
            if kind in ("count", "runs") and len(rest) == 1:
                members, self.tests[name] = read_set(rest)
                self.counted.append((name, kind, members))
            elif kind == "map" and set(rest) == {"changes"} and self.map is None:
                table, self.tests[name] = read_changes(rest["changes"])
                self.map = (name, table)
            else:
                raise JobError(f"{name}: kind must be count, runs, or a single map, with only its own fields")

    def example(self, example):
        """{"text" or "hex": input, and the expected value of every output by name}"""
        key = "text" if "text" in example else "hex"
        if set(example) != {key, *self.tests}:
            raise JobError(f"each example needs text or hex, and {sorted(self.tests)}")
        parts = [f"{n}: {example[n]}" for n, _, _ in self.counted]
        if self.map:
            parts.append(f"{self.map[0]}: {list(example[self.map[0]].encode())}")
        data = example["text"].encode() if key == "text" else bytes.fromhex(example["hex"])
        return data, f"Answer {{ {', '.join(parts)} }}"

    # The scan function's header and call, with or without the output buffer.
    def header(self, name):
        output = ", output: &mut [u8]" if self.map else ""
        return f"fn {name}(input: &[u8]{output}, state: &mut State)"

    def call(self, name, start=""):
        part = f"[{start}..]" if start else ""
        source, target = (f"&input{part}", f"&mut output{part}, ") if part else ("input", "output, ")
        return f"{name}({source}, {target if self.map else ''}state);"

    def shared(self):
        """State, the test for each output, and the plain loop."""
        lines = ["/// Running totals. Pass the same State to every call for one stream.",
                 "#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]", "pub struct State {"]
        lines += [f"    pub {n}: u64," for n, _, _ in self.counted]
        lines += [f"    pub {n}_open: bool, // the last byte seen was inside a run"
                  for n, kind, _ in self.counted if kind == "runs"]
        lines.append("}")
        for name, test in self.tests.items():
            kind = "u8" if self.map and name == self.map[0] else "bool"
            lines += ["#[inline(always)]", f"pub fn f_{name}(b: u8) -> {kind} {{ {test} }}"]
        lines += ["", "/// The obvious version: one byte at a time.", "#[inline(always)]",
                  "pub " + self.header("one_by_one") + " {", "    let mut s = *state;"]
        if self.map:
            lines += ["    assert_eq!(input.len(), output.len());",
                      "    for (&b, out) in input.iter().zip(output.iter_mut()) {",
                      f"        *out = f_{self.map[0]}(b);"]
        else:
            lines.append("    for &b in input {")
        for n, kind, _ in self.counted:
            if kind == "count":
                lines.append(f"        s.{n} += f_{n}(b) as u64;")
            else:
                lines += [f"        let now = f_{n}(b);", f"        s.{n} += (now && !s.{n}_open) as u64;",
                          f"        s.{n}_open = now;"]
        return "\n".join([*lines, "    }", "    *state = s;", "}"])

    def judged(self, name, scan, pieces):
        """A function in the judge's form, optionally feeding the input through in pieces."""
        lines = [f"pub fn {name}(input: &[u8], answer: &mut Answer) {{", "    let state = &mut State::default();"]
        if self.map:
            # Resizing keeps old contents, which the scan must then overwrite.
            lines += [f"    answer.{self.map[0]}.resize(input.len(), 0);",
                      f"    let output = &mut answer.{self.map[0]}[..];"]
        if pieces:
            lines += ["    let (mut at, mut size) = (0, 1 + input.len() % 97);", "    while at < input.len() {",
                      "        let end = input.len().min(at + size);",
                      f"        {scan}(&input[at..end], {'&mut output[at..end], ' if self.map else ''}state);",
                      "        at = end;", "        size = 1 + size * 7 % 211;", "    }"]
        else:
            lines.append("    " + self.call(scan))
        return "\n".join(lines + [f"    answer.{n} = state.{n};" for n, _, _ in self.counted] + ["}"])

    def common(self):
        fields = [f"pub {n}: u64" for n, _, _ in self.counted]
        if self.map:
            fields.append(f"pub {self.map[0]}: Vec<u8>")
        return "\n".join([self.shared(), "#[derive(Default, Debug, PartialEq)]",
                          f"pub struct Answer {{ {', '.join(fields)} }}",
                          self.judged("plain", "one_by_one", False)])

    def ordinary(self):
        """Plain loops, also compiled with permission to use this CPU's vector instructions."""
        found = [dict(loop=loop, level=level) for loop in ("plain", "separate") for level in ("base", *self.levels)]
        return found + ([dict(loop="table", level="base")] if len(self.counted) <= 8 else [])

    def starts(self, sample):
        return [dict(loop="vector", level=level, unroll=2, share=True, how=dict.fromkeys(self.tests, how))
                for level in self.levels for how in ("ranges", "shuffle")]

    def mutate(self, recipe, rng):
        """Copy a vector recipe and change one thing about it."""
        new = dict(recipe)
        part = rng.choice(("level", "unroll", "share", "how", "how", "how"))
        if part == "how":
            name = rng.choice(list(self.tests))
            ways = ("ranges", "shuffle") + (("nibbles",) if self.map and name == self.map[0] else ())
            new["how"] = recipe["how"] | {name: rng.choice(ways)}
        else:
            new[part] = rng.choice({"level": self.levels, "unroll": (1, 2, 4), "share": (True, False)}[part])
        return new

    def describe(self, recipe):
        text = f"{recipe['loop']} level={recipe['level']}"
        if recipe["loop"] == "vector":
            how = ",".join(f"{k}:{v}" for k, v in recipe["how"].items())
            text += f" unroll={recipe['unroll']} share={recipe['share']} {how}"
        return text

    def block(self, recipe):
        """Rust for one block starting at byte `at`: load it, test it, count, store."""
        width, v, body = WIDTH[recipe["level"]], Block(recipe["level"], recipe["share"]), []
        for n, kind, members in self.counted:
            mark = v.member(members, recipe["how"][n])
            if v.bits == 256:
                mark = f"_mm256_movemask_epi8({mark}) as u32 as u64"
            body.append(f"let m: u64 = {mark};")  # one bit per byte of the block
            if kind == "count":
                body.append(f"s.{n} += m.count_ones() as u64;")
            else:
                # A run starts where a byte is in and the byte before it was not.
                body += [f"s.{n} += (m & !((m << 1) | open_{n})).count_ones() as u64;",
                         f"open_{n} = (m >> {width - 1}) & 1;"]
        how = recipe["how"][self.map[0]] if self.map else ""
        if self.map:
            body += v.replace(self.map[1], how)
            body.append(v.op(f"storeu_{v.whole}", "output.as_mut_ptr().add(at).cast()", "r") + ";")
        head = [f"let v = {v.op(f'loadu_{v.whole}', 'input.as_ptr().add(at).cast()')};"]
        if v.tables or how == "nibbles":
            head += [f"let low = {v.both('v', v.all(15))};",
                     f"let high = {v.both(v.op('srli_epi16::<4>', 'v'), v.all(15))};"]
        for low, high, _, number in v.tables:
            head.append(f"let t{number} = " + v.both(v.op("shuffle_epi8", v.lookup(low), "low"),
                                                    v.op("shuffle_epi8", v.lookup(high), "high")) + ";")
        return ["{", *("    " + line for line in head + body), "}", f"at += {width};"]

    def body(self, recipe):
        """The inside of one version's scan function."""
        loop = recipe["loop"]
        if loop == "plain":
            return [self.call("one_by_one")]
        lines = ["assert_eq!(input.len(), output.len());"] if self.map else []
        lines.append("let mut s = *state;")
        if loop == "separate":
            if self.map:
                lines.append("for (&b, out) in input.iter().zip(output.iter_mut()) "
                             f"{{ *out = f_{self.map[0]}(b); }}")
            for n, kind, _ in self.counted:
                if kind == "count":
                    lines.append(f"s.{n} += input.iter().filter(|&&b| f_{n}(b)).count() as u64;")
                    continue
                # Compare each byte with its neighbour. The first one uses the saved state.
                lines += ["if let (Some(&first), Some(&last)) = (input.first(), input.last()) {",
                          f"    s.{n} += (f_{n}(first) && !s.{n}_open) as u64;",
                          f"    s.{n} += input.iter().zip(&input[1..])"
                          f".filter(|&(&a, &b)| !f_{n}(a) && f_{n}(b)).count() as u64;",
                          f"    s.{n}_open = f_{n}(last);", "}"]
            return [*lines, "*state = s;"]
        if loop == "table":
            flags = [sum((b in members) << i for i, (_, _, members) in enumerate(self.counted))
                     for b in range(256)]
            lines.append(f"static FLAGS: [u8; 256] = {flags};")
            if self.map:
                lines += [f"static NEW: [u8; 256] = {self.map[1]};",
                          "for (&b, out) in input.iter().zip(output.iter_mut()) {", "    *out = NEW[b as usize];"]
            else:
                lines.append("for &b in input {")
            for i, (n, kind, _) in enumerate(self.counted):
                lines.append(f"    let x = (FLAGS[b as usize] >> {i}) & 1;")
                lines += ([f"    s.{n} += x as u64;"] if kind == "count" else
                          [f"    s.{n} += (x & !(s.{n}_open as u8)) as u64;", f"    s.{n}_open = x != 0;"])
            return [*lines, "}", "*state = s;"]
        runs = [n for n, kind, _ in self.counted if kind == "runs"]
        lines += [f"let mut open_{n} = s.{n}_open as u64;" for n in runs] + ["let mut at = 0usize;"]
        block, width = self.block(recipe), WIDTH[recipe["level"]]
        for blocks in sorted({recipe["unroll"], 1}, reverse=True):
            lines += [f"while at + {width * blocks} <= input.len() {{", *block * blocks, "}"]
        # The last few bytes do not fill a block, so the plain loop finishes them.
        return [*lines, *(f"s.{n}_open = open_{n} != 0;" for n in runs), "*state = s;",
                self.call("one_by_one", "at")]

    def final(self, recipe):
        """One version as an application uses it. Falls back to the plain loop on CPUs
        without the instructions it needs."""
        inside = ["    " + line for line in self.body(recipe)]
        level = recipe["level"]
        if level == "base":
            return "\n".join(["pub " + self.header("scan") + " {", *inside, "}"])
        return "\n".join([
            '#[cfg(target_arch = "x86_64")]', f'#[target_feature(enable = "{FEATURES[level]}")]',
            "unsafe " + self.header("kernel") + " {", "    use std::arch::x86_64::*;", *inside, "}",
            "/// The selected version, or the plain loop if this CPU lacks the instructions.",
            "pub " + self.header("scan") + " {", '    #[cfg(target_arch = "x86_64")]',
            f"    if {has_features(level)} {{", f"        return unsafe {{ {self.call('kernel')[:-1]} }};",
            "    }", "    " + self.call("one_by_one"), "}"])

    def version(self, recipe):
        return "\n".join([self.final(recipe), self.judged("judged", "scan", False),
                          self.judged("judged_in_pieces", "scan", True)])

    def module(self, recipe, notes):
        return "\n".join([*(f"// {line}" for line in notes), "#![allow(dead_code, unused_parens, unused_unsafe, unused_mut)]", "",
                          self.shared(), "", self.final(recipe), ""])

"""Writes the bytes engine's recipes as Rust."""

from bitloom.engines import FEATURES, WIDTH, has_features

from .vector import Block


class Writer:
    """Rust for one engine's settings. self.e is the engine: its outputs and their tests."""

    def __init__(self, engine):
        self.e = engine

    # The scan function's header and call, with or without the output buffer.
    def header(self, name):
        output = ", output: &mut [u8]" if self.e.map else ""
        return f"fn {name}(input: &[u8]{output}, state: &mut State)"

    def call(self, name, start=""):
        part = f"[{start}..]" if start else ""
        source, target = (f"&input{part}", f"&mut output{part}, ") if part else ("input", "output, ")
        return f"{name}({source}, {target if self.e.map else ''}state);"

    def shared(self):
        """State, the test for each output, and the plain loop."""
        lines = ["/// Running totals. Pass the same State to every call for one stream.",
                 "#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]", "#[repr(C)]  // laid out as C and C++ lay out a struct", "pub struct State {"]
        lines += [f"    pub {n}: u64," for n, _, _ in self.e.counted]
        lines += [f"    pub {n}_open: bool, // the last byte seen was inside a run"
                  for n, kind, _ in self.e.counted if kind == "runs"]
        lines.append("}")
        for name, test in self.e.tests.items():
            kind = "u8" if self.e.map and name == self.e.map[0] else "bool"
            lines += ["#[inline(always)]", f"pub fn f_{name}(b: u8) -> {kind} {{ {test} }}"]
        lines += ["", "/// The obvious version: one byte at a time.", "#[inline(always)]",
                  "pub " + self.header("one_by_one") + " {", "    let mut s = *state;"]
        if self.e.map:
            lines += ["    assert_eq!(input.len(), output.len());",
                      "    for (&b, out) in input.iter().zip(output.iter_mut()) {",
                      f"        *out = f_{self.e.map[0]}(b);"]
        else:
            lines.append("    for &b in input {")
        for n, kind, _ in self.e.counted:
            if kind == "count":
                lines.append(f"        s.{n} += f_{n}(b) as u64;")
            else:
                lines += [f"        let now = f_{n}(b);", f"        s.{n} += (now && !s.{n}_open) as u64;",
                          f"        s.{n}_open = now;"]
        return "\n".join([*lines, "    }", "    *state = s;", "}"])

    def judged(self, name, scan, pieces):
        """A function in the judge's form, optionally feeding the input through in pieces."""
        lines = [f"pub fn {name}(input: &[u8], answer: &mut Answer) {{", "    let state = &mut State::default();"]
        if self.e.map:
            # Resizing keeps old contents, which the scan must then overwrite.
            lines += [f"    answer.{self.e.map[0]}.resize(input.len(), 0);",
                      f"    let output = &mut answer.{self.e.map[0]}[..];"]
        if pieces:
            lines += ["    let (mut at, mut size) = (0, 1 + input.len() % 97);", "    while at < input.len() {",
                      "        let end = input.len().min(at + size);",
                      f"        {scan}(&input[at..end], {'&mut output[at..end], ' if self.e.map else ''}state);",
                      "        at = end;", "        size = 1 + size * 7 % 211;", "    }"]
        else:
            lines.append("    " + self.call(scan))
        return "\n".join(lines + [f"    answer.{n} = state.{n};" for n, _, _ in self.e.counted] + ["}"])

    def common(self):
        fields = [f"pub {n}: u64" for n, _, _ in self.e.counted]
        if self.e.map:
            fields.append(f"pub {self.e.map[0]}: Vec<u8>")
        return "\n".join([self.shared(), "#[derive(Default, Debug, PartialEq)]",
                          f"pub struct Answer {{ {', '.join(fields)} }}",
                          self.judged("plain", "one_by_one", False)])

    def block(self, recipe):
        """Rust for one block starting at byte `at`: load it, test it, count, store."""
        width, v, body = WIDTH[recipe["level"]], Block(recipe["level"], recipe["share"]), []
        for n, kind, members in self.e.counted:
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
        how = recipe["how"][self.e.map[0]] if self.e.map else ""
        if self.e.map:
            body += v.replace(self.e.map[1], how)
            body.append(v.op(f"storeu_{v.whole}", "output.as_mut_ptr().add(at).cast()", "r") + ";")
        head = [f"let v = {v.op(f'loadu_{v.whole}', 'input.as_ptr().add(at).cast()')};"]
        if v.tables or how == "nibbles":
            head += [f"let low = {v.both('v', v.all(15))};",
                     f"let high = {v.both(v.shift4('v'), v.all(15))};"]
        for low, high, _, number in v.tables:
            head.append(f"let t{number} = " + v.both(v.op("shuffle_epi8", v.lookup(low), "low"),
                                                    v.op("shuffle_epi8", v.lookup(high), "high")) + ";")
        return ["{", *("    " + line for line in head + body), "}", f"at += {width};"]

    def body(self, recipe):
        """The inside of one version's scan function."""
        loop = recipe["loop"]
        if loop == "plain":
            return [self.call("one_by_one")]
        lines = ["assert_eq!(input.len(), output.len());"] if self.e.map else []
        lines.append("let mut s = *state;")
        if loop == "separate":
            if self.e.map:
                lines.append("for (&b, out) in input.iter().zip(output.iter_mut()) "
                             f"{{ *out = f_{self.e.map[0]}(b); }}")
            for n, kind, _ in self.e.counted:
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
            flags = [sum((b in members) << i for i, (_, _, members) in enumerate(self.e.counted))
                     for b in range(256)]
            lines.append(f"static FLAGS: [u8; 256] = {flags};")
            if self.e.map:
                lines += [f"static NEW: [u8; 256] = {self.e.map[1]};",
                          "for (&b, out) in input.iter().zip(output.iter_mut()) {", "    *out = NEW[b as usize];"]
            else:
                lines.append("for &b in input {")
            for i, (n, kind, _) in enumerate(self.e.counted):
                lines.append(f"    let x = (FLAGS[b as usize] >> {i}) & 1;")
                lines += ([f"    s.{n} += x as u64;"] if kind == "count" else
                          [f"    s.{n} += (x & !(s.{n}_open as u8)) as u64;", f"    s.{n}_open = x != 0;"])
            return [*lines, "}", "*state = s;"]
        runs = [n for n, kind, _ in self.e.counted if kind == "runs"]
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

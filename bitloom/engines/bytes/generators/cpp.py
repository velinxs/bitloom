"""Writes the bytes engine's recipes as C11 or C++17.

The result is the same scan as the Rust writer's, strategy for strategy: one loop, separate
loops, tables, or vector instructions with the same plan (vector.py). Vector versions are
compiled for their instructions with a target attribute and chosen while running, so the
program still runs, more slowly, on processors without them.

The code is the same in both languages. C++ puts it in a namespace. C has none, so every
name starts with a prefix instead, and State has no built-in zero: start it with = {0}.
"""

from bitloom.engines import WIDTH

from ..plan import ranges
from .vector import Block

# The compiler's names for each level's instructions, and the run-time tests for them.
TARGET = {"avx2": "avx2,popcnt,bmi,bmi2", "avx512": "avx2,avx512f,avx512bw,popcnt,bmi,bmi2"}
CPU = {"avx2": ("avx2", "popcnt", "bmi", "bmi2"), "avx512": ("avx2", "avx512f", "avx512bw", "popcnt", "bmi", "bmi2")}


def test(members):
    """A C++ expression that is true when the byte b is one of `members`."""
    # b is unsigned and at most 255, so a range from 0 or to 255 needs one test only;
    # compilers warn about tests that are always true.
    def one(a, z):
        if a == z:
            return f"b == {a}"
        if (a, z) == (0, 255):
            return "true"
        return f"b <= {z}" if a == 0 else f"b >= {a}" if z == 255 else f"(b >= {a} && b <= {z})"
    parts = [one(a, z) for a, z in ranges(members)]
    return " || ".join(parts) or "false"


class Writer:
    """C or C++ for one engine's settings. self.e is the engine: its outputs, sets and table.
    self.p starts every name in C, and is empty in C++."""

    def __init__(self, engine, language="cpp", prefix=""):
        self.e, self.c, self.p = engine, language == "c", prefix

    def params(self):
        """The scan functions' parameters: the input, the output if there is a map, the length, the state."""
        return "const uint8_t* input, " + ("uint8_t* output, " if self.e.map else "") + f"size_t n, {self.p}State* state"

    def call(self, name, start=""):
        """A call of one of the scan functions, from byte `start` on."""
        name = self.p + name
        if start:
            out = f"output + {start}, " if self.e.map else ""
            return f"{name}(input + {start}, {out}n - {start}, state);"
        return f"{name}(input, {'output, ' if self.e.map else ''}n, state);"

    def shared(self):
        """State, the test for each output, and the plain loop."""
        p, zero = self.p, "" if self.c else " = 0"
        lines = ["// Running totals. Pass the same State to every call for one stream.", "typedef struct {"]
        lines += [f"    uint64_t {n}{zero};" for n, _, _ in self.e.counted]
        lines += [f"    bool {n}_open{'' if self.c else ' = false'};  // the last byte seen was inside a run"
                  for n, kind, _ in self.e.counted if kind == "runs"]
        lines.append(f"}} {p}State;")
        for name, kind, members in self.e.counted:
            lines.append(f"static inline bool {p}f_{name}(uint8_t b) {{ return {test(members)}; }}")
        if self.e.map:
            name, table = self.e.map
            lines += [f"static const uint8_t {p}NEW_{name}[256] = {{{', '.join(map(str, table))}}};",
                      f"static inline uint8_t {p}f_{name}(uint8_t b) {{ return {p}NEW_{name}[b]; }}"]
        lines += ["// The obvious version: one byte at a time.",
                  f"static inline void {p}one_by_one({self.params()}) {{", f"    {p}State s = *state;",
                  "    for (size_t i = 0; i < n; i++) {", "        uint8_t b = input[i];"]
        if self.e.map:
            lines.append(f"        output[i] = {p}f_{self.e.map[0]}(b);")
        for n, kind, _ in self.e.counted:
            if kind == "count":
                lines.append(f"        s.{n} += {p}f_{n}(b);")
            else:
                lines += [f"        bool now_{n} = {p}f_{n}(b);", f"        s.{n} += now_{n} && !s.{n}_open;",
                          f"        s.{n}_open = now_{n};"]
        return "\n".join([*lines, "    }", "    *state = s;", "}"])

    def block(self, recipe):
        """C++ for one block starting at byte `at`: load it, test it, count, store."""
        width, v, body = WIDTH[recipe["level"]], Block(recipe["level"], recipe["share"], "cpp"), []
        pointer = f"(const __m{v.bits}i*)(input + at)" if v.bits == 256 else "(const void*)(input + at)"
        for n, kind, members in self.e.counted:
            mark = v.member(members, recipe["how"][n])
            if v.bits == 256:
                mark = f"(uint64_t)(uint32_t)_mm256_movemask_epi8({mark})"
            body.append(f"uint64_t m_{n} = (uint64_t)({mark});")  # one bit per byte of the block
            if kind == "count":
                body.append(f"s.{n} += __builtin_popcountll(m_{n});")
            else:
                body += [f"s.{n} += __builtin_popcountll(m_{n} & ~((m_{n} << 1) | open_{n}));",
                         f"open_{n} = (m_{n} >> {width - 1}) & 1;"]
        how = recipe["how"][self.e.map[0]] if self.e.map else ""
        if self.e.map:
            body += v.replace(self.e.map[1], how)
            target = f"(__m{v.bits}i*)(output + at)" if v.bits == 256 else "(void*)(output + at)"
            body.append(v.op(f"storeu_{v.whole}", target, "r") + ";")
        head = [f"__m{v.bits}i v = {v.op(f'loadu_{v.whole}', pointer)};"]
        if v.tables or how == "nibbles":
            head += [f"__m{v.bits}i low = {v.both('v', v.all(15))};",
                     f"__m{v.bits}i high = {v.both(v.shift4('v'), v.all(15))};"]
        for low, high, _, number in v.tables:
            head.append(f"__m{v.bits}i t{number} = " + v.both(v.op("shuffle_epi8", v.lookup(low), "low"),
                                                            v.op("shuffle_epi8", v.lookup(high), "high")) + ";")
        return ["{", *("    " + line for line in head + body), "}", f"at += {width};"]

    def body(self, recipe):
        """The inside of one version's scan function."""
        loop = recipe["loop"]
        p = self.p
        if loop == "plain":
            return [self.call("one_by_one")]
        lines = [f"{p}State s = *state;"]
        if loop == "separate":
            if self.e.map:
                lines.append(f"for (size_t i = 0; i < n; i++) output[i] = {p}f_{self.e.map[0]}(input[i]);")
            for n, kind, _ in self.e.counted:
                f = f"{p}f_{n}"
                if kind == "count":
                    lines.append(f"for (size_t i = 0; i < n; i++) s.{n} += {f}(input[i]);")
                    continue
                # Compare each byte with its neighbour. The first one uses the saved state.
                lines += ["if (n > 0) {", f"    s.{n} += {f}(input[0]) && !s.{n}_open;",
                          f"    for (size_t i = 1; i < n; i++) s.{n} += !{f}(input[i - 1]) && {f}(input[i]);",
                          f"    s.{n}_open = {f}(input[n - 1]);", "}"]
            return [*lines, "*state = s;"]
        if loop == "table":
            flags = [sum((b in members) << i for i, (_, _, members) in enumerate(self.e.counted)) for b in range(256)]
            lines += [f"static const uint8_t FLAGS[256] = {{{', '.join(map(str, flags))}}};",
                      "for (size_t i = 0; i < n; i++) {", "    uint8_t b = input[i];"]
            if self.e.map:
                lines.append(f"    output[i] = {p}NEW_{self.e.map[0]}[b];")
            for i, (n, kind, _) in enumerate(self.e.counted):
                lines.append(f"    uint8_t x_{n} = (FLAGS[b] >> {i}) & 1;")
                lines += ([f"    s.{n} += x_{n};"] if kind == "count" else
                          [f"    s.{n} += x_{n} & !s.{n}_open;", f"    s.{n}_open = x_{n} != 0;"])
            return [*lines, "}", "*state = s;"]
        runs = [n for n, kind, _ in self.e.counted if kind == "runs"]
        lines += [f"uint64_t open_{n} = s.{n}_open;" for n in runs] + ["size_t at = 0;"]
        block, width = self.block(recipe), WIDTH[recipe["level"]]
        for blocks in sorted({recipe["unroll"], 1}, reverse=True):
            lines += [f"while (at + {width * blocks} <= n) {{", *("    " + x for x in block * blocks), "}"]
        # The last few bytes do not fill a block, so the plain loop finishes them.
        return [*lines, *(f"s.{n}_open = open_{n} != 0;" for n in runs), "*state = s;",
                self.call("one_by_one", "at")]

    def final(self, recipe):
        """The scan as an application uses it. A vector version falls back to the plain loop
        on processors without its instructions."""
        inside = ["    " + line for line in self.body(recipe)]
        level = recipe["level"]
        p = self.p
        if level == "base":
            return "\n".join([f"static inline void {p}scan({self.params()}) {{", *inside, "}"])
        check = " && ".join(f'__builtin_cpu_supports("{f}")' for f in CPU[level])
        return "\n".join([
            "#if defined(__x86_64__)", f'__attribute__((target("{TARGET[level]}")))',
            f"static void {p}kernel({self.params()}) {{", *inside, "}", "#endif",
            "// The selected version, or the plain loop if this processor lacks the instructions.",
            f"static inline void {p}scan({self.params()}) {{", "#if defined(__x86_64__)",
            f"    if ({check}) {{ {self.call('kernel')} return; }}", "#endif",
            f"    {self.call('one_by_one')}", "}"])

    def includes(self):
        """The standard headers, in each language's spelling. C needs stdbool.h for bool."""
        names = ["stdbool", "stddef", "stdint"] if self.c else ["cstddef", "cstdint"]
        return [f"#include <{n}.h>" if self.c else f"#include <{n}>" for n in names] + [
            "#if defined(__x86_64__)", "#include <immintrin.h>", "#endif"]

    def unit(self, recipe):
        """Everything one version needs, in the order a compiler wants it."""
        return "\n".join([*self.includes(), self.shared(), self.final(recipe)])

    def version(self, recipe, tag):
        """(source, Rust glue) for one version, as the judge links them. The only function
        other code can see is `tag`_scan. In C++ the rest is in namespace `tag`; in C it is
        static, with names starting `tag`_i_."""
        rust = __import__(f"{__package__}.rust", fromlist=["Writer"]).Writer(self.e)
        output = "output" if self.e.map else "NULL"
        state = f"{tag}_i_State" if self.c else f"{tag}::State"
        head = f"void {tag}_scan(const uint8_t* input, uint8_t* output, size_t n, {state}* state)"
        if self.c:
            inner = Writer(self.e, "c", f"{tag}_i_")
            call = f"{tag}_i_scan(input, {output + ', ' if self.e.map else ''}n, state);"
            source = "\n".join([inner.unit(recipe), f"{head} {{ (void)output; {call} }}"])
        else:
            call = f"{tag}::scan(input, {'output, ' if self.e.map else ''}n, state);"
            unit = self.unit(recipe)
            start = unit.index("// Running totals")
            source = "\n".join([unit[:start], f"namespace {tag} {{", unit[start:], "}",
                                 f'extern "C" {head} {{ (void)output; {call} }}'])
        pointer = "output.as_mut_ptr()" if self.e.map else "std::ptr::null_mut()"
        glue = "\n".join([
            f'extern "C" {{ fn {tag}_scan(input: *const u8, output: *mut u8, n: usize, state: *mut State); }}',
            "pub " + rust.header("scan") + " {",
            *(["    assert_eq!(input.len(), output.len());"] if self.e.map else []),
            f"    unsafe {{ {tag}_scan(input.as_ptr(), {pointer}, input.len(), state) }}", "}",
            rust.judged("judged", "scan", False), rust.judged("judged_in_pieces", "scan", True)])
        return source, glue

    def module(self, recipe, notes, name):
        """The finished header for an application. C++: namespace `name` with State and
        scan(const uint8_t* input, [uint8_t* output,] size_t n, State* state). C: the same,
        named name_State and name_scan; start a name_State with = {0}."""
        top = [*(f"// {line}" for line in notes), "#pragma once"]
        if self.c:
            return "\n".join([*top, Writer(self.e, "c", f"{name}_").unit(recipe), ""])
        body = self.unit(recipe).replace("static inline ", "inline ").replace("static void kernel", "inline void kernel")
        start = body.index("// Running totals")
        return "\n".join([*top, body[:start].rstrip(), f"namespace {name} {{", body[start:],
                          f"}}  // namespace {name}", ""])

"""Writes the patterns engine's recipes as C11 or C++17, the same code for both.

Each version has the same three parts as the Rust ones: the signatures, stored XORed with
HIDE so that other virus scanners do not report the program itself; an exact check that looks
four bytes up in a table and compares the signatures listed there in full; and a filter
that decides which positions go to the exact check. The filter is the recipe's loop:

  every   no filter: every position goes to the exact check (the ordinary way in C and
          C++, which have no ready-made multi-pattern library)
  bits    one bit table, indexed by a scramble of the next four bytes
  vector  32 or 64 positions at once, with AND gates on 16-entry lookups

Matches are reported through a function the caller passes: report(context, offset,
signature). They come in no particular order. C++ puts everything in a namespace; C has
none, so every name starts with a prefix instead.
"""

from bitloom.engines import WIDTH

from ..plan import HIDE, SCRAMBLE, fixed_run, slot  # noqa: F401  (fixed_run is used by the engine)

TARGET = {"avx2": "avx2,popcnt,bmi,bmi2", "avx512": "avx2,avx512f,avx512bw,popcnt,bmi,bmi2"}
CPU = {"avx2": ("avx2", "popcnt", "bmi", "bmi2"), "avx512": ("avx2", "avx512f", "avx512bw", "popcnt", "bmi", "bmi2")}


def array(name, kind, values):
    """A C array of numbers, which may not be empty in C."""
    values = list(values) or [0]
    return f"static const {kind} {name}[{len(values)}] = {{{', '.join(map(str, values))}}};"


class Writer:
    """C or C++ for one engine's signatures. self.p starts every name in C, and is empty in C++."""

    def __init__(self, engine, language="cpp", prefix=""):
        self.e, self.c, self.p = engine, language == "c", prefix

    def includes(self, vector):
        names = ["stdbool", "stddef", "stdint"] if self.c else ["cstddef", "cstdint"]
        found = [f"#include <{n}.h>" if self.c else f"#include <{n}>" for n in names]
        return found + (["#if defined(__x86_64__)", "#include <immintrin.h>", "#endif"] if vector else [])

    def signatures(self):
        """The signatures as C data, the type of the report function, and present()."""
        p, rows, lines = self.p, [], []
        for i, s in enumerate(self.e.signatures):
            free = [k for k, v in enumerate(s.values) if v is None]
            lines.append(array(f"{p}HIDDEN{i}", "uint8_t", [(v or 0) ^ HIDE for v in s.values]))
            if free:
                lines.append(array(f"{p}ANY{i}", "uint16_t", free))
            rows.append(f'    {{"{s.name}", {p}HIDDEN{i}, {len(s.values)}, {f"{p}ANY{i}" if free else "NULL"}, {len(free)}}},')
        longest = max(len(s.values) for s in self.e.signatures)
        return "\n".join([
            "// One pattern. `any` lists the positions where every byte is accepted, in order.",
            "typedef struct { const char* name; const uint8_t* hidden; uint32_t length; const uint16_t* any; uint32_t free; }"
            f" {p}Signature;",
            "// Called once for every match, with the offset of its first byte and its number in SIGNATURES.",
            f"typedef void (*{p}Report)(void* context, size_t offset, uint32_t signature);",
            *lines, f"static const {p}Signature {p}SIGNATURES[{len(rows)}] = {{", *rows, "};",
            f"enum {{ {p}COUNT = {len(rows)}, {p}LONGEST = {longest} }};  // a stream must carry LONGEST - 1 bytes over",
            "// Is this whole signature present at this exact place?",
            f"static inline bool {p}present(const uint8_t* input, size_t n, size_t offset, uint32_t signature) {{",
            f"    const {p}Signature* s = &{p}SIGNATURES[signature];",
            "    if (offset > n || n - offset < s->length) return false;",
            "    uint32_t next = 0;  // the next position in `any`",
            "    for (uint32_t i = 0; i < s->length; i++) {",
            "        if (next < s->free && s->any[next] == i) { next++; continue; }",
            f"        if ((uint8_t)(input[offset + i] ^ {HIDE}) != s->hidden[i]) return false;", "    }",
            "    return true;", "}",
            "// The next four bytes as one number, the first byte lowest, on any processor.",
            f"static inline uint32_t {p}load4(const uint8_t* at) {{",
            "    return (uint32_t)at[0] | (uint32_t)at[1] << 8 | (uint32_t)at[2] << 16 | (uint32_t)at[3] << 24;", "}"])

    def exact_check(self, windows):
        """check(): given a place the filter stopped, report which signatures match. The same
        table, keys and scramble as the Rust exact check."""
        p, signatures = self.p, self.e.signatures
        bits = max(8, len(signatures).bit_length() + 3)
        order = sorted(range(len(windows)), key=lambda i: slot(signatures[i].key(windows[i]), bits))
        places = [slot(signatures[i].key(windows[i]), bits) for i in order]
        starts, at = [], 0
        for place in range((1 << bits) + 1):
            while at < len(places) and places[at] < place:
                at += 1
            starts.append(at)
        hidden = int.from_bytes(bytes([HIDE] * 4), "little")
        keys = [int.from_bytes(signatures[i].key(windows[i]), "little") ^ hidden for i in order]
        return "\n".join([
            array(f"{p}STARTS", "uint32_t", starts), array(f"{p}ORDER", "uint32_t", order),
            array(f"{p}KEYS", "uint32_t", keys), array(f"{p}BEFORE", "uint32_t", [windows[i] for i in order]),
            f"static void {p}check(const uint8_t* input, size_t n, size_t at, void* context, {p}Report report) {{",
            "    if (at > n || n - at < 4) return;",
            f"    uint32_t key = {p}load4(input + at);",
            f"    uint32_t slot = (uint32_t)(key * {SCRAMBLE}u) >> {32 - bits};",
            f"    for (uint32_t i = {p}STARTS[slot]; i < {p}STARTS[slot + 1]; i++) {{",
            "        // BEFORE is how far the window sits from the start of its signature.",
            f"        if ({p}KEYS[i] == (key ^ {hidden}u) && at >= {p}BEFORE[i]) {{",
            f"            size_t offset = at - {p}BEFORE[i];",
            f"            if ({p}present(input, n, offset, {p}ORDER[i])) report(context, offset, {p}ORDER[i]);",
            "        }", "    }", "}"])

    def head(self, name):
        return f"{name}(const uint8_t* input, size_t n, void* context, {self.p}Report report)"

    def every(self, recipe):
        return "\n".join([f"static void {self.head(self.p + 'scan')} {{",
                          f"    for (size_t at = 0; at + 4 <= n; at++) {self.p}check(input, n, at, context, report);", "}"])

    def bits(self, recipe):
        """Visit every position and test one bit. Most positions stop there."""
        p, size = self.p, recipe["size"]
        table = [0] * (1 << (size - 5))
        for s, w in zip(self.e.signatures, recipe["windows"]):
            place = slot(s.key(w), size)
            table[place >> 5] |= 1 << (place & 31)
        return "\n".join([
            array(f"{p}MAYBE", "uint32_t", table), f"static void {self.head(p + 'scan')} {{",
            "    for (size_t at = 0; at + 4 <= n; at++) {",
            f"        uint32_t place = (uint32_t)({p}load4(input + at) * {SCRAMBLE}u) >> {32 - size};",
            f"        if ({p}MAYBE[place >> 5] >> (place & 31) & 1) {p}check(input, n, at, context, report);",
            "    }", "}"])

    def vector(self, recipe):
        """32 or 64 positions at once, with the same gates as the Rust vector version: per
        group of signatures, per window byte, a 16-entry table for each half of the byte."""
        p, level, depth, unroll = self.p, recipe["level"], recipe["depth"], recipe["unroll"]
        width, narrow = WIDTH[level], level == "avx2"
        bits_, whole = (256, "si256") if narrow else (512, "si512")
        banks = recipe["groups"] // 8
        tables = [[[[0] * 16, [0] * 16] for _ in range(depth)] for _ in range(banks)]
        for s, w, g in zip(self.e.signatures, recipe["windows"], recipe["group"]):
            for j, byte in enumerate(s.key(w)[:depth]):
                tables[g // 8][j][0][byte & 15] |= 1 << g % 8
                tables[g // 8][j][1][byte >> 4] |= 1 << g % 8

        def op(name, *args):
            return f"_mm{bits_}_{name}({', '.join(args)})"
        repeat = "broadcastsi128_si256" if narrow else "broadcast_i32x4"
        kind = f"__m{bits_}i"
        lines = [f"{kind} t{b}_{j}_{h} = " + op(repeat, "_mm_setr_epi8(" + ", ".join(f"(char){v}" for v in half) + ")") + ";"
                 for b, bank in enumerate(tables) for j, pair in enumerate(bank) for h, half in enumerate(pair)]
        lines += [f"{kind} half = {op('set1_epi8', '15')};", "size_t at = 0;"]

        def block(k):
            """Leaves one bit per position in m<k>: 1 means a match may start there."""
            out = [f"uint64_t m{k};", "{"]
            for j in range(depth):
                pointer = f"(const {kind}*)(input + at + {k * width + j})" if narrow else f"(const void*)(input + at + {k * width + j})"
                out += [f"    {kind} v{j} = {op(f'loadu_{whole}', pointer)};",
                        f"    {kind} low{j} = {op(f'and_{whole}', f'v{j}', 'half')};",
                        f"    {kind} high{j} = {op(f'and_{whole}', op('srli_epi16', f'v{j}', '4'), 'half')};"]
            marks = []
            for b in range(banks):
                gates = [op("shuffle_epi8", f"t{b}_{j}_{h}", f"{part}{j}") for j in range(depth)
                         for h, part in enumerate(("low", "high"))]
                text = gates[0]
                for gate in gates[1:]:
                    text = op(f"and_{whole}", text, gate)
                out.append(f"    {kind} g{b} = {text};")
                marks.append(f"g{b}")
            out.append(f"    {kind} any = {marks[0] if banks == 1 else op(f'or_{whole}', *marks)};")
            out.append(f"    m{k} = (uint64_t)(uint32_t)~(uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(any, _mm256_setzero_si256()));"
                       if narrow else f"    m{k} = (uint64_t)_mm512_test_epi8_mask(any, any);")
            return out + ["}"]

        for blocks in sorted({unroll, 1}, reverse=True):
            # Three extra bytes are read past the last block, so they must exist.
            lines.append(f"while (at + {width * blocks + 3} <= n) {{")
            for k in range(blocks):
                lines += ["    " + x for x in block(k)]
            lines.append(f"    if ({' | '.join(f'm{k}' for k in range(blocks))}) {{")
            for k in range(blocks):
                lines += [f"        {{ uint64_t m = m{k};", "          while (m) {",
                          f"            {p}check(input, n, at + {k * width} + (size_t)__builtin_ctzll(m), context, report);",
                          "            m &= m - 1;", "          } }"]
            lines += ["    }", f"    at += {width * blocks};", "}"]
        check = " && ".join(f'__builtin_cpu_supports("{f}")' for f in CPU[level])
        return "\n".join([
            "#if defined(__x86_64__)", f'__attribute__((target("{TARGET[level]}")))',
            f"static size_t {self.head(p + 'blocks')} {{", *("    " + x for x in lines), "    return at;", "}", "#endif",
            "// Finds every signature. Without the needed instructions, or for the last few bytes,",
            "// every position goes straight to the exact check.",
            f"static void {self.head(p + 'scan')} {{", "    size_t at = 0;", "#if defined(__x86_64__)",
            f"    if ({check}) at = {p}blocks(input, n, context, report);", "#endif",
            f"    for (; at + 4 <= n; at++) {p}check(input, n, at, context, report);", "}"])

    def unit(self, recipe):
        """Everything one version needs, in the order a compiler wants it."""
        loop = {"every": self.every, "bits": self.bits, "vector": self.vector}[recipe["loop"]]
        return "\n".join([*self.includes(recipe["loop"] == "vector"), self.signatures(),
                          self.exact_check(recipe["windows"]), loop(recipe)])

    def version(self, recipe, tag, judged):
        """(source, Rust glue) for one version, as the judge links them. Only `tag`_scan is
        visible to other code. The Rust collects the reports into the engine's Answer, sorts
        them as the Rust versions do, and adds `judged`, the judge's two entry points."""
        head = f"void {tag}_scan(const uint8_t* input, size_t n, void* context, void (*report)(void*, size_t, uint32_t))"
        if self.c:
            source = "\n".join([Writer(self.e, "c", f"{tag}_i_").unit(recipe),
                                f"{head} {{ {tag}_i_scan(input, n, context, report); }}"])
        else:
            unit = self.unit(recipe)
            start = unit.index("// One pattern.")
            source = "\n".join([unit[:start], f"namespace {tag} {{", unit[start:], "}",
                                f'extern "C" {head} {{ {tag}::scan(input, n, context, report); }}'])
        glue = "\n".join([
            f'extern "C" {{ fn {tag}_scan(input: *const u8, n: usize, context: *mut std::ffi::c_void,',
            "    report: extern \"C\" fn(*mut std::ffi::c_void, usize, u32)); }",
            "extern \"C\" fn collect(context: *mut std::ffi::c_void, offset: usize, signature: u32) {",
            "    unsafe { (*(context as *mut Vec<Hit>)).push(Hit { offset, signature }) }", "}",
            "pub fn scan(input: &[u8], hits: &mut Vec<Hit>) {", "    let from = hits.len();",
            f"    unsafe {{ {tag}_scan(input.as_ptr(), input.len(), hits as *mut Vec<Hit> as *mut std::ffi::c_void, collect) }};",
            "    hits[from..].sort_unstable();", "}", judged])
        return source, glue

    def module(self, recipe, notes, name):
        """The finished header. C++: namespace `name` with scan(input, n, context, report),
        SIGNATURES, Report and LONGEST. C: the same names, starting with name_."""
        top = [*(f"// {line}" for line in notes), "#pragma once"]
        if self.c:
            return "\n".join([*top, Writer(self.e, "c", f"{name}_").unit(recipe), ""])
        unit = self.unit(recipe)
        start = unit.index("// One pattern.")
        return "\n".join([*top, unit[:start].rstrip(), f"namespace {name} {{", unit[start:], f"}}  // namespace {name}", ""])

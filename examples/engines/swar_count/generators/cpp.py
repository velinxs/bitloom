"""Writes swar_count's recipes as C and C++."""


def table(engine):
    return "{" + ", ".join("1" if b in engine.members else "0" for b in range(256)) + "}"


def count(engine, recipe):
    """C and C++ statements of a function body that return how many bytes of input[0..n) are in the set."""
    kind = recipe["strategy"]
    if kind == "plain":
        test = " || ".join(f"b == {b}" for b in sorted(engine.members)) or "false"
        return ["uint64_t total = 0;", "for (size_t i = 0; i < n; i++) { uint8_t b = input[i]; total += (" + test + "); }",
                "return total;"]
    lines = [f"static const uint8_t IN_SET[256] = {table(engine)};"]
    if kind == "table":
        return lines + ["uint64_t total = 0;", "for (size_t i = 0; i < n; i++) total += IN_SET[input[i]];",
                        "return total;"]
    if kind == "swar":
        return lines + swar(engine, recipe["words"])
    lanes = recipe["lanes"]
    return lines + [f"uint64_t totals[{lanes}] = {{0}};", "size_t i = 0;",
                    f"for (; i + {lanes} <= n; i += {lanes})",
                    f"    for (size_t k = 0; k < {lanes}; k++) totals[k] += IN_SET[input[i + k]];",
                    "uint64_t total = 0;", f"for (size_t k = 0; k < {lanes}; k++) total += totals[k];",
                    "for (; i < n; i++) total += IN_SET[input[i]];", "return total;"]


def body(engine, recipe, name="count"):
    """The counting function, valid as C and as C++: static inline uint64_t name(input, n)."""
    return "\n".join([f"static inline uint64_t {name}(const uint8_t* input, size_t n) {{",
                      *("    " + line for line in count(engine, recipe)), "}"])


def includes(language):
    """The standard headers the code needs, in each language's spelling."""
    names = ("stddef", "stdint", "string")
    return [f"#include <{n}.h>" if language == "c" else f"#include <c{n}>" for n in names]


def version(engine, recipe, tag, language):
    """(C or C++ source, Rust glue) for one version, as the judge links them. The only
    function other code can see is `tag`_count; the rest is static, or in a namespace."""
    if language == "c":
        source = [*includes("c"), body(engine, recipe, f"{tag}_inner"),
                  f"uint64_t {tag}_count(const uint8_t* input, size_t n) {{ return {tag}_inner(input, n); }}"]
    else:
        source = [*includes("cpp"), f"namespace {tag} {{", body(engine, recipe), "}",
                  f'extern "C" uint64_t {tag}_count(const uint8_t* input, size_t n) {{ return {tag}::count(input, n); }}']
    glue = (f'extern "C" {{ fn {tag}_count(input: *const u8, n: usize) -> u64; }}\n'
            f"pub fn judged(input: &[u8], answer: &mut Answer) {{ answer.count = unsafe {{ {tag}_count(input.as_ptr(), input.len()) }}; }}")
    return "\n".join(source), glue


def module(engine, recipe, notes, name, language):
    """The finished header. C++: name::count(input, n). C: name_count(input, n). Both
    return how many bytes of input[0..n) are in the set."""
    top = [*(f"// {line}" for line in notes), "#pragma once", *includes(language)]
    if language == "c":
        return "\n".join([*top, body(engine, recipe, f"{name}_count"), ""])
    return "\n".join([*top, f"namespace {name} {{", body(engine, recipe).replace("static inline", "inline"), "}", ""])


def swar(engine, words):
    """Eight bytes per 64-bit word; see the Rust writer for how the bit trick works."""
    tests = [f"        {{ uint64_t x = w ^ {0x0101010101010101 * c:#x}ULL; hits |= ~(((x & LOW) + LOW) | x) & HIGH; }}"
             for c in sorted(engine.members)]
    step = 8 * words
    return ["const uint64_t LOW = 0x7f7f7f7f7f7f7f7fULL, HIGH = 0x8080808080808080ULL;", "uint64_t total = 0;",
            "size_t i = 0;", f"for (; i + {step} <= n; i += {step})", f"    for (size_t k = 0; k < {step}; k += 8) {{",
            "        uint64_t w; memcpy(&w, input + i + k, 8);", "        uint64_t hits = 0;", *tests,
            "        total += __builtin_popcountll(hits);", "    }", "for (; i < n; i++) total += IN_SET[input[i]];",
            "return total;"]

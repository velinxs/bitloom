"""Writes swar_count's recipes as Rust."""

FIELDS = "#[derive(Default, Debug, PartialEq)]\npub struct Answer { pub count: u64 }"


def table(engine):
    """The 256 answers, as a Rust array of 0s and 1s."""
    return "[" + ", ".join("1" if b in engine.members else "0" for b in range(256)) + "]"


def test(engine):
    """A Rust expression that is true when the byte b is in the set."""
    return " || ".join(f"b == {b}" for b in sorted(engine.members)) or "false"


def count(engine, recipe):
    """The counting function for one recipe: pub fn count(input: &[u8]) -> u64."""
    kind = recipe["strategy"]
    if kind == "plain":
        return f"pub fn count(input: &[u8]) -> u64 {{ input.iter().filter(|&&b| {test(engine)}).count() as u64 }}"
    if kind == "table":
        return (f"static IN_SET: [u8; 256] = {table(engine)};\n"
                "pub fn count(input: &[u8]) -> u64 { input.iter().map(|&b| IN_SET[b as usize] as u64).sum() }")
    if kind == "swar":
        return swar(engine, recipe["words"])
    lanes = recipe["lanes"]
    # Each lane keeps its own total, so the processor can work on several bytes at once.
    return (f"static IN_SET: [u8; 256] = {table(engine)};\n"
            "pub fn count(input: &[u8]) -> u64 {\n"
            f"    let mut totals = [0u64; {lanes}];\n"
            f"    let mut blocks = input.chunks_exact({lanes});\n"
            "    for block in &mut blocks {\n"
            "        for (total, &b) in totals.iter_mut().zip(block) { *total += IN_SET[b as usize] as u64; }\n"
            "    }\n"
            "    let rest: u64 = blocks.remainder().iter().map(|&b| IN_SET[b as usize] as u64).sum();\n"
            "    totals.iter().sum::<u64>() + rest\n"
            "}")


def common(engine):
    """Answer, and the obvious slow version that every other one is compared with."""
    return (f"{FIELDS}\n"
            f"pub fn plain(input: &[u8], answer: &mut Answer) {{ answer.count = 0; "
            f"for &b in input {{ if {test(engine)} {{ answer.count += 1; }} }} }}")


def version(engine, recipe):
    """One version in the judge's form."""
    return count(engine, recipe) + "\npub fn judged(input: &[u8], answer: &mut Answer) { answer.count = count(input); }"


def module(engine, recipe, notes):
    """The finished Rust file for an application: pub fn count(input: &[u8]) -> u64."""
    return "\n".join([*(f"// {line}" for line in notes), count(engine, recipe), ""])


def swar(engine, words):
    """Eight bytes per 64-bit word. For each set member c, x = word XOR (c in every byte)
    has a zero byte exactly where the word held c. ((x & LOW) + LOW) | x has its top bit
    clear only in those bytes, so NOT of it, masked to the top bits, marks them, with no
    carries between bytes. Marks from all members are combined, then counted."""
    tests = "".join(f"        let x = w ^ {0x0101010101010101 * c:#x}; hits |= !(((x & LOW) + LOW) | x) & HIGH;\n"
                    for c in sorted(engine.members))
    step = 8 * words
    return (f"static IN_SET: [u8; 256] = {table(engine)};\n"
            "const LOW: u64 = 0x7f7f7f7f7f7f7f7f;\nconst HIGH: u64 = 0x8080808080808080;\n"
            "pub fn count(input: &[u8]) -> u64 {\n    let mut total = 0u64;\n"
            f"    let mut steps = input.chunks_exact({step});\n"
            "    for step in &mut steps {\n      for word in step.chunks_exact(8) {\n"
            "        let w = u64::from_le_bytes(word.try_into().unwrap());\n        let mut hits = 0u64;\n"
            f"{tests}        total += hits.count_ones() as u64;\n      }}\n    }}\n"
            "    total + steps.remainder().iter().map(|&b| IN_SET[b as usize] as u64).sum::<u64>()\n}")

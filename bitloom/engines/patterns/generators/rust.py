"""Writes the patterns engine's recipes as Rust."""

from bitloom.engines import FEATURES, WIDTH, has_features

from ..plan import HIDE, SCRAMBLE, fixed_run, slot

STREAM = """/// Searches a file or other source without loading it all. Pass the same `buffer` each time.
pub fn scan_stream(source: &mut impl std::io::Read, buffer: &mut Vec<u8>,
                   hits: &mut Vec<Hit>) -> std::io::Result<usize> {
    in_pieces(scan, source, buffer, 1 << 18, hits)
}"""


def numbers(name, kind, values):
    return f"static {name}: [{kind}; {len(values)}] = {list(values)};"


def common(job):
    """The part every version shares: the signatures, the exact check, the plain search.

    Signatures are stored XORed with a constant. Otherwise other virus scanners would
    find the patterns inside the finished program and report the program itself.
    """
    rows = []
    for s in job.signatures:
        data = ", ".join(str((v or 0) ^ HIDE) for v in s.values)
        free = [i for i, v in enumerate(s.values) if v is None]
        rows.append(f'    Signature {{ name: "{s.name}", hidden: &[{data}], any: &{free} }},')
    return "\n".join([
        "/// One pattern. `any` lists the positions where every byte is accepted.",
        "pub struct Signature { pub name: &'static str, hidden: &'static [u8], any: &'static [u16] }",
        "/// One place a signature was found: its first byte, and its number in SIGNATURES.",
        "#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]",
        "pub struct Hit { pub offset: usize, pub signature: u32 }",
        "pub type Answer = Vec<Hit>;",
        f"pub static SIGNATURES: [Signature; {len(rows)}] = [", *rows, "];", f"""
/// Is this whole signature present at this exact place?
#[inline]
pub fn present(input: &[u8], offset: usize, signature: u32) -> bool {{
    let s = &SIGNATURES[signature as usize];
    let Some(here) = input.get(offset..).and_then(|rest| rest.get(..s.hidden.len())) else {{
        return false;
    }};
    here.iter().zip(s.hidden).enumerate()
        .all(|(i, (a, b))| a ^ {HIDE} == *b || s.any.contains(&(i as u16)))
}}

/// The ordinary version: tries every signature at every position. Slow, easy to trust.
pub fn plain(input: &[u8], hits: &mut Vec<Hit>) {{
    hits.clear();
    for offset in 0..input.len() {{
        for signature in 0..SIGNATURES.len() as u32 {{
            if present(input, offset, signature) {{ hits.push(Hit {{ offset, signature }}); }}
        }}
    }}
}}

/// Length of the longest signature.
pub const LONGEST: usize = {max(len(s.values) for s in job.signatures)};

/// Searches a file or other source piece by piece, keeping only `piece` bytes in memory.
///
/// The end of each piece is carried to the front of the next, so a signature cut in two
/// is still found whole. Matches lying entirely in the carried part were already reported
/// and are dropped. Returns how many bytes were read. Offsets count from the source's start.
pub fn in_pieces(scan: impl Fn(&[u8], &mut Vec<Hit>), source: &mut impl std::io::Read,
                 buffer: &mut Vec<u8>, piece: usize, hits: &mut Vec<Hit>) -> std::io::Result<usize> {{
    let first = hits.len();
    buffer.resize(LONGEST - 1 + piece, 0);
    let (mut carried, mut before) = (0, 0); // bytes carried over, bytes already let go
    loop {{
        let mut filled = carried;
        let mut ended = false;
        while filled < buffer.len() && !ended {{
            match source.read(&mut buffer[filled..]) {{
                Ok(0) => ended = true,
                Ok(count) => filled += count,
                Err(problem) if problem.kind() == std::io::ErrorKind::Interrupted => {{}}
                Err(problem) => return Err(problem),
            }}
        }}
        let from = hits.len();
        if filled > carried {{ scan(&buffer[..filled], hits); }}
        let mut kept = from;
        for i in from..hits.len() {{
            let Hit {{ offset, signature }} = hits[i];
            if offset + SIGNATURES[signature as usize].hidden.len() > carried {{
                hits[kept] = Hit {{ offset: before + offset, signature }};
                kept += 1;
            }}
        }}
        hits.truncate(kept);
        if ended {{
            hits[first..].sort_unstable();
            return Ok(before + filled);
        }}
        carried = filled.min(LONGEST - 1);
        buffer.copy_within(filled - carried..filled, 0);
        before += filled - carried;
    }}
}}"""])


def exact_check(job, windows):
    """Rust for `check`: given a place the filter stopped, find which signatures match.

    Looks the next four bytes up in a table that lists the signatures whose chosen
    window has those bytes, then compares each of those signatures in full.
    """
    bits = max(8, len(job.signatures).bit_length() + 3)
    order = sorted(range(len(windows)), key=lambda i: slot(job.signatures[i].key(windows[i]), bits))
    places = [slot(job.signatures[i].key(windows[i]), bits) for i in order]
    starts, at = [], 0
    for place in range((1 << bits) + 1):
        while at < len(places) and places[at] < place:
            at += 1
        starts.append(at)
    hidden = int.from_bytes(bytes([HIDE] * 4), "little")
    return "\n".join([
        numbers("STARTS", "u32", starts), numbers("ORDER", "u32", order),
        numbers("KEYS", "u32", [int.from_bytes(job.signatures[i].key(windows[i]), "little") ^ hidden
                                for i in order]),
        numbers("BEFORE", "u32", [windows[i] for i in order]), f"""
#[inline(never)]
fn check(input: &[u8], at: usize, hits: &mut Vec<Hit>) {{
    let Some(four) = input.get(at..at + 4) else {{ return }};
    let key = u32::from_le_bytes(four.try_into().unwrap());
    let slot = (key.wrapping_mul({SCRAMBLE}) >> {32 - bits}) as usize;
    for i in STARTS[slot] as usize..STARTS[slot + 1] as usize {{
        // BEFORE is how far the window sits from the start of its signature.
        if KEYS[i] == key ^ {hidden} && at >= BEFORE[i] as usize {{
            let offset = at - BEFORE[i] as usize;
            if present(input, offset, ORDER[i]) {{ hits.push(Hit {{ offset, signature: ORDER[i] }}); }}
        }}
    }}
}}"""])


def library(job, recipe):
    """Use the aho-corasick package to find the next place any fixed stretch begins.

    The search restarts one byte later each time, so overlapping matches are kept.
    """
    runs = sorted({tuple(v ^ HIDE for v in fixed_run(s, w))
                   for s, w in zip(job.signatures, recipe["windows"])})
    setting = ".kind(Some(aho_corasick::AhoCorasickKind::DFA))" if recipe["automaton"] == "dfa" else ""
    rows = ", ".join(f"&{list(r)}" for r in runs)
    return f"""
static RUNS: [&[u8]; {len(runs)}] = [{rows}];
static FINDER: std::sync::LazyLock<aho_corasick::AhoCorasick> = std::sync::LazyLock::new(|| {{
    let runs = RUNS.iter().map(|r| r.iter().map(|b| b ^ {HIDE}).collect::<Vec<u8>>());
    aho_corasick::AhoCorasick::builder()
        .match_kind(aho_corasick::MatchKind::LeftmostFirst){setting}.build(runs).unwrap()
}});
pub fn scan(input: &[u8], hits: &mut Vec<Hit>) {{
    let from = hits.len();
    let mut at = 0;
    while let Some(found) = FINDER.find(aho_corasick::Input::new(input).range(at..)) {{
        check(input, found.start(), hits);
        at = found.start() + 1;
    }}
    hits[from..].sort_unstable();
}}"""


def bits(job, recipe):
    """Visit every position and test one bit. Most positions stop there."""
    size = recipe["size"]
    table = [0] * (1 << (size - 5))
    for s, w in zip(job.signatures, recipe["windows"]):
        place = slot(s.key(w), size)
        table[place >> 5] |= 1 << (place & 31)
    return numbers("MAYBE", "u32", table) + f"""
pub fn scan(input: &[u8], hits: &mut Vec<Hit>) {{
    let from = hits.len();
    for (at, four) in input.windows(4).enumerate() {{
        let key = u32::from_le_bytes(four.try_into().unwrap());
        let place = key.wrapping_mul({SCRAMBLE}) >> {32 - size};
        if MAYBE[(place >> 5) as usize] >> (place & 31) & 1 != 0 {{ check(input, at, hits); }}
    }}
    hits[from..].sort_unstable();
}}"""


def vector(job, recipe):
    """Test 32 or 64 positions at once with lookups and AND gates.

    Signatures are split into 8 or 16 groups, one bit per group. For each of the first
    `depth` window bytes there are two 16-entry tables, one for each half of the byte,
    saying which groups accept that half. ANDing all the answers leaves a group's bit
    set only where every half was acceptable to it. Those places go to `check`.
    """
    level, depth, unroll = recipe["level"], recipe["depth"], recipe["unroll"]
    width, narrow = WIDTH[level], level == "avx2"
    bank_count = recipe["groups"] // 8
    tables = [[[[0] * 16, [0] * 16] for _ in range(depth)] for _ in range(bank_count)]
    for s, w, g in zip(job.signatures, recipe["windows"], recipe["group"]):
        for j, byte in enumerate(s.key(w)[:depth]):
            tables[g // 8][j][0][byte & 15] |= 1 << g % 8
            tables[g // 8][j][1][byte >> 4] |= 1 << g % 8
    op = (lambda name, *a: f"_mm256_{name}({', '.join(a)})") if narrow else (
        lambda name, *a: f"_mm512_{name}({', '.join(a)})")
    whole = "si256" if narrow else "si512"
    land = lambda a, b: op(f"and_{whole}", a, b)
    repeat = "broadcastsi128_si256" if narrow else "broadcast_i32x4"
    setup = [f"let t{b}_{j}_{h} = " + op(repeat, f"std::mem::transmute::<[u8; 16], __m128i>({half})") + ";"
             for b, bank in enumerate(tables) for j, pair in enumerate(bank)
             for h, half in enumerate(pair)]
    setup.append(f"let half = {op('set1_epi8', '15')};")

    def block(n):
        """Rust that leaves one bit per position in m<n>: 1 means a match may start here."""
        lines = [f"let m{n}: u64 = {{"]
        for j in range(depth):
            # The j-th window byte of all positions is the input shifted along by j.
            place = f"input.as_ptr().add(at + {n * width + j}).cast()"
            lines += [f"    let v = {op(f'loadu_{whole}', place)};",
                      f"    let low{j} = {land('v', 'half')};",
                      f"    let high{j} = {land(op('srli_epi16::<4>', 'v'), 'half')};"]
        marks = []
        for b in range(bank_count):
            gates = [op("shuffle_epi8", f"t{b}_{j}_{h}", f"{part}{j}")
                     for j in range(depth) for h, part in enumerate(("low", "high"))]
            text = gates[0]
            for gate in gates[1:]:
                text = land(text, gate)
            lines.append(f"    let g{b} = {text};")
            marks.append(f"g{b}")
        any_group = marks[0] if bank_count == 1 else op(f"or_{whole}", *marks)
        lines.append(f"    let any = {any_group};")
        none = op("cmpeq_epi8", "any", op("setzero_si256")) if narrow else ""
        lines += [f"    !(_mm256_movemask_epi8({none}) as u32) as u64" if narrow
                  else "    _mm512_test_epi8_mask(any, any)", "};"]
        return lines

    def loop(blocks):
        # Three extra bytes are read past the last block, so they must exist.
        lines = [f"while at + {width * blocks + 3} <= input.len() {{"]
        for n in range(blocks):
            lines += ["    " + line for line in block(n)]
        lines.append(f"    if {' | '.join(f'm{n}' for n in range(blocks))} != 0 {{")
        for n in range(blocks):
            lines += [f"        let mut m = m{n};", "        while m != 0 {",
                      f"            check(input, at + {n * width} + m.trailing_zeros() as usize, hits);",
                      "            m &= m - 1;", "        }"]
        return [*lines, "    }", f"    at += {width * blocks};", "}"]

    inside = [*setup, "let mut at = 0usize;"]
    for blocks in sorted({unroll, 1}, reverse=True):
        inside += loop(blocks)
    needed = FEATURES[level]
    tests = has_features(level)
    return "\n".join([
        "", "/// Filters whole blocks and returns the position where it stopped.",
        '#[cfg(target_arch = "x86_64")]', f'#[target_feature(enable = "{needed}")]',
        "unsafe fn blocks(input: &[u8], hits: &mut Vec<Hit>) -> usize {",
        "    use std::arch::x86_64::*;", *("    " + line for line in inside), "    at", "}",
        "/// Finds every signature, ordered by position. Without the needed CPU instructions,",
        "/// or for the last few bytes, every position goes straight to the exact check.",
        "pub fn scan(input: &[u8], hits: &mut Vec<Hit>) {", "    let from = hits.len();",
        "    let mut at = 0;", '    #[cfg(target_arch = "x86_64")]',
        f"    if {tests} {{ at = unsafe {{ blocks(input, hits) }}; }}",
        "    while at + 4 <= input.len() { check(input, at, hits); at += 1; }",
        "    hits[from..].sort_unstable();", "}"])

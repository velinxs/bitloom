"""The plan for one block of bytes with vector instructions, shared by the Rust and C++ writers."""

from ..plan import halves, ranges, replacement_groups


class Block:
    """Writes the code for one block of 32 or 64 bytes held in the variable v, in Rust or C++.

    Both languages call the same Intel intrinsic functions, such as _mm256_cmpeq_epi8, so
    the plan is shared and only the syntax around the calls differs.
    """

    def __init__(self, level, share, language="rust"):
        self.share, self.cpp = share, language == "cpp"
        self.bits = 256 if level == "avx2" else 512
        self.whole = f"si{self.bits}"
        self.tables = []   # each: low-half table, high-half table, bits already taken

    def declare(self, name):
        """The start of a statement that makes a new vector variable."""
        return f"__m{self.bits}i {name} = " if self.cpp else f"let mut {name} = "

    def shift4(self, value):
        """Each 16-bit lane shifted right by four bits."""
        return self.op("srli_epi16", value, "4") if self.cpp else self.op("srli_epi16::<4>", value)

    def op(self, name, *args):
        return f"_mm{self.bits}_{name}({', '.join(args)})"

    def all(self, value):
        """A vector with the same byte in every position."""
        return self.op("set1_epi8", f"(char){value}" if self.cpp else f"{value}u8 as i8")

    def both(self, a, b):
        return self.op(f"and_{self.whole}", a, b)

    def lookup(self, values):
        """A 16-entry table repeated across the whole vector."""
        repeat = "broadcastsi128_si256" if self.bits == 256 else "broadcast_i32x4"
        if self.cpp:  # _mm_setr_epi8 takes the bytes in memory order, like the Rust array
            return self.op(repeat, "_mm_setr_epi8(" + ", ".join(f"(char){v}" for v in values) + ")")
        data = ", ".join(str(v) for v in values)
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
        text = "(" + (" | ".join(tests) or ("(uint64_t)0" if self.cpp else "0u64")) + ")"
        return f"({'~' if self.cpp else '!'}{text})" if flip else text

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
            lines = [f"{self.declare('r')}{self.op(f'setzero_{self.whole}')};"]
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
        lines = [f"{self.declare('r')}v;"]
        for kind, value, members in replacement_groups(table):
            new = self.all(value) if kind == "become" else self.op("add_epi8", "v", self.all(value))
            mark = self.member(members, how)
            lines.append(f"r = {self.op('blendv_epi8', 'r', new, mark)};" if self.bits == 256
                         else f"r = {self.op('mask_mov_epi8', 'r', mark, new)};")
        return lines

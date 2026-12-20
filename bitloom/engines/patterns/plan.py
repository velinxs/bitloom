"""Language-free parts of the patterns engine: reading signatures, and the arithmetic that
every version, in any language, must share exactly: the scramble of four bytes into a table
position, and the constant that hides stored signature bytes."""

from dataclasses import dataclass
import re

from bitloom.engines import JobError

SCRAMBLE = 0x9E3779B1
HIDE = 0xA5  # stored signature bytes are XORed with this


@dataclass
class Signature:
    name: str
    values: list    # the bytes to match, with None where any byte is accepted

    def windows(self):
        """Every position where four fixed bytes sit in a row (first 256 positions)."""
        return [i for i in range(min(len(self.values) - 3, 256))
                if None not in self.values[i:i + 4]]

    def key(self, at):
        return bytes(self.values[at:at + 4])


def read_signatures(path):
    """Read an .ndb file. Refuses any line whose meaning this engine cannot honour."""
    found = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.strip().split(":")
        where = f"{path.name} line {number}"
        if len(parts) != 4:
            raise JobError(f"{where}: expected Name:0:*:hex")
        name, target, offset, text = parts
        if target != "0" or offset != "*":
            raise JobError(f"{where}: only file type 0 and offset * are supported")
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", name):
            raise JobError(f"{where}: unsupported character in the name")
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2}|\?\?)+", text):
            raise JobError(f"{where}: the pattern may hold only hex byte pairs and ??")
        values = [None if text[i] == "?" else int(text[i:i + 2], 16) for i in range(0, len(text), 2)]
        signature = Signature(name, values)
        if not signature.windows():
            raise JobError(f"{where}: needs four fixed bytes in a row near its start")
        found.append(signature)
    names = [s.name for s in found]
    if not found or len(set(names)) != len(names):
        raise JobError("give at least one signature, and give every signature its own name")
    return found


def slot(key, bits):
    """Scramble four bytes into a table position. Matches the Rust expression below."""
    return (int.from_bytes(key, "little") * SCRAMBLE & 0xFFFFFFFF) >> (32 - bits)


def fixed_run(signature, at):
    """The unbroken stretch of fixed bytes that begins at a position."""
    run = []
    for value in signature.values[at:]:
        if value is None:
            break
        run.append(value)
    return run

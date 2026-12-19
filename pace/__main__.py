"""Interpret a Pace program, emit C, or build a native executable."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from .language import Interpreter, PaceError, parse
from .native import Generator
from .tune import Variant, compile_c, tune


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("run", "emit", "build", "tune"):
        command = commands.add_parser(action)
        command.add_argument("source", type=Path)
        if action in ("build", "tune"):
            command.add_argument("-o", "--output", required=True, type=Path)
        if action == "tune":
            command.add_argument("--sample", required=True, type=Path)
    args = parser.parse_args()
    try:
        program = parse(args.source.read_text(encoding="utf-8"))
        if args.action == "run":
            data = sys.stdin.buffer.read() if any(s.kind == "each" for s in walk(program.body)) else b""
            sys.stdout.buffer.write(Interpreter(program, data).run())
        elif args.action == "emit":
            print(Generator(program, False).generate())
        else:
            if args.output.exists():
                raise PaceError(f"{args.output} exists. Choose a new output name.")
            with TemporaryDirectory(dir=args.output.parent, prefix=".pace-") as temp:
                directory = Path(temp).resolve()
                if args.action == "tune":
                    binary = tune(program, args.sample, directory)
                else:
                    binary = directory / "program"
                    compile_c(Generator(program, False).generate(), Variant(), binary)
                os.link(binary, args.output)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"{args.source}: {exc}\n")


def walk(block):
    for statement in block:
        yield statement
        yield from walk(statement.body)
        yield from walk(statement.other)


if __name__ == "__main__":
    main()

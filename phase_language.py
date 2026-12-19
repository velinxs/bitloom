"""Run a phase program on the exact quadratic interference solver.

Rules flip the sign of matching paths. Repeating a rule cancels it.
Outcome labels are binary, with bit 0 on the right.
"""

import argparse
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from neural_interference import bits, compile_plan, plan_cache_file, run_plan


TRANSLATOR_PROMPT = """Translate the request into a .phase program.
Return only source text, using exactly this grammar:
split into all N-bit paths
flip phase when bit I is 1
flip phase when bit I is 1 and bit J is 1
amplitude of BITS
The first line sets a width from 1 to 64. Use zero or more phase rules before
one or more amplitude queries. Bit 0 is on the right, and BITS must be padded
to the full width. Do not invent missing details or emit any other code.
If the request is ambiguous or outside this grammar, return a single line
starting with 'Clarification: ' followed by the question or reason.
"""


def translate(prompt, endpoint, model):
    headers = {"Content-Type": "application/json"}
    key = os.getenv("PHASE_MODEL_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = Request(
        endpoint, headers=headers, method="POST",
        data=json.dumps({
            "model": model,
            "messages": [
                {"role": "system", "content": TRANSLATOR_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }).encode(),
    )
    try:
        with urlopen(request, timeout=60) as response:
            result = json.load(response)
        source = result["choices"][0]["message"]["content"].strip()
    except HTTPError as exc:
        raise ValueError(f"model endpoint returned HTTP {exc.code}") from exc
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError("model endpoint did not return source text") from exc
    if source.startswith("Clarification: "):
        raise ValueError(source)
    parse(source)
    return source


def parse(source):
    n = None
    linear = 0
    edges = set()
    outcomes = []
    for number, raw in enumerate(source.splitlines(), 1):
        line = raw.partition("#")[0].strip().lower()
        if not line:
            continue
        try:
            if n is None:
                match = re.fullmatch(r"split into all ([0-9]+)-bit paths", line)
                if not match:
                    raise ValueError("expected 'split into all N-bit paths'")
                n = int(match[1])
                if not 1 <= n <= 64:
                    raise ValueError("path width must be between 1 and 64")
                continue

            flip = re.fullmatch(
                r"flip phase when bit ([0-9]+) is 1"
                r"(?: and bit ([0-9]+) is 1)?", line
            )
            query = re.fullmatch(r"amplitude of ([01]+)", line)
            if query:
                if len(query[1]) != n:
                    raise ValueError(f"outcome must contain exactly {n} bits")
                outcomes.append(query[1])
            elif flip:
                if outcomes:
                    raise ValueError("put phase rules before amplitude queries")
                x = int(flip[1])
                y = int(flip[2]) if flip[2] is not None else x
                if max(x, y) >= n:
                    raise ValueError(f"bit indices must be between 0 and {n - 1}")
                if x == y:
                    linear ^= 1 << x
                else:
                    edges.symmetric_difference_update([tuple(sorted((x, y)))])
            else:
                raise ValueError("expected a phase rule or an amplitude query")
        except ValueError as exc:
            raise ValueError(f"line {number}: {exc}") from exc
    if not outcomes:
        raise ValueError("add at least one 'amplitude of BITS' query")
    return n, sorted(edges), linear, outcomes


def support_checks(n, plan):
    """Express each surviving coefficient as parity(input & mask) XOR constant."""
    steps, remaining = plan
    # Track each affine expression as n input bits plus one constant bit.
    coefficients = [1 << index for index in range(n)]
    for x, y, a, b in steps:
        for index in bits(a):
            coefficients[index] ^= coefficients[y]
        for index in bits(b):
            coefficients[index] ^= coefficients[x]
        for index in bits(a & b):
            coefficients[index] ^= 1 << n
    return [(coefficients[index] & ((1 << n) - 1), coefficients[index] >> n)
            for index in bits(remaining)]


def emit_c(n, plan, linear, outcomes, *, early_zero=True):
    """Specialize the exact solver to the program's fixed interaction graph."""
    steps, remaining = plan
    # Nonzero amplitudes have magnitude 2^(-len(steps)). Use a reduced
    # numerator and denominator when the original values might overflow.
    denominator = 1 << (len(steps) if n >= 63 else n)
    magnitude = 1 if n >= 63 else 1 << (n - len(steps))
    lines = [
        "#include <inttypes.h>",
        "#include <stddef.h>",
        "#include <stdio.h>",
        "",
        f"const uint64_t phase_denominator = UINT64_C({denominator});",
        "",
        f"/* outcome is an unsigned {n}-bit value. */",
        "int64_t phase_numerator(uint64_t outcome) {",
        f"    uint64_t mask = outcome ^ UINT64_C({linear});",
        "    uint64_t negative = 0;",
    ]
    checks = support_checks(n, plan) if early_zero else []
    # A surviving variable with coefficient 1 sums to (+1) + (-1).
    if steps and 0 < len(checks) <= len(steps):
        for mask, constant in checks:
            lines.append(
                f"    if (__builtin_parityll(mask & UINT64_C({mask}))"
                f" != {constant}) return 0;"
            )
        remaining = 0
    for index, (x, y, a, b) in enumerate(steps):
        lines.extend([
            f"    uint64_t ax_{index} = (mask >> {x}) & 1;",
            f"    uint64_t by_{index} = (mask >> {y}) & 1;",
            f"    negative ^= ax_{index} & by_{index};",
            f"    mask ^= UINT64_C({a & b}) ^ (ax_{index} * UINT64_C({b}))"
            f" ^ (by_{index} * UINT64_C({a}));",
        ])
    if remaining:
        lines.append(f"    if (mask & UINT64_C({remaining})) return 0;")
    lines.extend([
        f"    int64_t magnitude = INT64_C({magnitude});",
        "    return negative ? -magnitude : magnitude;",
        "}",
        "",
        "void phase_batch(const uint64_t *outcomes, int64_t *results, size_t count) {",
        "    for (size_t i = 0; i < count; ++i) {",
        "        results[i] = phase_numerator(outcomes[i]);",
        "    }",
        "}",
        "",
        "#ifndef PHASE_LIBRARY",
        "int main(void) {",
    ])
    for outcome in outcomes:
        lines.append(
            f'    printf("{outcome}  amplitude %" PRId64 "/%" PRIu64 "\\n",'
            f" phase_numerator(UINT64_C({int(outcome, 2)})), phase_denominator);"
        )
    return "\n".join([*lines, "    return 0;", "}", "#endif"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path, nargs="?")
    parser.add_argument("--cache-dir", type=Path, default=Path(".interference-cache"))
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--emit-c", action="store_true",
                        help="emit standalone C source instead of evaluating queries")
    action.add_argument("--build", type=Path, metavar="EXECUTABLE",
                        help="compile and verify a native executable with cc")
    action.add_argument("--translate", metavar="REQUEST",
                        help="print validated .phase source using a configured language model")
    args = parser.parse_args()
    if args.translate is not None:
        if args.program is not None:
            parser.error("--translate expects English in place of a program file")
        endpoint, model = os.getenv("PHASE_MODEL_URL"), os.getenv("PHASE_MODEL")
        if not endpoint or not model:
            parser.error("set PHASE_MODEL_URL (a chat completions endpoint) and PHASE_MODEL")
        try:
            print(translate(args.translate, endpoint, model))
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        return
    if args.program is None:
        parser.error("provide a .phase program or use --translate")
    try:
        n, edges, linear, outcomes = parse(args.program.read_text())
        strategy, priority = 1, None
        cache_file = plan_cache_file(n, edges, args.cache_dir)
        try:
            strategy, priority = json.loads(cache_file.read_text())
        except FileNotFoundError:
            pass
        plan = compile_plan(n, edges, strategy, priority)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.emit_c:
        print(emit_c(n, plan, linear, outcomes))
        return
    if args.build is not None:
        try:
            with TemporaryDirectory(prefix=".phase-build-", dir=args.build.parent) as temp:
                source = Path(temp, "program.c")
                executable = Path(temp, "program")
                source.write_text(emit_c(n, plan, linear, outcomes))
                subprocess.run(
                    ["cc", "-O3", "-march=native", str(source), "-o", str(executable)],
                    check=True,
                )
                output = subprocess.check_output([str(executable.resolve())], text=True)
                actual = [(label, Fraction(amplitude)) for label, _, amplitude in
                          (line.split() for line in output.splitlines())]
                expected = [
                    (outcome, Fraction(run_plan(n, plan, linear ^ int(outcome, 2)), 1 << n))
                    for outcome in outcomes
                ]
                if actual != expected:
                    raise ValueError("native output disagrees with the interpreter")
                os.link(executable, args.build)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            parser.error(str(exc))
        return
    for outcome in outcomes:
        mask = linear ^ int(outcome, 2)
        amplitude = Fraction(run_plan(n, plan, mask), 1 << n)
        print(f"{outcome}  amplitude {amplitude}  probability {amplitude ** 2}")


if __name__ == "__main__":
    main()

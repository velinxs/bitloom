"""Compare explicit path sums and factored sums for H–phase–H circuits."""

import argparse
from collections.abc import Callable
from statistics import median
from time import perf_counter


def enumerate_paths(qubits: int, phase_mask: int, outcome: int) -> int:
    """Return the signed numerator of the amplitude for one outcome."""
    # The phase layer and the final Hadamards each contribute a parity sign.
    mismatch = phase_mask ^ outcome
    return sum(
        (-1 if (path & mismatch).bit_count() % 2 else 1)
        for path in range(1 << qubits)
    )


def factor_paths(qubits: int, phase_mask: int, outcome: int) -> int:
    """Compute the same numerator using independent factors for each bit."""
    # Each matching bit has factor (1 + 1). A differing bit has (1 - 1).
    return (1 << qubits) if phase_mask == outcome else 0


def verify() -> None:
    for qubits in range(1, 6):
        for phase_mask in range(1 << qubits):
            for outcome in range(1 << qubits):
                if enumerate_paths(qubits, phase_mask, outcome) != factor_paths(
                    qubits, phase_mask, outcome
                ):
                    raise RuntimeError("The path-sum implementations disagree.")


def timed(operation: Callable[[], int]) -> tuple[int, float]:
    samples = []
    for _ in range(5):
        start = perf_counter()
        result = operation()
        samples.append(perf_counter() - start)
    return result, median(samples)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qubits", type=int, choices=range(1, 25), default=20)
    args = parser.parse_args()
    verify()

    qubits = args.qubits
    denominator = 1 << qubits
    phase_mask = int(("10" * qubits)[:qubits], 2)
    print(f"{qubits} simulated qubits, {denominator:,} paths per outcome")
    print(f"Phase flips on bit mask {phase_mask:0{qubits}b}")
    for outcome in (phase_mask, phase_mask ^ 1):
        explicit, explicit_time = timed(
            lambda: enumerate_paths(qubits, phase_mask, outcome)
        )
        factored, factored_time = timed(
            lambda: factor_paths(qubits, phase_mask, outcome)
        )
        if explicit != factored:
            raise RuntimeError("The benchmark results disagree.")
        probability = (factored / denominator) ** 2
        print(f"Outcome {outcome:0{qubits}b} has probability {probability:g}")
        print(f"  Explicit sum  {explicit_time * 1e3:10.3f} ms (median)")
        print(f"  Factored sum  {factored_time * 1e6:10.3f} µs (median)")


if __name__ == "__main__":
    main()

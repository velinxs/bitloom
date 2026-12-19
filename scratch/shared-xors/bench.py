"""Compile single circuits to native code, check their answers and time them."""

from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
import os
import random
from time import perf_counter_ns

import numpy as np

import sharing
from sharing import pilot
import gates_only

WORKERS = 12  # compilers running at once
CPU = gates_only.CPU


class Bench:
    """Holds the compiler, the packed inputs and the exact answers for all circuits."""

    def __init__(self, rustc, directory):
        self.rustc = rustc
        self.directory = directory
        self.all_cpus = os.sched_getaffinity(0)
        scalar = pilot.design(None, 0).sources[0]
        self.helpers = self.library(scalar + "\nuse std::arch::x86_64::*;\n"
                                    + pilot.wide.PACKERS + gates_only.REPEAT_CALLS)
        self.helpers.repeat_calls.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_void_p,
                                              ct.c_size_t, ct.c_size_t]
        self.helpers.repeat_calls.restype = None
        self.load_inputs(91001)

    def library(self, code):
        folder = self.directory / f"build{len(list(self.directory.iterdir()))}"
        folder.mkdir()
        return pilot.Compiler(self.rustc, folder).compile(code)

    def load_inputs(self, seed):
        """Draw 100,000 fresh inputs, pack them, and compute exact answers with the solver."""
        self.work = pilot.Workload(self.helpers, seed)
        work = self.work
        work.pack(work.inputs.ctypes.data, work.planes.ctypes.data, len(work.inputs))

    def compile(self, sources):
        """Compile Rust sources into callable functions, eight to a library, in parallel."""
        chunks = [range(i, min(i + 8, len(sources))) for i in range(0, len(sources), 8)]
        folders = []
        for _ in chunks:
            folders.append(self.directory / f"build{len(list(self.directory.iterdir()))}")
            folders[-1].mkdir()

        def build(job):
            chunk, folder = job
            code = "\n".join(
                f"mod m{i} {{\n{sources[i].replace('wide_eval', f'circuit_{i}')}\n}}" for i in chunk)
            library = pilot.Compiler(self.rustc, folder).compile(code)
            return [pilot.wide.bind(library, f"circuit_{i}") for i in chunk]

        with ThreadPoolExecutor(WORKERS) as workers:
            return [f for built in workers.map(build, zip(chunks, folders)) for f in built]

    def check(self, stage, function):
        """Stop unless the function gives the exact solver's answer on all 100,000 inputs."""
        work = self.work
        signs, output = work.signs[stage], work.outputs[stage]
        signs.fill(0)
        function(work.planes.ctypes.data, signs.ctypes.data, len(work.planes))
        work.expand(signs.ctypes.data, output.ctypes.data, len(work.inputs), pilot.magnitude)
        if not np.array_equal(output, work.reference[stage]):
            raise RuntimeError("A compiled circuit gave a wrong answer")

    def race(self, functions, rounds, seed, mode="small"):
        """Time every function once per round, in a new shuffled order each round.

        small: the first 2,048 packed inputs, 100 times in a row.
        gates: all 100,000 packed inputs once, after one untimed pass.
        Returns a table of nanoseconds, one row per function, one column per round.
        Timing runs on one fixed CPU. Nothing is compiling while it runs.
        """
        rng = random.Random(seed)
        planes, signs = self.work.planes.ctypes.data, self.work.signs[0].ctypes.data
        order = list(range(len(functions)))
        times = np.zeros((len(functions), rounds))
        os.sched_setaffinity(0, {CPU})
        try:
            for column in range(rounds):
                rng.shuffle(order)
                for i in order:
                    if mode == "small":
                        start = perf_counter_ns()
                        self.helpers.repeat_calls(functions[i], planes, signs,
                                                  gates_only.SMALL_BLOCKS, 100)
                    else:
                        functions[i](planes, signs, len(self.work.planes))
                        start = perf_counter_ns()
                        functions[i](planes, signs, len(self.work.planes))
                    times[i, column] = perf_counter_ns() - start
        finally:
            os.sched_setaffinity(0, self.all_cpus)
        return times

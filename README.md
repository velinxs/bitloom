# Bitloom

Bitloom explores a practical question. Can a small neural network pick faster ways to compute the same function on a CPU?

The current experiment evaluates three related 42-bit circuits. A compiler turns an exact algebraic shortcut into AND and XOR operations. Rust compiles those operations into native code that handles 256 inputs at once with AVX2. A 16-unit neural network ranks possible implementations before deployment. Every candidate must match the reference on the benchmark inputs.

See the [shortcut diagram](scratch/visualizations/phase-shortcut.html), [implementation plan](PLAN.md) and [original pilot](scratch/neural-gates/pilot.py). The proposed coding agent plugin is still at the design stage. The Python scripts and Pace examples are research prototypes.

## Reproduce the experiment

Use Python 3.11 or newer with NumPy. Run from the repository root. The first two commands check the scalar solver and replay the saved experiment. The third builds all 192 native candidates, runs the benchmark and replaces the saved timings. It needs x86-64 Linux with AVX2, a working Rust compiler and a system linker.

```sh
python -B -c 'from neural_interference import verify; verify()'
python -B scratch/neural-gates/check_curve.py
python -B scratch/neural-gates/learning_curve.py rustc
```

The [raw results](scratch/neural-gates/learning_curve.json) contain the feature vectors, timing samples, predicted scores, shortlists and winners. All times include packing inputs, evaluating three circuits and expanding the output signs to integers. Compilation, training, reference checks and search time are excluded.

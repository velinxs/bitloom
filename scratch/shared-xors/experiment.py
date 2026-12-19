"""Does a small neural network find faster shared circuits than simpler searches?

Four searches get the same budget: 8 rounds of 32 circuits, each compiled and timed.
  simple   always combines the most common pair, ties broken at random. No feedback.
  mutate   keeps the first part of one of its fastest circuits, redoes the rest with
           the simple rule. Uses timing feedback, has no network.
  untaught a network with random weights scores the pairs. The weights never improve.
  neural   the same network, but each round moves its weights toward those that built
           the fastest circuits in the round before.
Two references are timed alongside: today's generator, and one single run of simple.

The whole contest is run for 3 circuits with 3 random seeds each: 9 contests.

Rule fixed before the first full run: the network helps if, on fresh inputs, its winner
is at least 2% faster (median over contests) than the winner of BOTH simple and mutate,
and faster than each in at least 7 of 9 contests.
"""

import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory

import numpy as np

import bench
import sharing
from sharing import INPUTS, pilot

ROUNDS, PER_ROUND, KEEP = 8, 32, 8
ARMS = ("simple", "mutate", "untaught", "neural")
SEEDS = (1, 2, 3)
FEATURES, HIDDEN = 10, 6
SIZE = FEATURES * HIDDEN + HIDDEN + HIDDEN  # weights in, offsets, weights out
SPREAD = 0.5  # how far each trial network strays from the current one


def network_choice(weights, target, rng):
    """Pick pairs with a small network.

    Looks at pairs that are the most common or one short of it. A pair's score is a
    penalty for being one short, plus the network's opinion, plus a little randomness
    to break ties. With all weights at zero this is the simple rule.
    """
    inner = weights[:FEATURES * HIDDEN].reshape(FEATURES, HIDDEN)
    offsets, outer = weights[FEATURES * HIDDEN:-HIDDEN], weights[-HIDDEN:]
    # Where in the program each parity is consumed, from 0 (first) to 1 (last).
    place = np.zeros(len(target.rows))
    for k, pair in enumerate(target.products):
        place[list(pair)] = k / (len(target.products) - 1)

    def choose(table, counts, a, b, depth):
        common = counts[a, b]
        top = common.max()
        near = np.flatnonzero(common >= top - 1)
        x, y, shared_by = a[near], b[near], common[near]
        used = table.shape[1]
        uses = table.sum(axis=0)
        holders = (table[:, x] & table[:, y]).astype(bool)
        where = np.where(holders, place[:, None], np.nan)
        first, last = np.nanmin(where, axis=0), np.nanmax(where, axis=0)
        facts = np.stack([
            shared_by / top, np.full(len(near), top / 12),       # how common the pair is
            depth[x] / 5, depth[y] / 5,                          # how layered each half is
            (x >= INPUTS) * (x / used), (y >= INPUTS) * (y / used),  # how recent
            (uses[x] - shared_by) / 20, (uses[y] - shared_by) / 20,  # other uses left
            last - first, first,                                 # how long it is needed
        ], axis=1)
        opinion = np.tanh(facts @ inner + offsets) @ outer
        return near[np.argmax(opinion + 2.0 * (shared_by - top) + 0.1 * rng.random(len(near)))]
    return choose


def replay_then_simple(steps, keep, rng):
    """Repeat the first `keep` choices of an earlier circuit, then use the simple rule."""
    simple = sharing.most_common_pair(rng)
    done = [0]

    def choose(table, counts, a, b, depth):
        if done[0] < keep:
            x, y = steps[done[0]]
            done[0] += 1
            return np.flatnonzero((a == x) & (b == y))[0]
        return simple(table, counts, a, b, depth)
    return choose


class Search:
    """One arm in one contest: proposes circuits, then learns from their timings."""

    def __init__(self, arm, target, seed):
        self.arm, self.target = arm, target
        self.rng = np.random.default_rng([seed, ARMS.index(arm)])
        self.circuits, self.scores, self.functions = [], [], []
        # Starting network: random first layer, zero last layer, so it begins as `simple`.
        self.weights = self.rng.normal(0, 0.5, SIZE)
        self.weights[-HIDDEN:] = 0

    def propose(self):
        rng, target = self.rng, self.target
        if self.arm in ("untaught", "neural"):
            # Trial networks come in opposite pairs around the current one.
            half = rng.normal(0, 1, (PER_ROUND // 2, SIZE))
            self.moves = np.concatenate([half, -half])
            rules = [network_choice(self.weights + SPREAD * m, target, rng) for m in self.moves]
        elif self.arm == "mutate" and self.scores:
            best = np.argsort(self.scores)[:KEEP]
            rules = []
            for _ in range(PER_ROUND):
                steps = self.circuits[rng.choice(best)][0]
                rules.append(replay_then_simple(steps, int(rng.integers(len(steps))), rng))
        else:
            rules = [sharing.most_common_pair(rng) for _ in range(PER_ROUND)]
        self.latest = [sharing.share(target, rule) for rule in rules]
        for circuit in self.latest:
            sharing.check(target, circuit)
        return [sharing.rust_source(target, c) for c in self.latest]

    def learn(self, functions, scores):
        self.circuits += self.latest
        self.functions += functions
        self.scores += list(scores)
        if self.arm == "neural":
            # Average the moves of the faster half, favouring the fastest, and step there.
            order = np.argsort(scores)[:PER_ROUND // 2]
            share = np.log(len(order) + 0.5) - np.log(np.arange(1, len(order) + 1))
            self.weights = self.weights + SPREAD * (share / share.sum()) @ self.moves[order]


def contest(machine, stage, target, today, seed):
    """Run all four searches side by side and return them with their timings."""
    searches = [Search(arm, target, seed) for arm in ARMS]
    for number in range(ROUNDS):
        sources = [source for s in searches for source in s.propose()]
        functions = machine.compile(sources)
        for f in functions:
            machine.check(stage, f)
        times = np.median(machine.race([today] + functions, 31, seed * 100 + number, "gates"), axis=1)
        ratio = times[1:] / times[0]  # 0.9 = takes 90% of the time of today's circuit
        for k, s in enumerate(searches):
            part = slice(k * PER_ROUND, (k + 1) * PER_ROUND)
            s.learn(functions[part], ratio[part])
    print(f"circuit {stage} seed {seed} best so far:",
          {s.arm: round(min(s.scores), 3) for s in searches}, flush=True)
    return searches


def main(rustc):
    targets = [sharing.read_target(stage) for stage in range(3)]
    with TemporaryDirectory(dir=sharing.HERE) as temp:
        machine = bench.Bench(rustc, Path(temp))
        today = machine.compile([t.today for t in targets])
        cells = [dict(stage=stage, seed=seed,
                      searches=contest(machine, stage, targets[stage], today[stage], seed))
                 for seed in SEEDS for stage in range(3)]
        # Retime each search's 8 fastest together on new inputs, and pick its winner there.
        machine.load_inputs(91002)
        for cell in cells:
            short = [(k, i) for k, s in enumerate(cell["searches"])
                     for i in np.argsort(s.scores)[:KEEP]]
            functions = [cell["searches"][k].functions[i] for k, i in short]
            times = np.median(machine.race(functions, 101, cell["seed"], "gates"), axis=1)
            cell["winners"] = [min((t, i) for t, (j, i) in zip(times, short) if j == k)[1]
                               for k in range(len(ARMS))]
        # Final timing of the frozen winners on inputs no search has seen.
        machine.load_inputs(91003)
        names = ("today", "single") + ARMS
        report = []
        for cell in cells:
            stage, searches = cell["stage"], cell["searches"]
            cell["final"] = [today[stage], searches[0].functions[0]] + [
                s.functions[i] for s, i in zip(searches, cell["winners"])]
            for f in cell["final"]:
                machine.check(stage, f)
            entry = dict(circuit=stage, seed=cell["seed"],
                         xors={s.arm: sharing.xor_count(s.circuits[i])
                               for s, i in zip(searches, cell["winners"])},
                         search={s.arm: s.scores for s in searches})
            for mode in ("gates", "small"):
                times = machine.race(cell["final"], 201, cell["seed"], mode)
                entry[mode + "_us"] = dict(zip(names, (np.median(times, axis=1) / 1000).tolist()))
            report.append(entry)
        # The whole job (pack, three circuits, expand) using each method's three winners.
        whole = []
        for seed in SEEDS:
            trio = [c["final"] for c in cells if c["seed"] == seed]
            functions = {k: [f[k] for f in trio] for k in range(len(names))}
            bench.os.sched_setaffinity(0, {bench.CPU})
            times = pilot.race(machine.work, functions, range(len(names)), 201,
                               bench.random.Random(seed))
            bench.os.sched_setaffinity(0, machine.all_cpus)
            whole.append({n: median(times[k]) / 1000 for k, n in enumerate(names)})

    def saved(mode, a, b):
        return [100 * (1 - e[mode][a] / e[mode][b]) for e in report]
    verdict = {}
    for mode in ("gates_us", "small_us"):
        print(f"\n{mode}: % faster than today's gates, median of 9 contests")
        for n in names[1:]:
            print(f"  {n:9}{median(saved(mode, n, 'today')):6.1f}")
        for other in ("simple", "mutate", "untaught"):
            s = saved(mode, "neural", other)
            verdict[f"{mode}_vs_{other}"] = dict(median_pct=median(s), wins=sum(v > 0 for v in s))
            print("  neural vs", other, [round(v, 1) for v in s], verdict[f"{mode}_vs_{other}"])
    helps = all(verdict[f"gates_us_vs_{o}"]["median_pct"] >= 2 and
                verdict[f"gates_us_vs_{o}"]["wins"] >= 7 for o in ("simple", "mutate"))
    print("\nWhole job, us:", [{k: round(v, 1) for k, v in w.items()} for w in whole])
    print("Network helps by the fixed rule:", helps)
    (sharing.HERE / "results.json").write_text(json.dumps(dict(
        contests=report, whole_us=whole, verdict=verdict, network_helps=helps)) + "\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "rustc")

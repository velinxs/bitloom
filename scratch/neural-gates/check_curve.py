"""Check the recorded split, shortlists, winners and reported times without Rust."""

import json
from statistics import median

import numpy as np

import learning_curve as curve


def main():
    report = json.loads((curve.pilot.HERE / "learning_curve.json").read_text())
    pool = curve.designs()
    assert len({tuple(d.sources) for d in pool}) == len(pool)
    features = np.array([d.features for d in pool])
    np.testing.assert_array_equal(features, report["features"])
    test = report["test"]
    train, selection, confirmation = [
        {int(i): times for i, times in report[key].items()}
        for key in ("training_ns", "selection_ns", "confirmation_ns")
    ]
    assert set(train) == set(range(max(curve.SIZES)))
    assert set(test) == set(selection) == set(range(len(train), len(pool)))
    assert len(test) == len(selection) == curve.TEST_SIZE
    for data, rounds in ((train, 31), (selection, 41), (confirmation, 101)):
        assert all(len(values) == rounds and min(values) > 0 for values in data.values())
    expected = curve.predict(features, train, test)
    assert len(expected) == len(report["runs"])
    finalists = {0}
    for saved, replay in zip(report["runs"], expected):
        assert saved["order"] == replay["order"]
        assert saved["shortlists"] == replay["shortlists"]
        assert set(saved["winners"]) == set(replay["shortlists"])
        for method, ids in replay["shortlists"].items():
            assert len(set(ids)) == curve.BUDGET and set(ids) <= set(test)
            np.testing.assert_allclose(saved["predictions"][method], replay["predictions"][method])
            best = min(ids, key=lambda i: median(selection[i]))
            assert best == saved["winners"][method]
            finalists.add(best)
    assert set(confirmation) == finalists
    metrics = curve.summarize(test, report["runs"], selection, confirmation)
    assert metrics == report["summary"]
    print("Recorded split, predictions, winners and summary verified")


if __name__ == "__main__":
    main()

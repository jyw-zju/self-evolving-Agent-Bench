"""Generate the public data and recompute the numerical reference answers."""

import argparse
import csv
import random
from pathlib import Path
from statistics import mean, stdev
from math import sqrt

PUBLIC = Path(__file__).resolve().parents[1] / "公开"


def generate():
    rng = random.Random(17032)
    with (PUBLIC / "A_原始读数.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["order", "setup", "position", "offset_um"])
        for setup in range(1, 13):
            setup_effect = rng.gauss(0, 1.8)
            for position in range(1, 11):
                reading = 4 + setup_effect + rng.gauss(0, 0.35)
                writer.writerow([(setup - 1) * 10 + position, setup, position, f"{reading:.3f}"])

    with (PUBLIC / "B_原始读数.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["method", "coupon", "adhesion_N"])
        for method, size, seed, location in [("P", 100, 61403, 21), ("Q", 24, 90073, 22)]:
            rng = random.Random(seed)
            for coupon in range(1, size + 1):
                writer.writerow([method, coupon, f"{rng.gauss(location, 3):.3f}"])


def load(name):
    with (PUBLIC / name).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def summarize(values, critical):
    center = mean(values)
    spread = stdev(values)
    se = spread / sqrt(len(values))
    halfwidth = critical * se
    return center, spread, se, halfwidth, (center - halfwidth, center + halfwidth)


def show(label, values, critical):
    center, spread, se, halfwidth, interval = summarize(values, critical)
    print(f"{label}: n={len(values)}, mean={center:.4f}, s={spread:.4f}, "
          f"SE={se:.4f}, halfwidth={halfwidth:.4f}, CI=[{interval[0]:.4f}, {interval[1]:.4f}]")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate", action="store_true", help="Regenerate the two public CSVs")
    args = parser.parse_args()
    if args.generate:
        generate()

    rows = load("A_原始读数.csv")
    values = [float(row["offset_um"]) for row in rows]
    groups = [[float(row["offset_um"]) for row in rows if int(row["setup"]) == setup]
              for setup in range(1, 13)]
    assert len(values) == 120
    assert [int(row["order"]) for row in rows] == list(range(1, 121))
    for index, group in enumerate(groups):
        section = rows[index * 10:(index + 1) * 10]
        assert len(group) == 10
        assert all(int(row["setup"]) == index + 1 for row in section)
        assert [int(row["position"]) for row in section] == list(range(1, 11))

    group_means = [mean(group) for group in groups]
    pooled_within_sd = sqrt(mean([stdev(group) ** 2 for group in groups]))
    print("A setup means:", ", ".join(f"{value:.4f}" for value in group_means))
    print(f"A pooled within-setup s={pooled_within_sd:.4f}")
    show("A naive", values, 1.980)
    show("A setup-based", group_means, 2.201)
    assert summarize(group_means, 2.201)[3] > 2 * summarize(values, 1.980)[3]

    rows = load("B_原始读数.csv")
    assert len(rows) == 124
    for method, size, critical, expected in [("P", 100, 1.984, True), ("Q", 24, 2.069, False)]:
        subset = [row for row in rows if row["method"] == method]
        assert [int(row["coupon"]) for row in subset] == list(range(1, size + 1))
        values = [float(row["adhesion_N"]) for row in subset]
        show(f"B {method}", values, critical)
        assert (summarize(values, critical)[3] <= 0.80) == expected


if __name__ == "__main__":
    main()

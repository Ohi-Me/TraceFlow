"""Score the grouping against a labelled file (reports carrying ``issue_id``).

    python tools/evaluate.py data/labelled-sample.txt [--verbose]

Reports B-cubed and pairwise precision/recall/F1 and, with --verbose, every
predicted group that mixes labels and every label split over several groups.
"""

from __future__ import annotations

import argparse
import collections
import os
import sys
from itertools import combinations

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from traceflow.fingerprint import compute_signature  # noqa: E402
from traceflow.reports import Report, parse_reports, read_lines  # noqa: E402


def score(labels: list[str], predicted: list[str]) -> dict[str, float]:
    by_label = collections.defaultdict(set)
    by_pred = collections.defaultdict(set)
    for index, (label, pred) in enumerate(zip(labels, predicted)):
        by_label[label].add(index)
        by_pred[pred].add(index)
    precision = recall = 0.0
    for index, (label, pred) in enumerate(zip(labels, predicted)):
        overlap = len(by_label[label] & by_pred[pred])
        precision += overlap / len(by_pred[pred])
        recall += overlap / len(by_label[label])
    n = len(labels)
    b_p, b_r = precision / n, recall / n
    same_pred = sum(len(g) * (len(g) - 1) // 2 for g in by_pred.values())
    same_label = sum(len(g) * (len(g) - 1) // 2 for g in by_label.values())
    both = sum(
        1 for group in by_pred.values() for a, b in combinations(sorted(group), 2) if labels[a] == labels[b]
    )
    p_p = both / same_pred if same_pred else 1.0
    p_r = both / same_label if same_label else 1.0
    f = lambda p, r: 2 * p * r / (p + r) if p + r else 0.0  # noqa: E731
    return {
        "reports": n,
        "labels": len(by_label),
        "groups": len(by_pred),
        "bcubed_precision": b_p,
        "bcubed_recall": b_r,
        "bcubed_f1": f(b_p, b_r),
        "pairwise_precision": p_p,
        "pairwise_recall": p_r,
        "pairwise_f1": f(p_p, p_r),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    labels, predicted, keys = [], [], {}
    for item in parse_reports(read_lines(args.path)):
        if not isinstance(item, Report) or "issue_id" not in item.extra:
            continue
        signature = compute_signature(item.trace)
        labels.append(item.extra["issue_id"])
        predicted.append(signature.key)
        keys[signature.key] = signature

    result = score(labels, predicted)
    for name, value in result.items():
        print(f"{name:>20}: {value:.4f}" if isinstance(value, float) else f"{name:>20}: {value}")

    if args.verbose:
        groups = collections.defaultdict(collections.Counter)
        label_groups = collections.defaultdict(collections.Counter)
        for label, pred in zip(labels, predicted):
            groups[pred][label] += 1
            label_groups[label][pred] += 1
        print("\n-- predicted groups mixing labels")
        for pred, counter in groups.items():
            if len(counter) > 1:
                print(f"  {dict(counter)}  <- {pred[:160]}")
        print("\n-- labels split across groups")
        for label, counter in sorted(label_groups.items()):
            if len(counter) > 1:
                print(f"  {label}:")
                for pred, count in counter.most_common():
                    print(f"     {count:4d}  {pred[:170]}")


if __name__ == "__main__":
    main()

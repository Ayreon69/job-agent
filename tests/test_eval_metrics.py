"""Tests for scoring/eval/metrics.py — pure functions, no database."""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scoring.eval.metrics import (
    MAYBE,
    NEGATIVE,
    POSITIVE,
    ScoredOffer,
    auc,
    auc_by_zone,
    bootstrap_auc_ci,
    coverage_by_bin,
    disagreements,
    render_report,
    threshold_table,
)


def pairwise_auc(pos: list[float], neg: list[float]) -> float:
    """The definition, O(n*m): used as the reference for the rank formula."""
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def offer(id_: int, score: int, verdict: str | None) -> ScoredOffer:
    return ScoredOffer(id=id_, score=score, verdict=verdict, title=f"offre {id_}")


def test_auc_known_values() -> None:
    assert auc([90, 80], [10, 20]) == 1.0
    assert auc([10, 20], [90, 80]) == 0.0
    assert auc([50, 50], [50, 50]) == 0.5
    assert abs(auc([80, 70, 60], [65, 50]) - 5 / 6) < 1e-12
    assert auc([70], [70, 60]) == 0.75  # one tie (1/2) + one win


def test_auc_undefined_without_both_classes() -> None:
    assert auc([], [1, 2]) is None
    assert auc([1, 2], []) is None


def test_auc_matches_pairwise_definition() -> None:
    rng = random.Random(42)
    for _ in range(200):
        pos = [rng.randint(0, 20) for _ in range(rng.randint(1, 15))]  # narrow range: many ties
        neg = [rng.randint(0, 20) for _ in range(rng.randint(1, 15))]
        assert abs(auc(pos, neg) - pairwise_auc(pos, neg)) < 1e-9, (pos, neg)


def test_bootstrap_ci() -> None:
    assert bootstrap_auc_ci([80], [20, 30]) is None
    assert bootstrap_auc_ci([80, 90], [20, 30]) == (1.0, 1.0)
    pos = [88, 75, 62, 81, 70, 55, 90]
    neg = [60, 72, 40, 58, 65, 50]
    ci = bootstrap_auc_ci(pos, neg)
    assert ci is not None and ci[0] <= auc(pos, neg) <= ci[1]
    assert bootstrap_auc_ci(pos, neg) == ci  # seeded: same verdicts, same report


def test_threshold_table() -> None:
    offers = [
        offer(1, 85, POSITIVE),
        offer(2, 82, NEGATIVE),
        offer(3, 81, None),
        offer(4, 72, POSITIVE),
        offer(5, 65, MAYBE),
        offer(6, 40, POSITIVE),
    ]
    row80, = threshold_table(offers, (80,))
    assert (row80.n_above, row80.n_labeled_above, row80.n_positive_above) == (3, 2, 1)
    assert row80.precision == 0.5  # unlabeled offer 3 doesn't count against precision
    assert abs(row80.recall - 1 / 3) < 1e-12
    row0, = threshold_table(offers, (0,))
    assert row0.recall == 1.0
    empty, = threshold_table([offer(1, 50, None)], (40,))
    assert empty.precision is None and empty.recall is None


def test_coverage_by_bin_edges() -> None:
    offers = [offer(1, 0, None), offer(2, 49, NEGATIVE), offer(3, 50, POSITIVE), offer(4, 100, MAYBE), offer(5, 80, None)]
    rows = {(r.low, r.high): r for r in coverage_by_bin(offers)}
    assert rows[(0, 50)].n_scored == 2 and rows[(0, 50)].counts[NEGATIVE] == 1
    assert rows[(50, 60)].counts[POSITIVE] == 1
    assert rows[(80, 101)].n_scored == 2 and rows[(80, 101)].n_labeled == 1
    assert sum(r.n_scored for r in rows.values()) == len(offers)


def test_disagreements_order() -> None:
    offers = [offer(1, 90, NEGATIVE), offer(2, 70, NEGATIVE), offer(3, 30, POSITIVE), offer(4, 85, POSITIVE), offer(5, 95, None)]
    false_pos, false_neg = disagreements(offers, k=1)
    assert [o.id for o in false_pos] == [1]
    assert [o.id for o in false_neg] == [3]


def test_disagreements_only_misordered_pairs() -> None:
    # Every interesting offer above every rejected one: nothing to list.
    assert disagreements([offer(1, 88, POSITIVE), offer(2, 92, POSITIVE), offer(3, 40, NEGATIVE)]) == ([], [])
    # No rejected offer yet: no pair exists, high-scored positives aren't "mal notées".
    assert disagreements([offer(1, 88, POSITIVE), offer(2, 92, POSITIVE)]) == ([], [])
    # Only the offers on the wrong side of the other class's extreme; a tie counts.
    offers = [offer(1, 80, POSITIVE), offer(2, 60, POSITIVE), offer(3, 60, NEGATIVE), offer(4, 30, NEGATIVE)]
    false_pos, false_neg = disagreements(offers)
    assert [o.id for o in false_pos] == [3]
    assert [o.id for o in false_neg] == [2]


def test_auc_by_zone() -> None:
    offers = [
        ScoredOffer(1, 90, POSITIVE, "a", geography_zone="rhone_alpes"),
        ScoredOffer(2, 40, NEGATIVE, "b", geography_zone="rhone_alpes"),
        ScoredOffer(3, 30, POSITIVE, "c", geography_zone="suisse_romande"),
        ScoredOffer(4, 80, NEGATIVE, "d", geography_zone="suisse_romande"),
        ScoredOffer(5, 70, NEGATIVE, "e", geography_zone="suisse_romande"),
        ScoredOffer(6, 75, None, "f", geography_zone="uae_gcc"),
        ScoredOffer(7, 60, None, "g", geography_zone=None),
    ]
    rows = {r.zone: r for r in auc_by_zone(offers)}
    assert rows["rhone_alpes"].auc == 1.0
    assert rows["suisse_romande"].auc == 0.0
    assert rows["uae_gcc"].auc is None and rows["uae_gcc"].n_scored == 1
    assert rows["inconnu"].n_scored == 1  # missing zone grouped, not dropped
    assert [r.zone for r in auc_by_zone(offers)][0] == "suisse_romande"  # most verdicts first


def test_report_flags_inconclusive_and_blind_bins() -> None:
    offers = [offer(1, 88, POSITIVE), offer(2, 30, None), offer(3, 64, None)]
    report = render_report(offers, n_unscored=4)
    assert "Non concluant" in report
    assert "Aucune offre jugée dans : 0–49, 60–69" in report
    assert "4 offres sans score exclues" in report
    assert "AUC stricte (intéressante vs pas intéressante) : **–**" in report


def test_report_without_any_verdict() -> None:
    report = render_report([offer(1, 70, None)])
    assert "dont 0 avec un verdict" in report


TESTS: list[Callable[[], None]] = [
    test_auc_known_values,
    test_auc_undefined_without_both_classes,
    test_auc_matches_pairwise_definition,
    test_bootstrap_ci,
    test_threshold_table,
    test_coverage_by_bin_edges,
    test_disagreements_order,
    test_disagreements_only_misordered_pairs,
    test_auc_by_zone,
    test_report_flags_inconclusive_and_blind_bins,
    test_report_without_any_verdict,
]


def main() -> None:
    failures = 0
    for test in TESTS:
        try:
            test()
        except AssertionError as exc:
            failures += 1
            print(f"[FAIL] {test.__name__}: {exc!r}")
        else:
            print(f"[OK] {test.__name__}")
    print(f"\n{len(TESTS) - failures}/{len(TESTS)} tests passés")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""Offline evaluation of the scoring agent against the user's own verdicts.

The question this module answers: does the agent's score order offers the
way the user would? The ground truth is jobs.user_verdict (dashboard
triage), never anything the pipeline produced itself — an agent graded
against its own opinion can only ever agree with itself.

Metrics, and why these ones:

- AUC (interessante vs pas_interessante). The probability that an offer the
  user found interesting scores higher than one they rejected (ties count
  half). It is the Mann-Whitney U statistic divided by n_pos * n_neg,
  computed here from ranks. Chosen over accuracy because the score is
  continuous and no cut-off has been decided: AUC judges the ordering
  without picking one, and doesn't move with the share of positives in the
  labeled set. 0.5 = no better than random, 1.0 = every interesting offer
  above every rejected one.
- A bootstrap confidence interval on that AUC. With a few dozen verdicts a
  point estimate means little; the interval says how much. Positives and
  negatives are resampled separately (stratified), so every resample keeps
  both classes.
- A threshold table: for a few cut-offs, how many offers sit above it,
  what share of them the user found interesting (precision) and what share
  of all interesting offers it keeps (recall). The operational question:
  "if I only read offers >= 80, what do I miss?"
- Coverage by score bin: what share of the scored offers in each bin carry
  a verdict. The dashboard's triage queue is sorted by score, so verdicts
  pile up at the top; a bin with no verdicts is a bin where the agent's
  misses (interesting offers scored low) cannot be seen at all.
- Disagreements: the rejected offers with the highest scores and the
  interesting offers with the lowest. They're what to read before touching
  a prompt — the metrics say how wrong, these say why.

peut_etre is shown everywhere but kept out of the strict AUC: it is the
user's "unsure", not a signal in either direction. The lenient AUC counts
it as positive, for comparison.
"""

from __future__ import annotations

import random
import statistics
from dataclasses import dataclass

POSITIVE = "interessante"
MAYBE = "peut_etre"
NEGATIVE = "pas_interessante"
VERDICT_ORDER = (POSITIVE, MAYBE, NEGATIVE)

# Below this many verdicts in either class, the report says the AUC is not
# conclusive. Not a statistical law, a reading aid: at 10 vs 10 the 95%
# bootstrap interval is typically still ±0.15 wide.
MIN_PER_CLASS = 10

DEFAULT_THRESHOLDS = (60, 70, 80)

# Upper bounds are exclusive except the last. The scores observed so far
# sit between 0 and 92 with a median in the 60s, hence finer bins there.
SCORE_BINS: tuple[tuple[int, int], ...] = ((0, 50), (50, 60), (60, 70), (70, 80), (80, 101))


@dataclass(frozen=True)
class ScoredOffer:
    id: int
    score: int
    verdict: str | None
    title: str
    company: str | None = None
    geography_zone: str | None = None


@dataclass(frozen=True)
class ThresholdRow:
    threshold: int
    n_above: int
    n_labeled_above: int
    n_positive_above: int
    precision: float | None  # positives / labeled offers above the threshold
    recall: float | None  # positives above / all positives


@dataclass(frozen=True)
class BinCoverage:
    low: int
    high: int
    n_scored: int
    n_labeled: int
    counts: dict[str, int]


def _average_ranks(values: list[float]) -> list[float]:
    """1-based ranks, ties sharing the mean of the ranks they span."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        mean_rank = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = mean_rank
        i = j + 1
    return ranks


def auc(positive_scores: list[float], negative_scores: list[float]) -> float | None:
    """P(score of a random positive > score of a random negative), ties = 1/2.

    None when either side is empty: the quantity isn't defined, and 0.5
    would read as "random" when it means "unknown".
    """
    n_pos, n_neg = len(positive_scores), len(negative_scores)
    if n_pos == 0 or n_neg == 0:
        return None
    ranks = _average_ranks(list(positive_scores) + list(negative_scores))
    rank_sum_pos = sum(ranks[:n_pos])
    u_statistic = rank_sum_pos - n_pos * (n_pos + 1) / 2
    return u_statistic / (n_pos * n_neg)


def bootstrap_auc_ci(
    positive_scores: list[float],
    negative_scores: list[float],
    *,
    n_resamples: int = 2000,
    level: float = 0.95,
    seed: int = 0,
) -> tuple[float, float] | None:
    """Percentile bootstrap interval for auc(), resampling each class
    separately. Seeded so the same verdicts always give the same report.
    None below 2 offers per class (every resample would be identical)."""
    if len(positive_scores) < 2 or len(negative_scores) < 2:
        return None
    rng = random.Random(seed)
    estimates: list[float] = []
    for _ in range(n_resamples):
        pos = rng.choices(positive_scores, k=len(positive_scores))
        neg = rng.choices(negative_scores, k=len(negative_scores))
        value = auc(pos, neg)
        assert value is not None  # both samples are non-empty by construction
        estimates.append(value)
    estimates.sort()
    alpha = (1 - level) / 2
    low_index = int(alpha * (n_resamples - 1))
    high_index = int((1 - alpha) * (n_resamples - 1))
    return estimates[low_index], estimates[high_index]


def scores_for(offers: list[ScoredOffer], verdicts: tuple[str, ...]) -> list[float]:
    return [o.score for o in offers if o.verdict in verdicts]


def verdict_summary(offers: list[ScoredOffer]) -> dict[str, dict[str, float | int | None]]:
    """n, mean and median score per verdict (labeled offers only)."""
    summary: dict[str, dict[str, float | int | None]] = {}
    for verdict in VERDICT_ORDER:
        values = scores_for(offers, (verdict,))
        summary[verdict] = {
            "n": len(values),
            "mean": statistics.fmean(values) if values else None,
            "median": statistics.median(values) if values else None,
        }
    return summary


def threshold_table(offers: list[ScoredOffer], thresholds: tuple[int, ...] = DEFAULT_THRESHOLDS) -> list[ThresholdRow]:
    total_positive = sum(1 for o in offers if o.verdict == POSITIVE)
    rows: list[ThresholdRow] = []
    for threshold in thresholds:
        above = [o for o in offers if o.score >= threshold]
        labeled_above = [o for o in above if o.verdict is not None]
        positive_above = sum(1 for o in labeled_above if o.verdict == POSITIVE)
        rows.append(
            ThresholdRow(
                threshold=threshold,
                n_above=len(above),
                n_labeled_above=len(labeled_above),
                n_positive_above=positive_above,
                precision=positive_above / len(labeled_above) if labeled_above else None,
                recall=positive_above / total_positive if total_positive else None,
            )
        )
    return rows


def coverage_by_bin(offers: list[ScoredOffer], bins: tuple[tuple[int, int], ...] = SCORE_BINS) -> list[BinCoverage]:
    rows: list[BinCoverage] = []
    for low, high in bins:
        in_bin = [o for o in offers if low <= o.score < high]
        counts = {v: sum(1 for o in in_bin if o.verdict == v) for v in VERDICT_ORDER}
        rows.append(
            BinCoverage(low=low, high=high, n_scored=len(in_bin), n_labeled=sum(counts.values()), counts=counts)
        )
    return rows


@dataclass(frozen=True)
class ZoneRow:
    zone: str
    n_scored: int
    n_positive: int
    n_negative: int
    auc: float | None
    ci: tuple[float, float] | None


def auc_by_zone(offers: list[ScoredOffer]) -> list[ZoneRow]:
    """Strict AUC per geography zone, zones with the most verdicts first.
    The user triages some zones and not others (UAE set aside): a global
    AUC mixes them, and a zone with few verdicts gets a wide interval
    rather than a misleading point estimate."""
    zones = sorted({o.geography_zone or "inconnu" for o in offers})
    rows: list[ZoneRow] = []
    for zone in zones:
        in_zone = [o for o in offers if (o.geography_zone or "inconnu") == zone]
        positives = scores_for(in_zone, (POSITIVE,))
        negatives = scores_for(in_zone, (NEGATIVE,))
        rows.append(
            ZoneRow(
                zone=zone,
                n_scored=len(in_zone),
                n_positive=len(positives),
                n_negative=len(negatives),
                auc=auc(positives, negatives),
                ci=bootstrap_auc_ci(positives, negatives),
            )
        )
    return sorted(rows, key=lambda r: (-(r.n_positive + r.n_negative), r.zone))


def disagreements(offers: list[ScoredOffer], k: int = 5) -> tuple[list[ScoredOffer], list[ScoredOffer]]:
    """(rejected offers scored highest, interesting offers scored lowest),
    keeping only offers in at least one misordered pair — the pairs the AUC
    counts against the agent. A rejected offer scored 40 while every
    interesting one sits above 80 is a correct call, not a disagreement;
    with no verdicts on the other side, nothing is misordered yet."""
    positive_scores = scores_for(offers, (POSITIVE,))
    negative_scores = scores_for(offers, (NEGATIVE,))
    if not positive_scores or not negative_scores:
        return [], []
    lowest_positive, highest_negative = min(positive_scores), max(negative_scores)
    rejected = sorted(
        (o for o in offers if o.verdict == NEGATIVE and o.score >= lowest_positive), key=lambda o: (-o.score, o.id)
    )
    interesting = sorted(
        (o for o in offers if o.verdict == POSITIVE and o.score <= highest_negative), key=lambda o: (o.score, o.id)
    )
    return rejected[:k], interesting[:k]


def _fmt(value: float | None, pattern: str = "{:.2f}") -> str:
    return "–" if value is None else pattern.format(value)


def _offer_line(offer: ScoredOffer) -> str:
    company = f" — {offer.company}" if offer.company else ""
    zone = f", {offer.geography_zone}" if offer.geography_zone else ""
    return f"- #{offer.id} **{offer.score}** · {offer.title}{company}{zone}"


def render_report(offers: list[ScoredOffer], *, n_unscored: int = 0, top_k: int = 5) -> str:
    """Markdown report over every scored offer, labeled or not (the
    unlabeled ones feed the coverage table and the threshold counts)."""
    labeled = [o for o in offers if o.verdict is not None]
    positives = scores_for(offers, (POSITIVE,))
    negatives = scores_for(offers, (NEGATIVE,))
    lenient_positives = scores_for(offers, (POSITIVE, MAYBE))

    lines: list[str] = ["# Évaluation du scoring contre les verdicts", ""]
    lines.append(
        f"{len(offers)} offres notées, dont {len(labeled)} avec un verdict"
        + (f" ; {n_unscored} offres sans score exclues." if n_unscored else ".")
    )
    lines.append("")

    lines += ["## Score moyen par verdict", "", "| Verdict | n | moyenne | médiane |", "|---|---|---|---|"]
    for verdict, stats in verdict_summary(offers).items():
        lines.append(f"| {verdict} | {stats['n']} | {_fmt(stats['mean'], '{:.1f}')} | {_fmt(stats['median'], '{:.1f}')} |")
    lines.append("")

    lines += ["## Pouvoir de classement (AUC)", ""]
    strict = auc(positives, negatives)
    strict_ci = bootstrap_auc_ci(positives, negatives)
    lenient = auc(lenient_positives, negatives)
    ci_text = f" (IC 95 % : {strict_ci[0]:.2f}–{strict_ci[1]:.2f})" if strict_ci else ""
    lines.append(f"- AUC stricte (intéressante vs pas intéressante) : **{_fmt(strict)}**{ci_text}")
    lines.append(f"- AUC large (intéressante + peut-être vs pas intéressante) : {_fmt(lenient)}")
    if len(positives) < MIN_PER_CLASS or len(negatives) < MIN_PER_CLASS:
        lines.append(
            f"- ⚠ Non concluant : il faut au moins {MIN_PER_CLASS} verdicts « intéressante » et "
            f"{MIN_PER_CLASS} « pas intéressante » (actuellement {len(positives)} et {len(negatives)})."
        )
    lines.append("")

    lines += [
        "## Par zone géographique",
        "",
        "| Zone | offres | intéressantes | pas intéressantes | AUC | IC 95 % |",
        "|---|---|---|---|---|---|",
    ]
    for row in auc_by_zone(offers):
        ci_cell = f"{row.ci[0]:.2f}–{row.ci[1]:.2f}" if row.ci else "–"
        lines.append(
            f"| {row.zone} | {row.n_scored} | {row.n_positive} | {row.n_negative} | {_fmt(row.auc)} | {ci_cell} |"
        )
    lines.append("")

    lines += [
        "## Seuils",
        "",
        "| Seuil | offres au-dessus | dont jugées | intéressantes | précision | rappel |",
        "|---|---|---|---|---|---|",
    ]
    for row in threshold_table(offers):
        lines.append(
            f"| ≥ {row.threshold} | {row.n_above} | {row.n_labeled_above} | {row.n_positive_above} "
            f"| {_fmt(row.precision, '{:.0%}')} | {_fmt(row.recall, '{:.0%}')} |"
        )
    lines.append("")

    lines += [
        "## Couverture des verdicts par tranche de score",
        "",
        "| Tranche | offres | jugées | intéressante | peut-être | pas intéressante |",
        "|---|---|---|---|---|---|",
    ]
    empty_bins: list[str] = []
    for row in coverage_by_bin(offers):
        label = f"{row.low}–{row.high - 1}"
        share = f" ({row.n_labeled / row.n_scored:.0%})" if row.n_scored else ""
        lines.append(
            f"| {label} | {row.n_scored} | {row.n_labeled}{share} | {row.counts[POSITIVE]} "
            f"| {row.counts[MAYBE]} | {row.counts[NEGATIVE]} |"
        )
        if row.n_scored and not row.n_labeled:
            empty_bins.append(label)
    if empty_bins:
        lines.append("")
        lines.append(
            f"⚠ Aucune offre jugée dans : {', '.join(empty_bins)}. Une offre intéressante mal notée "
            "y resterait invisible : le rappel ci-dessus est surestimé d'autant."
        )
    lines.append("")

    false_positives, false_negatives = disagreements(offers, top_k)
    lines += ["## Désaccords à relire", "", "Rejetées mais bien notées :"]
    lines += [_offer_line(o) for o in false_positives] or ["- (aucune)"]
    lines += ["", "Intéressantes mais mal notées :"]
    lines += [_offer_line(o) for o in false_negatives] or ["- (aucune)"]
    lines.append("")
    return "\n".join(lines)

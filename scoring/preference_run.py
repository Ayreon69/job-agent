"""Entry point: evaluate the preference layer and rank the offers not yet judged.

Usage:
    python -m scoring.preference_run
    python -m scoring.preference_run --out preference_report.md --top 60
    python -m scoring.preference_run --write

Read-only unless --write, which refits on the current verdicts and replaces
jobs.interest_prob, never a score or a verdict. --write logs counts and
nothing else: it runs in GitHub Actions, and the report (learned taste,
ranking) is as private as the verdicts it comes from.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scoring.eval.metrics import ScoredOffer
from scoring.preference import EvaluationResult, PreferenceModel, evaluate, rankable, trainable
from storage.db import connect, set_interest_probs

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def load_offers() -> tuple[list[ScoredOffer], set[int]]:
    """(scored offers that are active or judged, ids of the active ones)."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, score, user_verdict, title, company, geography_zone, archived_at IS NULL "
            "FROM jobs WHERE score IS NOT NULL AND (archived_at IS NULL OR user_verdict IS NOT NULL) ORDER BY id"
        ).fetchall()
    offers = [
        ScoredOffer(id=r[0], score=r[1], verdict=r[2], title=r[3], company=r[4], geography_zone=r[5]) for r in rows
    ]
    return offers, {r[0] for r in rows if r[6]}


def write_probabilities(model: PreferenceModel, targets: list[ScoredOffer]) -> int:
    probs = dict(zip([o.id for o in targets], model.predict(targets)))
    with connect() as conn:
        return set_interest_probs(conn, probs)


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def render_evaluation(result: EvaluationResult) -> str:
    lines = [
        "## Pouvoir de classement hors échantillon",
        "",
        f"{result.n} offres jugées ({result.n_positive} intéressantes), hors zones exclues de l'entraînement.",
        "",
        "| Mesure | Score LLM seul | LLM + titre (modèle) |",
        "|---|---|---|",
        f"| AUC, validation croisée (5 plis × 3) | {_fmt(result.cv_auc_llm)} | {_fmt(result.cv_auc_model)} |",
        f"| AUC, offres les plus récentes (n={result.holdout_n}) | {_fmt(result.holdout_auc_llm)} | {_fmt(result.holdout_auc_model)} |",
    ]
    if result.holdout_precision:
        lines += ["", "Sur les offres les plus récentes (modèle appris sur les plus anciennes) :", ""]
        lines += ["| Rappel visé | Précision LLM | Offres lues LLM | Précision modèle | Offres lues modèle |", "|---|---|---|---|---|"]
        for p in result.holdout_precision:
            lines.append(
                f"| {p.target_recall:.0%} | {p.llm_precision:.0%} | {p.llm_kept} | {p.model_precision:.0%} | {p.model_kept} |"
            )
    return "\n".join(lines)


def render_terms(model: PreferenceModel) -> str:
    up, down = model.top_terms(15)
    return "\n".join(
        [
            "## Mots du titre qui comptent",
            "",
            "Poussent vers « intéressante » : " + ", ".join(f"{t} ({c:+.1f})" for t, c in up),
            "",
            "Poussent vers « rejetée » : " + ", ".join(f"{t} ({c:+.1f})" for t, c in down),
            "",
            f"Poids du score LLM dans le modèle : {model.score_weight:+.2f} (écart-type du score = 1 unité).",
        ]
    )


def render_ranking(offers: list[ScoredOffer], probs: list[float], top: int) -> str:
    ranked = sorted(zip(offers, probs), key=lambda x: -x[1])[:top]
    lines = [
        f"## Offres non jugées, classées par probabilité d'intérêt (top {len(ranked)})",
        "",
        "| P(intéressante) | Score LLM | Zone | Titre | Entreprise | id |",
        "|---|---|---|---|---|---|",
    ]
    for o, p in ranked:
        lines.append(f"| {p:.0%} | {o.score} | {o.geography_zone or '?'} | {o.title} | {o.company or ''} | {o.id} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the preference layer and rank unjudged offers")
    parser.add_argument("--out", type=str, default=None, help="Optional path to write the markdown report")
    parser.add_argument("--top", type=int, default=40, help="Unjudged offers listed")
    parser.add_argument("--write", action="store_true", help="Store the probabilities in jobs.interest_prob (no report)")
    args = parser.parse_args()
    if args.write and args.out:
        parser.error("--write ne produit pas de rapport : lancer --out séparément")

    offers, active_ids = load_offers()
    labeled = trainable(offers)
    logger.info("%d offres chargées, %d jugées exploitables pour l'entraînement", len(offers), len(labeled))

    model = PreferenceModel().fit(labeled)
    unjudged = rankable(offers, active_ids)
    if args.write:
        logger.info("interest_prob écrite pour %d offres", write_probabilities(model, unjudged))
        return

    result = evaluate(labeled)
    probs = model.predict(unjudged)

    report = "\n\n".join(
        ["# Couche de préférence", render_evaluation(result), render_terms(model), render_ranking(unjudged, probs, args.top)]
    )
    print(report)
    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
        logger.info("Rapport écrit dans %s", args.out)


if __name__ == "__main__":
    main()

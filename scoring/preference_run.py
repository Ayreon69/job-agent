"""Entry point: evaluate the preference layer and rank the offers not yet judged.

Usage:
    python -m scoring.preference_run
    python -m scoring.preference_run --out preference_report.md --top 60

Read-only: it reads jobs, fits in memory, and writes a markdown file. It
never updates a score, a verdict, or any table. Wiring the probability into
the database or the dashboard is a separate, deliberate step.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scoring.eval.metrics import ScoredOffer
from scoring.preference import EvaluationResult, PreferenceModel, evaluate, trainable
from storage.db import connect

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def load_offers() -> list[ScoredOffer]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, score, user_verdict, title, company, geography_zone "
            "FROM jobs WHERE score IS NOT NULL AND (archived_at IS NULL OR user_verdict IS NOT NULL) ORDER BY id"
        ).fetchall()
    return [
        ScoredOffer(id=r[0], score=r[1], verdict=r[2], title=r[3], company=r[4], geography_zone=r[5])
        for r in rows
        if r[1] is not None
    ]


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
    args = parser.parse_args()

    offers = load_offers()
    labeled = trainable(offers)
    logger.info("%d offres chargées, %d jugées exploitables pour l'entraînement", len(offers), len(labeled))

    result = evaluate(labeled)
    model = PreferenceModel().fit(labeled)

    unjudged = [o for o in offers if o.verdict is None and o.geography_zone != "uae_gcc"]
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

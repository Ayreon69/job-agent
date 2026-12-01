"""Entry point: evaluate the stored scores against the user's verdicts.

Usage:
    python -m scoring.eval.run
    python -m scoring.eval.run --out eval_report.md --top-k 10

Read-only: it never rescores anything and never touches a verdict. It
measures the scores as they are in the database, i.e. as produced by
whichever prompt and model version last scored each offer.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from scoring.eval.metrics import ScoredOffer, render_report
from storage.db import connect

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def load_scored_offers() -> tuple[list[ScoredOffer], int]:
    """(every offer with a score, number of offers without one)."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, score, user_verdict, title, company, geography_zone FROM jobs WHERE score IS NOT NULL ORDER BY id"
        ).fetchall()
        n_unscored = conn.execute("SELECT count(*) FROM jobs WHERE score IS NULL").fetchone()[0]
    offers = [
        ScoredOffer(id=r[0], score=r[1], verdict=r[2], title=r[3], company=r[4], geography_zone=r[5]) for r in rows
    ]
    logger.info(
        "%d offres notées chargées (%d avec verdict), %d sans score",
        len(offers),
        sum(1 for o in offers if o.verdict is not None),
        n_unscored,
    )
    return offers, n_unscored


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate scoring against the user's verdicts")
    parser.add_argument("--out", type=str, default=None, help="Optional path to write the markdown report")
    parser.add_argument("--top-k", type=int, default=5, help="Disagreements listed per side")
    args = parser.parse_args()

    offers, n_unscored = load_scored_offers()
    report = render_report(offers, n_unscored=n_unscored, top_k=args.top_k)
    print(report)
    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
        logger.info("Rapport écrit dans %s", args.out)


if __name__ == "__main__":
    main()

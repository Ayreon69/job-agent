"""Entry point: run the orchestrator over a single offer or over every
offer currently at status='nouveau' in the database.

Usage:
    python -m orchestrator.run --offer-id 7
    python -m orchestrator.run
        (batch mode: every offer with status='nouveau')
    python -m orchestrator.run --max-minutes 45
        (batch mode, no new offer started once 45 minutes have passed)

Each processed offer's analysis and traces are stored in the analyses table
(storage/db.py) by process_offer itself, in the same transaction as its
final status.
"""

from __future__ import annotations

import argparse
import io
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from orchestrator.agent import process_offer
from scoring.geography import check_geography_rules
from storage.db import connect, init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def load_offer(offer_id: int) -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT id, title, location, description, company, url, source FROM jobs WHERE id = %s", (offer_id,)
        ).fetchone()
    if row is None:
        raise ValueError(f"No offer with id={offer_id}")
    return {
        "id": row[0], "title": row[1], "location": row[2], "description": row[3], "company": row[4], "url": row[5],
        "source": row[6],
    }


def load_new_offers(include_missing_scores: bool = False, limit: int | None = None, scoring_only: bool = False) -> list[dict]:
    where = "status = 'nouveau'"
    if include_missing_scores:
        # Offers analyzed before the scoring summary was stored in the
        # database (2026-09-17) have no score column value: rescore them too.
        where = "(status = 'nouveau' OR score IS NULL)"
    if scoring_only:
        # The scoring-only backfill is for offers already through the
        # pipeline. It used to take 'nouveau' offers too: harmless while the
        # batch before it always emptied the queue, but once that batch
        # stops on its time budget (session 19) it scored 40 queued offers
        # that the next batch then scored again, fully.
        where = "score IS NULL AND status != 'nouveau'"
    # Archived offers (storage/cleanup.py) are no longer listed anywhere:
    # no LLM call is spent on them.
    sql = (
        "SELECT id, title, location, description, company, url, source FROM jobs "
        f"WHERE {where} AND archived_at IS NULL ORDER BY id"
    )
    with connect() as conn:
        rows = conn.execute(sql).fetchall()
    offers = [
        {"id": r[0], "title": r[1], "location": r[2], "description": r[3], "company": r[4], "url": r[5], "source": r[6]}
        for r in rows
    ]
    # Geographic priority first, then arrival order (session 19). A batch
    # scores ~70 offers in its 55 minutes; LinkedIn's first run alone adds
    # ~180, and in plain id order every new Suisse romande offer would wait
    # days behind that backlog. The zone comes from the same deterministic
    # rules scoring applies (no LLM call); unranked zones go last.
    offers.sort(key=lambda o: (check_geography_rules(o["location"] or "", o["source"]).priority_rank or 99, o["id"]))
    return offers[:limit] if limit is not None else offers


def score_only(offer: dict) -> int:
    """Scoring step alone, summary written to the database; status left
    untouched. Returns 1 on success, 0 on failure (logged, batch continues)."""
    from scoring.agent import score_offer
    from storage.db import set_scoring_summary

    try:
        result = score_offer(
            offer_id=offer["id"], title=offer["title"],
            location=offer.get("location"), description=offer.get("description"), source=offer.get("source"),
        )
    except Exception as exc:
        logger.error("[offer %s] scoring échoué: %r", offer["id"], exc)
        return 0
    with connect() as conn:
        set_scoring_summary(
            conn, offer["id"], score=result.score, geography_zone=result.geography_zone,
            sector=result.sector, gaps_count=len(result.gaps), uncertain_count=len(result.uncertain_flags),
        )
    logger.info("[offer %s] score=%s zone=%s", offer["id"], result.score, result.geography_zone)
    return 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the orchestrator (scoring -> generation) on job offers")
    parser.add_argument("--offer-id", type=int, default=None, help="Process a single offer instead of the full batch")
    parser.add_argument(
        "--delay-seconds", type=float, default=2.0,
        help="Pause between offers in batch mode, to avoid bursting the Mistral API rate limit (seen in practice: 13/30 offers failed with HTTP 429 when run back-to-back without delay)",
    )
    parser.add_argument(
        "--missing-scores", action="store_true",
        help="Also process offers with no stored score (backfill after the 2026-09-17 migration)",
    )
    parser.add_argument("--limit", type=int, default=None, help="Process at most N offers in batch mode")
    parser.add_argument(
        "--max-minutes", type=float, default=None,
        help="Batch mode: start no new offer once this many minutes have passed (the queue resumes on the next run)",
    )
    parser.add_argument(
        "--scoring-only", action="store_true",
        help="Score and store the summary only, without generating an analysis (cheap backfill of already-analyzed offers)",
    )
    args = parser.parse_args()

    init_db()
    started = time.monotonic()

    offers = [load_offer(args.offer_id)] if args.offer_id is not None else load_new_offers(args.missing_scores, args.limit, args.scoring_only)
    if not offers:
        logger.info("Aucune offre à traiter (statut 'nouveau' introuvable).")
        return

    logger.info("Traitement de %d offre(s)...", len(offers))

    summary = {"analyse": 0, "a_valider_geographie": 0, "echec": 0}
    processed = 0
    for i, offer in enumerate(offers):
        # Checked before each offer, not each batch: every offer is stored
        # as soon as it's processed, so stopping here loses nothing.
        if args.max_minutes is not None and time.monotonic() - started >= args.max_minutes * 60:
            logger.info("Budget de %.0f min atteint : %d offre(s) laissée(s) pour le prochain run.", args.max_minutes, len(offers) - i)
            break
        if i > 0 and args.delay_seconds > 0:
            time.sleep(args.delay_seconds)
        logger.info("=== Offre %s: %s ===", offer["id"], offer["title"])
        processed += 1
        if args.scoring_only:
            summary["scored"] = summary.get("scored", 0) + score_only(offer)
            continue
        result = process_offer(offer)
        summary[result.status] = summary.get(result.status, 0) + 1
        logger.info("[offer %s] statut final: %s", offer["id"], result.status)

    print("\n=== Résumé du run ===")
    for status, count in summary.items():
        print(f"  {status}: {count}")
    print(f"Total: {processed}/{len(offers)}")

    if args.offer_id is None and not args.missing_scores:
        with connect() as conn:
            remaining = conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'nouveau' AND archived_at IS NULL").fetchone()[0]
        print(f"REMAINING={remaining}")


if __name__ == "__main__":
    main()

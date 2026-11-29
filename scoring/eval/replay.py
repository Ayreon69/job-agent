"""Replay the CURRENT scoring code on already-judged offers, without writing
anything, and compare against the scores stored in the database.

This is the before/after half of the evaluation loop: change a prompt or a
threshold, replay it on the same offers, and look at the paired difference
before letting it touch the stored scores. Both versions are measured on
the same offers — comparing a new AUC on new offers with an old AUC on old
ones would mix the change with the sample.

Usage:
    python -m scoring.eval.replay --sample 30 --out replay.jsonl
    python -m scoring.eval.replay --ids 6786 5494 --out replay.jsonl

--sample N draws N "interessante" and N "pas_interessante" offers (seeded),
among offers whose stored trace shows a normal scoring run.

Cost: two Mistral calls per offer (extraction + final verdict), no
generation call.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from scoring.agent import score_offer
from scoring.eval.metrics import NEGATIVE, POSITIVE, auc
from storage.db import connect

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Offers whose stored scoring trace has no RAG query besides the geography
# tone one: the requirement extraction came back empty (bug fixed in
# session 21) and the final LLM scored them without any profile chunk.
NO_REQUIREMENT_QUERIES_SQL = """
    SELECT j.id FROM jobs j JOIN analyses a ON a.job_id = j.id
    WHERE a.scoring_trace IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM jsonb_array_elements(a.scoring_trace->'rag_queries') q
        WHERE q->>'step' <> 'geography_tone')
    ORDER BY j.id
"""


def offers_without_requirement_queries() -> list[int]:
    with connect() as conn:
        return [r[0] for r in conn.execute(NO_REQUIREMENT_QUERIES_SQL).fetchall()]


def sample_judged(n_per_class: int, seed: int, exclude: set[int]) -> list[int]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT j.id, j.user_verdict FROM jobs j JOIN analyses a ON a.job_id = j.id "
            "WHERE j.score IS NOT NULL AND j.user_verdict IN (%s, %s) AND a.scoring_trace IS NOT NULL ORDER BY j.id",
            (POSITIVE, NEGATIVE),
        ).fetchall()
    rng = random.Random(seed)
    ids: list[int] = []
    for verdict in (POSITIVE, NEGATIVE):
        pool = [r[0] for r in rows if r[1] == verdict and r[0] not in exclude]
        ids += rng.sample(pool, min(n_per_class, len(pool)))
    return sorted(ids)


def load(ids: list[int]) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, title, location, description, score, user_verdict, source FROM jobs WHERE id = ANY(%s) ORDER BY id",
            (ids,),
        ).fetchall()
    return [
        {"id": r[0], "title": r[1], "location": r[2], "description": r[3], "old_score": r[4], "verdict": r[5], "source": r[6]}
        for r in rows
    ]


def replay(offers: list[dict], out: Path, delay_seconds: float) -> list[dict]:
    """Score each offer with the current code; one JSON line per offer,
    appended as it goes so an interrupted run keeps what it did."""
    records: list[dict] = []
    with out.open("a", encoding="utf-8") as fh:
        for i, offer in enumerate(offers):
            if i > 0 and delay_seconds > 0:
                time.sleep(delay_seconds)
            try:
                result = score_offer(
                    offer["id"], offer["title"], offer["location"] or "", offer["description"] or "", offer["source"]
                )
            except Exception as exc:
                logger.error("[offer %s] rejeu échoué: %r", offer["id"], exc)
                continue
            record = {
                "id": offer["id"],
                "title": offer["title"],
                "verdict": offer["verdict"],
                "old_score": offer["old_score"],
                "new_score": result.score,
                "n_matches": len(result.matches),
                "n_gaps": len(result.gaps),
                "uncertain_flags": result.uncertain_flags,
                "dropped_matches": result.trace.dropped_matches,
                "n_requirement_queries": sum(1 for q in result.trace.rag_queries if q.step != "geography_tone"),
            }
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            records.append(record)
            logger.info("[%d/%d] offre %s : %s -> %s", i + 1, len(offers), offer["id"], offer["old_score"], result.score)
    return records


def summarize(records: list[dict]) -> str:
    def auc_of(key: str) -> float | None:
        return auc(
            [r[key] for r in records if r["verdict"] == POSITIVE],
            [r[key] for r in records if r["verdict"] == NEGATIVE],
        )

    n = len(records)
    if not n:
        return "Aucune offre rejouée."
    deltas = [r["new_score"] - r["old_score"] for r in records]
    old_auc, new_auc = auc_of("old_score"), auc_of("new_score")
    lines = [
        f"{n} offres rejouées.",
        f"AUC sur ces offres : avant {old_auc:.3f}, après {new_auc:.3f}" if old_auc is not None and new_auc is not None
        else "AUC non calculable (il faut les deux verdicts dans l'échantillon).",
        f"Écart de score moyen : {sum(deltas) / n:+.1f} ; écart absolu moyen : {sum(abs(d) for d in deltas) / n:.1f}",
        f"Offres avec au moins un match écarté par l'ancrage : {sum(1 for r in records if r['dropped_matches'])}"
        f" ({sum(len(r['dropped_matches']) for r in records)} matches)",
        f"Offres sans aucune exigence extraite : {sum(1 for r in records if r['n_requirement_queries'] == 0)}",
    ]
    for verdict in (POSITIVE, NEGATIVE):
        subset = [r for r in records if r["verdict"] == verdict]
        if subset:
            lines.append(
                f"  {verdict} : score moyen {sum(r['old_score'] for r in subset) / len(subset):.1f}"
                f" -> {sum(r['new_score'] for r in subset) / len(subset):.1f} (n={len(subset)})"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay current scoring on judged offers, without writing")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--ids", type=int, nargs="+", help="Offer ids to replay")
    group.add_argument("--sample", type=int, help="N 'interessante' + N 'pas_interessante' offers, seeded")
    group.add_argument("--summarize", type=str, help="Only summarize an existing JSONL replay file")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", type=str, default="replay.jsonl")
    parser.add_argument("--delay-seconds", type=float, default=2.0)
    args = parser.parse_args()

    if args.summarize:
        records = [json.loads(line) for line in Path(args.summarize).read_text(encoding="utf-8").splitlines() if line]
        print(summarize(records))
        return

    if args.ids:
        ids = args.ids
    else:
        # The offers hit by the empty-extraction bug are kept out of the
        # sample: it measures regressions on ordinary offers.
        ids = sample_judged(args.sample, args.seed, exclude=set(offers_without_requirement_queries()))
    offers = load(ids)
    logger.info("%d offres à rejouer", len(offers))
    records = replay(offers, Path(args.out), args.delay_seconds)
    failed = len(offers) - len(records)
    if failed:
        # A failed offer is left out of the comparison: say so, since a
        # sample shrunk by rate limiting no longer has the planned balance.
        print(f"⚠ {failed}/{len(offers)} offres non rejouées (erreur, voir les logs) : exclues de la comparaison.")
    print(summarize(records))


if __name__ == "__main__":
    main()

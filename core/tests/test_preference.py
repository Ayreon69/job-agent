"""Tests for scoring/preference.py (pure functions), plus one end-to-end run
of `preference_run --write` on a throwaway schema (db_fixture.py).

Standalone like the other tests: python tests/test_preference.py
"""

from __future__ import annotations

import os
import random
import subprocess
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from storage.testdb import temp_database
from scoring.eval.metrics import NEGATIVE, POSITIVE, ScoredOffer
from scoring.preference import PreferenceModel, evaluate, precision_at_recall, rankable, trainable
from storage.db import connect

LIKED = ["Data Analyst", "Data Scientist", "AI Engineer", "Consultant Power BI"]
DISLIKED = ["Comptable", "Auditeur financier", "Risk Manager", "Lead Cloud Architect"]


def assert_raises(action: Callable[[], object], message: str = "") -> None:
    try:
        action()
    except ValueError as exc:
        assert message in str(exc), str(exc)
        return
    raise AssertionError("ValueError attendue")


def synthetic(n_per_class: int = 60, seed: int = 0, zone: str = "suisse_romande") -> list[ScoredOffer]:
    """Liked titles score high on average but with noise that overlaps the
    disliked ones, so only the title can separate them cleanly."""
    rng = random.Random(seed)
    offers: list[ScoredOffer] = []
    for i in range(n_per_class):
        offers.append(ScoredOffer(2 * i, rng.randint(60, 90), POSITIVE, f"{rng.choice(LIKED)} H/F", geography_zone=zone))
        offers.append(ScoredOffer(2 * i + 1, rng.randint(60, 90), NEGATIVE, f"{rng.choice(DISLIKED)} H/F", geography_zone=zone))
    return offers


def test_trainable_keeps_strict_verdicts_and_drops_excluded_zones() -> None:
    offers = [
        ScoredOffer(1, 80, POSITIVE, "a", geography_zone="suisse_romande"),
        ScoredOffer(2, 80, NEGATIVE, "b", geography_zone="rhone_alpes"),
        ScoredOffer(3, 80, "peut_etre", "c", geography_zone="suisse_romande"),
        ScoredOffer(4, 80, None, "d", geography_zone="suisse_romande"),
        ScoredOffer(5, 80, POSITIVE, "e", geography_zone="uae_gcc"),
    ]
    assert [o.id for o in trainable(offers)] == [1, 2]


def test_fit_refuses_too_few_verdicts() -> None:
    assert_raises(lambda: PreferenceModel().fit(synthetic(n_per_class=5)), "Trop peu de verdicts")


def test_model_learns_the_title_signal_beyond_the_llm_score() -> None:
    model = PreferenceModel().fit(synthetic(seed=0))
    fresh = [
        ScoredOffer(1, 70, None, "Data Analyst Senior"),
        ScoredOffer(2, 70, None, "Auditeur financier junior"),
    ]
    liked, disliked = model.predict(fresh)
    assert liked > 0.8 > 0.2 > disliked


def test_predict_returns_probabilities_and_handles_empty() -> None:
    model = PreferenceModel().fit(synthetic())
    assert model.predict([]) == []
    assert all(0.0 <= p <= 1.0 for p in model.predict(synthetic(n_per_class=5, seed=1)))


def test_top_terms_name_the_discriminating_words() -> None:
    model = PreferenceModel().fit(synthetic())
    up, down = model.top_terms(5)
    assert any("data" in term for term, _ in up)
    assert any(term in {"comptable", "auditeur", "risk", "lead", "cloud", "financier", "manager"} for term, _ in down)


def test_precision_at_recall_known_values() -> None:
    scores = [0.9, 0.8, 0.7, 0.6, 0.5]
    labels = [1, 0, 1, 0, 1]
    # Best-first: covering 2 of 3 positives (>= 0.6) takes the top 3 offers.
    assert precision_at_recall(scores, labels, 0.6) == (2 / 3, 3)
    assert precision_at_recall(scores, labels, 1.0) == (3 / 5, 5)
    assert_raises(lambda: precision_at_recall(scores, [0] * 5, 0.8))


def test_precision_at_recall_does_not_depend_on_order_inside_a_tie() -> None:
    scores = [78.0, 78.0, 78.0, 78.0, 40.0]
    assert precision_at_recall(scores, [1, 0, 0, 0, 0], 1.0) == (1 / 4, 4)
    assert precision_at_recall(scores, [0, 0, 0, 1, 0], 1.0) == (1 / 4, 4)


def test_rankable_keeps_active_unjudged_offers_of_learned_zones() -> None:
    offers = [
        ScoredOffer(1, 80, None, "gardée", geography_zone="suisse_romande"),
        ScoredOffer(2, 80, POSITIVE, "jugée", geography_zone="suisse_romande"),
        ScoredOffer(3, 80, "peut_etre", "jugée", geography_zone="rhone_alpes"),
        ScoredOffer(4, 80, None, "UAE", geography_zone="uae_gcc"),
        ScoredOffer(5, 80, None, "archivée", geography_zone="suisse_romande"),
    ]
    assert [o.id for o in rankable(offers, active_ids={1, 2, 3, 4})] == [1]


def _run_write(dsn: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scoring.preference_run", "--write"],
        cwd=Path(__file__).resolve().parent.parent,
        env={**os.environ, "DATABASE_URL": dsn, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )


def _insert(conn, key: str, title: str, score: int | None, verdict: str | None, zone: str, archived: bool = False) -> int:
    return conn.execute(
        "INSERT INTO jobs (source, source_id, url, title, score, user_verdict, geography_zone, archived_at) "
        "VALUES ('jobup', %s, 'https://example.test/', %s, %s, %s, %s, CASE WHEN %s THEN now() END) RETURNING id",
        (key, title, score, verdict, zone, archived),
    ).fetchone()[0]


def test_write_fills_only_rankable_offers_and_logs_no_title() -> None:
    with temp_database() as dsn:
        with connect(dsn) as conn:
            for o in synthetic(n_per_class=40):
                _insert(conn, f"train-{o.id}", o.title, o.score, o.verdict, "suisse_romande")
            liked = _insert(conn, "liked", "Data Analyst", 70, None, "suisse_romande")
            disliked = _insert(conn, "disliked", "Comptable", 70, None, "suisse_romande")
            _insert(conn, "uae", "Data Analyst", 70, None, "uae_gcc")
            _insert(conn, "archived", "Data Analyst", 70, None, "suisse_romande", archived=True)
            _insert(conn, "unscored", "Data Analyst", None, None, "suisse_romande")
            before = conn.execute("SELECT id, score, user_verdict FROM jobs ORDER BY id").fetchall()

        run = _run_write(dsn)
        assert run.returncode == 0, run.stderr
        logs = run.stdout + run.stderr
        assert "Data Analyst" not in logs and "Comptable" not in logs, logs

        with connect(dsn) as conn:
            stored = dict(conn.execute("SELECT id, interest_prob FROM jobs WHERE interest_prob IS NOT NULL").fetchall())
            assert conn.execute("SELECT id, score, user_verdict FROM jobs ORDER BY id").fetchall() == before
        assert set(stored) == {liked, disliked}
        assert stored[liked] > 0.5 > stored[disliked]


def test_write_with_too_few_verdicts_fails_and_keeps_what_was_stored() -> None:
    with temp_database() as dsn:
        with connect(dsn) as conn:
            kept = _insert(conn, "kept", "Data Analyst", 70, None, "suisse_romande")
            conn.execute("UPDATE jobs SET interest_prob = 0.4 WHERE id = %s", (kept,))
        run = _run_write(dsn)
        assert run.returncode != 0 and "Trop peu de verdicts" in run.stderr, run.stderr
        with connect(dsn) as conn:
            assert round(conn.execute("SELECT interest_prob FROM jobs").fetchone()[0], 3) == 0.4


def test_evaluate_beats_the_llm_score_when_the_title_carries_the_taste() -> None:
    result = evaluate(synthetic(n_per_class=80), repeats=1)
    assert result.cv_auc_model is not None and result.cv_auc_llm is not None
    assert result.cv_auc_model > 0.95
    assert result.cv_auc_llm < 0.7  # the LLM score is pure noise here by construction
    assert result.holdout_auc_model is not None and result.holdout_auc_model > 0.9
    assert len(result.holdout_precision) == 2


def main() -> None:
    tests = [(name, fn) for name, fn in list(globals().items()) if name.startswith("test_") and callable(fn)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:  # reported, then turned into a non-zero exit
            failures += 1
            print(f"[FAIL] {name}: {exc!r}")
        else:
            print(f"[OK] {name}")
    print(f"\n{len(tests) - failures}/{len(tests)} tests passés")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

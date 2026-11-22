"""Tests for scoring/preference.py — pure functions, no database."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scoring.eval.metrics import NEGATIVE, POSITIVE, ScoredOffer
from scoring.preference import PreferenceModel, evaluate, precision_at_recall, trainable

LIKED = ["Data Analyst", "Data Scientist", "AI Engineer", "Consultant Power BI"]
DISLIKED = ["Comptable", "Auditeur financier", "Risk Manager", "Lead Cloud Architect"]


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
    with pytest.raises(ValueError, match="Trop peu de verdicts"):
        PreferenceModel().fit(synthetic(n_per_class=5))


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
    with pytest.raises(ValueError):
        precision_at_recall(scores, [0] * 5, 0.8)


def test_evaluate_beats_the_llm_score_when_the_title_carries_the_taste() -> None:
    result = evaluate(synthetic(n_per_class=80), repeats=1)
    assert result.cv_auc_model is not None and result.cv_auc_llm is not None
    assert result.cv_auc_model > 0.95
    assert result.cv_auc_llm < 0.7  # the LLM score is pure noise here by construction
    assert result.holdout_auc_model is not None and result.holdout_auc_model > 0.9
    assert len(result.holdout_precision) == 2

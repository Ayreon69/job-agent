"""Preference layer: re-rank scored offers with what the user's verdicts say.

Why it exists. The LLM score measures skill fit against the profile. The
user's triage (jobs.user_verdict) also depends on the *kind* of role — a
"Data Analyst" is read, a "Risk Manager" or a "Lead Cloud Engineer" is
rejected even when the skills overlap. Measured on 700 verdicts, the LLM
score alone gives an AUC of 0.89; a model on the job title plus that score
gives 0.95-0.96 (cross-validation and a temporal holdout on the newest 30 %).

The model, and why this one:

- Features: TF-IDF on the title (word uni- and bi-grams, sublinear term
  frequency) plus the LLM score, standardised. The title alone carries most
  of the signal; the description added noise in tests (AUC 0.93, lower than
  the title alone at 0.946).
- Logistic regression. With ~700 labels, a linear model is the right size,
  and its coefficients are readable: top_terms() says which title words push
  an offer up or down, so a surprising ranking can be explained.
- It is a re-ranker, not a filter. It outputs P(interesting), kept next to
  the LLM score, never replacing it, and nothing is dropped on its account:
  a model fit on past taste under-ranks a role type the user has not seen yet.
- Retrain, don't persist: fitting takes about a second, so every run fits on
  the verdicts as they are now and there is no stale model file to drift.

Pure functions over ScoredOffer (see scoring/eval/metrics.py): no database
access here, so everything is testable without one.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix, hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold

from scoring.eval.metrics import NEGATIVE, POSITIVE, ScoredOffer, auc

# Zones left out of training by default: UAE offers are judged rarely (55
# verdicts) and on other criteria (visa, relocation), so mixing them in
# would teach the model a taste that is not the one it ranks for.
DEFAULT_EXCLUDED_ZONES = frozenset({"uae_gcc"})

# Below this many labeled offers in a class, fitting is refused rather than
# returning a model that looks fine and means nothing.
MIN_PER_CLASS = 20


def _titles(offers: list[ScoredOffer]) -> list[str]:
    return [o.title or "" for o in offers]


def trainable(offers: list[ScoredOffer], excluded_zones: frozenset[str] = DEFAULT_EXCLUDED_ZONES) -> list[ScoredOffer]:
    """Offers with a strict verdict (interessante / pas_interessante) outside
    the excluded zones. peut_etre is the user's "unsure": no signal."""
    return [o for o in offers if o.verdict in (POSITIVE, NEGATIVE) and o.geography_zone not in excluded_zones]


def rankable(
    offers: list[ScoredOffer], active_ids: set[int], excluded_zones: frozenset[str] = DEFAULT_EXCLUDED_ZONES
) -> list[ScoredOffer]:
    """Offers that get a probability: active, not judged, in a learned zone.
    A judged offer would get an in-sample, inflated value for nothing."""
    return [o for o in offers if o.id in active_ids and o.verdict is None and o.geography_zone not in excluded_zones]


class PreferenceModel:
    """P(interesting | title, LLM score), fit on the user's verdicts."""

    def __init__(self, c: float = 2.0, min_df: int = 3) -> None:
        self._c = c
        self._min_df = min_df
        self._vectorizer: TfidfVectorizer | None = None
        self._clf: LogisticRegression | None = None
        self._score_mean = 0.0
        self._score_std = 1.0

    def _matrix(self, offers: list[ScoredOffer], fit: bool) -> csr_matrix:
        scores = np.array([o.score for o in offers], dtype=float)
        if fit:
            self._vectorizer = TfidfVectorizer(ngram_range=(1, 2), min_df=self._min_df, sublinear_tf=True)
            text = self._vectorizer.fit_transform(_titles(offers))
            self._score_mean = float(scores.mean())
            self._score_std = float(scores.std()) or 1.0
        else:
            assert self._vectorizer is not None, "fit() first"
            text = self._vectorizer.transform(_titles(offers))
        z = ((scores - self._score_mean) / self._score_std)[:, None]
        return hstack([text, csr_matrix(z)]).tocsr()

    def fit(self, offers: list[ScoredOffer]) -> "PreferenceModel":
        positives = sum(1 for o in offers if o.verdict == POSITIVE)
        negatives = sum(1 for o in offers if o.verdict == NEGATIVE)
        if positives < MIN_PER_CLASS or negatives < MIN_PER_CLASS:
            raise ValueError(
                f"Trop peu de verdicts pour apprendre ({positives} intéressantes, {negatives} "
                f"pas intéressantes ; minimum {MIN_PER_CLASS} de chaque)."
            )
        y = np.array([1 if o.verdict == POSITIVE else 0 for o in offers])
        self._clf = LogisticRegression(C=self._c, max_iter=2000).fit(self._matrix(offers, fit=True), y)
        return self

    def predict(self, offers: list[ScoredOffer]) -> list[float]:
        """P(interesting) for each offer, in [0, 1]."""
        assert self._clf is not None, "fit() first"
        if not offers:
            return []
        return [float(p) for p in self._clf.predict_proba(self._matrix(offers, fit=False))[:, 1]]

    def top_terms(self, n: int = 15) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
        """(terms pushing towards "interesting", terms pushing towards
        "rejected"), by logistic-regression coefficient. The last coefficient
        is the LLM score's, not a word, and is left out."""
        assert self._clf is not None and self._vectorizer is not None, "fit() first"
        terms = self._vectorizer.get_feature_names_out()
        coefs = self._clf.coef_[0][: len(terms)]
        order = np.argsort(coefs)
        up = [(str(terms[i]), float(coefs[i])) for i in order[::-1][:n]]
        down = [(str(terms[i]), float(coefs[i])) for i in order[:n]]
        return up, down

    @property
    def score_weight(self) -> float:
        """Coefficient of the standardised LLM score: how much the model still
        leans on it next to the title."""
        assert self._clf is not None, "fit() first"
        return float(self._clf.coef_[0][-1])


@dataclass(frozen=True)
class PrecisionAtRecall:
    target_recall: float
    llm_precision: float
    llm_kept: int
    model_precision: float
    model_kept: int


@dataclass(frozen=True)
class EvaluationResult:
    n: int
    n_positive: int
    cv_auc_llm: float | None
    cv_auc_model: float | None
    holdout_n: int
    holdout_auc_llm: float | None
    holdout_auc_model: float | None
    holdout_precision: list[PrecisionAtRecall]


def precision_at_recall(scores: list[float], labels: list[int], target_recall: float) -> tuple[float, int]:
    """Read offers best-first until `target_recall` of the interesting ones
    are covered; (precision of what was read, how many offers that took).
    Tied scores are read together: the LLM reuses a few values (78, 88), and
    cutting inside a tie would make the result depend on the input order."""
    total = sum(labels)
    if total == 0:
        raise ValueError("no positive label")
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    found = 0
    for rank, i in enumerate(order, start=1):
        found += labels[i]
        if rank < len(order) and scores[order[rank]] == scores[i]:
            continue
        if found / total >= target_recall:
            return found / rank, rank
    return found / len(order), len(order)


def _auc(offers: list[ScoredOffer], values: list[float]) -> float | None:
    pos = [v for o, v in zip(offers, values) if o.verdict == POSITIVE]
    neg = [v for o, v in zip(offers, values) if o.verdict == NEGATIVE]
    return auc(pos, neg)


def evaluate(
    offers: list[ScoredOffer],
    *,
    repeats: int = 3,
    folds: int = 5,
    holdout_share: float = 0.3,
    recalls: tuple[float, ...] = (0.8, 0.9),
) -> EvaluationResult:
    """Honest out-of-sample numbers, two ways:

    - repeated stratified k-fold: every offer is scored by a model that never
      saw it (predictions averaged over the repeats);
    - temporal holdout: fit on the oldest offers (lowest ids), test on the
      newest `holdout_share`. This is the closer match to real use — the
      model ranks offers scraped after the verdicts it learned from.

    `offers` must already be restricted with trainable(). Ordering by id
    stands in for scraping order (ids are sequential).
    """
    data = sorted(offers, key=lambda o: o.id)
    y = np.array([1 if o.verdict == POSITIVE else 0 for o in data])

    oof = np.zeros(len(data))
    for seed in range(repeats):
        for train_idx, test_idx in StratifiedKFold(folds, shuffle=True, random_state=seed).split(data, y):
            model = PreferenceModel().fit([data[i] for i in train_idx])
            oof[test_idx] += np.array(model.predict([data[i] for i in test_idx])) / repeats

    cut = int(len(data) * (1 - holdout_share))
    train, test = data[:cut], data[cut:]
    holdout_auc_llm = holdout_auc_model = None
    holdout_precision: list[PrecisionAtRecall] = []
    test_labels = [1 if o.verdict == POSITIVE else 0 for o in test]
    can_holdout = (
        sum(test_labels) >= 1 and sum(test_labels) < len(test_labels)
        and sum(1 for o in train if o.verdict == POSITIVE) >= MIN_PER_CLASS
        and sum(1 for o in train if o.verdict == NEGATIVE) >= MIN_PER_CLASS
    )
    if can_holdout:
        probs = PreferenceModel().fit(train).predict(test)
        llm = [float(o.score) for o in test]
        holdout_auc_llm = _auc(test, llm)
        holdout_auc_model = _auc(test, probs)
        for recall in recalls:
            lp, lk = precision_at_recall(llm, test_labels, recall)
            mp, mk = precision_at_recall(probs, test_labels, recall)
            holdout_precision.append(PrecisionAtRecall(recall, lp, lk, mp, mk))

    return EvaluationResult(
        n=len(data),
        n_positive=int(y.sum()),
        cv_auc_llm=_auc(data, [float(o.score) for o in data]),
        cv_auc_model=_auc(data, [float(p) for p in oof]),
        holdout_n=len(test),
        holdout_auc_llm=holdout_auc_llm,
        holdout_auc_model=holdout_auc_model,
        holdout_precision=holdout_precision,
    )

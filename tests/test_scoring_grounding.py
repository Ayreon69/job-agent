"""Tests for the scoring agent's grounding guard (correctif session 21).

Offline: the LLM and the vector search are replaced by fakes, so these
check the agent's own logic — what it lets through — not Mistral. The fake
final LLM deliberately fabricates matches, as the real one did on offer
6786 (a nurse posting scored 85 with an invented nursing diploma).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scoring.agent as agent
from scoring.agent import (
    MIN_GROUNDING_OVERLAP,
    NO_REQUIREMENTS_FLAG,
    DecisionTrace,
    _ground_matches,
    grounding_overlap,
)
from scoring.embeddings.index import PROFILE_DIR
from scoring.embeddings.parser import Chunk, parse_profile_dir
from scoring.geography import ZONE_CONFIG

SQL_CHUNK = Chunk(id="skills.md::sql", source_file="skills.md", text="SQL avancé chez ECA Assurances", tags=[])
TONE_CHUNK = Chunk(id="geo.md::rhone", source_file="geography_rules.md", text="Lyon : pas de mobilité", tags=[])

FABRICATED = {"skill": "Diplôme d'infirmier", "matched_chunk_summary": "Diplôme validé par la Croix-Rouge"}
GROUNDED = {"skill": "SQL", "matched_chunk_summary": "SQL avancé chez ECA Assurances"}


def fake_search(query: str, n_results: int = 3) -> list[tuple[Chunk, float]]:
    if "SQL" in query:
        return [(SQL_CHUNK, 0.3)]
    if "comptabilité" in query:
        # A tone rule in the top 3 of a skill search (offer 5895).
        return [(SQL_CHUNK, 0.6), (TONE_CHUNK, 0.65)]
    return [(SQL_CHUNK, 0.95)]  # above the noise threshold: no reliable match


def install_fakes(extraction: dict, final: dict) -> list[str]:
    """Replace the agent's LLM/RAG dependencies; returns the captured final prompt."""
    prompts: list[str] = []

    def fake_llm(system_prompt: str, user_prompt: str) -> dict:
        if system_prompt.startswith("Tu extrais"):
            return dict(extraction)
        prompts.append(user_prompt)
        return dict(final)

    agent.call_llm_json = fake_llm
    agent.search_profile_with_scores = fake_search
    agent.get_profile_chunk = lambda chunk_id: TONE_CHUNK
    agent.get_noise_threshold = lambda: 0.67
    return prompts


def test_grounding_overlap() -> None:
    assert grounding_overlap("SQL avancé chez ECA Assurances", SQL_CHUNK.text) == 1.0
    assert grounding_overlap("Diplôme validé par la Croix-Rouge", SQL_CHUNK.text) == 0.0
    assert grounding_overlap("requête SQL", "requêtes SQL complexes") == 1.0  # plural meets singular
    assert grounding_overlap("de la et", "anything") is None  # stop words only


def test_ground_matches_checks_content_not_label() -> None:
    trace = DecisionTrace(offer_id=1)
    # Real case (offer 6600): the LLM named the match with the PROFILE's
    # wording, not the offer requirement's — a label check dropped it.
    profile_worded = {"skill": "SQL (requêtes avancées)", "matched_chunk_summary": "SQL avancé, ECA Assurances"}
    kept = _ground_matches(trace, [GROUNDED, profile_worded, FABRICATED], [SQL_CHUNK.text])
    assert kept == [GROUNDED, profile_worded]
    assert trace.dropped_matches == ["Diplôme d'infirmier"]


def test_ground_matches_threshold() -> None:
    evidence = ["Modèle de churn en production, recall 85 %"]
    half = {"skill": "ML", "matched_chunk_summary": "modèle churn hôpital patients"}  # 2/4 words
    below = {"skill": "ML", "matched_chunk_summary": "modèle infirmier hôpital patients"}  # 1/4
    assert grounding_overlap(half["matched_chunk_summary"], evidence[0]) == MIN_GROUNDING_OVERLAP
    assert _ground_matches(DecisionTrace(offer_id=1), [half, below], evidence) == [half]
    assert _ground_matches(DecisionTrace(offer_id=1), [half], []) == []  # no evidence, no match


def test_no_requirements_means_no_matches() -> None:
    prompts = install_fakes(
        extraction={"skills": [], "seniority": None, "role_focus": None, "sector": "Santé"},
        final={"score": 85, "matches": [FABRICATED], "gaps": [], "reasoning_summary": "..."},
    )
    result = agent.score_offer(6786, "Infirmier·ère", "Yverdon-les-Bains", "Diplôme d'infirmier requis")
    assert result.matches == []
    assert NO_REQUIREMENTS_FLAG in result.uncertain_flags
    assert result.trace.dropped_matches == ["Diplôme d'infirmier"]
    assert "AUCUNE exigence n'a pu être extraite" in prompts[0]


def test_fabricated_match_dropped_grounded_kept() -> None:
    install_fakes(
        extraction={
            "skills": [
                {"label": "SQL", "atoms": ["SQL"]},
                {"label": "Diplôme d'infirmier", "atoms": ["diplôme d'infirmier"]},
            ],
            "seniority": None,
            "role_focus": "hors_data",
            "sector": "Santé",
        },
        final={"score": 40, "matches": [GROUNDED, FABRICATED], "gaps": [], "reasoning_summary": "..."},
    )
    result = agent.score_offer(1, "Poste", "Lyon", "SQL et diplôme d'infirmier")
    assert result.matches == [GROUNDED]
    assert "Diplôme d'infirmier" in result.uncertain_flags  # RAG found nothing reliable
    assert result.trace.dropped_matches == ["Diplôme d'infirmier"]


def test_tone_rule_is_not_skill_evidence() -> None:
    tone_backed = {"skill": "comptabilité", "matched_chunk_summary": TONE_CHUNK.text}
    install_fakes(
        extraction={
            "skills": [{"label": "comptabilité", "atoms": ["comptabilité"]}],
            "seniority": None, "role_focus": "hors_data", "sector": "Finance",
        },
        final={"score": 65, "matches": [tone_backed], "gaps": [], "reasoning_summary": "..."},
    )
    result = agent.score_offer(5895, "Comptable", "Lausanne", "comptabilité")
    assert result.matches == []
    assert result.trace.dropped_matches == ["comptabilité"]


def test_every_zone_has_its_own_tone_rule() -> None:
    """Session 26 : la règle de ton est lue par id. Chaque zone connue (hors
    « inconnu ») doit pointer vers une règle du profil réel, et les zones
    qui n'ont pas le même droit à la mobilité vers des règles distinctes."""
    zones = {z for z in ZONE_CONFIG if z != "inconnu"}
    assert set(agent.ZONE_TO_TONE_CHUNK) == zones, sorted(zones ^ set(agent.ZONE_TO_TONE_CHUNK))
    rules = agent.ZONE_TO_TONE_CHUNK
    assert rules["rhone_alpes"] == rules["autre_france"]
    assert len({rules[z] for z in ("rhone_alpes", "suisse_romande", "suisse_autre", "uae_gcc")}) == 4
    if PROFILE_DIR.is_dir():  # profil hors git : absent d'un clone neuf
        ids = {c.id for c in parse_profile_dir(PROFILE_DIR)}
        missing = set(rules.values()) - ids
        assert not missing, missing


def test_tone_rule_read_by_zone() -> None:
    install_fakes(
        extraction={"skills": [], "seniority": None, "role_focus": None, "sector": None},
        final={"score": 50, "matches": [], "gaps": [], "reasoning_summary": "..."},
    )
    asked: list[str] = []
    agent.get_profile_chunk = lambda chunk_id: asked.append(chunk_id) or TONE_CHUNK
    result = agent.score_offer(1, "Poste", "Lausanne", "texte")
    tone = [q for q in result.trace.rag_queries if q.step == "geography_tone"]
    assert asked == ["geography_rules::rule_switzerland_mobility"], asked
    assert len(tone) == 1 and tone[0].results[0]["id"] == TONE_CHUNK.id
    asked.clear()
    agent.score_offer(2, "Poste", "Remote", "texte")  # zone inconnue : aucune règle
    assert asked == [], asked


TESTS: list[Callable[[], None]] = [
    test_every_zone_has_its_own_tone_rule,
    test_tone_rule_read_by_zone,
    test_tone_rule_is_not_skill_evidence,
    test_grounding_overlap,
    test_ground_matches_checks_content_not_label,
    test_ground_matches_threshold,
    test_no_requirements_means_no_matches,
    test_fabricated_match_dropped_grounded_kept,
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

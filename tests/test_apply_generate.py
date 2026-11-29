"""Tests for apply/generate.py with a fake runner (no `claude` call): the
schema, the per-field check and the single retry. Inline profile and the
fictitious example identity, so nothing private is needed."""

from __future__ import annotations

import copy
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apply.generate import GenerationError, build_prompt, check_dossier, generate, letter_words, schema
from apply.identity import load_identity
from apply.profile import Profile
from scoring.embeddings.parser import Chunk

IDENT = load_identity(Path(__file__).resolve().parent.parent / "apply" / "identity.example.yaml")
TODAY = date(2026, 11, 29)
PROFILE = Profile(
    facts=[
        Chunk("skills::skills_maitrisees_data", "skills.md", "Compétences maîtrisées : SQL, Python, Power BI.",
              ["SQL", "Python", "maîtrisé"]),
        Chunk("skills::skills_notions_seulement", "skills.md", "Notions seulement : AWS.", ["notions"]),
        Chunk("skills::skills_notions_ia_data_avancees", "skills.md", "Notions : LangChain.", ["gap"]),
        Chunk("skills::skills_gaps_specifiques_cern", "skills.md", "Gaps : Monte Carlo.", ["gap"]),
        Chunk("achievements::realisation_un", "achievements.md",
              "Automatisation d'un reporting en Python : de 10 heures à 35 minutes par mois.", []),
        Chunk("achievements::realisation_deux", "achievements.md", "Tableaux de bord Power BI pour 12 agences.", []),
        Chunk("achievements::projet_un", "achievements.md", "Agent de recherche d'emploi en Python et SQL.", []),
    ],
    tone_rules={"geography_rules::rule_lyon_no_mobility": Chunk(
        "geography_rules::rule_lyon_no_mobility", "geography_rules.md", "Zone Lyon : jamais de mobilité.", [])},
)
OFFER = {"title": "Data Analyst H/F", "company": "ACME", "location": "Lyon",
         "description": "ACME conçoit des capteurs pour l'agriculture. Vous travaillerez en SQL et Python."}
ANALYSIS = {"matches": [{"skill": "SQL", "matched_chunk_summary": "maîtrisé"}],
            "gaps": [{"skill": "Spark", "note": "absent du profil"}], "uncertain_flags": []}

PARAGRAPH = ("J'automatise des reportings en Python et je construis des tableaux de bord Power BI pour des "
             "équipes métier qui en ont besoin chaque semaine, avec une attention constante à la qualité des "
             "données, à la clarté des indicateurs et à la façon dont les équipes les utilisent ensuite. ") * 2
GOOD = {
    "role_title": "Data Analyst",
    "headline": "Data Analyst · SQL, Python",
    "summary": "Data Analyst depuis 4 ans, SQL et Python au quotidien.",
    "key_points": ["SQL maîtrisé", "Python", "Power BI", "Automatisation"],
    "experience": [{"job_key": "actuel", "bullets": [
        {"lead": "Automatisation", "text": "reporting passé de 10 heures à 35 minutes par mois",
         "chunk_id": "achievements::realisation_un"},
        {"lead": "Pilotage", "text": "tableaux de bord Power BI pour 12 agences",
         "chunk_id": "achievements::realisation_deux"}]}],
    "projects": [{"name": "Job Agent", "text": "agent en Python et SQL", "chunk_id": "achievements::projet_un"},
                 {"name": "Job Agent bis", "text": "agent", "chunk_id": "achievements::projet_un"}],
    "skills": [{"category": "Data", "terms": "SQL, Python"}, {"category": "BI", "terms": "Power BI"},
               {"category": "Outils", "terms": "Python"}],
    "letter": {"subject": "Candidature au poste de Data Analyst", "greeting": "Madame, Monsieur,",
               "paragraphs": ["Vous concevez des capteurs pour l'agriculture, et le poste demande SQL et Python. "
                              + PARAGRAPH, PARAGRAPH, PARAGRAPH],
               "closing": "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées."},
    "company_fact": {"quote": "ACME conçoit des capteurs pour l'agriculture.", "used_as": "accroche"},
    "injection_suspected": False, "injection_note": "",
}


def issues_of(raw: dict) -> list[str]:
    return [f"{i.kind}:{i.value}" for i in check_dossier(raw, OFFER, PROFILE, IDENT, "rhone_alpes", "fr", TODAY)]


def test_good_dossier_passes() -> None:
    assert 250 <= letter_words(GOOD["letter"]) <= 400, letter_words(GOOD["letter"])
    assert issues_of(GOOD) == [], issues_of(GOOD)


def test_number_from_another_chunk_is_refused() -> None:
    raw = copy.deepcopy(GOOD)
    raw["experience"][0]["bullets"][0]["text"] = "reporting automatisé pour 12 agences"
    assert "nombre:12" in issues_of(raw)


def test_digit_in_company_name_is_not_a_claim() -> None:
    raw = copy.deepcopy(GOOD)
    raw["letter"]["paragraphs"][0] = raw["letter"]["paragraphs"][0].replace("Vous concevez", "Chez Unit8, vous concevez")
    offer = dict(OFFER, company="Unit8")
    assert check_dossier(raw, offer, PROFILE, IDENT, "rhone_alpes", "fr", TODAY) == []
    assert any(i.value == "8" for i in check_dossier(raw, OFFER, PROFILE, IDENT, "rhone_alpes", "fr", TODAY))


def test_wrong_chunk_for_job_is_refused() -> None:
    raw = copy.deepcopy(GOOD)
    raw["experience"][0]["bullets"][0]["chunk_id"] = "achievements::projet_un"
    assert "source:achievements::projet_un" in issues_of(raw)


def test_notion_and_unknown_tool_are_refused() -> None:
    raw = copy.deepcopy(GOOD)
    raw["skills"][0]["terms"] = "SQL, LangChain, Spark"
    found = issues_of(raw)
    assert "notion:LangChain" in found and "outil:Spark" in found, found


def test_quote_must_come_from_offer() -> None:
    raw = copy.deepcopy(GOOD)
    raw["company_fact"]["quote"] = "ACME est leader mondial."
    assert any(i.startswith("citation:") for i in issues_of(raw))


def test_letter_length_filler_and_language() -> None:
    raw = copy.deepcopy(GOOD)
    raw["letter"]["paragraphs"] = ["Je suis dynamique et motivé.", "Court.", "Court."]
    found = issues_of(raw)
    assert any(i.startswith("longueur:") for i in found) and "formule:dynamique et motive" in found, found
    raw = copy.deepcopy(GOOD)
    raw["letter"]["paragraphs"] = [("I build reporting tools in Python and dashboards for the teams that use "
                                    "them every week, and I care about the quality of the data. ") * 4] * 3
    assert any(i.startswith("langue_texte:") for i in issues_of(raw))


def test_template_rows_and_signature_refused() -> None:
    raw = copy.deepcopy(GOOD)
    raw["skills"].append({"category": "Langues", "terms": "Français"})
    raw["letter"]["closing"] = "Cordialement,\nPrénom"
    found = issues_of(raw)
    assert any("Langues" in i for i in found) and any("signature" in i for i in found), found


def test_mobility_refused_in_france() -> None:
    raw = copy.deepcopy(GOOD)
    raw["summary"] = "Ouvert à une relocalisation à l'international."
    assert any(i.startswith("mobilite:") for i in issues_of(raw))


def fake_runner(answers: list[dict]):
    calls: list[str] = []

    def run(system: str, prompt: str, json_schema: dict, model: str, effort: str) -> dict:
        calls.append(prompt)
        return {"structured_output": answers[len(calls) - 1], "total_cost_usd": 0.01, "duration_ms": 1000,
                "modelUsage": {"claude-test": {}}}
    return run, calls


def test_retry_with_feedback_then_success() -> None:
    bad = copy.deepcopy(GOOD)
    bad["skills"][0]["terms"] = "SQL, Spark"
    run, calls = fake_runner([bad, GOOD])
    result = generate(OFFER, ANALYSIS, PROFILE, IDENT, "rhone_alpes", "fr", TODAY, runner=run)
    assert len(calls) == 2 and "<controle>" not in calls[0]
    assert "Spark" in calls[1].split("<controle>")[1]
    assert len(result.attempts) == 2 and result.attempts[1].issues == []
    assert result.dossier["experience"]["actuel"][0]["chunk_id"] == "achievements::realisation_un"
    assert not result.company_fact_missing and abs(result.cost_usd - 0.02) < 1e-9


def test_two_failures_raise() -> None:
    bad = copy.deepcopy(GOOD)
    bad["summary"] = "Expert Kubernetes depuis 15 ans."
    run, _ = fake_runner([bad, bad])
    try:
        generate(OFFER, ANALYSIS, PROFILE, IDENT, "rhone_alpes", "fr", TODAY, runner=run)
    except GenerationError as e:
        assert any(i.kind == "outil" for i in e.issues) and any(i.kind == "nombre" for i in e.issues)
        return
    raise AssertionError("deux échecs du contrôle doivent lever GenerationError")


def test_prompt_and_schema() -> None:
    prompt = build_prompt(OFFER, ANALYSIS, PROFILE, IDENT, "rhone_alpes", TODAY)
    assert "[achievements::realisation_un]" in prompt and "Notions : LangChain." in prompt
    assert prompt.index("<notions>") > prompt.index("</profil>")      # notions hors du bloc profil
    assert "Ancienneté dans l'emploi actuel à ce jour : 4 ans" in prompt and "Spark" in prompt
    assert "Zone Lyon : jamais de mobilité." in prompt.split("<ton>")[1]
    s = schema(IDENT)
    items = s["properties"]["experience"]["items"]["properties"]["bullets"]["items"]
    assert items["properties"]["chunk_id"]["enum"] == ["achievements::realisation_deux",
                                                       "achievements::realisation_un"]


def test_one_role_title_only() -> None:
    both = copy.deepcopy(GOOD)
    both["letter"]["paragraphs"][1] = "Je suis Data Analyst / Data Scientist chez ACME. " + PARAGRAPH
    assert "intitule:les deux intitulés ensemble, un seul : Data Analyst" in issues_of(both), issues_of(both)
    other = copy.deepcopy(GOOD)
    other["summary"] = "En tant que Data Scientist, SQL et Python au quotidien."
    assert any(i.startswith("intitule:présenté avec l'autre") for i in issues_of(other)), issues_of(other)
    certif = copy.deepcopy(GOOD)
    certif["summary"] = "Certifications Associate Data Analyst et Associate Data Scientist, SQL et Python."
    assert not any(i.startswith("intitule") for i in issues_of(certif)), issues_of(certif)
    missing = copy.deepcopy(GOOD)
    missing["role_title"] = "Data Engineer"
    assert any(i.startswith("intitule:role_title") for i in issues_of(missing)), issues_of(missing)
    assert schema(IDENT)["properties"]["role_title"]["enum"] == ["Data Scientist", "Data Analyst"]
    assert "role_title" in schema(IDENT)["required"]
    assert "Data Scientist ou Data Analyst" in build_prompt(OFFER, ANALYSIS, PROFILE, IDENT, "rhone_alpes", TODAY)


def main() -> None:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"[OK]   {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"[FAIL] {t.__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} tests OK")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

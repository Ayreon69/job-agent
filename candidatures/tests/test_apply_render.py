"""Tests for apply/identity.py and apply/render.py, on the fictitious
`apply/identity.example.yaml` (the real identity.yaml is outside git).
HTML only: printing a PDF needs a browser and stays a manual check."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apply.identity import load_identity
from apply.render import letter_text, pdf_page_count, place_and_date, render_html

EXAMPLE = Path(__file__).resolve().parent.parent / "apply" / "identity.example.yaml"
TODAY = date(2026, 11, 29)

DOSSIER = {
    "headline": "Data Scientist",
    "summary": "Résumé <b>non HTML</b> & sûr.",
    "key_points": ["Point A", "Point B"],
    "experience": {"actuel": [{"lead": "Automatisation", "text": "Texte A", "chunk_id": "achievements::realisation_un"}]},
    "projects": [{"name": "Projet", "text": "Texte P", "chunk_id": "achievements::projet_un"}],
    "skills": [{"category": "Programmation", "terms": "Python, SQL"}],
    "letter": {"subject": "Candidature", "greeting": "Madame, Monsieur,", "paragraphs": ["Un.", "Deux."],
               "closing": "Salutations."},
}


def test_identity_example_loads() -> None:
    ident = load_identity(EXAMPLE)
    assert ident.seniority_years(TODAY) == 4
    assert ident.seniority_years(date(2026, 8, 1)) == 3
    assert ident.address("suisse_romande")["city"] == "Genève"
    assert ident.address("rhone_alpes")["city"] == "Lyon"
    assert ident.experience_chunks == {"actuel": ["achievements::realisation_un", "achievements::realisation_deux"]}


def test_cv_html_french() -> None:
    html = render_html("cv", DOSSIER, load_identity(EXAMPLE), "rhone_alpes", "fr", "ACME", TODAY)
    assert "Points clés" in html and "Expérience professionnelle" in html
    assert "<b>Automatisation :</b> Texte A" in html
    assert "69000 Lyon" in html
    assert "Nationalité" not in html            # seulement pour la Suisse
    assert "&lt;b&gt;non HTML&lt;/b&gt; &amp; sûr" in html   # contenu du modèle échappé
    assert '"Segoe UI"' in html                 # CSS non échappé


def test_cv_role_title_is_the_chosen_one() -> None:
    ident = load_identity(EXAMPLE)
    analyst = render_html("cv", {**DOSSIER, "role_title": "Data Analyst"}, ident, "rhone_alpes", "fr", "ACME", TODAY)
    assert '<div class="role">Data Analyst</div>' in analyst and "Data Analyst / Data Scientist" not in analyst
    default = render_html("cv", DOSSIER, ident, "rhone_alpes", "fr", "ACME", TODAY)   # dossier d'avant le choix
    assert '<div class="role">Data Scientist</div>' in default
    odd = render_html("cv", {**DOSSIER, "role_title": "CEO"}, ident, "rhone_alpes", "fr", "ACME", TODAY)
    assert '<div class="role">Data Scientist</div>' in odd                            # hors choix : ignoré


def test_cv_html_english_swiss() -> None:
    html = render_html("cv", DOSSIER, load_identity(EXAMPLE), "suisse_romande", "en", "ACME", TODAY)
    assert "Key strengths" in html and "<b>Automatisation:</b>" in html
    assert "1200 Genève" in html and "French citizen (EU)" in html


def test_letter() -> None:
    ident = load_identity(EXAMPLE)
    assert place_and_date(ident, "rhone_alpes", "fr", TODAY) == "Lyon, le 29 novembre 2026"
    assert place_and_date(ident, "suisse_romande", "en", TODAY) == "Genève, 29 November 2026"
    html = render_html("letter", DOSSIER, ident, "rhone_alpes", "fr", "ACME", TODAY)
    assert "Objet : Candidature" in html and "<p>Deux.</p>" in html and "ACME" in html
    txt = letter_text(DOSSIER, ident, "suisse_romande", "en", "ACME", TODAY)
    assert txt.splitlines()[2] == "Subject: Candidature"
    assert txt.rstrip().endswith("Prénom Nom")


def test_unknown_language_refused() -> None:
    try:
        render_html("cv", DOSSIER, load_identity(EXAMPLE), "suisse_romande", "de", "ACME", TODAY)
    except ValueError:
        return
    raise AssertionError("une offre en allemand doit être refusée par le gabarit")


def test_pdf_page_count() -> None:
    fake = b"<< /Type /Pages /Kids [1 0 R 2 0 R] >> << /Type /Page >> << /Type/Page /Parent 3 0 R >>"
    assert pdf_page_count(fake) == 2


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

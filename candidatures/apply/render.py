"""Dossier → HTML → PDF: the CV and the letter, from Jinja2 templates.

The model never writes HTML. It returns structured content (apply/generate.py)
and this module places it in a fixed layout copied from the candidate's 2026
CVs: one column, real text, no image of text, so an ATS reads it in order.
Contact details, dates, degrees and certifications come from identity.yaml,
never from the model.

PDF through Playwright (already a scraper dependency): it prints HTML exactly
like a browser. On Windows it drives the installed Edge: generation only runs
on the candidate's PC (ADR-016) and Playwright's bundled headless shell
crashes there (missing ICU data).
"""

from __future__ import annotations

import logging
import re
import sys
from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from apply.identity import SWISS_ZONES, Identity

logger = logging.getLogger(__name__)

TEMPLATES = Path(__file__).resolve().parent / "templates"

LABELS: dict[str, dict[str, str]] = {
    "fr": {"colon": " :", "profile": "Profil", "strengths": "Points clés", "experience": "Expérience professionnelle",
           "projects": "Projets", "projects_note": "Démos et code accessibles depuis",
           "education": "Formation", "skills": "Compétences", "languages": "Langues",
           "certifications": "Certifications", "references": "Références disponibles sur demande",
           "portfolio": "Portfolio", "letter": "Lettre de motivation", "subject": "Objet"},
    "en": {"colon": ":", "profile": "Profile", "strengths": "Key strengths", "experience": "Professional experience",
           "projects": "Projects", "projects_note": "Demos and code available at",
           "education": "Education", "skills": "Skills", "languages": "Languages",
           "certifications": "Certifications", "references": "References available on request",
           "portfolio": "Portfolio", "letter": "Cover letter", "subject": "Subject"},
}

MONTHS = {
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
           "octobre", "novembre", "décembre"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"],
}

_env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["j2", "html"]),
                   undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)


def place_and_date(identity: Identity, zone: str, lang: str, today: date) -> str:
    city = identity.address(zone)["city"]
    month = MONTHS[lang][today.month - 1]
    if lang == "fr":
        return f"{city}, le {today.day} {month} {today.year}"
    return f"{city}, {today.day} {month} {today.year}"


def jobs_for(dossier: dict, identity: Identity) -> list[dict]:
    """The experience entries, the current job titled with the dossier's
    role_title when identity.yaml offers a choice (one title, never both)."""
    jobs = [dict(j) for j in identity.data["experience"]]
    chosen = dossier.get("role_title")
    if chosen and chosen in identity.title_choices:
        jobs[0]["title"] = {"fr": chosen, "en": chosen}
    return jobs


def _context(dossier: dict, identity: Identity, zone: str, lang: str, company: str, today: date) -> dict:
    if lang not in LABELS:
        raise ValueError(f"langue non gérée par le gabarit : {lang}")
    return {
        "d": dossier, "id": identity.data, "lang": lang, "t": LABELS[lang],
        "address": identity.address(zone), "swiss": zone in SWISS_ZONES,
        "jobs": jobs_for(dossier, identity), "company": company,
        "place_and_date": place_and_date(identity, zone, lang, today),
        "css": (TEMPLATES / "style.css").read_text(encoding="utf-8"),
    }


def render_html(kind: str, dossier: dict, identity: Identity, zone: str, lang: str, company: str,
                today: date) -> str:
    """kind: "cv" or "letter"."""
    return _env.get_template(f"{kind}.html.j2").render(**_context(dossier, identity, zone, lang, company, today))


def letter_text(dossier: dict, identity: Identity, zone: str, lang: str, company: str, today: date) -> str:
    """Plain-text letter, for a form field or an email body."""
    letter = dossier["letter"]
    parts = [place_and_date(identity, zone, lang, today), "",
             f"{LABELS[lang]['subject']}{LABELS[lang]['colon']} {letter['subject']}", "", letter["greeting"], ""]
    for para in letter["paragraphs"]:
        parts += [para, ""]
    parts += [letter["closing"], "", identity.data["name"]]
    return "\n".join(parts) + "\n"


def pdf_page_count(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page(?![s\w])", pdf))


def html_to_pdf(items: list[tuple[str, Path]]) -> dict[Path, int]:
    """Print each (html, path) to an A4 PDF with one browser launch.
    Returns the page count of each file."""
    from playwright.sync_api import sync_playwright

    pages: dict[Path, int] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="msedge" if sys.platform == "win32" else None)
        try:
            page = browser.new_page()
            for html, path in items:
                page.set_content(html, wait_until="load")
                pdf = page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
                path.write_bytes(pdf)
                pages[path] = pdf_page_count(pdf)
                logger.info("PDF écrit : %s (%d page(s))", path, pages[path])
        finally:
            browser.close()
    return pages

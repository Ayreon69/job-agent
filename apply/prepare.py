"""Prepare the application dossier of one offer: CV, letter, trace.

    .venv/Scripts/python.exe -m apply.prepare --job-id 1234 [--model sonnet --effort medium]

Phase 1 of the semi-automatic application (docs/prompts/candidature-semi-auto.md):
everything stays local. The database is read in a READ ONLY transaction,
nothing is sent anywhere, and the dossier lands in `applications/<job_id>/`
(outside git): cv.pdf, lettre.pdf, lettre.txt, dossier.json, trace.json and
notif.md, the text a Telegram notification will carry in phase 2.

Gates, before any generation (each refusal says why):
  - offer active, analysed, zone rhone_alpes or suisse_romande, not judged
    « pas_interessante », score >= --min-score (80 by default);
  - no injection pattern and no request for sensitive documents in the offer;
  - offer in French or English (German is out of profile);
  - offer still online: an expired offer costs no generation. « inconnue »
    (page unreadable) does not block and is written in the notification.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

from psycopg.rows import dict_row

from apply.generate import GenerationError, generate
from apply.identity import load_identity
from apply.offer_page import OfferPageStatus, check_offer
from apply.profile import load_profile
from apply.render import html_to_pdf, letter_text, render_html
from apply.safety import offer_language, scan_offer
from storage.db import connect

logger = logging.getLogger("apply.prepare")

ROOT = Path(__file__).resolve().parent.parent
APPLICATIONS_DIR = ROOT / "applications"
ZONES = ("rhone_alpes", "suisse_romande")
MIN_SCORE = 80


class Refused(RuntimeError):
    """The offer does not go to generation; the message says why."""


def load_offer(job_id: int) -> tuple[dict, dict]:
    with connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id, source, source_id, url, title, company, location, description, score, "
                        "geography_zone, user_verdict, archived_at, status FROM jobs WHERE id = %s", (job_id,))
            job = cur.fetchone()
            cur.execute("SELECT matches, gaps, uncertain_flags FROM analyses WHERE job_id = %s", (job_id,))
            analysis = cur.fetchone()
    if job is None:
        raise Refused(f"offre {job_id} introuvable")
    if analysis is None:
        raise Refused(f"offre {job_id} sans analyse en base")
    return job, analysis


def gate(job: dict, min_score: int) -> str:
    """Database-only checks. Returns the offer language."""
    if job["archived_at"] is not None:
        raise Refused("offre archivée (plus vue depuis 30 jours)")
    if job["geography_zone"] not in ZONES:
        raise Refused(f"zone {job['geography_zone']!r} hors périmètre {ZONES}")
    if job["user_verdict"] == "pas_interessante":
        raise Refused("offre jugée « pas intéressante »")
    if job["score"] is None or job["score"] < min_score:
        raise Refused(f"score {job['score']} < {min_score}")
    findings = scan_offer(job["title"], job["description"])
    if findings:
        raise Refused("offre suspecte, à lire soi-même : " + " ; ".join(str(f) for f in findings))
    lang = offer_language(job["title"], job["description"])
    if lang not in ("fr", "en"):
        raise Refused(f"offre en {lang} : hors profil")
    return lang


def notification(job: dict, analysis: dict, page: OfferPageStatus, result, pages: dict[str, int]) -> str:
    fact = result.dossier["company_fact"]
    lines = [
        f"# {job['title']} — {job['company'] or 'entreprise non précisée'}",
        "",
        f"Score {job['score']} · {job['geography_zone']} · {job['location'] or ''}",
        f"Offre : {job['url']}",
        f"En ligne : {page.liveness}" + (f" ({page.detail})" if page.detail else ""),
        f"Canal : {page.channel}" + (f" → {page.destination}" if page.destination else "")
        + (f" (ATS {page.ats})" if page.ats else ""),
        "",
        "## Fait sur l'entreprise",
        f"« {fact['quote']} » ({fact['used_as']})" if fact["quote"].strip()
        else "Aucun fait concret sur l'entreprise dans l'offre : la lettre reste sur le poste.",
        "",
        "## Écarts (de l'analyse, non masqués)",
        *([f"- {g.get('skill')} : {g.get('note')}" for g in analysis["gaps"]] or ["- aucun"]),
        "",
        f"CV {pages['cv']} page(s), lettre {pages['lettre']} page(s). "
        f"Contrôle passé à l'essai {len(result.attempts)}. Coût estimé {result.cost_usd:.3f} $.",
    ]
    if result.injection_suspected:
        lines += ["", "⚠ Le modèle signale une possible injection dans l'offre : relire l'offre avant tout."]
    if page.liveness == "inconnue":
        lines += ["", "⚠ Page de l'offre illisible : vérifier qu'elle est encore en ligne."]
    return "\n".join(lines) + "\n"


def prepare(job_id: int, model: str, effort: str, min_score: int, force: bool, today: date) -> Path:
    out = APPLICATIONS_DIR / str(job_id)
    if (out / "dossier.json").exists() and not force:
        raise Refused(f"dossier déjà préparé : {out} (--force pour le refaire)")

    job, analysis = load_offer(job_id)
    lang = gate(job, min_score)
    logger.info("Offre %d « %s » (%s), zone %s, langue %s", job_id, job["title"], job["company"],
                job["geography_zone"], lang)

    page = check_offer(job["source"], job["url"], job["source_id"], job["description"])
    logger.info("Page : %s, canal %s %s", page.liveness, page.channel, page.destination or "")
    if page.liveness == "expiree":
        raise Refused(f"offre expirée : {page.detail}")

    profile, identity = load_profile(), load_identity()
    zone = job["geography_zone"]
    try:
        result = generate(job, analysis, profile, identity, zone, lang, today, model=model, effort=effort)
    except GenerationError as e:
        out.mkdir(parents=True, exist_ok=True)
        (out / "echec.json").write_text(json.dumps(
            {"job_id": job_id, "error": str(e), "issues": [asdict(i) for i in e.issues], "model": model,
             "effort": effort, "at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        raise

    out.mkdir(parents=True, exist_ok=True)
    company = job["company"] or ""
    cv_html = render_html("cv", result.dossier, identity, zone, lang, company, today)
    letter_html = render_html("letter", result.dossier, identity, zone, lang, company, today)
    printed = html_to_pdf([(cv_html, out / "cv.pdf"), (letter_html, out / "lettre.pdf")])
    pages = {"cv": printed[out / "cv.pdf"], "lettre": printed[out / "lettre.pdf"]}
    (out / "lettre.txt").write_text(letter_text(result.dossier, identity, zone, lang, company, today),
                                    encoding="utf-8")
    meta = {
        "job_id": job_id, "title": job["title"], "company": job["company"], "url": job["url"],
        "source": job["source"], "zone": zone, "lang": lang, "score": job["score"],
        "status": "brouillon", "prepared_at": datetime.now(timezone.utc).isoformat(),
        "model": model, "effort": effort, "page": asdict(page), "pages": pages,
    }
    (out / "dossier.json").write_text(json.dumps({"meta": meta, "dossier": result.dossier}, ensure_ascii=False,
                                                 indent=2), encoding="utf-8")
    (out / "trace.json").write_text(json.dumps(
        {"attempts": [{"issues": [asdict(i) for i in a.issues], "cost_usd": a.cost_usd,
                       "duration_s": a.duration_s, "model": a.model} for a in result.attempts],
         "injection_suspected": result.injection_suspected,
         "injection_note": result.dossier.get("injection_note", "")}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    (out / "notif.md").write_text(notification(job, analysis, page, result, pages), encoding="utf-8")
    (out / "echec.json").unlink(missing_ok=True)
    logger.info("Dossier prêt : %s", out)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Prépare CV et lettre d'une offre (local, rien n'est envoyé).")
    parser.add_argument("--job-id", type=int, required=True)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--min-score", type=int, default=MIN_SCORE)
    parser.add_argument("--force", action="store_true", help="refaire un dossier déjà préparé")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        out = prepare(args.job_id, args.model, args.effort, args.min_score, args.force, date.today())
    except Refused as e:
        logger.error("Offre %d refusée : %s", args.job_id, e)
        sys.exit(2)
    except GenerationError as e:
        logger.error("Génération échouée : %s", e)
        for issue in e.issues:
            logger.error("  %s", issue)
        sys.exit(1)
    print(out)


if __name__ == "__main__":
    main()

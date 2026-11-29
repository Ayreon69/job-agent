"""Prepare the application dossier of one offer, or of every eligible one.

    .venv/Scripts/python.exe -m apply.prepare --job-id 1234 [--model sonnet --effort medium]
    .venv/Scripts/python.exe -m apply.prepare --pending [--limit 5]

Runs on the candidate's PC (ADR-016). Nothing is sent anywhere: the dossier
lands in `applications/<job_id>/` (outside git) — cv.pdf, lettre.pdf,
lettre.txt, dossier.json, trace.json, notif.md — and its row in the
`applications` table becomes en_attente, waiting for the candidate's
validation (ADR-015). `jobs` and `analyses` are read in a READ ONLY
transaction; the only table written is `applications` (standing agreement
of 2026-11-29). `--local` skips that write (trials).

Gates, before any generation (each refusal says why):
  - offer active, analysed, zone rhone_alpes or suisse_romande, not judged
    « pas_interessante », score >= --min-score (80 by default);
  - no candidature already decided for this offer (validee, envoyee,
    a_completer, ignoree — --force to redo the dossier, never an envoyee);
  - no live candidature to the same post on another offer (same company
    and title, whatever the source);
  - no injection pattern and no request for sensitive documents in the offer;
  - offer in French or English (German is out of profile);
  - offer still online: an expired offer costs no generation. « inconnue »
    (page unreadable) does not block and is written in the notification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

from psycopg.rows import dict_row

from apply.generate import GenerationError, GenerationResult, generate
from apply.identity import load_identity
from apply.offer_page import OfferPageStatus, check_offer
from apply.profile import load_profile
from apply.render import html_to_pdf, letter_text, render_html
from apply.safety import offer_language, scan_offer
from storage.applications import (
    dedup_key, find_duplicate, get_application, jobs_without_application, save_failure, save_prepared,
)
from storage.db import connect

logger = logging.getLogger("apply.prepare")

ROOT = Path(__file__).resolve().parent.parent
APPLICATIONS_DIR = ROOT / "applications"
ZONES = ("rhone_alpes", "suisse_romande")
MIN_SCORE = 80
# Already decided by the candidate or by a submitter: a new dossier only on --force.
DECIDED = ("validee", "a_completer", "ignoree")


class Refused(RuntimeError):
    """The offer does not go to generation; the message says why."""


def load_offer(job_id: int) -> tuple[dict, dict, dict | None]:
    """The offer, its analysis and its candidature row, read only."""
    with connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id, source, source_id, url, title, company, location, description, score, "
                        "geography_zone, user_verdict, archived_at, status FROM jobs WHERE id = %s", (job_id,))
            job = cur.fetchone()
            cur.execute("SELECT matches, gaps, uncertain_flags FROM analyses WHERE job_id = %s", (job_id,))
            analysis = cur.fetchone()
        current = get_application(conn, job_id)
        duplicate = None
        if job is not None:
            duplicate = find_duplicate(conn, job_id, dedup_key(job["company"], job["title"], job_id))
    if job is None:
        raise Refused(f"offre {job_id} introuvable")
    if analysis is None:
        raise Refused(f"offre {job_id} sans analyse en base")
    if duplicate is not None:
        raise Refused(f"même poste déjà en candidature : offre {duplicate['job_id']} ({duplicate['status']})")
    return job, analysis, current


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


def notification(job: dict, analysis: dict, page: OfferPageStatus, result: GenerationResult,
                 pages: dict[str, int]) -> str:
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


def files_hash(*paths: Path) -> str:
    """Fingerprint of the PDFs: a validation holds for these exact files."""
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.read_bytes())
    return digest.hexdigest()


def prepare(job_id: int, model: str, effort: str, min_score: int, force: bool, today: date,
            record: bool = True) -> Path:
    out = APPLICATIONS_DIR / str(job_id)
    job, analysis, current = load_offer(job_id)
    if current is not None and current["status"] == "envoyee":
        raise Refused("candidature déjà envoyée : le dossier n'est jamais remplacé")
    if current is not None and current["status"] in DECIDED and not force:
        raise Refused(f"candidature au statut {current['status']} (--force pour refaire le dossier)")
    if current is not None and current["status"] == "en_attente" and not force:
        raise Refused("dossier déjà prêt, en attente de validation (--force pour le refaire)")
    if current is None and (out / "dossier.json").exists() and not force:
        raise Refused(f"dossier local déjà préparé : {out} (--force pour le refaire)")
    lang = gate(job, min_score)
    key = dedup_key(job["company"], job["title"], job_id)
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
        issues = [asdict(i) for i in e.issues]
        (out / "echec.json").write_text(json.dumps(
            {"job_id": job_id, "error": str(e), "issues": issues, "model": model, "effort": effort,
             "at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2), encoding="utf-8")
        if record:
            with connect() as conn:
                status = save_failure(conn, job_id, key=key, error=str(e), issues=issues, model=model)
            logger.info("Candidature %d : %s", job_id, status)
        raise

    out.mkdir(parents=True, exist_ok=True)
    company = job["company"] or ""
    cv_html = render_html("cv", result.dossier, identity, zone, lang, company, today)
    letter_html = render_html("letter", result.dossier, identity, zone, lang, company, today)
    printed = html_to_pdf([(cv_html, out / "cv.pdf"), (letter_html, out / "lettre.pdf")])
    pages = {"cv": printed[out / "cv.pdf"], "lettre": printed[out / "lettre.pdf"]}
    text = letter_text(result.dossier, identity, zone, lang, company, today)
    notif = notification(job, analysis, page, result, pages)
    fingerprint = files_hash(out / "cv.pdf", out / "lettre.pdf")
    (out / "lettre.txt").write_text(text, encoding="utf-8")
    meta = {
        "job_id": job_id, "title": job["title"], "company": job["company"], "url": job["url"],
        "source": job["source"], "zone": zone, "lang": lang, "score": job["score"],
        "prepared_at": datetime.now(timezone.utc).isoformat(), "files_hash": fingerprint,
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
    (out / "notif.md").write_text(notif, encoding="utf-8")
    (out / "echec.json").unlink(missing_ok=True)
    if record:
        with connect() as conn:
            status = save_prepared(conn, job_id, key=key, channel=page.channel, destination=page.destination,
                                   ats=page.ats, lang=lang, files_hash=fingerprint, cv_html=cv_html,
                                   letter_html=letter_html, letter_text=text, notif_markdown=notif,
                                   dossier=result.dossier, model=f"{model}/{effort}")
        logger.info("Candidature %d : %s (à valider)", job_id, status)
    logger.info("Dossier prêt : %s", out)
    return out


def pending(min_score: int) -> list[int]:
    """Every eligible offer without a candidature, best score first."""
    with connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        return jobs_without_application(conn, zones=ZONES, min_score=min_score)


def run_batch(ids: list[int], *, model: str, effort: str, min_score: int, force: bool, today: date,
              record: bool = True, limit: int | None = None) -> dict[str, list[int]]:
    """Prepare the dossiers of `ids` in order. `limit` counts the dossiers
    made, not the offers tried: an offer refused at the gate (expired, local
    folder, duplicate) costs no model call and must not eat a place, or the
    same refused offers would fill every daily batch. A failed generation
    does count: it costs a call."""
    outcome: dict[str, list[int]] = {"pret": [], "refusee": [], "echec": []}
    for job_id in ids:
        if limit and len(outcome["pret"]) + len(outcome["echec"]) >= limit:
            break
        try:
            prepare(job_id, model, effort, min_score, force, today, record=record)
            outcome["pret"].append(job_id)
        except Refused as e:
            logger.error("Offre %d refusée : %s", job_id, e)
            outcome["refusee"].append(job_id)
        except GenerationError as e:
            logger.error("Offre %d : génération échouée : %s", job_id, e)
            for issue in e.issues:
                logger.error("  %s", issue)
            outcome["echec"].append(job_id)
    logger.info("Bilan : %s", {k: v for k, v in outcome.items() if v})
    return outcome


def main() -> None:
    parser = argparse.ArgumentParser(description="Prépare CV et lettre (rien n'est envoyé ; la candidature "
                                                 "attend une validation).")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--job-id", type=int)
    target.add_argument("--pending", action="store_true", help="toutes les offres éligibles sans candidature")
    parser.add_argument("--limit", type=int, help="avec --pending : nombre maximal de dossiers produits "
                        "(les offres refusées avant génération ne comptent pas)")
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--min-score", type=int, default=MIN_SCORE)
    parser.add_argument("--force", action="store_true", help="refaire un dossier déjà préparé ou décidé")
    parser.add_argument("--local", action="store_true", help="fichiers seulement, rien écrit en base")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    ids = [args.job_id] if args.job_id else pending(args.min_score)
    if args.pending:
        logger.info("%d offre(s) éligible(s) sans candidature : %s", len(ids), ids)
    outcome = run_batch(ids, model=args.model, effort=args.effort, min_score=args.min_score, force=args.force,
                        today=date.today(), record=not args.local, limit=args.limit if args.pending else None)
    if args.job_id and not outcome["pret"]:
        sys.exit(2 if outcome["refusee"] else 1)


if __name__ == "__main__":
    main()

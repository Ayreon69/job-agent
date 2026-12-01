"""Submit a validated dossier through the submitter of its channel.

    .venv/Scripts/python.exe -m apply.submit.run --job-id 7682

Two runs per dossier (session 32, ADR-015):
  - the trial (`trial=True`, a dry_run), before the notification: the form
    is filled up to its sending button and captured; the notification shows
    the captures and every value typed;
  - the real run, after the ✅ on that notification: only if the trial
    filled the form on the same files (storage.applications.trial_passed),
    else it is a trial again.
SUBMIT_TRIAL_ONLY (.env), e.g. SUBMIT_TRIAL_ONLY=jobup or ats:softgarden.de
(the `mode_key`), keeps a submitter in trials: the candidate's switch when
a site misbehaves. --essai forces a dry_run anyway.

Gates before any browser opens (each refusal says why, nothing is written
but a trace event):
  - the candidature is validee and its files are still the validated ones,
    in the database (approved_hash) and on disk (cv.pdf + lettre.pdf); a
    trial also runs on an en_attente dossier, on its current files;
  - no other candidature to the same post already sent (rule 5);
  - a submitter knows this channel;
  - real mode only: today's automatic sends are under SUBMIT_DAILY_CAP
    (10 by default, rule 6), and LinkedIn Easy Apply under 5 a day.
The database connection is not held while the browser works (Neon bills
the time it stays awake).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from psycopg.rows import dict_row

from apply.identity import Identity, load_identity
from apply.prepare import APPLICATIONS_DIR, files_hash
from apply.submit.base import Candidate, SubmissionInput, SubmissionResult, Submitter
from apply.submit.ats import AtsSubmitter
from apply.submit.hellowork import HelloWorkSubmitter
from apply.submit.jobup import JobupSubmitter
from apply.submit.linkedin import EASY_APPLY_DAILY_CAP, LinkedInSubmitter
from storage.applications import (
    get_application, record_event, record_submission, submissions_today, trial_passed,
)
from storage.db import connect

logger = logging.getLogger("apply.submit")

# The generic submitter last: a channel's own submitter always wins.
SUBMITTERS: list[Submitter] = [HelloWorkSubmitter(), JobupSubmitter(), LinkedInSubmitter(), AtsSubmitter()]
DEFAULT_DAILY_CAP = 10


def trial_only() -> set[str]:
    return {s.strip() for s in os.environ.get("SUBMIT_TRIAL_ONLY", "").split(",") if s.strip()}


def mode_key(submitter: Submitter, url: str) -> str:
    """What SUBMIT_TRIAL_ONLY lists to keep this submitter, on this url, in trials."""
    key = getattr(submitter, "mode_key", None)
    return key(url) if key else submitter.name


def daily_cap() -> int:
    return int(os.environ.get("SUBMIT_DAILY_CAP", DEFAULT_DAILY_CAP))


def candidate_of(identity: Identity) -> Candidate:
    """First and last name: explicit keys if identity.yaml has them, else
    the name split at its first space."""
    first, _, last = identity["name"].partition(" ")
    return Candidate(first_name=identity.data.get("first_name", first), last_name=identity.data.get("last_name", last),
                     email=identity["email"], phone=identity["phone"])


def target_url(app: dict) -> str:
    destination = app.get("destination") or ""
    if app.get("channel") == "email" and destination:
        return f"mailto:{destination}"
    return destination if destination.startswith("http") else app["url"]


def submit_mode(app: dict, submitters: list[Submitter] | None = None) -> tuple[str, bool] | None:
    """(submitter name, trial only) for a candidature (channel, destination,
    url), None if no submitter knows its channel. Said in the notification,
    before the ✅."""
    url = target_url(app)
    submitter = next((s for s in (SUBMITTERS if submitters is None else submitters) if s.can_handle(url)), None)
    if submitter is None:
        return None
    key = mode_key(submitter, url)
    return key, key in trial_only()


@dataclass
class SubmitReport:
    job_id: int
    title: str
    url: str | None = None
    submitter: str | None = None
    mode_key: str | None = None           # submitter, or ats:<site> (SUBMIT_TRIAL_ONLY)
    dry_run: bool = True
    trial: bool = False                   # the trial before the notification
    trial_only: bool = False              # listed in SUBMIT_TRIAL_ONLY: never a real send
    refused: str | None = None            # a gate stopped it: nothing was attempted
    result: SubmissionResult | None = None
    status: str | None = None             # the candidature's status afterwards


def _refuse(conn, report: SubmitReport, reason: str) -> SubmitReport:
    logger.warning("offre %d : soumission refusée, %s", report.job_id, reason)
    record_event(conn, report.job_id, "soumission_refusee", raison=reason)
    report.refused = reason
    return report


def submit_application(job_id: int, *, trial: bool = False, force_dry_run: bool = False,
                       submitters: list[Submitter] | None = None,
                       connect: Callable = connect, applications_dir: Path = APPLICATIONS_DIR,
                       identity: Identity | None = None) -> SubmitReport:
    submitters = SUBMITTERS if submitters is None else submitters
    folder = applications_dir / str(job_id)
    with connect() as conn:
        app = get_application(conn, job_id)
        if app is None:
            raise ValueError(f"aucune candidature pour l'offre {job_id}")
        with conn.cursor(row_factory=dict_row) as cur:
            job = cur.execute("SELECT title, company, url, geography_zone, source FROM jobs WHERE id = %s",
                              (job_id,)).fetchone()
            twin = cur.execute(
                "SELECT job_id FROM applications WHERE dedup_key = %s AND job_id <> %s AND status = 'envoyee' LIMIT 1",
                (app["dedup_key"], job_id)).fetchone()
        report = SubmitReport(job_id=job_id, title=job["title"], trial=trial)
        if trial:
            if app["status"] not in ("en_attente", "validee"):
                return _refuse(conn, report, f"statut {app['status']} : pas d'essai")
        elif app["status"] != "validee":
            return _refuse(conn, report, f"statut {app['status']}, seule une candidature validée est soumise")
        elif not (app["files_hash"] and app["files_hash"] == app["approved_hash"]):
            return _refuse(conn, report, "le dossier a changé depuis la validation")
        on_disk = files_hash(folder / "cv.pdf", folder / "lettre.pdf") if (folder / "cv.pdf").exists() \
            and (folder / "lettre.pdf").exists() else None
        if on_disk != app["files_hash"]:
            return _refuse(conn, report, f"les PDF de {folder} ne sont pas ceux qui ont été validés")
        if twin:
            return _refuse(conn, report, f"candidature déjà envoyée pour ce poste (offre {twin['job_id']})")
        url = target_url({**app, "url": job["url"]})
        submitter = next((s for s in submitters if s.can_handle(url)), None)
        report.url = url
        if submitter is None:
            return _refuse(conn, report, f"aucun soumetteur pour le canal {app['channel']} ({url}) : envoi à la main")
        report.submitter = submitter.name
        report.mode_key = mode_key(submitter, url)
        report.trial_only = report.mode_key in trial_only()
        # No trial filled the form on these files: this run is one (the
        # candidate sees it, then sends with 📨).
        report.dry_run = (trial or force_dry_run or report.trial_only or not trial_passed(app))
        if not report.dry_run and submissions_today(conn) >= daily_cap():
            return _refuse(conn, report, f"plafond de {daily_cap()} envois automatiques atteint aujourd'hui")
        if (not report.dry_run and app["channel"] == "linkedin_easy_apply"
                and submissions_today(conn, "linkedin_easy_apply") >= EASY_APPLY_DAILY_CAP):
            return _refuse(conn, report, f"plafond de {EASY_APPLY_DAILY_CAP} candidatures simplifiées LinkedIn "
                                         "atteint aujourd'hui : /soumettre demain")
        letter_text = (folder / "lettre.txt").read_text(encoding="utf-8")

    identity = identity or load_identity()
    application = SubmissionInput(
        job_id=job_id, url=url, title=job["title"], company=job["company"], cv_pdf=folder / "cv.pdf",
        letter_pdf=folder / "lettre.pdf", letter_text=letter_text, candidate=candidate_of(identity),
        captures_dir=folder / "captures", answers=dict(app.get("answers") or {}),
        zone=job["geography_zone"] or "rhone_alpes", found_on=job["source"])
    logger.info("offre %d : soumetteur %s, %s", job_id, submitter.name,
                "essai avant notification" if trial else "essai" if report.dry_run else "RÉEL")
    try:
        result = submitter.submit(application, report.dry_run)
    except Exception as exc:
        # A submitter classifies its own failures; one that escapes is
        # unknown territory: in real mode the click may have happened.
        logger.exception("offre %d : le soumetteur %s a échoué", job_id, submitter.name)
        result = SubmissionResult("a_completer" if report.dry_run else "incertain",
                                  f"erreur du soumetteur : {type(exc).__name__}: {exc}")
    report.result = result
    logger.info("offre %d : %s (%s)", job_id, result.outcome, result.reason)

    with connect() as conn:
        row = record_submission(conn, job_id, submitter=submitter.name, dry_run=report.dry_run,
                                files_hash=app["files_hash"], result=result.to_trace())
        report.status = row["status"]
    return report


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")
    parser = argparse.ArgumentParser(description="Soumettre une candidature validée (essai par défaut)")
    parser.add_argument("--job-id", type=int, required=True)
    parser.add_argument("--essai", action="store_true", help="forcer un essai même si le soumetteur est en mode réel")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    report = submit_application(args.job_id, force_dry_run=args.essai)
    if report.refused:
        print(f"Refusé : {report.refused}")
        sys.exit(1)
    r = report.result
    print(f"{report.submitter} ({'essai' if report.dry_run else 'réel'}) : {r.outcome} — {r.reason}")
    for f in r.filled:
        print(f"  {f.name} ← {f.source}")
    for c in r.captures:
        print(f"  capture : {c}")
    print(f"Statut : {report.status}")


if __name__ == "__main__":
    main()

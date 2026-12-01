"""Tests for storage/applications.py on a throwaway schema (db_fixture.py):
the statut de candidature transitions, the validation bound to files_hash,
the duplicate key and the SQL invariants (ADR-015)."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg

from storage.testdb import temp_database
from storage.applications import (
    ApplicationConflict, approve, dedup_key, find_duplicate, get_application, ignore, jobs_without_application,
    list_applications, mark_sent, save_failure, save_prepared,
)
from storage.db import Job, connect, save_analysis, set_scoring_summary, upsert_job

failures = 0


def check(label: str, got, expected) -> None:
    global failures
    ok = got == expected
    failures += 0 if ok else 1
    print(f"[{'OK' if ok else 'FAIL'}] {label}: {got!r}" + ("" if ok else f"  (attendu {expected!r})"))


def raises(label: str, fn, exc=ApplicationConflict) -> None:
    try:
        fn()
    except exc as e:
        check(label, True, True)
        return str(e)
    check(label + " (aucune erreur levée)", False, True)


def _job(conn, source_id: str, title: str = "Data Analyst (H/F)", company: str | None = "Acme SA",
         score: int = 88, zone: str = "rhone_alpes") -> int:
    upsert_job(conn, Job(source="hellowork", source_id=source_id, url=f"https://example.test/{source_id}",
                         title=title, company=company, location="Lyon"))
    job_id = conn.execute("SELECT id FROM jobs WHERE source_id = %s", (source_id,)).fetchone()[0]
    set_scoring_summary(conn, job_id, score=score, geography_zone=zone, sector=None, gaps_count=0, uncertain_count=0)
    save_analysis(conn, job_id, matches=[], gaps=[], uncertain_flags=[], analysis_markdown="", orchestrator_trace={},
                  scoring_trace=None, generation_trace=None)
    return job_id


def _prepare(conn, job_id: int, files_hash: str = "h1", title: str = "Data Analyst (H/F)",
             company: str | None = "Acme SA") -> str:
    return save_prepared(conn, job_id, key=dedup_key(company, title, job_id), channel="hellowork",
                         destination=None, ats=None, lang="fr", files_hash=files_hash, cv_html="<p>cv</p>",
                         letter_html="<p>lettre</p>", letter_text="lettre", notif_markdown="# notif",
                         dossier={"headline": "x"}, model="sonnet")


def main() -> None:
    check("clé : marqueur H/F et casse neutralisés", dedup_key("ACME SA", "Data Analyst H/F", 1),
          dedup_key("Acme SA", "data analyst (h/f)", 2))
    check("clé : entreprise anonyme jamais en doublon",
          dedup_key("Cette entreprise souhaite rester anonyme", "Data Analyst", 1)
          == dedup_key("Cette entreprise souhaite rester anonyme", "Data Analyst", 2), False)
    check("clé : entreprise inconnue jamais en doublon", dedup_key(None, "Data Analyst", 1) == dedup_key(None, "Data Analyst", 2),
          False)

    with temp_database() as dsn:
        with connect(dsn) as conn:
            a, b, c = _job(conn, "a"), _job(conn, "b"), _job(conn, "c", title="Data Scientist", score=70)
            d = _job(conn, "d", title="Autre poste", zone="uae_gcc")
            check("éligibles sans dossier (score >= 80, zone, analysée)",
                  jobs_without_application(conn, zones=("rhone_alpes", "suisse_romande"), min_score=80), [a, b])

            check("dossier préparé → en_attente", _prepare(conn, a), "en_attente")
            row = get_application(conn, a)
            check("trace : un événement de préparation", [e["event"] for e in row["trace"]], ["dossier_prepare"])
            check("plus éligible une fois préparée",
                  jobs_without_application(conn, zones=("rhone_alpes",), min_score=80), [b])
            check("même poste sur une autre offre = doublon",
                  find_duplicate(conn, b, dedup_key("Acme SA", "Data Analyst (H/F)", b)), {"job_id": a, "status": "en_attente"})

            raises("validation refusée si le dossier a changé (hash)",
                   lambda: approve(conn, a, via="dashboard", files_hash="autre"))
            raises("validation : canal inconnu", lambda: approve(conn, a, via="verdict", files_hash="h1"), ValueError)
            row = approve(conn, a, via="dashboard", files_hash="h1")
            check("validation → validee, tracée", (row["status"], row["approved_via"], row["approved_hash"]),
                  ("validee", "dashboard", "h1"))
            raises("pas de double validation", lambda: approve(conn, a, via="telegram", files_hash="h1"))

            _prepare(conn, a, files_hash="h2")
            row = get_application(conn, a)
            check("dossier régénéré après validation → validation retirée et tracée",
                  (row["status"], row["approved_at"], row["trace"][-1]["validation_annulee"]),
                  ("en_attente", None, True))
            _prepare(conn, a, files_hash="h2")
            check("régénération sans validation préalable : rien à annuler",
                  get_application(conn, a)["trace"][-1]["validation_annulee"], False)

            check("échec de préparation sans ligne → erreur",
                  save_failure(conn, b, key=dedup_key("Acme SA", "Data Analyst (H/F)", b), error="contrôle",
                               issues=[{"kind": "outil"}], model="sonnet"), "erreur")
            check("une erreur ne compte pas comme doublon",
                  find_duplicate(conn, a, dedup_key("Acme SA", "Data Analyst (H/F)", a)), None)
            approve(conn, a, via="dashboard", files_hash="h2")
            check("échec d'une régénération : la validation reste",
                  save_failure(conn, a, key="k", error="x", issues=[], model="sonnet"), "validee")

            row = ignore(conn, a, via="dashboard")
            check("ignorer retire la validation", (row["status"], row["approved_at"]), ("ignoree", None))
            raises("ignorer deux fois", lambda: ignore(conn, a, via="dashboard"))
            raises("valider une offre sans candidature", lambda: approve(conn, d, via="dashboard", files_hash="x"))

            check("liste jointe à l'offre",
                  sorted((r["job_id"], r["status"], r["title"]) for r in list_applications(conn)),
                  sorted([(a, "ignoree", "Data Analyst (H/F)"), (b, "erreur", "Data Analyst (H/F)")]))

        # Manual send (the candidate applied themself): validated first, and
        # their statement of what proves it.
        with connect(dsn) as conn:
            _prepare(conn, c, title="Data Scientist", company="Gamma")
            sent = lambda **kw: mark_sent(conn, c, via="dashboard", **{"proof_note": "mail de confirmation", **kw})
            raises("envoi manuel refusé avant validation", sent)
            approve(conn, c, via="dashboard", files_hash="h1")
            raises("envoi manuel : preuve vide refusée", lambda: sent(proof_note="  "), ValueError)
            raises("envoi manuel : date future refusée", lambda: sent(submitted_on=date.today() + timedelta(days=2)), ValueError)
            raises("envoi manuel : date antérieure au dossier refusée",
                   lambda: sent(submitted_on=date.today() - timedelta(days=30)), ValueError)
            row = sent(proof_note="Mail de confirmation du recruteur, réf. 123")
            check("envoi manuel → envoyee, preuve déclarée et liée aux fichiers",
                  (row["status"], row["proof"], row["submitted_at"] is not None, row["approved_via"]),
                  ("envoyee", {"mode": "manuel", "declaration": "Mail de confirmation du recruteur, réf. 123",
                               "files_hash": "h1"}, True, "dashboard"))
            check("envoi manuel tracé", (row["trace"][-1]["event"], row["trace"][-1]["statut_precedent"]),
                  ("envoi_manuel", "validee"))
            raises("pas de second envoi", sent)
            raises("une candidature envoyée ne s'ignore plus", lambda: ignore(conn, c, via="dashboard"))

        with connect(dsn) as conn:
            conn.execute("UPDATE applications SET status = 'envoyee', submitted_at = now(), proof = '{}' WHERE job_id = %s",
                         (b,))
            raises("une candidature envoyée n'est jamais remplacée", lambda: _prepare(conn, b))

        for label, sql in [
            ("SQL : validee sans approved_at refusée", "UPDATE applications SET status = 'validee' WHERE job_id = %s"),
            ("SQL : envoyee sans preuve refusée",
             "UPDATE applications SET status = 'envoyee', proof = NULL WHERE job_id = %s"),
            ("SQL : approved_via sans approved_at refusé",
             "UPDATE applications SET approved_via = 'dashboard' WHERE job_id = %s"),
        ]:
            try:
                with connect(dsn) as conn:
                    conn.execute(sql, (a,))
                check(label, "accepté", "refusé")
            except psycopg.errors.CheckViolation:
                check(label, "refusé", "refusé")

        with connect(dsn) as conn:
            conn.execute("DELETE FROM jobs WHERE id = %s", (a,))
            check("suppression de l'offre → candidature supprimée", get_application(conn, a), None)

    print(f"{'Tous les' if not failures else failures} cas {'passés' if not failures else 'en échec'}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

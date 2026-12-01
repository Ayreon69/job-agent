"""Tests for the API's two views of the data (api/main.py): the public one
(offers, scores, counts) and the owner's (verdicts, analyses), on a
throwaway schema (db_fixture.py) with FastAPI's in-process TestClient.

API_MODE=readonly: the embedding model is never loaded, as on the deployed
dashboard. Not pytest: standalone script like the other tests.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from storage.testdb import temp_database
from storage import db
from storage.applications import save_prepared
from storage.db import Job, archive_jobs, connect, save_analysis, upsert_job

TOKEN = "jeton-de-test"
OWNER = {"Authorization": f"Bearer {TOKEN}"}


def check(label: str, got, expected) -> int:
    ok = got == expected
    print(f"[{'OK' if ok else 'FAIL'}] {label}: {got!r}" + ("" if ok else f"  (attendu {expected!r})"))
    return 0 if ok else 1


def _seed(dsn: str) -> int:
    with connect(dsn) as conn:
        upsert_job(conn, Job(source="jobup", source_id="uuid-1", url="https://example.test/1", title="Data Scientist",
                             location="Genève", description="Texte de l'offre"))
        job_id = conn.execute("SELECT id FROM jobs").fetchone()[0]
        conn.execute("UPDATE jobs SET status = 'analyse', score = 77, gaps_count = 1 WHERE id = %s", (job_id,))
        save_analysis(conn, job_id, matches=[{"skill": "SQL", "matched_chunk_summary": "ECA"}],
                      gaps=[{"skill": "Spark", "note": "absent du profil"}], uncertain_flags=[],
                      analysis_markdown="## Résumé du matching", orchestrator_trace={"decisions": []},
                      scoring_trace=None, generation_trace=None)
    return job_id


def main() -> None:
    failures = 0
    with temp_database() as dsn:
        os.environ.update(DATABASE_URL=dsn, OWNER_TOKEN=TOKEN, API_MODE="readonly")
        from fastapi.testclient import TestClient

        from api.main import app

        job_id = _seed(dsn)
        with TestClient(app) as client:
            listing = client.get("/offers").json()
            failures += check("liste : score et date ISO UTC", (listing[0]["score"], listing[0]["first_seen_at"][-1]), (77, "Z"))

            public = client.get(f"/offers/{job_id}").json()
            failures += check("détail public : compteurs oui, analyse non",
                              (public["gaps_count"], public["gaps"], public["analysis_markdown"], public["description"]),
                              (1, [], None, "Texte de l'offre"))
            wrong = client.get(f"/offers/{job_id}", headers={"Authorization": "Bearer mauvais"}).json()
            failures += check("détail avec un mauvais jeton : vue publique", wrong["gaps"], [])

            owned = client.get(f"/offers/{job_id}", headers=OWNER)
            failures += check("détail propriétaire : écarts et analyse rédigée",
                              (owned.json()["gaps"][0]["skill"], owned.json()["analysis_markdown"]), ("Spark", "## Résumé du matching"))
            failures += check("détail propriétaire : jamais en cache partagé", owned.headers.get("cache-control"), "private, no-store")

            failures += check("GET /owner sans jeton", client.get("/owner").json(), {"owner": False})
            failures += check("GET /owner avec le jeton", client.get("/owner", headers=OWNER).json(), {"owner": True})

            with connect(dsn) as conn:
                conn.execute("UPDATE jobs SET interest_prob = 0.75 WHERE id = %s", (job_id,))
            bad_token = {"Authorization": "Bearer mauvais"}
            failures += check("interest_prob : masquée au visiteur, liste et détail, même avec un mauvais jeton",
                              (client.get("/offers").json()[0]["interest_prob"],
                               client.get(f"/offers/{job_id}").json()["interest_prob"],
                               client.get("/offers", headers=bad_token).json()[0]["interest_prob"]), (None, None, None))
            failures += check("interest_prob : servie au propriétaire, liste et détail",
                              (client.get("/offers", headers=OWNER).json()[0]["interest_prob"],
                               client.get(f"/offers/{job_id}", headers=OWNER).json()["interest_prob"]), (0.75, 0.75))

            verdict = {"verdict": "interessante"}
            failures += check("verdict sans jeton : 401", client.post(f"/offers/{job_id}/verdict", json=verdict).status_code, 401)
            failures += check("verdict avec le jeton : 200", client.post(f"/offers/{job_id}/verdict", json=verdict, headers=OWNER).status_code, 200)
            with connect(dsn) as conn:
                stored = conn.execute("SELECT user_verdict FROM jobs WHERE id = %s", (job_id,)).fetchone()[0]
            failures += check("verdict enregistré en base", stored, "interessante")

            # The verdict is the owner's: a visitor never reads it.
            public_list = client.get("/offers")
            failures += check("liste publique : verdict masqué, réponse marquée Vary: Authorization",
                              (public_list.json()[0]["user_verdict"], public_list.headers.get("vary")), (None, "Authorization"))
            failures += check("détail public : verdict masqué", client.get(f"/offers/{job_id}").json()["user_verdict"], None)
            owned_list = client.get("/offers", headers=OWNER)
            failures += check("liste propriétaire : verdict visible, jamais en cache partagé",
                              (owned_list.json()[0]["user_verdict"], owned_list.headers.get("cache-control")),
                              ("interessante", "private, no-store"))
            failures += check("détail propriétaire : verdict visible",
                              client.get(f"/offers/{job_id}", headers=OWNER).json()["user_verdict"], "interessante")
            failures += check("verdict invalide : 422",
                              client.post(f"/offers/{job_id}/verdict", json={"verdict": "bof"}, headers=OWNER).status_code, 422)
            failures += check("verdict sur une offre inconnue : 404",
                              client.post("/offers/999999/verdict", json=verdict, headers=OWNER).status_code, 404)

            failures += check("/analyze sans jeton : 401", client.post("/analyze", json={"offer_id": job_id}).status_code, 401)
            failures += check("/analyze en lecture seule, même propriétaire : 503",
                              client.post("/analyze", json={"offer_id": job_id}, headers=OWNER).status_code, 503)

            failures += check("santé : base accessible", client.get("/health").json()["checks"]["database_accessible"], True)

            failures += check("compression : une réponse de plus de 1 Ko part en gzip",
                              client.get("/static/app.css").headers.get("content-encoding"), "gzip")
            # Every request above went through the pool opened by the app's
            # lifespan: one connection made, then reused.
            failures += check("pool : une seule connexion ouverte pour toutes les requêtes",
                              db._pool.get_stats().get("connections_num"), 1)

            # Candidatures (ADR-015): personal, owner only; validation bound
            # to the files shown.
            with connect(dsn) as conn:
                save_prepared(conn, job_id, key="acme|data scientist", channel="jobup", destination=None, ats=None,
                              lang="fr", files_hash="h1", cv_html="<p>CV</p><script>alert(1)</script>",
                              letter_html="<p>Lettre</p>", letter_text="Lettre", notif_markdown="# Notif",
                              dossier={}, model="sonnet")
            failures += check("candidatures sans jeton : 401 (liste, détail, CV, validation)",
                              [client.get("/applications").status_code,
                               client.get(f"/applications/{job_id}").status_code,
                               client.get(f"/applications/{job_id}/cv.html").status_code,
                               client.post(f"/applications/{job_id}/approve", json={"files_hash": "h1"}).status_code],
                              [401, 401, 401, 401])
            apps_list = client.get("/applications", headers=OWNER)
            failures += check("liste des candidatures : statut, canal, jamais en cache",
                              (apps_list.json()[0]["status"], apps_list.json()[0]["channel"],
                               apps_list.headers.get("cache-control")), ("en_attente", "jobup", "private, no-store"))
            detail = client.get(f"/applications/{job_id}", headers=OWNER).json()
            failures += check("détail : notif, lettre, trace", (detail["notif_markdown"], detail["letter_text"],
                              [e["event"] for e in detail["trace"]]), ("# Notif", "Lettre", ["dossier_prepare"]))
            cv = client.get(f"/applications/{job_id}/cv.html", headers=OWNER)
            failures += check("CV servi en HTML, CSP sans script", (cv.text.startswith("<p>CV</p>"),
                              "default-src 'none'" in cv.headers.get("content-security-policy", ""),
                              "script-src" in cv.headers.get("content-security-policy", "")), (True, True, False))
            failures += check("document inconnu ou offre sans candidature : 404",
                              (client.get(f"/applications/{job_id}/passeport.html", headers=OWNER).status_code,
                               client.get("/applications/999999", headers=OWNER).status_code), (404, 404))
            failures += check("valider un dossier qui a changé : 409",
                              client.post(f"/applications/{job_id}/approve", json={"files_hash": "ancien"},
                                          headers=OWNER).status_code, 409)
            approved = client.post(f"/applications/{job_id}/approve", json={"files_hash": "h1"}, headers=OWNER)
            failures += check("Postuler : validee via le dashboard",
                              (approved.status_code, approved.json()["status"], approved.json()["approved_via"]),
                              (200, "validee", "dashboard"))
            failures += check("valider deux fois : 409",
                              client.post(f"/applications/{job_id}/approve", json={"files_hash": "h1"},
                                          headers=OWNER).status_code, 409)
            ignored = client.post(f"/applications/{job_id}/ignore", headers=OWNER)
            failures += check("Ignorer retire la validation",
                              (ignored.json()["status"], ignored.json()["approved_at"]), ("ignoree", None))
            # « Marquer comme envoyée »: the owner applied themself.
            with connect(dsn) as conn:
                save_prepared(conn, job_id, key="acme|data scientist", channel="jobup", destination=None, ats=None,
                              lang="fr", files_hash="h2", cv_html="<p>CV</p>", letter_html="<p>Lettre</p>",
                              letter_text="Lettre", notif_markdown="# Notif", dossier={}, model="sonnet")
            proof = {"proof_note": "Mail de confirmation du recruteur"}
            failures += check("envoi manuel : 401 sans jeton, 409 avant validation",
                              (client.post(f"/applications/{job_id}/sent", json=proof).status_code,
                               client.post(f"/applications/{job_id}/sent", json=proof, headers=OWNER).status_code),
                              (401, 409))
            client.post(f"/applications/{job_id}/approve", json={"files_hash": "h2"}, headers=OWNER)
            failures += check("envoi manuel : preuve trop courte ou date future → 422",
                              (client.post(f"/applications/{job_id}/sent", json={"proof_note": "ok"}, headers=OWNER).status_code,
                               client.post(f"/applications/{job_id}/sent", json={**proof, "submitted_on": "2999-01-01"},
                                           headers=OWNER).status_code), (422, 422))
            sent = client.post(f"/applications/{job_id}/sent", json=proof, headers=OWNER)
            failures += check("Marquer comme envoyée : envoyee, date d'envoi",
                              (sent.status_code, sent.json()["status"], sent.json()["submitted_at"] is not None),
                              (200, "envoyee", True))
            failures += check("détail : preuve déclarée",
                              client.get(f"/applications/{job_id}", headers=OWNER).json()["proof"]["declaration"],
                              "Mail de confirmation du recruteur")
            failures += check("envoyée : ni second envoi ni Ignorer (409)",
                              (client.post(f"/applications/{job_id}/sent", json=proof, headers=OWNER).status_code,
                               client.post(f"/applications/{job_id}/ignore", headers=OWNER).status_code), (409, 409))
            failures += check("candidature absente de la liste publique des offres",
                              "status_candidature" in client.get("/offers").json()[0], False)

            with connect(dsn) as conn:
                archive_jobs(conn, [job_id])
            failures += check("offre archivée : absente de la liste, détail toujours servi",
                              (client.get("/offers").json(), client.get(f"/offers/{job_id}").status_code), ([], 200))

            os.environ["OWNER_TOKEN"] = ""
            failures += check("aucun OWNER_TOKEN configuré : personne n'est propriétaire",
                              client.post(f"/offers/{job_id}/verdict", json=verdict, headers={"Authorization": "Bearer "}).status_code, 401)

    failures += check("pool fermé à l'arrêt de l'application", db._pool, None)

    total = 41
    print(f"\n{total - failures}/{total} cas passés")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""The `applications` table: one candidature per offer (ADR-015).

Every change of statut de candidature goes through a function here, and each
one appends an event to `trace`, so what happened in the candidate's name can
be read back later. The transitions:

    (none) ──prepare──▶ en_attente ──approve──▶ validee ──submitter──▶ envoyee (proof: confirmation + capture)
                │                                   │         └──────▶ a_completer (blocked, or send uncertain)
                └─fail─▶ erreur                     └──mark_sent──▶ envoyee (proof: the candidate's statement)
    validee ──submitter in dry_run──▶ validee (trace only)
    en_attente / validee / a_completer / erreur ──ignore──▶ ignoree

  - approve() only accepts the files_hash of the dossier the person saw: a
    dossier regenerated meanwhile is not validated by a click on the old one.
  - Preparing again a validated dossier drops the validation (back to
    en_attente, ADR-015 « un fichier régénéré après validation demande une
    nouvelle validation »).
  - An application already envoyee is never overwritten.

The SQL constraints (storage/db.py) hold the same invariants: no validee
without approved_at, no envoyee without a proof.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from storage.db import APPROVAL_CHANNELS

# A company name that says « unknown »: two such offers are not the same
# employer, so they never count as duplicates of each other.
_ANONYMOUS = ("cette entreprise souhaite rester anonyme", "confidentiel", "confidential", "entreprise confidentielle")

IGNORABLE = ("brouillon", "en_attente", "validee", "a_completer", "erreur")
REPREPARABLE = ("brouillon", "en_attente", "validee", "a_completer", "erreur", "ignoree")


class ApplicationConflict(RuntimeError):
    """The requested transition does not fit the current state (HTTP 409)."""


def _event(name: str, **fields: Any) -> Jsonb:
    return Jsonb([{"at": datetime.now(timezone.utc).isoformat(), "event": name, **fields}])


def dedup_key(company: str | None, title: str, job_id: int) -> str:
    """« company|title », normalized like the cross-source twin check. An
    unknown company gets a key of its own: it cannot prove a duplicate.

    Imported here: scraper.jobup loads Playwright, which the API (that
    imports this module but never calls this function) must not (ADR-008)."""
    from scraper.cross_source import company_key
    from scraper.jobup import normalize_title

    key = company_key(company)
    if not key or any(key.startswith(a) for a in _ANONYMOUS):
        return f"?{job_id}|{normalize_title(title)}"
    return f"{key}|{normalize_title(title)}"


def get_application(conn: psycopg.Connection, job_id: int) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT * FROM applications WHERE job_id = %s", (job_id,)).fetchone()


def find_duplicate(conn: psycopg.Connection, job_id: int, key: str) -> dict | None:
    """Another live candidature for the same post (erreur and ignoree don't
    count: nothing was sent)."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT job_id, status FROM applications WHERE dedup_key = %s AND job_id <> %s "
            "AND status NOT IN ('erreur', 'ignoree') ORDER BY job_id LIMIT 1",
            (key, job_id),
        ).fetchone()


def save_prepared(
    conn: psycopg.Connection,
    job_id: int,
    *,
    key: str,
    channel: str | None,
    destination: str | None,
    ats: str | None,
    lang: str,
    files_hash: str,
    cv_html: str,
    letter_html: str,
    letter_text: str,
    notif_markdown: str,
    dossier: dict,
    model: str,
) -> str:
    """Store a freshly prepared dossier; returns the resulting status
    (always en_attente). Raises ApplicationConflict for an envoyee one."""
    current = get_application(conn, job_id)
    if current is not None and current["status"] not in REPREPARABLE:
        raise ApplicationConflict(f"candidature {job_id} déjà {current['status']} : dossier non remplacé")
    # Any regeneration drops a validation: it was given to the files shown,
    # and a new generation is a new dossier (its PDF bytes always differ).
    dropped = current is not None and current["approved_at"] is not None
    conn.execute(
        """
        INSERT INTO applications
            (job_id, status, dedup_key, channel, destination, ats, lang, files_hash, cv_html, letter_html,
             letter_text, notif_markdown, dossier, prepared_at, trace)
        VALUES (%(job_id)s, 'en_attente', %(key)s, %(channel)s, %(destination)s, %(ats)s, %(lang)s, %(hash)s,
                %(cv)s, %(letter)s, %(text)s, %(notif)s, %(dossier)s, now(), %(event)s)
        ON CONFLICT (job_id) DO UPDATE SET
            status = 'en_attente', dedup_key = EXCLUDED.dedup_key, channel = EXCLUDED.channel,
            destination = EXCLUDED.destination, ats = EXCLUDED.ats, lang = EXCLUDED.lang,
            files_hash = EXCLUDED.files_hash, cv_html = EXCLUDED.cv_html, letter_html = EXCLUDED.letter_html,
            letter_text = EXCLUDED.letter_text, notif_markdown = EXCLUDED.notif_markdown,
            dossier = EXCLUDED.dossier, prepared_at = now(), notes = NULL,
            approved_at = NULL, approved_via = NULL, approved_hash = NULL,
            trace = applications.trace || EXCLUDED.trace, updated_at = now()
        """,
        {"job_id": job_id, "key": key, "channel": channel, "destination": destination, "ats": ats, "lang": lang,
         "hash": files_hash, "cv": cv_html, "letter": letter_html, "text": letter_text, "notif": notif_markdown,
         "dossier": Jsonb(dossier),
         "event": _event("dossier_prepare", files_hash=files_hash, model=model, validation_annulee=dropped)},
    )
    return "en_attente"


def save_failure(conn: psycopg.Connection, job_id: int, *, key: str, error: str, issues: list[dict],
                 model: str) -> str:
    """Record a failed preparation. A validated or further application keeps
    its state: a failed regeneration does not undo what was decided."""
    current = get_application(conn, job_id)
    event = _event("dossier_echec", error=error, issues=issues, model=model)
    if current is not None and current["status"] not in ("brouillon", "en_attente", "erreur"):
        conn.execute("UPDATE applications SET trace = trace || %s, updated_at = now() WHERE job_id = %s",
                     (event, job_id))
        return current["status"]
    conn.execute(
        """
        INSERT INTO applications (job_id, status, dedup_key, notes, trace)
        VALUES (%s, 'erreur', %s, %s, %s)
        ON CONFLICT (job_id) DO UPDATE SET status = 'erreur', notes = EXCLUDED.notes,
            trace = applications.trace || EXCLUDED.trace, updated_at = now()
        """,
        (job_id, key, error, event),
    )
    return "erreur"


def approve(conn: psycopg.Connection, job_id: int, *, via: str, files_hash: str) -> dict:
    """The human gesture (ADR-015): en_attente → validee, only for the
    dossier the person was shown (same files_hash)."""
    if via not in APPROVAL_CHANNELS:
        raise ValueError(f"validation inconnue {via!r}, attendu {APPROVAL_CHANNELS}")
    current = get_application(conn, job_id)
    if current is None:
        raise ApplicationConflict(f"aucune candidature pour l'offre {job_id}")
    if current["status"] != "en_attente":
        raise ApplicationConflict(f"candidature {job_id} au statut {current['status']}, pas en_attente")
    if current["files_hash"] != files_hash:
        raise ApplicationConflict("le dossier a changé depuis son affichage : le recharger avant de valider")
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "UPDATE applications SET status = 'validee', approved_at = now(), approved_via = %s, approved_hash = %s, "
            "trace = trace || %s, updated_at = now() WHERE job_id = %s RETURNING *",
            (via, files_hash, _event("validation", via=via, files_hash=files_hash), job_id),
        ).fetchone()


def ignore(conn: psycopg.Connection, job_id: int, *, via: str) -> dict:
    """The candidate declines (❌, « Ignorer »). Also withdraws a validation
    that has not been acted on yet."""
    current = get_application(conn, job_id)
    if current is None:
        raise ApplicationConflict(f"aucune candidature pour l'offre {job_id}")
    if current["status"] not in IGNORABLE:
        raise ApplicationConflict(f"candidature {job_id} au statut {current['status']} : ne peut plus être ignorée")
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "UPDATE applications SET status = 'ignoree', approved_at = NULL, approved_via = NULL, "
            "approved_hash = NULL, trace = trace || %s, updated_at = now() WHERE job_id = %s RETURNING *",
            (_event("ignoree", via=via, statut_precedent=current["status"]), job_id),
        ).fetchone()


SENDABLE = ("validee", "a_completer")
# The candidate's calendar (Lyon, Geneva): "today" is their day, not UTC's.
CANDIDATE_TZ = ZoneInfo("Europe/Paris")


def mark_sent(conn: psycopg.Connection, job_id: int, *, via: str, proof_note: str,
              submitted_on: date | None = None) -> dict:
    """The candidate sent the dossier themself (validee, or a_completer once a
    submitter stopped) and says what proves it: confirmation e-mail,
    reference... That statement is the proof of a manual send; a submitter's
    proof (phase 4) will carry its capture instead.

    submitted_on: the day it was sent, if not today; never in the future nor
    before the dossier was prepared."""
    note = proof_note.strip()
    if len(note) < 5:
        raise ValueError("preuve vide : dire ce qui prouve l'envoi (mail de confirmation, référence…)")
    current = get_application(conn, job_id)
    if current is None:
        raise ApplicationConflict(f"aucune candidature pour l'offre {job_id}")
    if current["status"] not in SENDABLE:
        raise ApplicationConflict(f"candidature {job_id} au statut {current['status']} : "
                                  "seule une candidature validée ou à compléter peut être marquée envoyée")
    today = datetime.now(CANDIDATE_TZ).date()
    if submitted_on is not None:
        if submitted_on > today:
            raise ValueError(f"date d'envoi {submitted_on} dans le futur")
        prepared_on = current["prepared_at"].astimezone(CANDIDATE_TZ).date() if current["prepared_at"] else None
        if prepared_on is not None and submitted_on < prepared_on:
            raise ValueError(f"date d'envoi {submitted_on} antérieure au dossier ({prepared_on})")
    # A past day is stored at noon UTC: the day is what matters, not the hour.
    sent_at = (datetime.now(timezone.utc) if submitted_on in (None, today)
               else datetime.combine(submitted_on, time(12), tzinfo=timezone.utc))
    proof = {"mode": "manuel", "declaration": note, "files_hash": current["files_hash"]}
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "UPDATE applications SET status = 'envoyee', submitted_at = %s, proof = %s, "
            "trace = trace || %s, updated_at = now() WHERE job_id = %s RETURNING *",
            (sent_at, Jsonb(proof), _event("envoi_manuel", via=via, statut_precedent=current["status"],
                                           envoye_le=sent_at.isoformat()), job_id),
        ).fetchone()


def record_submission(conn: psycopg.Connection, job_id: int, *, submitter: str, dry_run: bool,
                      files_hash: str, result: dict) -> dict:
    """What a submitter did with a validated dossier (apply/submit/run.py).
    `result` is SubmissionResult.to_trace(): fields seen, values typed and
    their source, captures, proof. A dry_run never changes the status.

    Only the validated files may be submitted: the dossier must still be the
    one approved (approved_hash), else nothing is recorded as sent."""
    current = get_application(conn, job_id)
    if current is None:
        raise ApplicationConflict(f"aucune candidature pour l'offre {job_id}")
    if current["status"] == "en_attente" and dry_run:
        # The trial before the notification (session 32): the files are the
        # ones the notification will show.
        if current["files_hash"] != files_hash:
            raise ApplicationConflict("les fichiers essayés ne sont plus ceux du dossier")
    elif current["status"] != "validee":
        raise ApplicationConflict(f"candidature {job_id} au statut {current['status']}, pas validee")
    elif not (current["files_hash"] == current["approved_hash"] == files_hash):
        raise ApplicationConflict("les fichiers soumis ne sont pas ceux qui ont été validés")
    outcome = result["outcome"]
    fields = {"soumetteur": submitter, "mode": "essai" if dry_run else "reel", "files_hash": files_hash, **result}
    with conn.cursor(row_factory=dict_row) as cur:
        if outcome == "questions":
            # Nothing sent: still validee, the answers resume the run.
            return cur.execute(
                "UPDATE applications SET notes = %s, trace = trace || %s, updated_at = now() WHERE job_id = %s "
                "RETURNING *", (result["reason"], _event("questions_posees", **fields), job_id)).fetchone()
        if dry_run and outcome != "incertain":
            # A trial that may have sent (« incertain ») is recorded like a
            # real one: never left validee, never retried.
            return cur.execute(
                "UPDATE applications SET trace = trace || %s, updated_at = now() WHERE job_id = %s RETURNING *",
                (_event("essai_soumission", **fields), job_id)).fetchone()
        if outcome == "envoyee":
            proof = result.get("proof") or {}
            if not (proof.get("confirmation") and proof.get("capture")):
                raise ValueError("envoyee exige une preuve : page de confirmation détectée et capture")
            return cur.execute(
                "UPDATE applications SET status = 'envoyee', submitted_at = now(), proof = %s, notes = NULL, "
                "trace = trace || %s, updated_at = now() WHERE job_id = %s RETURNING *",
                (Jsonb({"mode": "soumetteur", "soumetteur": submitter, "files_hash": files_hash, **proof}),
                 _event("envoi_soumetteur", **fields), job_id)).fetchone()
        if outcome in ("a_completer", "incertain"):
            note = ("Envoi incertain, vérifier avant toute action : " if outcome == "incertain" else "") + result["reason"]
            return cur.execute(
                "UPDATE applications SET status = 'a_completer', notes = %s, trace = trace || %s, updated_at = now() "
                "WHERE job_id = %s RETURNING *",
                (note, _event("soumission_" + outcome, **fields), job_id)).fetchone()
    raise ValueError(f"issue de soumission inattendue en mode réel : {outcome!r}")


SUBMISSION_EVENTS = ("questions_posees", "essai_soumission", "envoi_soumetteur", "soumission_a_completer",
                     "soumission_incertain")


def _last_submission(app: dict) -> dict | None:
    return next((e for e in reversed(app.get("trace") or []) if e.get("event") in SUBMISSION_EVENTS), None)


def last_trial(app: dict) -> dict | None:
    """The last trial of the dossier's current files (an essai_soumission or
    questions_posees event in mode essai), None if none ran on them."""
    return next((e for e in reversed(app.get("trace") or [])
                 if e.get("event") in ("essai_soumission", "questions_posees") and e.get("mode") == "essai"
                 and e.get("files_hash") == app.get("files_hash")), None)


def trial_passed(app: dict) -> bool:
    """A trial filled the form up to its sending button, on the files that
    are now the validated ones: the condition for a real send (ADR-015,
    session 32: the candidate validated knowing what will be submitted)."""
    trial = last_trial(app)
    return bool(trial and trial["event"] == "essai_soumission" and trial.get("outcome") == "essai"
                and app.get("approved_hash") in (None, app.get("files_hash")))


def pending_questions(app: dict) -> list[dict]:
    """The questions of the last stop on questions ([{question, options}]),
    an empty list if the last submission did not stop on questions."""
    last = _last_submission(app)
    return list(last.get("questions") or []) if last and last["event"] == "questions_posees" else []


def retry_blocker(app: dict) -> str | None:
    """Why this candidature cannot be resubmitted; None if it can. Only a
    submitter's stop BEFORE the final click, in real mode, on the files
    still validated: never after an uncertain send (it may have left),
    never when the submitter excluded it (the site already shows it sent)."""
    if app["status"] != "a_completer":
        return f"statut {app['status']} : seule une candidature à compléter se resoumet"
    last = _last_submission(app)
    if last is None or last["event"] == "soumission_incertain":
        return ("envoi incertain : jamais resoumis, vérifier sur le site" if last
                else "pas laissée à compléter par un soumetteur")
    if last["event"] != "soumission_a_completer":
        return "pas laissée à compléter par un soumetteur"
    if last.get("retryable") is False:
        return f"exclue par le soumetteur : {last.get('reason')}"
    if not (app["files_hash"] and app["files_hash"] == app["approved_hash"] == last.get("files_hash")):
        return "le dossier a changé depuis la validation"
    return None


def reopen_for_retry(conn: psycopg.Connection, job_id: int, *, via: str) -> dict:
    """Back to validee for a new submitter run, on the candidate's explicit
    gesture (🔁 or /soumettre), traced as `resoumission`. The validated files
    are unchanged (retry_blocker checks it): the original validation holds."""
    current = get_application(conn, job_id)
    if current is None:
        raise ApplicationConflict(f"aucune candidature pour l'offre {job_id}")
    if (why := retry_blocker(current)) is not None:
        raise ApplicationConflict(f"candidature {job_id} non resoumissible : {why}")
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            "UPDATE applications SET status = 'validee', notes = NULL, trace = trace || %s, updated_at = now() "
            "WHERE job_id = %s AND status = 'a_completer' RETURNING *",
            (_event("resoumission", via=via, raison_precedente=current["notes"]), job_id)).fetchone()
    if row is None:
        raise ApplicationConflict(f"candidature {job_id} modifiée entre-temps")
    return row


def save_answer(conn: psycopg.Connection, job_id: int, *, key: str, question: str, answer: str, via: str) -> dict:
    """The candidate's answer to a question a submitter asked (rule 8),
    kept in applications.answers ({key: answer}) and traced."""
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            "UPDATE applications SET answers = answers || %s, trace = trace || %s, updated_at = now() "
            "WHERE job_id = %s RETURNING *",
            (Jsonb({key: answer}), _event("reponse_candidat", via=via, question=question, reponse=answer), job_id),
        ).fetchone()
    if row is None:
        raise ApplicationConflict(f"aucune candidature pour l'offre {job_id}")
    return row


def submissions_today(conn: psycopg.Connection, channel: str | None = None) -> int:
    """Candidatures sent by a submitter today (the candidate's day): the
    daily cap counts these, not the ones the candidate sent by hand.
    `channel`: only that channel (LinkedIn Easy Apply has its own cap)."""
    start = datetime.combine(datetime.now(CANDIDATE_TZ).date(), time(0), tzinfo=CANDIDATE_TZ)
    return conn.execute(
        "SELECT count(*) FROM applications WHERE status = 'envoyee' AND proof->>'mode' = 'soumetteur' "
        "AND submitted_at >= %s AND submitted_at < %s AND (%s::text IS NULL OR channel = %s)",
        (start, start + timedelta(days=1), channel, channel)).fetchone()[0]


def record_event(conn: psycopg.Connection, job_id: int, name: str, **fields: Any) -> None:
    """Append an event that changes no status (a notification sent...)."""
    conn.execute("UPDATE applications SET trace = trace || %s, updated_at = now() WHERE job_id = %s",
                 (_event(name, **fields), job_id))


def to_notify(conn: psycopg.Connection) -> list[dict]:
    """en_attente dossiers not yet sent to Telegram in their current version:
    a regenerated dossier (new files_hash) is notified again. With what the
    message shows: the offer, its strengths and gaps."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            SELECT a.job_id, a.files_hash, a.channel, a.destination, a.ats, a.dossier, a.notes, a.trace, a.answers,
                   j.title, j.company, j.location, j.url, j.score, j.geography_zone,
                   an.matches, an.gaps
            FROM applications a JOIN jobs j ON j.id = a.job_id LEFT JOIN analyses an ON an.job_id = a.job_id
            WHERE a.status = 'en_attente' AND a.files_hash IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(a.trace) e
                              WHERE e->>'event' = 'notif_telegram' AND e->>'files_hash' = a.files_hash)
            ORDER BY j.score DESC NULLS LAST, a.job_id
            """
        ).fetchall()


def counts_by_status(conn: psycopg.Connection) -> dict[str, int]:
    """For the daily recap: candidatures per statut, plus recruiter answers
    received and follow-ups planned."""
    rows = conn.execute("SELECT status, count(*) FROM applications GROUP BY status").fetchall()
    counts = {status: n for status, n in rows}
    counts["reponses"] = conn.execute("SELECT count(*) FROM applications WHERE response <> 'aucune'").fetchone()[0]
    counts["relances"] = conn.execute(
        "SELECT count(*) FROM applications WHERE followup_at IS NOT NULL AND followup_at > now() "
        "AND status = 'envoyee' AND response = 'aucune'").fetchone()[0]
    # "Today" is the candidate's day; its bounds computed here, not in SQL
    # (the time zone database of a server is not guaranteed).
    start = datetime.combine(datetime.now(CANDIDATE_TZ).date(), time(0), tzinfo=CANDIDATE_TZ)
    counts["envoyees_jour"] = conn.execute(
        "SELECT count(*) FROM applications WHERE status = 'envoyee' AND submitted_at >= %s AND submitted_at < %s",
        (start, start + timedelta(days=1))).fetchone()[0]
    return counts


LIST_COLUMNS = (
    "a.job_id, a.status, a.channel, a.destination, a.ats, a.lang, a.files_hash, a.prepared_at, a.approved_at, "
    "a.approved_via, a.submitted_at, a.response, a.notes, a.updated_at, j.title, j.company, j.location, j.url, "
    "j.score, j.geography_zone, j.source, j.archived_at"
)


def list_applications(conn: psycopg.Connection) -> list[dict]:
    """Every candidature with its offer, most recently changed first."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            f"SELECT {LIST_COLUMNS} FROM applications a JOIN jobs j ON j.id = a.job_id ORDER BY a.updated_at DESC"
        ).fetchall()


def jobs_without_application(conn: psycopg.Connection, *, zones: tuple[str, ...], min_score: int) -> list[int]:
    """Offers eligible for a dossier that have none yet (apply.prepare --pending)."""
    rows = conn.execute(
        """
        SELECT j.id FROM jobs j JOIN analyses an ON an.job_id = j.id
        LEFT JOIN applications a ON a.job_id = j.id
        WHERE a.job_id IS NULL AND j.archived_at IS NULL AND j.score >= %s AND j.geography_zone = ANY(%s)
          AND j.user_verdict IS DISTINCT FROM 'pas_interessante'
        ORDER BY j.score DESC, j.scraped_at DESC
        """,
        (min_score, list(zones)),
    ).fetchall()
    return [r[0] for r in rows]

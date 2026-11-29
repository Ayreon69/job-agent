"""apply/submit offline: the gates before a submitter runs, what a run
records (dry_run changes no status, envoyee needs a proof, an uncertain send
is never retried), the daily cap, and the bot handing a ✅ to the submitter.
Submitters are fakes; the database is a throwaway schema."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db_fixture import temp_database
from apply.identity import Identity
from apply.submit.base import FieldFill, SubmissionInput, SubmissionResult
from apply.submit.run import candidate_of, submit_application, submit_mode, target_url
from bot import messages
from bot.core import Bot
from storage.applications import (
    ApplicationConflict, approve, get_application, record_submission, save_prepared, submissions_today,
)
from storage.db import Job, connect, save_analysis, set_scoring_summary, upsert_job

OWNER = 111
failures = 0
IDENTITY = Identity({"name": "Camille Exemple", "email": "camille@example.test", "phone": "+33 6 00 00 00 00"})


def check(label: str, got, expected) -> None:
    global failures
    ok = got == expected
    failures += 0 if ok else 1
    print(f"[{'OK' if ok else 'FAIL'}] {label}: {got!r}" + ("" if ok else f"  (attendu {expected!r})"))


def raises(label: str, fn, exc=ApplicationConflict) -> None:
    try:
        fn()
    except exc:
        check(label, True, True)
        return
    check(label + " (aucune erreur levée)", False, True)


class FakeSubmitter:
    """Records what it was given; answers what the test says."""
    name = "faux"

    def __init__(self, outcome: str = "essai", proof: dict | None = None) -> None:
        self.outcome, self.proof = outcome, proof
        self.calls: list[tuple[SubmissionInput, bool]] = []

    def can_handle(self, url: str) -> bool:
        return url.startswith("https://faux.test/")

    def submit(self, application: SubmissionInput, dry_run: bool) -> SubmissionResult:
        self.calls.append((application, dry_run))
        application.captures_dir.mkdir(parents=True, exist_ok=True)
        capture = application.captures_dir / "1-avant.png"
        capture.write_bytes(b"png")
        outcome = "essai" if dry_run and self.outcome == "envoyee" else self.outcome
        return SubmissionResult(outcome, "raison du faux", fields_seen=["Email"],
                                filled=[FieldFill("Email", application.candidate.email, "profil:email")],
                                captures=[capture], proof=self.proof, question=None)


def _job(conn, sid: str, title: str, company: str = "Acme") -> int:
    upsert_job(conn, Job(source="hellowork", source_id=sid, url=f"https://faux.test/{sid}", title=title,
                         company=company, location="Lyon"))
    job_id = conn.execute("SELECT id FROM jobs WHERE source_id = %s", (sid,)).fetchone()[0]
    set_scoring_summary(conn, job_id, score=88, geography_zone="rhone_alpes", sector=None, gaps_count=0,
                        uncertain_count=0)
    save_analysis(conn, job_id, matches=[], gaps=[], uncertain_flags=[], analysis_markdown="",
                  orchestrator_trace={}, scoring_trace=None, generation_trace=None)
    return job_id


def _validated(conn, folder: Path, job_id: int, key: str | None = None, approve_it: bool = True) -> str:
    d = folder / str(job_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "cv.pdf").write_bytes(f"cv {job_id}".encode())
    (d / "lettre.pdf").write_bytes(f"lettre {job_id}".encode())
    (d / "lettre.txt").write_text("Madame, Monsieur,", encoding="utf-8")
    h = hashlib.sha256((d / "cv.pdf").read_bytes() + (d / "lettre.pdf").read_bytes()).hexdigest()
    save_prepared(conn, job_id, key=key or f"k{job_id}", channel="hellowork", destination=None, ats=None, lang="fr",
                  files_hash=h, cv_html="", letter_html="", letter_text="", notif_markdown="", dossier={},
                  model="sonnet")
    if approve_it:
        approve(conn, job_id, via="telegram", files_hash=h)
    return h


def test_pure() -> None:
    check("prénom / nom : coupés au premier espace", (candidate_of(IDENTITY).first_name,
                                                     candidate_of(IDENTITY).last_name), ("Camille", "Exemple"))
    explicit = Identity({**IDENTITY.data, "name": "Jean Pierre Durand", "first_name": "Jean Pierre",
                         "last_name": "Durand"})
    check("prénom composé : clés explicites", candidate_of(explicit).first_name, "Jean Pierre")
    check("canal email → mailto", target_url({"channel": "email", "destination": "rh@x.test", "url": "u"}),
          "mailto:rh@x.test")
    check("ATS externe → lien de destination", target_url({"channel": "externe", "destination": "https://ats.test/1",
                                                           "url": "u"}), "https://ats.test/1")
    check("HelloWork → page de l'offre", target_url({"channel": "hellowork", "destination": None, "url": "u"}), "u")
    fake = FakeSubmitter()
    os.environ.pop("SUBMIT_REAL", None)
    check("mode annoncé : essai par défaut", submit_mode({"channel": "hellowork", "url": "https://faux.test/1"}, [fake]),
          ("faux", True))
    os.environ["SUBMIT_REAL"] = "faux"
    check("mode annoncé : réel si listé dans SUBMIT_REAL",
          submit_mode({"channel": "hellowork", "url": "https://faux.test/1"}, [fake]), ("faux", False))
    os.environ.pop("SUBMIT_REAL")
    check("mode annoncé : aucun soumetteur", submit_mode({"channel": "externe", "url": "https://autre.test"}, [fake]),
          None)
    check("notif : ce que fera ✅ (essai)", "rien n'est envoyé" in messages.after_approval(("faux", True)), True)
    check("notif : ce que fera ✅ (réel)", "<b>et les envoie</b>" in messages.after_approval(("faux", False)), True)
    check("notif : ce que fera ✅ (pas de soumetteur)", "toi-même" in messages.after_approval(None), True)


def test_storage(dsn: str, folder: Path) -> None:
    ok = {"outcome": "envoyee", "reason": "confirmation", "proof": {"confirmation": "Candidature envoyée",
                                                                     "capture": "3-apres.png"}}
    with connect(dsn) as conn:
        a = _job(conn, "s1", "Data Analyst")
        h = _validated(conn, folder, a, approve_it=False)
        raises("soumission avant validation refusée",
               lambda: record_submission(conn, a, submitter="faux", dry_run=False, files_hash=h, result=ok))
        approve(conn, a, via="telegram", files_hash=h)
        raises("autres fichiers que ceux validés : refusé",
               lambda: record_submission(conn, a, submitter="faux", dry_run=False, files_hash="autre", result=ok))
        row = record_submission(conn, a, submitter="faux", dry_run=True, files_hash=h,
                                result={"outcome": "a_completer", "reason": "CAPTCHA"})
        check("essai : statut inchangé, tracé avec l'issue", (row["status"], row["trace"][-1]["event"],
              row["trace"][-1]["mode"], row["trace"][-1]["outcome"]), ("validee", "essai_soumission", "essai",
                                                                       "a_completer"))
        raises("envoyee sans preuve refusée", lambda: record_submission(
            conn, a, submitter="faux", dry_run=False, files_hash=h, result={"outcome": "envoyee", "reason": "x"}),
            ValueError)
        row = record_submission(conn, a, submitter="faux", dry_run=False, files_hash=h, result=ok)
        check("envoyee : preuve liée aux fichiers et au soumetteur", (row["status"], row["proof"]["mode"],
              row["proof"]["files_hash"] == h, row["proof"]["capture"]), ("envoyee", "soumetteur", True, "3-apres.png"))
        check("compte dans le plafond du jour", submissions_today(conn), 1)
        raises("pas de seconde soumission", lambda: record_submission(conn, a, submitter="faux", dry_run=False,
                                                                       files_hash=h, result=ok))

        b = _job(conn, "s2", "Data Scientist")
        hb = _validated(conn, folder, b)
        row = record_submission(conn, b, submitter="faux", dry_run=False, files_hash=hb,
                                result={"outcome": "incertain", "reason": "pas de confirmation après le clic"})
        check("envoi incertain → a_completer, raison explicite", (row["status"], row["notes"].startswith(
            "Envoi incertain")), ("a_completer", True))
        raises("envoi incertain : jamais resoumis", lambda: record_submission(
            conn, b, submitter="faux", dry_run=False, files_hash=hb, result=ok))


def test_run(dsn: str, folder: Path) -> None:
    common = {"connect": lambda: connect(dsn), "applications_dir": folder, "identity": IDENTITY}
    fake = FakeSubmitter(outcome="envoyee", proof={"confirmation": "Merci", "capture": "1-avant.png"})
    os.environ.pop("SUBMIT_REAL", None)
    with connect(dsn) as conn:
        a = _job(conn, "r1", "BI Analyst")
        _validated(conn, folder, a)
        p = _job(conn, "r2", "ML Engineer")
        _validated(conn, folder, p, approve_it=False)
        c = _job(conn, "r3", "Analyste", company="Twin")
        _validated(conn, folder, c, key="twin|analyste")
        d = _job(conn, "r4", "Analyste (autre source)", company="Twin")
        _validated(conn, folder, d, key="twin|analyste")
        record_submission(conn, d, submitter="faux", dry_run=False, files_hash=get_application(conn, d)["files_hash"],
                          result={"outcome": "envoyee", "reason": "", "proof": {"confirmation": "ok", "capture": "x"}})

    r = submit_application(p, submitters=[fake], **common)
    check("garde : pas validée → refusée, rien tenté", (r.refused is not None, len(fake.calls)), (True, 0))
    r = submit_application(c, submitters=[fake], **common)
    check("garde : même poste déjà envoyé → refusée", ("déjà envoyée" in (r.refused or ""), len(fake.calls)),
          (True, 0))
    (folder / str(a) / "cv.pdf").write_bytes(b"cv modifie")
    r = submit_application(a, submitters=[fake], **common)
    check("garde : PDF sur disque différents des validés → refusée", ("validés" in (r.refused or ""), len(fake.calls)),
          (True, 0))
    (folder / str(a) / "cv.pdf").write_bytes(f"cv {a}".encode())
    r = submit_application(a, submitters=[], **common)
    check("garde : aucun soumetteur pour le canal → à envoyer à la main", "aucun soumetteur" in (r.refused or ""),
          True)

    r = submit_application(a, submitters=[fake], **common)
    given, dry = fake.calls[-1]
    check("essai par défaut : dossier transmis, statut inchangé",
          (dry, given.candidate.email, given.letter_text, r.result.outcome, r.status),
          (True, "camille@example.test", "Madame, Monsieur,", "essai", "validee"))
    with connect(dsn) as conn:
        trace = get_application(conn, a)["trace"]
    check("trace : refus et essai, avec champs et sources", ([e["event"] for e in trace][-2:],
          trace[-1]["filled"][0]["source"], trace[-1]["captures"]),
          (["soumission_refusee", "essai_soumission"], "profil:email", ["1-avant.png"]))

    os.environ["SUBMIT_REAL"] = "faux"
    os.environ["SUBMIT_DAILY_CAP"] = "1"
    r = submit_application(a, submitters=[fake], **common)
    check("mode réel mais plafond atteint (1 envoi aujourd'hui) → refusée", ("plafond" in (r.refused or ""),
          r.dry_run), (True, False))
    os.environ["SUBMIT_DAILY_CAP"] = "5"
    r = submit_application(a, submitters=[fake], force_dry_run=True, **common)
    check("--essai force un essai même en mode réel", (r.dry_run, r.status), (True, "validee"))
    r = submit_application(a, submitters=[fake], **common)
    check("mode réel : envoyee avec preuve", (r.dry_run, r.status), (False, "envoyee"))

    class Crashing(FakeSubmitter):
        def submit(self, application, dry_run):
            raise RuntimeError("sélecteur introuvable")

    with connect(dsn) as conn:
        e = _job(conn, "r5", "Data Engineer")
        _validated(conn, folder, e)
    r = submit_application(e, submitters=[Crashing()], **common)
    check("soumetteur qui plante en réel → incertain, a_completer", (r.result.outcome, r.status),
          ("incertain", "a_completer"))
    os.environ.pop("SUBMIT_REAL")
    os.environ.pop("SUBMIT_DAILY_CAP")


class FakeTelegram:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.calls.append(("message", (text, reply_markup)))
        return {"message_id": len(self.calls)}

    def send_documents(self, chat_id, paths):
        self.calls.append(("documents", ([p.name for p in paths],)))

    def edit_message(self, chat_id, message_id, text, reply_markup=None):
        self.calls.append(("edit", (text,)))

    def edit_markup(self, chat_id, message_id, reply_markup):
        self.calls.append(("markup", ()))

    def answer_callback(self, callback_id, text=""):
        self.calls.append(("answer", (text,)))


def test_bot(dsn: str, folder: Path) -> None:
    fake = FakeSubmitter()
    common = {"connect": lambda: connect(dsn), "applications_dir": folder, "identity": IDENTITY}
    tg = FakeTelegram()
    bot = Bot(tg, OWNER, lambda: connect(dsn), folder, folder / ".bot_state.json", lambda: {},
              lambda: datetime(2026, 11, 30, 8, 0, tzinfo=ZoneInfo("Europe/Paris")),
              submit=lambda job_id: submit_application(job_id, submitters=[fake], **common),
              submit_mode=lambda app: submit_mode(app, [fake]))
    with connect(dsn) as conn:
        a = _job(conn, "b1", "Data Analyst bot")
        h = _validated(conn, folder, a, approve_it=False)
    bot.notify_pending()
    notif = [c for c in tg.calls if c[0] == "message"][-1][1][0]
    check("notif : annonce l'essai du soumetteur", "le soumetteur faux fait un essai" in notif, True)
    tg.calls.clear()
    bot.handle({"update_id": 1, "callback_query": {"id": "cb", "data": messages.callback("yes", a, h),
                                                   "from": {"id": OWNER},
                                                   "message": {"message_id": 5, "chat": {"id": OWNER}}}})
    check("✅ confirmé : message « essai en cours »", "Essai du soumetteur faux en cours" in tg.calls[0][1][0], True)
    bot.wait_submissions(30)
    tg.calls.clear()
    bot.tick()
    check("essai terminé : compte rendu puis captures", [c[0] for c in tg.calls], ["message", "documents"])
    report = tg.calls[0][1][0]
    check("compte rendu : rien envoyé, champs et sources, comment passer en réel",
          ("Rien n'a été envoyé" in report, "Email ← profil:email" in report, "SUBMIT_REAL=faux" in report), (True,) * 3)
    check("captures jointes", tg.calls[1][1][0], ["1-avant.png"])
    tg.calls.clear()
    bot.handle({"update_id": 2, "message": {"text": "/soumettre abc", "chat": {"id": OWNER}, "from": {"id": OWNER}}})
    check("/soumettre sans numéro : usage", "Usage" in tg.calls[0][1][0], True)
    tg.calls.clear()
    bot.handle({"update_id": 3, "message": {"text": f"/soumettre {a}", "chat": {"id": OWNER},
                                            "from": {"id": OWNER}}})
    bot.wait_submissions(30)
    bot.tick()
    check("/soumettre : relance l'essai d'un dossier validé", [c[0] for c in tg.calls], ["message", "message",
                                                                                          "documents"])


def test_hellowork() -> None:
    """The forms as recorded (scrubbed of personal data)."""
    from apply.submit.base import Candidate
    from apply.submit.hellowork import HelloWorkSubmitter, captcha_in, cv_upload_name, letter_message, read_form

    fixtures = Path(__file__).resolve().parent / "fixtures" / "hellowork_apply"
    hw = HelloWorkSubmitter()
    check("HelloWork : reconnaît une page d'offre", [hw.can_handle(u) for u in (
        "https://www.hellowork.com/fr-fr/emplois/12345678.html", "https://www.hellowork.com/fr-fr/entreprises/x.html",
        "https://evil.test/https://www.hellowork.com/fr-fr/emplois/1.html")], [True, False, False])
    signed = read_form((fixtures / "form_connecte.html").read_text(encoding="utf-8"))
    check("formulaire connecté : reconnu, rien d'inconnu d'obligatoire, CV du compte, message",
          (signed.signed_in, signed.unknown_required, signed.cv_choices, signed.has_message),
          (True, [], ["CV_Camille_Exemple_2026.pdf"], True))
    anonymous = read_form((fixtures / "form_anonyme.html").read_text(encoding="utf-8"))
    check("formulaire anonyme (création de compte) : session absente", anonymous.signed_in, False)
    extra = read_form((fixtures / "form_connecte.html").read_text(encoding="utf-8").replace(
        'name="MotivationLetter"', 'name="MotivationLetter"></textarea><input name="SalaryExpectation" required><x'))
    check("champ obligatoire inconnu (prétentions) : signalé", extra.unknown_required, ["SalaryExpectation"])
    check("pas de CAPTCHA dans le formulaire relevé", captcha_in((fixtures / "form_connecte.html").read_text(
        encoding="utf-8")), None)
    check("CAPTCHA repéré", captcha_in('<iframe src="https://www.google.com/recaptcha/api2/anchor" class="g-recaptcha">'),
          "g-recaptcha")
    letter = "Lyon, le 29 novembre 2026\n\nObjet : Candidature\n\nMadame, Monsieur,\n\nPremier.\n\nCordialement,\n\nC. E.\n"
    check("message : la lettre à partir de la formule d'appel", letter_message(letter),
          "Madame, Monsieur,\n\nPremier.\n\nCordialement,\n\nC. E.")
    check("message : lettre sans en-tête laissée telle quelle", letter_message("Bonjour,\n\nTexte."), "Bonjour,\n\nTexte.")
    check("nom du CV téléversé", cv_upload_name(Candidate("Zoé Anne", "D'Arc", "", "")), "CV_Zoe_Anne_D_Arc.pdf")


def main() -> None:
    test_pure()
    test_hellowork()
    with temp_database() as dsn, tempfile.TemporaryDirectory() as tmp:
        test_storage(dsn, Path(tmp))
        test_run(dsn, Path(tmp))
        test_bot(dsn, Path(tmp))
    print(f"{'Tous les' if not failures else failures} cas {'passés' if not failures else 'en échec'}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

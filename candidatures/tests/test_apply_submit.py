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

from storage.testdb import temp_database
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
    os.environ.pop("SUBMIT_TRIAL_ONLY", None)
    check("mode annoncé : envoi possible par défaut",
          submit_mode({"channel": "hellowork", "url": "https://faux.test/1"}, [fake]), ("faux", False))
    os.environ["SUBMIT_TRIAL_ONLY"] = "faux"
    check("mode annoncé : essai seul si listé dans SUBMIT_TRIAL_ONLY",
          submit_mode({"channel": "hellowork", "url": "https://faux.test/1"}, [fake]), ("faux", True))
    os.environ.pop("SUBMIT_TRIAL_ONLY")
    check("mode annoncé : aucun soumetteur", submit_mode({"channel": "externe", "url": "https://autre.test"}, [fake]),
          None)
    ok_trial = {"event": "essai_soumission", "outcome": "essai", "soumetteur": "faux",
                "filled": [{"name": "Prétentions", "value": "47000", "source": "profil:pretentions"}]}
    stopped = {"event": "essai_soumission", "outcome": "a_completer", "reason": "CAPTCHA", "soumetteur": "faux"}
    check("notif : ✅ envoie après un essai qui a rempli le formulaire",
          "<b>envoie la candidature</b>" in messages.after_approval(("faux", False), ok_trial), True)
    check("notif : essai arrêté, essai impossible, essai seul, pas de soumetteur → envoi à la main",
          ["toi-même" in messages.after_approval(m, t) for m, t in
           ((("faux", False), stopped), (("faux", False), None), (("faux", True), ok_trial), (None, None))],
          [True] * 4)
    text = messages.notification({"title": "T", "geography_zone": "suisse_romande"}, ("faux", False), ok_trial)
    check("notif : essai, prétentions en CHF, valeurs saisies avec leur source",
          ("Essai faux" in text, "47000 CHF brut annuel" in text, "Prétentions : 47000 <i>(profil:pretentions)</i>"
           in text), (True,) * 3)
    check("notif : raison de l'arrêt de l'essai", "CAPTCHA" in messages.notification(
        {"title": "T"}, ("faux", False), stopped), True)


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
        check("plafond LinkedIn simplifiée : seulement ce canal", submissions_today(conn, "linkedin_easy_apply"), 0)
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
    os.environ.pop("SUBMIT_TRIAL_ONLY", None)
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
    check("validée sans essai réussi : cette course est un essai, statut inchangé",
          (dry, given.candidate.email, given.letter_text, r.result.outcome, r.status),
          (True, "camille@example.test", "Madame, Monsieur,", "essai", "validee"))
    with connect(dsn) as conn:
        trace = get_application(conn, a)["trace"]
    check("trace : refus et essai, avec champs et sources", ([e["event"] for e in trace][-2:],
          trace[-1]["filled"][0]["source"], trace[-1]["captures"]),
          (["soumission_refusee", "essai_soumission"], "profil:email", ["1-avant.png"]))

    os.environ["SUBMIT_DAILY_CAP"] = "1"
    r = submit_application(a, submitters=[fake], **common)
    check("mode réel mais plafond atteint (1 envoi aujourd'hui) → refusée", ("plafond" in (r.refused or ""),
          r.dry_run), (True, False))
    os.environ["SUBMIT_DAILY_CAP"] = "5"
    r = submit_application(a, submitters=[fake], force_dry_run=True, **common)
    check("--essai force un essai même en mode réel", (r.dry_run, r.status), (True, "validee"))
    os.environ["SUBMIT_TRIAL_ONLY"] = "faux"
    r = submit_application(a, submitters=[fake], **common)
    check("SUBMIT_TRIAL_ONLY : jamais d'envoi réel", (r.dry_run, r.trial_only, r.status), (True, True, "validee"))
    os.environ.pop("SUBMIT_TRIAL_ONLY")
    r = submit_application(a, submitters=[fake], **common)
    check("mode réel : envoyee avec preuve", (r.dry_run, r.status), (False, "envoyee"))

    class Crashing(FakeSubmitter):
        def submit(self, application, dry_run):
            raise RuntimeError("sélecteur introuvable")

    with connect(dsn) as conn:
        e = _job(conn, "r5", "Data Engineer")
        _validated(conn, folder, e)
    submit_application(e, submitters=[fake], **common)        # the trial that makes the next run real
    r = submit_application(e, submitters=[Crashing()], **common)
    check("soumetteur qui plante en réel → incertain, a_completer", (r.result.outcome, r.status),
          ("incertain", "a_completer"))

    # The trial before the notification: on an en_attente dossier, status unchanged.
    r = submit_application(p, trial=True, submitters=[fake], **common)
    with connect(dsn) as conn:
        row = get_application(conn, p)
    check("essai avant notification : en_attente, tracé en mode essai sur ces fichiers",
          (r.dry_run, r.trial, row["status"], row["trace"][-1]["event"], row["trace"][-1]["mode"],
           row["trace"][-1]["files_hash"] == row["files_hash"]),
          (True, True, "en_attente", "essai_soumission", "essai", True))
    r = submit_application(c, trial=True, submitters=[fake], **common)
    check("essai : même poste déjà envoyé → refusé aussi", "déjà envoyée" in (r.refused or ""), True)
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
    fake = FakeSubmitter(outcome="envoyee", proof={"confirmation": "Merci", "capture": "1-avant.png"})
    common = {"connect": lambda: connect(dsn), "applications_dir": folder, "identity": IDENTITY}
    tg = FakeTelegram()
    bot = Bot(tg, OWNER, lambda: connect(dsn), folder, folder / ".bot_state.json", lambda: {},
              lambda: datetime(2026, 11, 30, 8, 0, tzinfo=ZoneInfo("Europe/Paris")),
              submit=lambda job_id, trial=False: submit_application(job_id, trial=trial, submitters=[fake], **common),
              submit_mode=lambda app: submit_mode(app, [fake]))
    click = lambda action, job, h: bot.handle({"update_id": 1, "callback_query": {
        "id": "cb", "data": messages.callback(action, job, h), "from": {"id": OWNER},
        "message": {"message_id": 5, "chat": {"id": OWNER}}}})
    bot.notify_pending()          # dossiers left en_attente by the tests above
    bot.wait_submissions(30)
    bot.tick()
    tg.calls.clear()
    with connect(dsn) as conn:
        a = _job(conn, "b1", "Data Analyst bot")
        h = _validated(conn, folder, a, approve_it=False)
    bot.notify_pending()
    check("soumetteur pour ce canal : l'essai d'abord, pas encore de notification", tg.calls, [])
    bot.wait_submissions(30)
    bot.tick()
    check("essai fini : PDF, captures de l'essai, puis la notification", [c[0] for c in tg.calls],
          ["documents", "documents", "message"])
    notif = tg.calls[-1][1][0]
    check("notification : essai, valeurs saisies, ✅ envoie", ("Essai faux" in notif, "camille@example.test" in notif,
                                                             "<b>envoie la candidature</b>" in notif), (True,) * 3)
    check("captures de l'essai jointes", tg.calls[1][1][0], ["1-avant.png"])
    with connect(dsn) as conn:
        row = get_application(conn, a)
    check("essai : en_attente, rien envoyé", ([e["event"] for e in row["trace"]][-2:], row["status"],
                                             len(fake.calls), fake.calls[0][1]),
          (["essai_soumission", "notif_telegram"], "en_attente", 1, True))
    tg.calls.clear()
    bot.notify_pending()
    check("pas de second essai ni de seconde notification", (tg.calls, len(fake.calls)), ([], 1))
    click("ok", a, h)
    check("✅ : la confirmation dit qu'elle envoie", tg.calls[0][0] == "markup", True)
    tg.calls.clear()
    click("yes", a, h)
    check("✅ confirmé : envoi en cours", "Envoi via faux en cours" in tg.calls[0][1][0], True)
    bot.wait_submissions(30)
    tg.calls.clear()
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, a)
    check("envoyée pour de vrai, compte rendu et capture", (row["status"], fake.calls[-1][1], [c[0] for c in tg.calls],
                                                            "Envoyée" in tg.calls[0][1][0]),
          ("envoyee", False, ["message", "documents"], True))

    # No submitter for the channel: notified at once, ✅ sends nothing.
    with connect(dsn) as conn:
        m = _job(conn, "b2", "Data Analyst LinkedIn")
        hm = _validated(conn, folder, m, approve_it=False)
        conn.execute("UPDATE jobs SET url = 'https://autre.test/2' WHERE id = %s", (m,))
    tg.calls.clear()
    bot.notify_pending()
    check("sans soumetteur : notification tout de suite, envoi à la main",
          ([c[0] for c in tg.calls], "toi-même" in tg.calls[-1][1][0], len(fake.calls)),
          (["documents", "message"], True, 2))
    tg.calls.clear()
    click("yes", m, hm)
    check("✅ sans soumetteur : validée, rien lancé", ("Rien n'est parti" in tg.calls[0][1][0], len(bot._submissions)),
          (True, 0))

    tg.calls.clear()
    bot.handle({"update_id": 2, "message": {"text": "/soumettre abc", "chat": {"id": OWNER}, "from": {"id": OWNER}}})
    check("/soumettre sans numéro : usage", "Usage" in tg.calls[0][1][0], True)

    # Validated elsewhere (dashboard), no trial: /soumettre runs one, then 📨 sends.
    with connect(dsn) as conn:
        b = _job(conn, "b3", "Data Analyst dashboard")
        hb = _validated(conn, folder, b)
    tg.calls.clear()
    bot.handle({"update_id": 3, "message": {"text": f"/soumettre {b}", "chat": {"id": OWNER},
                                            "from": {"id": OWNER}}})
    bot.wait_submissions(30)
    bot.tick()
    report = [c for c in tg.calls if c[0] == "message"][-1][1]
    check("/soumettre sans essai réussi : un essai, puis le bouton 📨",
          ("Rien n'a été envoyé" in report[0], [x["text"] for x in report[1]["inline_keyboard"][0]], fake.calls[-1][1]),
          (True, ["📨 Envoyer"], True))
    tg.calls.clear()
    click("go", b, hb)
    bot.wait_submissions(30)
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, b)
    check("📨 : envoi tracé puis réel", (row["status"], "envoi_demande" in [e["event"] for e in row["trace"]],
                                         fake.calls[-1][1]), ("envoyee", True, False))
    tg.calls.clear()
    click("go", b, hb)
    check("📨 une seconde fois : refusé", (len(bot._submissions), "Pas d'envoi" in tg.calls[-1][1][0]), (0, True))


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


def test_jobup_form() -> None:
    from apply.identity import load_identity
    from apply.submit.jobup import JobupSubmitter, digits, offer_uuid, read_form, zip_code

    fixtures = Path(__file__).resolve().parent / "fixtures"
    form = read_form((fixtures / "jobup_apply" / "formulaire.html").read_text(encoding="utf-8"))
    check("jobup : description du formulaire lue (champs, questions, un seul CV)",
          (sorted(form.fields)[:4], len(form.requirements), form.unknown_required, form.cv_slots()),
          (["availability", "documents", "email", "firstname"], 3, [], 1))
    check("jobup : page sans description → None", read_form((fixtures / "hellowork_apply" / "form_connecte.html")
                                                             .read_text(encoding="utf-8")), None)
    uuid = "00000000-0000-4000-8000-000000000000"
    check("jobup : reconnaît une offre, pas un lien externe", [JobupSubmitter().can_handle(u) for u in (
        f"https://www.jobup.ch/fr/emplois/detail/{uuid}/", f"https://www.jobup.ch/en/jobs/detail/{uuid}",
        "https://jobdb.softgarden.de/x")], [True, True, False])
    check("jobup : uuid de l'offre", offer_uuid(f"https://www.jobup.ch/fr/emplois/detail/{uuid}/"), uuid)
    example = load_identity(Path(__file__).resolve().parent.parent / "apply" / "identity.example.yaml")
    check("code postal selon la zone", (zip_code(example, "suisse_romande"), zip_code(example, "rhone_alpes")),
          ("1200", "69000"))
    check("téléphone : +33 6… = 06…", digits("+33 6 12 34 56 78") == digits("06 12 34 56 78"), True)


def test_answers(tmp: Path) -> None:
    from apply.profile import Profile
    from apply.submit.answers import AnswerMemory, Question, answer_questions, norm
    from scoring.embeddings.parser import Chunk

    profile = Profile(facts=[
        Chunk("skills::skills_maitrisees_data", "skills.md", "Compétences maîtrisées : SQL, Python, Power BI.",
              ["maîtrisé"]),
        Chunk("constraints::education", "constraints.md", "Master Économétrie et Statistiques, ISFA Lyon 1.", []),
    ], tone_rules={})
    q_python, q_tableau, q_master, q_home, q_mem = (
        Question("Bonne maîtrise de SQL et Python", ("Oui", "Non")),
        Question("Bonne maîtrise de Tableau Desktop et Python", ("Oui", "Non")),
        Question("Formation supérieure en statistiques (Master) ?", ("Oui", "Non")),
        Question("Résidence en Suisse obligatoire", ("Oui", "Non")),
        Question("Permis de conduire", ("Oui", "Non")))
    memory = AnswerMemory(tmp / "answers.yaml")
    memory.put(q_mem, "Oui", 1, __import__("datetime").date(2026, 11, 29))
    check("mémoire : relue depuis le fichier", AnswerMemory(tmp / "answers.yaml").get(
        Question("permis de conduire ?", ("Oui", "Non"))), "Oui")
    calls = []

    def runner(system, prompt, schema, model, effort):
        calls.append(prompt)
        skills = "Compétences maîtrisées : SQL, Python, Power BI."
        # The model only sees the questions left: Tableau, Master, Résidence.
        return {"structured_output": {"answers": [
            {"index": 0, "value": "Oui", "chunk_id": "skills::skills_maitrisees_data", "quote": skills},
            {"index": 1, "value": "Oui", "chunk_id": "constraints::education",
             "quote": "Master Économétrie et Statistiques"},
            {"index": 2, "value": "Oui", "chunk_id": "constraints::education",
             "quote": "Master Économétrie et Statistiques"}]}}

    res = answer_questions([q_python, q_tableau, q_master, q_home, q_mem], profile=profile, zone="suisse_romande",
                           offer_title="Data Analyst", given={norm("Bonne maîtrise de SQL et Python"): "Non"},
                           memory=memory, runner=runner)
    by = {a.question.text: (a.value, a.source) for a in res.answered}
    check("réponse du candidat prioritaire sur le modèle", by[q_python.text], ("Non", "candidature"))
    check("mémoire commune réutilisée", by[q_mem.text], ("Oui", "memoire"))
    check("profil cité et vérifié → réponse retenue", by[q_master.text], ("Oui", "profil:constraints::education"))
    check("« Oui » sur un outil absent du profil → question au candidat",
          [q.text for q in res.missing], [q_tableau.text, q_home.text])
    check("modèle appelé une fois, sans les questions déjà répondues",
          (len(calls), "SQL et Python" in calls[0], "Permis" in calls[0]), (1, False, False))


def test_questions_flow(dsn: str, folder: Path) -> None:
    from apply.submit.answers import AnswerMemory
    from storage.applications import pending_questions

    class Asking(FakeSubmitter):
        name = "faux"

        def submit(self, application, dry_run):
            self.calls.append((application, dry_run))
            asked = [{"question": "Résidence en Suisse obligatoire", "options": ["Oui", "Non"]},
                     {"question": "Permis B ?", "options": ["Oui", "Non"]}]
            from apply.submit.answers import norm
            missing = [q for q in asked if norm(q["question"]) not in application.answers]
            if missing:
                return SubmissionResult("questions", f"{len(missing)} question(s)", questions=missing)
            return SubmissionResult("essai", "rempli", filled=[FieldFill("q", application.answers[norm(
                asked[0]["question"])], "candidature")])

    asking = Asking()
    common = {"connect": lambda: connect(dsn), "applications_dir": folder, "identity": IDENTITY}
    tg = FakeTelegram()
    bot = Bot(tg, OWNER, lambda: connect(dsn), folder, folder / ".bot_state.json", lambda: {},
              lambda: datetime(2026, 11, 30, 8, 0, tzinfo=ZoneInfo("Europe/Paris")),
              submit=lambda job_id, trial=False: submit_application(job_id, trial=trial, submitters=[asking], **common),
              submit_mode=lambda app: submit_mode(app, [asking]), answer_memory=AnswerMemory(folder / "mem.yaml"))
    with connect(dsn) as conn:
        a = _job(conn, "q1", "Data Analyst Genève")
        _validated(conn, folder, a)
    bot._on_message({"text": f"/soumettre {a}", "chat": {"id": OWNER}, "from": {"id": OWNER}})
    bot.wait_submissions(30)
    tg.calls.clear()
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, a)
    check("questions : rien envoyé, reste validee, questions tracées", (row["status"], row["trace"][-1]["event"],
          len(pending_questions(row))), ("validee", "questions_posees", 2))
    buttons = [c[1][1] for c in tg.calls if c[0] == "message" and c[1][1]]
    check("une question par message, options en boutons", [[b["text"] for b in k["inline_keyboard"][0]]
                                                           for k in buttons], [["Oui", "Non"], ["Oui", "Non"]])
    first, second = buttons[0]["inline_keyboard"][0][1]["callback_data"], buttons[1]["inline_keyboard"][0][0][
        "callback_data"]
    click = lambda data: bot.handle({"update_id": 9, "callback_query": {
        "id": "cb", "data": data, "from": {"id": OWNER}, "message": {"message_id": 7, "chat": {"id": OWNER}}}})
    tg.calls.clear()
    click(first)
    check("première réponse : enregistrée, pas encore de reprise", (len(asking.calls), "Toutes les réponses"
          in " ".join(str(c) for c in tg.calls)), (1, False))
    click(second)
    bot.wait_submissions(30)
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, a)
    check("toutes répondues → reprise automatique avec les réponses", (len(asking.calls), row["trace"][-1]["event"],
          row["trace"][-1]["filled"][0]["value"]), (2, "essai_soumission", "Non"))
    check("réponses gardées en mémoire commune", AnswerMemory(folder / "mem.yaml").data != {}, True)
    tg.calls.clear()
    click(first)
    check("bouton d'une question déjà close : périmé", tg.calls[-1][1][0], "Question périmée.")

    # Before the notification: the trial's questions come first, then the dossier.
    with connect(dsn) as conn:
        n = _job(conn, "q2", "Data Scientist Genève")
        _validated(conn, folder, n, approve_it=False)
    tg.calls.clear()
    bot.notify_pending()
    bot.wait_submissions(30)
    bot.tick()
    sent = [c[1] for c in tg.calls if c[0] == "message"]
    check("essai arrêté sur des questions : questions posées, pas encore de notification",
          (len(sent), "je refais l'essai" in sent[0][0], any(m[1] and "inline_keyboard" in m[1] and
                                                              m[1]["inline_keyboard"][0][0]["text"] == "✅ Postuler"
                                                              for m in sent)), (3, True, False))
    tg.calls.clear()
    bot.notify_pending()
    check("en attente des réponses : rien relancé", (tg.calls, len(asking.calls)), ([], 3))
    with connect(dsn) as conn:
        row = get_application(conn, n)
    for i, q in enumerate(pending_questions(row)):
        click(messages.answer_callback(n, i, 1))
    bot.wait_submissions(30)
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, n)
    notif = [c[1] for c in tg.calls if c[0] == "message"][-1]
    check("réponses reçues : nouvel essai puis la notification, toujours en_attente",
          (len(asking.calls), row["status"], notif[1]["inline_keyboard"][0][0]["text"], "envoie la candidature"
           in notif[0]), (4, "en_attente", "✅ Postuler", True))


def test_retry(dsn: str, folder: Path) -> None:
    from storage.applications import reopen_for_retry, retry_blocker

    class Scripted(FakeSubmitter):
        """Returns the scripted results in order."""
        def __init__(self) -> None:
            super().__init__()
            self.results: list[SubmissionResult] = []

        def submit(self, application, dry_run):
            self.calls.append((application, dry_run))
            return self.results.pop(0)

    sub = Scripted()
    common = {"connect": lambda: connect(dsn), "applications_dir": folder, "identity": IDENTITY}
    tg = FakeTelegram()
    bot = Bot(tg, OWNER, lambda: connect(dsn), folder, folder / ".bot_state.json", lambda: {},
              lambda: datetime(2026, 11, 30, 8, 0, tzinfo=ZoneInfo("Europe/Paris")),
              submit=lambda job_id, trial=False: submit_application(job_id, trial=trial, submitters=[sub], **common),
              submit_mode=lambda app: submit_mode(app, [sub]))
    def tried(job: int) -> None:
        """A trial that filled the form on the validated files: runs are real."""
        with connect(dsn) as conn:
            record_submission(conn, job, submitter="faux", dry_run=True,
                              files_hash=get_application(conn, job)["files_hash"],
                              result={"outcome": "essai", "reason": "rempli"})

    say = lambda text: bot.handle({"update_id": 5, "message": {"text": text, "chat": {"id": OWNER},
                                                               "from": {"id": OWNER}}})
    with connect(dsn) as conn:
        a = _job(conn, "rl1", "Data Analyst relance")
        h = _validated(conn, folder, a)
    tried(a)
    with connect(dsn) as conn:
        check("resoumission : une candidature validée ne se resoumet pas", "statut validee" in retry_blocker(
            get_application(conn, a)), True)

    # 1. Stopped before the final click → 🔁 offered; the click resubmits.
    sub.results = [SubmissionResult("a_completer", "CV non pris"),
                   SubmissionResult("envoyee", "confirmé", proof={"confirmation": "envoyée", "capture": "x.png"})]
    say(f"/soumettre {a}")
    bot.wait_submissions(30)
    tg.calls.clear()
    bot.tick()
    keyboards = [c[1][1] for c in tg.calls if c[0] == "message" and c[1][1]]
    check("arrêt avant envoi : bouton 🔁 sous le compte rendu",
          [b["text"] for k in keyboards for row in k["inline_keyboard"] for b in row], ["🔁 Resoumettre"])
    tg.calls.clear()
    bot.handle({"update_id": 6, "callback_query": {
        "id": "cb", "data": messages.callback("rl", a, h), "from": {"id": OWNER},
        "message": {"message_id": 3, "chat": {"id": OWNER}}}})
    bot.wait_submissions(30)
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, a)
    events = [e["event"] for e in row["trace"]]
    check("🔁 : remise en validee tracée, soumetteur repassé",
          (events[-2:], row["trace"][-2]["via"], len(sub.calls), row["status"]),
          (["resoumission", "envoi_soumetteur"], "telegram", 2, "envoyee"))

    # 2. /soumettre on a stopped candidature = the same gesture.
    with connect(dsn) as conn:
        b = _job(conn, "rl2", "Data Analyst relance 2")
        _validated(conn, folder, b)
    tried(b)
    sub.results = [SubmissionResult("a_completer", "session expirée"), SubmissionResult("a_completer", "encore")]
    say(f"/soumettre {b}")
    bot.wait_submissions(30)
    bot.tick()
    say(f"/soumettre {b}")
    bot.wait_submissions(30)
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, b)
    check("/soumettre sur à compléter : resoumission tracée", ([e["event"] for e in row["trace"]][-2:],
                                                         row["trace"][-2]["via"], row["status"]),
          (["resoumission", "soumission_a_completer"], "telegram:/soumettre", "a_completer"))

    # 3. Never after an uncertain send, never when the submitter excluded it.
    with connect(dsn) as conn:
        c = _job(conn, "rl3", "Data Analyst incertain")
        _validated(conn, folder, c)
        d = _job(conn, "rl4", "Data Analyst déjà envoyée")
        _validated(conn, folder, d)
    tried(c)
    tried(d)
    sub.results = [SubmissionResult("incertain", "clic sans confirmation"),
                   SubmissionResult("a_completer", "le site l'affiche déjà envoyée", retryable=False)]
    for job in (c, d):
        say(f"/soumettre {job}")
        bot.wait_submissions(30)
    tg.calls.clear()
    bot.tick()
    check("incertain ou exclu : pas de bouton 🔁", [c_[1][1] for c_ in tg.calls if c_[0] == "message"],
          [None, None])
    tg.calls.clear()
    say(f"/soumettre {c}")
    say(f"/soumettre {d}")
    check("/soumettre refusé, raison dite, rien lancé",
          (["incertain" in m[1][0] for m in tg.calls], ["exclue" in m[1][0] for m in tg.calls], len(sub.calls)),
          ([True, False], [False, True], 6))
    with connect(dsn) as conn:
        try:
            reopen_for_retry(conn, c, via="test")
            refused = False
        except ApplicationConflict:
            refused = True
        check("storage : envoi incertain jamais remis en validee", (refused, get_application(conn, c)["status"]),
              (True, "a_completer"))
        conn.execute("UPDATE applications SET files_hash = 'autre' WHERE job_id = %s", (b,))
        check("dossier changé depuis la validation : pas de resoumission",
              "dossier a changé" in retry_blocker(get_application(conn, b)), True)


def test_typed_answers(dsn: str, folder: Path) -> None:
    from apply.submit.answers import AnswerMemory, norm

    countries = [f"Pays {i}" for i in range(11)] + ["Suisse"]
    asked = [{"question": "Date de naissance (jj.mm.aaaa)", "options": []},
             {"question": "Pays de résidence", "options": countries}]

    class Typed(FakeSubmitter):
        def submit(self, application, dry_run):
            self.calls.append((application, dry_run))
            missing = [q for q in asked if norm(q["question"]) not in application.answers]
            if missing:
                return SubmissionResult("questions", "questions", questions=missing)
            return SubmissionResult("essai", "rempli", filled=[FieldFill(q["question"], application.answers[
                norm(q["question"])], "candidature") for q in asked])

    sub = Typed()
    common = {"connect": lambda: connect(dsn), "applications_dir": folder, "identity": IDENTITY}
    tg = FakeTelegram()
    bot = Bot(tg, OWNER, lambda: connect(dsn), folder, folder / ".bot_state_typed.json", lambda: {},
              lambda: datetime(2026, 11, 30, 8, 0, tzinfo=ZoneInfo("Europe/Paris")),
              submit=lambda job_id, trial=False: submit_application(job_id, trial=trial, submitters=[sub], **common),
              submit_mode=lambda app: submit_mode(app, [sub]), answer_memory=AnswerMemory(folder / "mem_typed.yaml"))
    with connect(dsn) as conn:
        a = _job(conn, "ty1", "Data Analyst typé")
        _validated(conn, folder, a)
    say = lambda text, reply_to=None: bot.handle({"update_id": 8, "message": {
        "text": text, "chat": {"id": OWNER}, "from": {"id": OWNER},
        **({"reply_to_message": {"message_id": reply_to}} if reply_to else {})}})
    say(f"/soumettre {a}")
    bot.wait_submissions(30)
    tg.calls.clear()
    bot.tick()
    sent = [(i + 1, c[1]) for i, c in enumerate(tg.calls) if c[0] == "message" and c[1][1]]
    check("texte libre et liste trop longue : message « Réponds à ce message », pas de boutons",
          [(("force_reply" in (m[1] or {})), "Réponds à ce message" in m[0]) for _, m in sent], [(True, True)] * 2)
    (birth_id, _), (country_id, _) = sent
    tg.calls.clear()
    say("Mars", reply_to=country_id)
    check("réponse hors options : refusée, redemandée, rien enregistré",
          ("ne correspond à aucune option" in tg.calls[-1][1][0], len(sub.calls)), (True, 1))
    say("suisse", reply_to=country_id)
    say("01.02.1990", reply_to=birth_id)
    bot.wait_submissions(30)
    bot.tick()
    with connect(dsn) as conn:
        row = get_application(conn, a)
    check("réponses tapées gardées (option normalisée), reprise automatique",
          (row["answers"].get(norm("Pays de résidence")), row["answers"].get(norm("Date de naissance (jj.mm.aaaa)")),
           len(sub.calls), row["trace"][-1]["event"]), ("Suisse", "01.02.1990", 2, "essai_soumission"))
    tg.calls.clear()
    say("autre", reply_to=birth_id)
    check("réponse à une question déjà close : texte ordinaire (aide), rien enregistré",
          ("/recap" in tg.calls[-1][1][0], len(sub.calls)), (True, 2))


def main() -> None:
    test_pure()
    test_hellowork()
    test_jobup_form()
    with tempfile.TemporaryDirectory() as tmp:
        test_answers(Path(tmp))
    with temp_database() as dsn, tempfile.TemporaryDirectory() as tmp:
        test_storage(dsn, Path(tmp))
        test_run(dsn, Path(tmp))
        test_bot(dsn, Path(tmp))
        test_questions_flow(dsn, Path(tmp))
        test_retry(dsn, Path(tmp))
        test_typed_answers(dsn, Path(tmp))
    print(f"{'Tous les' if not failures else failures} cas {'passés' if not failures else 'en échec'}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

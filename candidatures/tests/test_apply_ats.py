"""apply/submit/ats.py and form.py offline (session 31).

Pure part: how the model's mapping is checked (plan_page), the site key of
real mode, free-text and salary answers. Browser part: the real submitter
on local synthetic forms (tests/fixtures/ats_apply/, file:// URLs, Chrome
installed), the model replaced by rules on the labels. No network, no
database; a throwaway browser profile.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apply.identity import load_identity
from apply.profile import Profile
from apply.submit.answers import AnswerMemory, Question, answer_questions, norm
from apply.submit.ats import (
    SYSTEM_PROMPT, AtsSubmitter, compatible, identity_values, plan_page, registrable, same_value,
)
from apply.submit.base import Candidate, SubmissionInput
from apply.submit.browser import profile_dir
from apply.submit.form import FormField, match_option, same_place
from apply.submit.hellowork import captcha_in
from apply.submit.run import mode_key, submit_mode

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ats_apply"
EXAMPLE = load_identity(Path(__file__).resolve().parent.parent / "apply" / "identity.example.yaml")
CAND = Candidate("Camille", "Exemple", "camille@example.test", "+33 6 00 00 00 00")
failures = 0


def check(label: str, got, expected) -> None:
    global failures
    ok = got == expected
    failures += 0 if ok else 1
    print(f"[{'OK' if ok else 'FAIL'}] {label}: {got!r}" + ("" if ok else f"  (attendu {expected!r})"))


def test_pure() -> None:
    check("compatibilité : fichier ↔ cv, case ↔ consentement, texte ↔ coordonnée",
          [compatible("file", "cv"), compatible("file", "email"), compatible("checkbox", "consentement_obligatoire"),
           compatible("checkbox", "prenom"), compatible("email", "email"), compatible("select", "pays"),
           compatible("text", "lettre_texte"), compatible("textarea", "lettre_texte"), compatible("file", "question")],
          [True, False, True, False, True, True, False, True, False])
    check("site (clé de SUBMIT_TRIAL_ONLY)", (registrable("https://jobdb.softgarden.de/x"),
                                                registrable("https://careers.ex.com/j/1")), ("softgarden.de", "ex.com"))
    sub = AtsSubmitter()
    check("ATS : jamais LinkedIn, ni HelloWork / jobup (soumetteurs dédiés)",
          [sub.can_handle(u) for u in ("https://careers.ex.com/jobs/1", "https://www.linkedin.com/jobs/view/1",
                                       "https://fr.linkedin.com/x", "https://www.jobup.ch/fr/x", "mailto:a@b.c")],
          [True, False, False, False, False])
    os.environ["SUBMIT_TRIAL_ONLY"] = "hellowork,ats:ex.com"
    check("essai seul par site", (mode_key(sub, "https://careers.ex.com/1"),
                                  submit_mode({"channel": "externe", "destination": "https://careers.ex.com/1",
                                               "url": "u"}, [sub]),
                                  submit_mode({"channel": "externe", "destination": "https://autre.org/1", "url": "u"},
                                              [sub])),
          ("ats:ex.com", ("ats:ex.com", True), ("ats:autre.org", False)))
    os.environ.pop("SUBMIT_TRIAL_ONLY")
    check("téléphone reformaté par le site : même valeur", (same_value("tel", "+33600000000", "+33 6 00 00 00 00"),
                                                            same_value("text", "Lyon ", "Lyon")), (True, True))
    check("montant formaté par le site : mêmes chiffres, pas un autre montant",
          [same_value("text", got, "95000") for got in ("95,000", "95'000", "95 000", "95000.00", "9,500", "95,000.5")],
          [True, True, True, True, False, False])
    check("option voulue : accents et casse ignorés, début unique", (
        match_option(["France", "Suisse"], "suisse"), match_option(["Oui", "Non"], "o"),
        match_option(["Suisse", "Suède"], "su")), ("Suisse", "Oui", None))

    values = identity_values(EXAMPLE, "Camille", "Exemple", "camille@example.test", "+33 6 00 00 00 00",
                             "suisse_romande")
    files = {"cv": {"name": "CV_Camille_Exemple.pdf"}, "lettre_pdf": {"name": "Lettre_Camille_Exemple.pdf"}}
    F = lambda key, kind, label, required=False, **kw: FormField(key=key, kind=kind, label=label, required=required, **kw)
    fields = [F("a", "text", "Prénom", True), F("b", "select", "Pays", True, options=["France", "Suisse"]),
              F("c", "checkbox", "J'accepte la politique de confidentialité", True),
              F("d", "checkbox", "Newsletter", False), F("e", "file", "CV", True), F("f", "file", "Portfolio", False),
              F("g", "textarea", "Message", False, maxlength=10), F("h", "text", "Date de naissance", True),
              F("i", "select", "Ville", True, options=["Berne"]), F("j", "text", "Code promo", False),
              F("k", "checkbox", "Je certifie détenir un permis B", True)]
    mapping = {"a": "prenom", "b": "pays", "c": "consentement_facultatif", "d": "consentement_obligatoire",
               "e": "cv", "f": "ignorer", "g": "lettre_texte", "h": "ignorer", "i": "ville", "j": "email",
               "k": "question"}
    plan = plan_page(fields, mapping, values, files, "Une lettre bien trop longue")
    check("plan : valeurs prises par Python (prénom, pays de la zone, CV)",
          [(a.field.key, a.value if not isinstance(a.value, dict) else a.value["name"], a.origin) for a in plan.actions],
          [("a", "Camille", "profil:prenom"), ("b", "Suisse", "profil:pays"),
           ("c", True, "consentement obligatoire (✅ sur l'offre)"), ("e", "CV_Camille_Exemple.pdf", "dossier:cv.pdf"),
           ("j", "camille@example.test", "profil:email")])   # a model's slip on an optional field: shown in the trial
    check("plan : case facultative jamais cochée, même reliée à « obligatoire »",
          any("Newsletter" in s for s in plan.skipped), True)
    check("plan : obligatoire ignoré ou introuvable dans le profil → question ; case-fait → question Oui/Non",
          [(f.key, q.options) for f, q in plan.questions], [("h", ()), ("i", ("Berne",)), ("k", ("Oui", "Non"))])
    check("plan : lettre trop longue pour le champ → bloquant (jamais tronquée)",
          [b for b in plan.blockers if "lettre trop longue" in b] != [], True)
    found = identity_values(EXAMPLE, "C", "E", "e@x.test", "+33", "suisse_romande", found_on="jobup")
    plan3 = plan_page([F("p", "select", "Où avez-vous trouvé cette offre ?", True, options=["LinkedIn", "JobUp", "Autre"])],
                      {"p": "provenance"}, found, files, "")
    check("provenance : la source de l'offre (jobs.source), jamais demandée", [(a.value, a.origin) for a in plan3.actions],
          [("JobUp", "profil:provenance")])
    plan2 = plan_page([F("x", "file", "Lettre de recommandation", True)], {"x": "ignorer"}, values, files, "")
    check("plan : fichier obligatoire non reconnu → bloquant", plan2.blockers,
          ["fichier obligatoire non reconnu : « Lettre de recommandation »"])
    dob = [F("d1", "text", "Date de naissance (jj.mm.aaaa)", True), F("d2", "date", "Date of birth", True),
           F("d3", "text", "Date de naissance JJ/MM/AAAA", True), F("d4", "text", "Birth date (MM/DD/YYYY)", True),
           F("d5", "text", "Geburtsdatum", True)]
    plan4 = plan_page(dob, {f.key: "date_naissance" for f in dob}, values, files, "")
    check("date de naissance : au format du champ, sinon celui de la zone (Suisse : points)",
          [(a.value, a.origin) for a in plan4.actions],
          [("01.01.1990", "profil:date_naissance"), ("1990-01-01", "profil:date_naissance"),
           ("01/01/1990", "profil:date_naissance"), ("01/01/1990", "profil:date_naissance"),
           ("01.01.1990", "profil:date_naissance")])
    check("date de naissance : en France, barres par défaut",
          plan_page([dob[4]], {"d5": "date_naissance"}, values, files, "", "france").actions[0].value, "01/01/1990")


def test_answers(tmp: Path) -> None:
    from apply.submit.answers import validate
    from scoring.embeddings.parser import Chunk

    prof = Profile(facts=[Chunk("constraints::education", "constraints.md",
                                "Master Économétrie et Statistiques, ISFA Lyon 1.", [])], tone_rules={})
    level = Question("Veuillez renseigner votre niveau d'étude le plus élevé.", ("1. Master Université", "2. Bachelor"))
    check("citation liée à l'option choisie (niveau d'étude → Master) : acceptée",
          validate(level, "1. Master Université", "constraints::education", "Master Économétrie et Statistiques",
                   prof, "suisse_romande"), None)
    check("citation sans lien ni avec la question ni avec l'option : refusée",
          validate(level, "2. Bachelor", "constraints::education", "Master Économétrie et Statistiques", prof,
                   "suisse_romande"), "citation sans rapport avec la question")
    memory = AnswerMemory(tmp / "answers.yaml")
    birth, salary = Question("Date de naissance", ()), Question("Prétentions salariales annuelles", ())
    memory.put(birth, "01.02.1990", 1, date(2026, 11, 29))
    memory.put(salary, "90000", 1, date(2026, 11, 29))
    check("mémoire : réponse tapée gardée, salaire jamais", (memory.get(birth), memory.get(salary),
                                                           norm(salary.text) in AnswerMemory(tmp / "answers.yaml").data),
          ("01.02.1990", None, False))
    calls = []
    res = answer_questions([birth, salary, Question("Nationalité", ())], profile=Profile(facts=[], tone_rules={}),
                           zone="suisse_romande", offer_title="x", given={norm(salary.text): "95000"}, memory=memory,
                           runner=lambda *a: calls.append(a))
    check("texte libre : candidat, mémoire, sinon à demander ; jamais au modèle",
          ([(a.question.text, a.value, a.source) for a in res.answered], [q.text for q in res.missing], calls),
          ([("Date de naissance", "01.02.1990", "memoire"), ("Prétentions salariales annuelles", "95000", "candidature")],
           ["Nationalité"], []))

    from apply.submit.answers import SALARY_SOURCE, amounts, salary_answer
    check("montants lus dans une option", (amounts("50 000 - 60 000 €"), amounts("entre 45 et 55k"),
                                            amounts("CHF 100'000.-"), amounts("Plus de 120k")),
          ([50000, 60000], [45000, 55000], [100000], [120000]))
    ranges = Question("Vos prétentions salariales", ("Moins de 40 000 €", "40 000 - 50 000 €", "50 000 - 60 000 €",
                                                     "Plus de 60 000 €"))
    check("prétentions : texte libre, option qui contient le montant, au-delà, sinon rien",
          (salary_answer(salary, 47000), salary_answer(ranges, 47000), salary_answer(ranges, 75000),
           salary_answer(Question("Prétentions salariales", ("A convenir", "Selon profil")), 47000),
           salary_answer(Question("Salaire mensuel souhaité", ()), 47000),
           salary_answer(Question("Nationalité", ()), 47000), salary_answer(salary, None)),
          ("47000", "40 000 - 50 000 €", "Plus de 60 000 €", None, None, None, None))
    res = answer_questions([salary, Question("Salaire mensuel brut souhaité", ())],
                           profile=Profile(facts=[], tone_rules={}), zone="rhone_alpes", offer_title="x", given={},
                           memory=memory, runner=None, salary=47000)
    check("prétentions de l'identité ; le mensuel reste au candidat",
          ([(a.value, a.source) for a in res.answered], [q.text for q in res.missing]),
          ([("47000", SALARY_SOURCE)], ["Salaire mensuel brut souhaité"]))
    res = answer_questions([salary], profile=Profile(facts=[], tone_rules={}), zone="rhone_alpes", offer_title="x",
                           given={norm(salary.text): "48000"}, memory=memory, runner=None, salary=47000)
    check("la réponse du candidat pour cette offre l'emporte", res.answered[0].value, "48000")
    nat = Question("Nationalité", ("Française", "Suisse"))
    res = answer_questions([nat, salary], profile=Profile(facts=[], tone_rules={}), zone="rhone_alpes",
                           offer_title="x", given={}, memory=memory, runner=lambda *a: calls.append(a),
                           salary=47000, replay={nat.key: ("Française", "profil:constraints::x"),
                                                 norm(salary.text): ("46000", SALARY_SOURCE)})
    check("envoi réel : les réponses de l'essai rejouées telles quelles, sans le modèle",
          ([(a.value, a.source) for a in res.answered], calls),
          ([("Française", "profil:constraints::x"), ("46000", SALARY_SOURCE)], []))
    from apply.identity import Identity
    ident = Identity({"salary_expectations": {"france": 47000, "suisse": 95000}})
    check("prétentions par pays de l'offre", (ident.salary("rhone_alpes"), ident.salary("suisse_romande"),
                                               Identity({}).salary("rhone_alpes")), (47000, 95000, None))


def rules_runner(system: str, prompt: str, schema: dict, model: str, effort: str) -> dict:
    """The model, replaced by rules on the labels (tests only)."""
    if system != SYSTEM_PROMPT:   # answers.py: the profile settles nothing here
        return {"structured_output": {"answers": []}}
    import json
    import re
    fields = json.loads(prompt.split("\n", 2)[2].rsplit("</formulaire>", 1)[0])
    rules = [(r"^prénom", "prenom"), (r"^nom\b", "nom"), (r"mail", "email"), (r"téléphone", "telephone"),
             (r"^(importer un )?cv", "cv"), (r"lettre de motivation", "lettre_texte"), (r"^pays", "pays"),
             (r"je consens|politique de confidentialité", "consentement_obligatoire"),
             (r"futures opportunités", "consentement_obligatoire"),   # wrong on purpose: never ticked anyway
             (r"fichiers supplémentaires", "ignorer"), (r"^adresse", "adresse")]
    out = []
    for f in fields:
        source = next((s for pat, s in rules if re.search(pat, f["libelle"], re.IGNORECASE)), "question")
        out.append({"key": f["key"], "source": source})
    return {"structured_output": {"champs": out}}


def serve_fixtures():
    """A local HTTP server for the pages that really POST: GET serves the
    fixtures; POST /applications answers 200 with the empty form again
    (accepted, no confirmation), POST /applications_ko answers 500."""
    import threading
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(FIXTURES), **kw)

        def log_message(self, *a) -> None:
            pass

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            ok = self.path == "/applications"
            body = (FIXTURES / "sans_confirmation.html").read_bytes() if ok else b"erreur"
            self.send_response(200 if ok else 500)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run(tmp: Path, page: str, dry_run: bool, answers: dict[str, str] | None = None, mem: str = "m.yaml",
        base: str | None = None):
    page, _, query = page.partition("?")
    folder = tmp / (page.replace(".html", "") + (f"_{query}" if query else ""))
    folder.mkdir(exist_ok=True)
    (folder / "cv.pdf").write_bytes(b"%PDF-1.4 cv")
    (folder / "lettre.pdf").write_bytes(b"%PDF-1.4 lettre")
    url = (f"{base}/{page}" if base else (FIXTURES / page).as_uri()) + (f"?{query}" if query else "")
    app = SubmissionInput(job_id=1, url=url, title="Data Analyst", company="Exemple SA",
                          cv_pdf=folder / "cv.pdf", letter_pdf=folder / "lettre.pdf",
                          letter_text="Lyon, le 1er décembre\n\nObjet : candidature\n\nMadame, Monsieur,\n\nTexte.",
                          candidate=CAND, captures_dir=folder / "captures", zone="suisse_romande",
                          answers=answers or {})
    sub = AtsSubmitter(identity_loader=lambda: EXAMPLE, runner=rules_runner, memory=AnswerMemory(tmp / mem),
                       site="test_ats", profile_loader=lambda: Profile(facts=[], tone_rules={}))
    return sub.submit(app, dry_run)


def test_browser(tmp: Path) -> None:
    given = {norm("Civilité"): "Monsieur", norm("Disposez-vous d'un permis de travail suisse ?"): "non",
             norm("Prétentions salariales annuelles (format : 75000)"): "95000"}
    r = run(tmp, "une_page.html", dry_run=True)
    check("questions sans réponse : arrêt, rien envoyé, toutes posées (liste, oui/non) ; salaire pris des prétentions",
          (r.outcome, [(q["question"], q["options"]) for q in r.questions],
           [(a["reponse"], a["source"]) for a in r.answers["repondues"]]),
          ("questions", [("Civilité", ["Monsieur", "Madame"]),
                         ("Disposez-vous d'un permis de travail suisse ?", ["oui", "non"])],
           [("90000", "profil:pretentions")]))
    check("bannière cookies : ses cases ne sont pas des champs", any("Analytique" in s for s in r.fields_seen), False)

    r = run(tmp, "une_page.html", dry_run=True, answers=given)
    filled = {f.name: (f.value, f.source) for f in r.filled}
    check("essai : rempli, bouton d'envoi du formulaire non cliqué (pas « Postuler » de l'en-tête)",
          (r.outcome, r.reason), ("essai", "rempli sur 1 étape(s), bouton « Envoyer ma candidature » non cliqué"))
    check("essai : coordonnées du profil relues sur la page (téléphone reformaté accepté)",
          (filled.get("Prénom"), filled.get("E-mail"), filled.get("Téléphone", ("",))[1]),
          (("Camille", "profil:prenom"), ("camille@example.test", "profil:email"), "profil:telephone"))
    check("essai : liste cachée (widget), radio et texte libre depuis les réponses du candidat",
          (filled.get("Civilité"), filled.get("Disposez-vous d'un permis de travail suisse ?"),
           filled.get("Prétentions salariales annuelles (format : 75000)")),
          (("Monsieur", "candidature"), ("non", "candidature"), ("95000", "candidature")))
    from apply.submit.answers import TrialMemo
    memo = TrialMemo(tmp / "une_page")
    check("essai gardé pour l'envoi réel : correspondance de la page et réponses",
          (len(memo.data.get("mappings") or {}), memo.given().get(norm("Civilité"))),
          (1, ("Monsieur", "candidature")))
    check("essai : CV ciblé listé, jamais téléversé ; lettre à partir de la formule d'appel",
          (filled.get("Importer un CV"), filled.get("Lettre de motivation")),
          (("CV_Camille_Exemple.pdf", "dossier:cv.pdf (téléversé seulement en mode réel)"),
           ("lettre, 25 caractères", "dossier:lettre.txt")))
    consents = [n for n in filled if n.startswith("consentement")]
    check("consentement obligatoire coché et cité ; facultatif jamais",
          (len(consents), "je consens" in consents[0] if consents else False,
           any("futures opportunités" in n for n in filled)), (1, True, False))

    r = run(tmp, "une_page.html", dry_run=False, answers=given)
    check("réel : clic sur le bouton du formulaire, confirmation lue → envoyee avec preuve",
          (r.outcome, (r.proof or {}).get("confirmation"), bool((r.proof or {}).get("capture"))),
          ("envoyee", "Merci pour votre candidature", True))

    r = run(tmp, "deux_etapes.html", dry_run=True, answers={norm("Date de naissance (jj.mm.aaaa) — date"): "01.02.1990"})
    check("deux étapes : « Suivant » puis page finale, envoi non cliqué",
          (r.outcome, r.reason), ("essai", "rempli sur 2 étape(s), bouton « Envoyer » non cliqué"))
    check("deux étapes : pays de la zone choisi dans la liste, date tapée par le candidat",
          ({f.name: f.value for f in r.filled}.get("Pays de résidence"),
           {f.name: f.value for f in r.filled}.get("Date de naissance (jj.mm.aaaa) — date")), ("Suisse", "01.02.1990"))
    r = run(tmp, "deux_etapes.html", dry_run=False, answers={norm("Date de naissance (jj.mm.aaaa) — date"): "01.02.1990"})
    check("deux étapes en réel : envoyee", (r.outcome, (r.proof or {}).get("confirmation")),
          ("envoyee", "Votre candidature a bien été envoyée"))

    r = run(tmp, "offre.html", dry_run=True, answers=given)
    check("page d'offre : suit « Postuler », jamais « Postuler via LinkedIn »", r.outcome, "essai")
    r = run(tmp, "connexion.html", dry_run=True)
    check("page de connexion : à compléter, aucun compte utilisé", (r.outcome, "connexion" in r.reason),
          ("a_completer", True))
    for dry in (True, False):
        r = run(tmp, "compte_existant.html", dry_run=dry)
        check(f"connexion apparue après l'email ({'essai' if dry else 'réel'}) : à compléter, rien cliqué",
              (r.outcome, "connexion une fois l'email saisi" in r.reason, "déjà enregistrée" in r.reason),
              ("a_completer", True, True))
    r = run(tmp, "adresse.html", dry_run=False)
    check("adresse à suggestions : la suggestion qui a les mêmes numéros est choisie, puis envoyee",
          (r.outcome, {f.name: f.value for f in r.filled}.get("Adresse")),
          ("envoyee", "Rue Exemple 1, 1200 Genève, Suisse"))
    r = run(tmp, "adresse.html?aucune", dry_run=False)
    check("adresse sans suggestion correspondante : à compléter, jamais envoyée tapée seule",
          (r.outcome, "aucune suggestion ne correspond" in r.reason), ("a_completer", True))
    check("même lieu : numéros de rue et postal", (same_place("1 rue Exemple, 1200 Genève", "Rue Exemple 1, 1200 Genève"),
                                                   same_place("1 rue Exemple, 1200 Genève", "Rue Exemple 3, 1200 Genève")),
          (True, False))
    r = run(tmp, "fenetre_email.html", dry_run=True)
    check("« Postuler » ouvre une fenêtre qui ne demande que l'e-mail : à compléter, rien saisi, pas de second clic",
          (r.outcome, "fenêtre sans le formulaire" in r.reason, r.filled), ("a_completer", True, []))
    server = serve_fixtures()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        r = run(tmp, "sans_confirmation.html", dry_run=False, base=base)
        check("site sans confirmation : envoi accepté (200) puis formulaire vide → envoyee, preuve plus faible",
              (r.outcome, (r.proof or {}).get("signal"), (r.proof or {}).get("reponse", "").startswith("POST /applications → 200")),
              ("envoyee", "formulaire accepté puis vidé", True))
        r = run(tmp, "sans_confirmation.html?ko", dry_run=False, base=base)
        check("site sans confirmation : envoi refusé (500) → incertain, jamais envoyee",
              (r.outcome, "applications_ko → 500" in r.reason), ("incertain", True))
    finally:
        server.shutdown()
    check("anti-robot Turnstile chargé par script seul (Workable) reconnu",
          captcha_in('<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>'),
          "challenges.cloudflare.com/turnstile")
    check("anti-robot FriendlyCaptcha reconnu", captcha_in('<div class="frc-captcha" data-sitekey="x"></div>'),
          "frc-captcha")


STYLED_RADIO = """<form><fieldset><legend>Are you able to work from the office?</legend>
<div class="o"><label><input type="radio" name="office" value="y" required><span>YES</span></label><i></i></div>
<div class="o"><label><input type="radio" name="office" value="n"><span>NO</span></label><i></i></div>
</fieldset></form>
<style>.o{position:relative;padding:12px} .o input{position:absolute;left:0;top:0}
.o i{position:absolute;left:0;top:0;width:40px;height:40px}</style>"""


def test_styled_radio() -> None:
    """Workable (6703): a layer over the radio takes the mouse click, the
    input's state does not change; its label still works."""
    from apply.submit.browser import site_context
    from apply.submit.form import fill, read_fields

    with site_context("test_ats") as ctx:
        page = ctx.new_page()
        page.set_content(STYLED_RADIO)
        field = next(f for f in read_fields(page)[0] if f.kind == "radio")
        check("radio stylé : le clic ne passe pas, le libellé coche l'option",
              (fill(page, field, "YES"), page.evaluate("document.querySelector('input[value=y]').checked")),
              ("YES", True))
        page.set_content(STYLED_RADIO.replace(' required>', ' checked>').replace('value="y" ', 'value="y" '))
        check("radio déjà coché à l'arrivée (brouillon restauré, sans required) : traité comme obligatoire",
              next(f.required for f in read_fields(page)[0] if f.kind == "radio"), True)
        page.set_content(CSS_STAR_BOXES)
        check("case à cocher : astérisque dessiné en CSS → obligatoire ; sans astérisque → facultative",
              [(f.label[:9], f.required) for f in read_fields(page)[0]], [("I consent", True), ("Newslette", False)])


# Workable (6703): the « * » of a required consent is the ::after of the box's
# styled wrapper, no required attribute.
CSS_STAR_BOXES = """<style>.req::after{content:"*";color:red}</style><form>
<label><div class="req" role="checkbox"><input type="checkbox" name="gdpr"></div><span>I consent to the processing</span></label>
<label><div role="checkbox"><input type="checkbox" name="news"></div><span>Newsletter</span></label></form>"""


def main() -> None:
    test_pure()
    try:
        test_styled_radio()
    finally:
        shutil.rmtree(profile_dir("test_ats"), ignore_errors=True)
    with tempfile.TemporaryDirectory() as tmp:
        test_answers(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        try:
            test_browser(Path(tmp))
        finally:
            shutil.rmtree(profile_dir("test_ats"), ignore_errors=True)
    print(f"{'Tous les' if not failures else failures} cas {'passés' if not failures else 'en échec'}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

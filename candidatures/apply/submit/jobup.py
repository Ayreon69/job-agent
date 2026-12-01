"""jobup.ch submitter: « Candidature simplifiée », in the candidate's
signed-in session (python -m apply.submit.login jobup). Session 30.

The form lives at /fr/application/create/<offer uuid>/. Its fields are
described by the page itself (React state `application/definition`): names,
required or not, choices, the offer's own questions (« requirements », yes or
no) and the documents (ONE CV). The submitter reads that description
(fixture tests/fixtures/jobup_apply/), not the layout.

  - identity (first and last name, phone): prefilled by the account,
    checked against the profile;
  - postal code: the address of the offer's zone (identity.yaml);
  - work permit and availability: what the candidate set in the account,
    kept and traced; empty → a_completer;
  - the offer's questions: apply/submit/answers.py (candidate, shared
    memory, profile with a checked quote); anything unsettled stops the
    run with the questions, asked on Telegram (rule 8), nothing sent;
  - letter: the text from the greeting on (2500 characters at most);
  - CV: the account's one is replaced by the targeted CV in real mode only
    (choosing a file uploads it to jobup at once).
« Continuer » leads to a review page (a draft at jobup, nothing for the
employer); the dry_run stops there, before the final button.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from apply.identity import Identity
from apply.submit.answers import AnswerMemory, Answers, Question, TrialMemo, answer_questions, to_json
from apply.submit.base import FieldFill, SubmissionInput, SubmissionResult
from apply.submit.hellowork import captcha_in, cv_upload_name, letter_message

logger = logging.getLogger(__name__)

OFFER_URL = re.compile(r"^https://www\.jobup\.ch/(?:fr|de|en)/(?:emplois|jobs|stellenangebote)/detail/"
                       r"([0-9a-f-]{36})/?")
CREATE_URL = "https://www.jobup.ch/fr/application/create/{uuid}/"
KNOWN_FIELDS = {"requirements", "gender", "firstname", "lastname", "email", "phone", "zipCode", "workPermit",
                "availability", "motivationalLetter", "documents"}
MESSAGE_MAX = 2500
YES_NO = ("Oui", "Non")
CONFIRMATION = re.compile(r"candidature (a (bien )?été |est )?(envoyée|transmise)|application (has been )?"
                          r"(sent|submitted)|merci pour votre candidature", re.IGNORECASE)
FINAL_BUTTON = re.compile(r"envoyer|postuler|soumettre|submit|send", re.IGNORECASE)
COOKIES_ESSENTIAL = "Uniquement les cookies essentiels"


@dataclass
class JobupForm:
    """What the form asks, from the page's own description (pure, testable)."""
    fields: dict[str, dict] = field(default_factory=dict)     # name -> validation
    requirements: list[str] = field(default_factory=list)

    @property
    def unknown_required(self) -> list[str]:
        return sorted(n for n, v in self.fields.items() if v.get("required") and n not in KNOWN_FIELDS)

    def cv_slots(self) -> int:
        docs = self.fields.get("documents", {}).get("documents", [])
        return next((d.get("maxFiles", 0) for d in docs if d.get("type") == "cv"), 0)


def read_form(html: str) -> JobupForm | None:
    """The `application/definition` entry of the page state, None if absent
    (offer closed, not signed in, page changed)."""
    decoder = json.JSONDecoder()
    for m in re.finditer(r'\{\s*"state"\s*:\s*\{\s*"data"\s*:\s*\[\s*\{\s*"name"\s*:', html):
        raw = re.sub(r":undefined\b", ":null", html[m.start():m.start() + 200_000])
        try:
            obj, _ = decoder.raw_decode(raw)
        except json.JSONDecodeError:
            logger.warning("jobup : état de page illisible à la position %d", m.start())
            continue
        key = obj.get("queryKey") or []
        if key and key[0] == "application/definition":
            fields = {f["name"]: f.get("validation", {}) for f in obj["state"]["data"]}
            reqs = [r["question"] for r in fields.get("requirements", {}).get("requirements", [])]
            return JobupForm(fields=fields, requirements=reqs)
    return None


def offer_uuid(url: str) -> str | None:
    m = OFFER_URL.match(url)
    return m.group(1) if m else None


def zip_code(identity: Identity, zone: str) -> str | None:
    m = re.search(r"\b\d{4,5}\b", identity.address(zone)["line"])
    return m.group(0) if m else None


def digits(phone: str) -> str:
    d = re.sub(r"\D", "", phone)
    return d[-9:]   # national part: +33 6… and 06… compare equal


def _remove_documents(page, items, limit: int = 5) -> int:
    """Delete the documents `items` matches, one at a time (the list
    re-renders after each deletion); returns how many were removed."""
    removed = 0
    while removed < limit and (n := items.count()):
        items.first.locator('button[id^="delete-document-"]').click()
        for _ in range(20):
            if items.count() < n:
                break
            page.wait_for_timeout(250)
        else:
            raise RuntimeError(f"jobup : document non supprimé après le clic ({n} restant(s))")
        removed += 1
    return removed


class JobupSubmitter:
    name = "jobup"

    def __init__(self, identity_loader: Callable[[], Identity] | None = None,
                 runner: Callable | None = None, memory: AnswerMemory | None = None) -> None:
        self._identity_loader = identity_loader
        self._runner = runner
        self._memory = memory

    def can_handle(self, url: str) -> bool:
        return offer_uuid(url) is not None

    def submit(self, application: SubmissionInput, dry_run: bool) -> SubmissionResult:
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        from apply.generate import claude_runner
        from apply.identity import load_identity
        from apply.profile import load_profile
        from apply.submit.browser import site_context

        identity = (self._identity_loader or load_identity)()
        runner = self._runner or claude_runner
        memory = self._memory or AnswerMemory()
        memo = TrialMemo(application.captures_dir.parent)   # the trial, replayed by the real run
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        application.captures_dir.mkdir(parents=True, exist_ok=True)
        captures: list[Path] = []
        filled: list[FieldFill] = []
        seen: list[str] = []

        def capture(page, label: str) -> None:
            path = application.captures_dir / f"{stamp}-{len(captures) + 1}-{label}.png"
            page.screenshot(path=str(path), full_page=True)
            captures.append(path)

        def result(outcome: str, reason: str, **kw) -> SubmissionResult:
            return SubmissionResult(outcome, reason, fields_seen=seen, filled=filled, captures=captures, **kw)

        uuid = offer_uuid(application.url)
        with site_context("jobup") as context:
            page = context.new_page()
            page.goto(CREATE_URL.format(uuid=uuid), wait_until="domcontentloaded")
            try:
                page.get_by_role("button", name=COOKIES_ESSENTIAL).click(timeout=4000)
            except PlaywrightTimeout:
                logger.info("jobup : pas de bandeau cookies (choix déjà fait dans ce profil)")
            try:
                page.wait_for_selector('[data-cy="firstname-input"], #user-nav-login-link', timeout=20000)
            except PlaywrightTimeout:
                if CONFIRMATION.search(page.inner_text("body")):
                    # jobup's own record, not a proof of ours: the candidate checks and marks it.
                    capture(page, "deja-envoyee")
                    return result("a_completer", "jobup indique une candidature déjà envoyée pour cette offre "
                                                 "depuis ce compte : vérifier, puis « Marquer comme envoyée »",
                                  retryable=False)
                capture(page, "sans-formulaire")
                return result("a_completer", "formulaire jobup introuvable (offre fermée ou page changée)")
            if page.locator("#user-nav-login-link").count() or page.get_by_text("Continuer sans compte").count():
                capture(page, "deconnecte")
                return result("a_completer", "session jobup absente ou expirée : relancer "
                                             "« python -m apply.submit.login jobup »")
            html = page.content()
            if (mark := captcha_in(html)):
                capture(page, "captcha")
                return result("a_completer", f"contrôle anti-robot ({mark}) : jamais contourné")
            form = read_form(html)
            if form is None:
                capture(page, "sans-definition")
                return result("a_completer", "description du formulaire jobup absente : page changée ?")
            seen += list(form.fields)
            capture(page, "formulaire")
            if form.unknown_required:
                return result("a_completer", "champ obligatoire inconnu : " + ", ".join(form.unknown_required))

            # Identity: the account's values, checked against the profile.
            cand = application.candidate
            for name, value, source in (("firstname", cand.first_name, "profil:prénom"),
                                        ("lastname", cand.last_name, "profil:nom")):
                box = page.locator(f'[data-cy="{name}-input"] input, input[name="{name}"]').first
                if box.input_value().strip().casefold() != value.casefold():
                    box.fill(value)
                    source += " (corrigé : le compte disait autre chose)"
                filled.append(FieldFill(name, value, source))
            phone = page.locator('input[name="phone"]').first.input_value()
            if digits(phone) != digits(cand.phone):
                return result("a_completer", "téléphone du compte jobup différent du profil : à corriger dans "
                                             "le compte")
            filled.append(FieldFill("phone", phone, "compte jobup, = profil:téléphone"))
            expected_zip = zip_code(identity, application.zone)
            zip_box = page.locator('input[name="zipCode"]').first
            if expected_zip and zip_box.input_value().strip() != expected_zip:
                zip_box.fill(expected_zip)
            filled.append(FieldFill("zipCode", zip_box.input_value(), f"profil:adresse ({application.zone})"))
            for name, cy in (("workPermit", "workpermit-input"), ("availability", "availability-input")):
                shown = page.locator(f'[data-cy="{cy}"] [data-cy="select-display-value"]')
                value = shown.first.inner_text().strip() if shown.count() else ""
                if not value and form.fields.get(name, {}).get("required"):
                    return result("a_completer", f"{name} vide dans le compte jobup : à renseigner une fois "
                                                 "dans le profil jobup")
                filled.append(FieldFill(name, value, "compte jobup (renseigné par le candidat)"))

            # The offer's own questions.
            questions = [Question(q, YES_NO) for q in form.requirements]
            answers = answer_questions(questions, profile=load_profile(), zone=application.zone,
                                       offer_title=application.title, given=application.answers,
                                       memory=memory, runner=runner, salary=identity.salary(application.zone),
                                       replay=memo.given()) if questions else Answers()
            memo.keep_answers(answers)
            if answers.missing:
                return result("questions", f"{len(answers.missing)} question(s) sans réponse dans le profil",
                              questions=to_json(answers)["a_poser"], answers=to_json(answers))
            for i, q in enumerate(questions):
                a = next(x for x in answers.answered if x.question.key == q.key)
                group = page.locator(f'[data-cy="requirement-{i}"]')
                group.locator(f'button[value="{"true" if a.value == "Oui" else "false"}"]').click()
                filled.append(FieldFill(f"question {i + 1} : {q.text[:80]}", a.value, a.source))

            message = letter_message(application.letter_text)
            if len(message) > MESSAGE_MAX:
                return result("a_completer", f"lettre de {len(message)} caractères, jobup en accepte {MESSAGE_MAX}")
            page.locator('textarea[name="motivationalLetter"]').fill(message)
            filled.append(FieldFill("motivationalLetter", f"lettre, {len(message)} caractères", "dossier:lettre.txt"))

            cv_name = cv_upload_name(cand)
            if dry_run:
                kept = page.locator('[data-cy="document-section-cv"] [data-cy="file-name"]')
                filled.append(FieldFill("CV", cv_name, "dossier:cv.pdf (téléversé seulement en mode réel ; l'essai "
                                        "garde le CV du compte : " + (kept.first.inner_text() if kept.count() else "?")
                                        + ")"))
            else:
                # The CV section's own input has no id: #cv-upload-input, despite its
                # name, is the cover letter's (session 31, a CV sent as a letter).
                section = page.locator('[data-cy="document-section-cv"]')
                ours = page.locator('[data-cy="file-list-item"]').filter(
                    has=page.locator('[data-cy="file-name"]', has_text=cv_name))
                removed = _remove_documents(page, section.locator('[data-cy="file-list-item"]'))
                removed += _remove_documents(page, ours)   # left by an earlier failed run
                logger.info("jobup : %d document(s) retiré(s) avant le téléversement du CV", removed)
                section.locator('input[type="file"]').set_input_files(
                    {"name": cv_name, "mimeType": "application/pdf", "buffer": application.cv_pdf.read_bytes()})
                try:
                    section.get_by_text(cv_name).wait_for(timeout=30000)
                except PlaywrightTimeout:
                    capture(page, "cv-non-pris")
                    return result("a_completer", "le CV ciblé n'a pas été pris en compte par jobup : rien n'a été "
                                                 "envoyé")
                if ours.count() != 1:
                    capture(page, "cv-en-double")
                    return result("a_completer", f"le CV ciblé apparaît {ours.count()} fois dans le formulaire "
                                                 "(attendu : une fois, section CV) : rien n'a été envoyé")
                filled.append(FieldFill("CV", cv_name, "dossier:cv.pdf (téléversé)"))
            capture(page, "rempli")

            # « Continuer »: the review page. A confirmation here would mean
            # the employer already received it: said, never hidden.
            page.locator('[data-cy="verify-application-button"]').click()
            page.wait_for_timeout(4000)
            body = page.inner_text("body")
            if CONFIRMATION.search(body):
                capture(page, "envoyee-des-continuer")
                return result("incertain", "« Continuer » a affiché une confirmation d'envoi : vérifier sur jobup")
            if page.locator('[data-cy="verify-application-button"]').count():
                capture(page, "refus-formulaire")
                errors = page.locator('[role="alert"], [data-cy="icon-alert"]').all_inner_texts()
                return result("a_completer", "jobup n'a pas accepté le formulaire : "
                              + ("; ".join(e.strip() for e in errors if e.strip())[:300] or "erreur non lue"))
            capture(page, "relecture")
            final = page.get_by_role("button", name=FINAL_BUTTON).last
            if not final.count():
                return result("a_completer", "page de relecture sans bouton d'envoi reconnu")
            label = final.inner_text().strip()
            if dry_run:
                return result("essai", f"rempli jusqu'à la relecture, bouton « {label} » non cliqué",
                              answers=to_json(answers))
            try:
                final.click()
                page.wait_for_function("(re) => new RegExp(re, 'i').test(document.body.innerText)",
                                       arg=CONFIRMATION.pattern, timeout=30000)
                text = CONFIRMATION.search(page.inner_text("body"))
                capture(page, "confirmation")
                return result("envoyee", "page de confirmation détectée", answers=to_json(answers),
                              proof={"confirmation": text.group(0) if text else "", "capture": captures[-1].name,
                                     "url": page.url})
            except Exception as exc:
                logger.exception("jobup : pas de confirmation après « %s »", label)
                try:
                    capture(page, "apres-clic")
                except Exception:
                    logger.exception("jobup : capture après clic impossible")
                return result("incertain", f"« {label} » cliqué, aucune confirmation lue ({type(exc).__name__})",
                              answers=to_json(answers))

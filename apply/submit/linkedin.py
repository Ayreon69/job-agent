"""LinkedIn offers (session 32, ADR-015 revised): the candidate's own
session, signed in once by hand (`python -m apply.submit.login linkedin`).

Two channels, read on the offer page:
  - « Apply » to the employer's site (linkedin_offsite): the link holds the
    employer's address (linkedin.com/safety/go/?url=…); it is read, never
    clicked, and the generic submitter (apply/submit/ats.py) takes it;
  - « Easy Apply » (linkedin_easy_apply): LinkedIn's own dialog, step by
    step. Contact details come from the LinkedIn account and are only
    checked against the candidate's; the tailored CV is uploaded under the
    candidate's name (real run only: an upload reaches LinkedIn at once);
    the cover letter only when the dialog requires one; questions go through
    apply/submit/answers.py; « Follow » the company is unticked. The trial
    stops before « Submit application » and discards the draft.

Never: typing a password, any LinkedIn check (checkpoint, CAPTCHA, sign-in
asked) → a_completer; no stealth, the browser is the installed Chrome. At
most EASY_APPLY_DAILY_CAP real Easy Apply sends a day (apply/submit/run.py).
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

from apply.identity import Identity
from apply.submit.answers import AnswerMemory, Question, TrialMemo, answer_questions, to_json
from apply.submit.ats import AtsSubmitter, answer_value, same_value
from apply.submit.base import FieldFill, SubmissionInput, SubmissionResult
from apply.submit.form import FormField, fill, fold, read_fields
from apply.submit.hellowork import captcha_in, cv_upload_name, letter_message
from apply.submit.jobup import digits

logger = logging.getLogger(__name__)

JOB_RE = re.compile(r"^https://([a-z]{2,3}\.|www\.)?linkedin\.com/jobs/view/(\d+)")
CHECK_RE = re.compile(r"/(checkpoint|authwall|login|uas/login|signup)\b")
EASY_RE = re.compile(r"Easy Apply|Candidature simplifiée", re.I)
APPLIED_RE = re.compile(r"\b(Applied \d+ \w+ ago|Application submitted|Candidature envoyée il y a)", re.I)
NEXT_RE = re.compile(r"^(Next|Continue|Review|Suivant|Continuer|Vérifier)$", re.I)
SUBMIT_RE = re.compile(r"^(Submit application|Envoyer la candidature)$", re.I)
CONFIRM_RE = re.compile(r"(Your application was sent|Application sent|Votre candidature a été envoyée|"
                        r"Candidature envoyée)", re.I)
PLACEHOLDER_RE = re.compile(r"^(select an option|sélectionnez une option|choisir)$", re.I)
EMAIL_RE = re.compile(r"\b(e-?mail|adresse e-?mail)\b", re.I)
PHONE_CODE_RE = re.compile(r"(country code|indicatif)", re.I)
PHONE_RE = re.compile(r"(phone|téléphone|mobile)", re.I)
FIRST_RE = re.compile(r"^(first name|prénom)$", re.I)
LAST_RE = re.compile(r"^(last name|nom)$", re.I)
LOCATION_RE = re.compile(r"(city|location|ville|localisation)", re.I)
LETTER_RE = re.compile(r"(cover letter|lettre de motivation)", re.I)
FOLLOW_RE = re.compile(r"^(follow|suivre)\b", re.I)
RESUME_RE = re.compile(r"\.(pdf|docx?)$", re.I)
EASY_APPLY_DAILY_CAP = 5
MAX_STEPS = 8

DIALOG = "dialog[open]"
IN_DIALOG = """k => { const d = document.querySelector('dialog[open]');
  const e = document.querySelector(`[data-ja-key="${k}"]`); return !!(d && e && d.contains(e)); }"""
DIALOG_BUTTONS = """() => { const d = document.querySelector('dialog[open]'); if (!d) return [];
  return [...d.querySelectorAll('button')].filter(b => (b.offsetParent || b.getClientRects().length) && !b.disabled)
    .map(b => (b.innerText || b.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim()); }"""
DIALOG_ERRORS = """() => { const d = document.querySelector('dialog[open]'); if (!d) return [];
  const out = new Set();
  for (const e of d.querySelectorAll('[role=alert], [aria-invalid=true], [id$="-error"], [class*="error"]')) {
    const t = (e.innerText || '').replace(/\\s+/g, ' ').trim();
    if (t && t.length < 200 && (e.offsetParent || e.getClientRects().length)) out.add(t); }
  return [...out].slice(0, 6); }"""
SELECTED = """k => { const e = document.querySelector(`[data-ja-key="${k}"]`);
  return e && e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : ''; }"""


def employer_url(href: str | None) -> str | None:
    """The employer's address behind LinkedIn's « Apply » link: the url
    parameter of linkedin.com/safety/go, or the link itself."""
    if not href:
        return None
    u = urlparse(href)
    host = (u.hostname or "").lower()
    if host.endswith("linkedin.com"):
        target = parse_qs(u.query).get("url", [None])[0]
        return target if target and target.startswith("http") else None
    return href if u.scheme in ("http", "https") else None


def phone_country(phone: str) -> str:
    """The country-code option for the candidate's number."""
    d = re.sub(r"[^\d+]", "", phone)
    return "Switzerland (+41)" if d.startswith(("+41", "0041")) else "France (+33)"


RADIO_NAMES = """k => [...document.querySelectorAll(`[data-ja-key="${k}"]`)]
  .map(e => { const w = e.closest('[aria-label]');
    return (w ? w.getAttribute('aria-label') : '') || (e.labels && e.labels[0] ? e.labels[0].innerText : '') || ''; })"""
RESUME_CHOSEN = """name => { const d = document.querySelector('dialog[open]'); if (!d) return false;
  return [...d.querySelectorAll('input[type=radio]')].some(e => { const w = e.closest('[aria-label]');
    return w && w.getAttribute('aria-label') === name && e.checked; }); }"""


def is_resume_list(page, f: FormField) -> bool:
    """The CVs stored on the account: radios named by file (aria-label on
    the one-page layout, label text on the step-by-step one)."""
    names = [n.strip() for n in page.evaluate(RADIO_NAMES, f.key)] or f.options
    return bool(names) and all(RESUME_RE.search(n) for n in names)


def question_options(f: FormField) -> tuple[str, ...]:
    return tuple(o for o in f.options if not PLACEHOLDER_RE.match(o.strip()))


class LinkedInSubmitter:
    name = "linkedin"

    def __init__(self, identity_loader: Callable[[], Identity] | None = None, runner: Callable | None = None,
                 memory: AnswerMemory | None = None, site: str = "linkedin", profile_loader: Callable | None = None,
                 ats: AtsSubmitter | None = None) -> None:
        self._identity_loader = identity_loader
        self._profile_loader = profile_loader
        self._runner = runner
        self._memory = memory
        self._site = site
        self._ats = ats

    def can_handle(self, url: str) -> bool:
        return bool(JOB_RE.match(url or ""))

    def submit(self, application: SubmissionInput, dry_run: bool) -> SubmissionResult:
        from apply.identity import load_identity
        from apply.submit.browser import site_context

        identity = (self._identity_loader or load_identity)()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        application.captures_dir.mkdir(parents=True, exist_ok=True)
        captures: list[Path] = []
        filled: list[FieldFill] = []
        seen: list[str] = []

        def capture(page, label: str) -> str:
            path = application.captures_dir / f"{stamp}-li-{len(captures) + 1}-{label}.png"
            page.screenshot(path=str(path), full_page=False)
            captures.append(path)
            return path.name

        def result(outcome, reason, **kw) -> SubmissionResult:
            return SubmissionResult(outcome, reason, fields_seen=seen, filled=filled, captures=captures, **kw)

        self._clicked = False
        employer = None
        try:
            with site_context(self._site) as context:
                page = context.new_page()
                page.goto(application.url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(5000)
                if (why := self._blocked(page)):
                    capture(page, "verification")
                    return result("a_completer", why)
                easy = page.get_by_role("button", name=EASY_RE)
                link = page.locator('a[data-view-name="job-apply-button"]')
                if not easy.count() and link.count():
                    employer = employer_url(link.first.get_attribute("href"))
                    if employer is None:
                        capture(page, "lien-employeur")
                        return result("a_completer", "lien « Apply » de LinkedIn sans adresse d'employeur lisible")
                elif easy.count():
                    return self._easy(page, easy.first, application, dry_run, identity, capture, result,
                                      filled, seen)
                else:
                    shot = capture(page, "offre")
                    if APPLIED_RE.search(page.inner_text("body")):
                        return result("a_completer", "LinkedIn affiche cette offre comme déjà postulée",
                                      retryable=False, proof={"capture": shot})
                    return result("a_completer", "ni candidature simplifiée ni lien vers l'employeur sur l'offre "
                                                 "(expirée ?)")
        except Exception as exc:
            if self._clicked:
                raise          # after « Submit application »: run.py records it as uncertain
            logger.exception("linkedin : erreur avant tout envoi")
            return result("a_completer", f"erreur avant tout envoi : {type(exc).__name__}: {str(exc)[:200]}")
        # The employer's site, with the generic submitter (its own browser profile).
        ats = self._ats or AtsSubmitter(identity_loader=self._identity_loader, runner=self._runner,
                                        memory=self._memory, profile_loader=self._profile_loader)
        logger.info("linkedin : candidature sur le site de l'employeur %s", urlparse(employer).hostname)
        if not ats.can_handle(employer):
            return result("a_completer", f"site de l'employeur non pris en charge : {employer}")
        r = ats.submit(replace(application, url=employer), dry_run)
        r.filled.insert(0, FieldFill("Site de l'employeur (lien « Apply » de LinkedIn)", employer, "linkedin"))
        r.captures = captures + r.captures
        return r

    @staticmethod
    def _blocked(page) -> str | None:
        if CHECK_RE.search(urlparse(page.url).path):
            return ("LinkedIn demande une connexion ou une vérification : se reconnecter "
                    "(python -m apply.submit.login linkedin), jamais fait par le soumetteur")
        if (mark := captcha_in(page.content())):
            return f"contrôle anti-robot LinkedIn ({mark}) : jamais contourné"
        return None

    def _easy(self, page, button, application: SubmissionInput, dry_run: bool, identity: Identity, capture,
              result, filled: list[FieldFill], seen: list[str]) -> SubmissionResult:
        from apply.profile import load_profile

        cand = application.candidate
        memo = TrialMemo(application.captures_dir.parent)
        memory = self._memory or AnswerMemory()
        if self._runner is None:
            from apply.generate import claude_runner
            runner = claude_runner
        else:
            runner = self._runner
        cv = {"name": cv_upload_name(cand), "mimeType": "application/pdf", "buffer": application.cv_pdf.read_bytes()}
        letter_pdf = {"name": cv_upload_name(cand).replace("CV_", "Lettre_", 1), "mimeType": "application/pdf",
                      "buffer": application.letter_pdf.read_bytes()}
        button.click()
        page.wait_for_timeout(4000)
        if not page.locator(DIALOG).count():
            capture(page, "sans-fenetre")
            return result("a_completer", "« Easy Apply » n'a pas ouvert la fenêtre de candidature")
        try:
            for step in range(1, MAX_STEPS + 1):
                if (why := self._blocked(page)):
                    capture(page, "verification")
                    return result("a_completer", why)
                fields = [f for f in read_fields(page, prefix=f"li{step}f")[0] if page.evaluate(IN_DIALOG, f.key)]
                seen += [f"{f.label} ({f.kind}{', obligatoire' if f.required else ''})" for f in fields]
                buttons = page.evaluate(DIALOG_BUTTONS)
                questions: list[tuple[FormField, Question]] = []
                for f in fields:
                    why = self._known_field(page, f, cand, identity, application, dry_run, cv, letter_pdf,
                                            "Upload resume" in buttons, filled)
                    if why is False:
                        questions.append((f, Question(f.label, question_options(f))))
                    elif why:
                        capture(page, f"etape-{step}-bloque")
                        return result("a_completer", why)
                if questions:
                    answers = answer_questions([q for _, q in questions], profile=(self._profile_loader or load_profile)(),
                                               zone=application.zone, offer_title=application.title,
                                               given=application.answers, memory=memory, runner=runner,
                                               salary=identity.salary(application.zone), replay=memo.given())
                    memo.keep_answers(answers)
                    if answers.missing:
                        capture(page, f"etape-{step}-questions")
                        asked = [{"question": q.text, "options": list(q.options)} for q in answers.missing]
                        return result("questions", f"{len(asked)} question(s) sans réponse dans le profil",
                                      questions=asked, answers=to_json(answers))
                    for f, q in questions:
                        given = next(a for a in answers.answered if a.question.key == q.key)
                        value, why = answer_value(f, given.value)
                        if why:
                            capture(page, f"etape-{step}-bloque")
                            return result("a_completer", why)
                        got = fill(page, f, value)
                        if not same_value(f.kind, str(got), str(value)):
                            capture(page, f"etape-{step}-valeur-refusee")
                            return result("a_completer", f"« {f.label} » n'a pas gardé la valeur attendue "
                                                         f"(lu : « {str(got)[:60]} »)")
                        filled.append(FieldFill(f.label[:300], str(got), given.source))
                page.wait_for_timeout(800)
                capture(page, f"etape-{step}")
                submit = next((b for b in buttons if SUBMIT_RE.match(b)), None)
                if submit:
                    if dry_run:
                        return result("essai", f"rempli sur {step} étape(s), « {submit} » non cliqué")
                    return self._send(page, submit, capture, result)
                nxt = next((b for b in buttons if NEXT_RE.match(b)), None)
                if nxt is None:
                    return result("a_completer", f"ni « Next » ni « Submit application » dans la fenêtre ({buttons})")
                before = page.locator(DIALOG).first.inner_text()
                page.locator(f"{DIALOG} button", has_text=re.compile(f"^{re.escape(nxt)}$")).first.click()
                page.wait_for_timeout(2500)
                if page.locator(DIALOG).count() and page.locator(DIALOG).first.inner_text() == before:
                    errors = page.evaluate(DIALOG_ERRORS)
                    capture(page, f"etape-{step}-refusee")
                    return result("a_completer", "LinkedIn refuse l'étape : " + (" | ".join(errors) or "sans message"))
            return result("a_completer", f"plus de {MAX_STEPS} étapes : laissé au candidat")
        finally:
            if not self._clicked:
                self._discard(page)

    def _known_field(self, page, f: FormField, cand, identity: Identity, application: SubmissionInput,
                     dry_run: bool, cv: dict, letter_pdf: dict, can_upload: bool,
                     filled: list[FieldFill]) -> str | None | bool:
        """Handles a field LinkedIn always asks (contact, CV, letter,
        follow). None: done; a string: why the run stops; False: a question."""
        label = f.label.strip()
        if f.kind == "select" and EMAIL_RE.search(label):
            if cand.email not in f.options:
                return f"l'adresse {cand.email} n'est pas une adresse du compte LinkedIn"
            got = fill(page, f, cand.email)
            filled.append(FieldFill(label, got, "profil:email (compte LinkedIn)"))
            return None
        if f.kind == "select" and PHONE_CODE_RE.search(label):
            if page.evaluate(SELECTED, f.key) in ("", "Select an option"):
                fill(page, f, phone_country(cand.phone))
            filled.append(FieldFill(label, page.evaluate(SELECTED, f.key), "profil:telephone"))
            return None
        if f.kind in ("tel", "text") and PHONE_RE.search(label) and not PHONE_CODE_RE.search(label):
            loc = page.locator(f'[data-ja-key="{f.key}"]').first
            now = loc.input_value()
            if not now:
                loc.fill(re.sub(r"^\+\d{2}\s*", "0", cand.phone))
                now = loc.input_value()
            if digits(now) != digits(cand.phone):
                return f"téléphone du compte LinkedIn ({now}) différent de celui du profil"
            filled.append(FieldFill(label, now, "profil:telephone (compte LinkedIn)"))
            return None
        for regex, wanted, source in ((FIRST_RE, cand.first_name, "profil:prenom"),
                                      (LAST_RE, cand.last_name, "profil:nom")):
            if f.kind == "text" and regex.match(label):
                loc = page.locator(f'[data-ja-key="{f.key}"]').first
                if not loc.input_value():
                    loc.fill(wanted)
                if fold(loc.input_value()) != fold(wanted):
                    return f"« {label} » du compte LinkedIn ({loc.input_value()}) différent du profil"
                filled.append(FieldFill(label, loc.input_value(), source + " (compte LinkedIn)"))
                return None
        if f.kind == "text" and LOCATION_RE.search(label) and not f.required:
            return None                                   # optional: left as the account has it
        if f.kind == "radio" and is_resume_list(page, f):
            if not can_upload:
                return "pas de bouton « Upload resume » : le CV adapté ne peut pas être joint"
            if dry_run:
                filled.append(FieldFill("CV", cv["name"], "dossier:cv.pdf (téléversé seulement en mode réel)"))
                return None
            with page.expect_file_chooser() as chooser:
                page.locator(f"{DIALOG} button", has_text="Upload resume").first.click()
            chooser.value.set_files(cv)
            page.wait_for_timeout(5000)
            if not page.evaluate(RESUME_CHOSEN, cv["name"]):
                return f"le CV téléversé ({cv['name']}) n'est pas celui sélectionné"
            filled.append(FieldFill("CV", cv["name"], "dossier:cv.pdf"))
            return None
        if LETTER_RE.search(label):
            if not f.required:
                return None                               # the candidate: a letter only when asked
            if f.kind == "file":
                if dry_run:
                    filled.append(FieldFill(label, letter_pdf["name"], "dossier:lettre.pdf (téléversée seulement en "
                                                                      "mode réel)"))
                    return None
                fill(page, f, letter_pdf)
                filled.append(FieldFill(label, letter_pdf["name"], "dossier:lettre.pdf"))
                return None
            text = letter_message(application.letter_text)
            got = fill(page, f, text[: f.maxlength] if f.maxlength else text)
            filled.append(FieldFill(label, f"lettre, {len(got)} caractères", "dossier:lettre"))
            return None
        if f.kind == "checkbox" and FOLLOW_RE.search(label):
            fill(page, f, False)
            filled.append(FieldFill(label, "non coché", "règle : ne pas suivre l'entreprise"))
            return None
        return False

    def _send(self, page, submit: str, capture, result) -> SubmissionResult:
        self._clicked = True
        page.locator(f"{DIALOG} button", has_text=re.compile(f"^{re.escape(submit)}$")).first.click()
        # The confirmation modal sits in a shadow root (seen on the first real
        # send, 6907): body.innerText misses it, a locator pierces it.
        confirm = page.get_by_text(CONFIRM_RE)
        text = ""
        for _ in range(8):
            page.wait_for_timeout(2000)
            if confirm.count():
                text = confirm.first.inner_text()
                break
        shot = capture(page, "apres-envoi")
        if (m := CONFIRM_RE.search(text)):
            return result("envoyee", "confirmation de LinkedIn", proof={"confirmation": m.group(0), "capture": shot,
                                                                       "url": page.url})
        return result("incertain", f"clic sur « {submit} » sans confirmation lisible : vérifier dans « Mes "
                                   "candidatures » de LinkedIn")

    @staticmethod
    def _discard(page) -> None:
        """Close the dialog without keeping a draft (trial, or a stop)."""
        try:
            if not page.locator(DIALOG).count():
                return
            page.keyboard.press("Escape")
            page.wait_for_timeout(1500)
            discard = page.get_by_role("button", name=re.compile(r"^(Discard|Supprimer|Ignorer)$", re.I))
            if discard.count():
                discard.first.click()
                page.wait_for_timeout(1000)
        except Exception:
            logger.exception("linkedin : fenêtre non refermée (brouillon possible)")

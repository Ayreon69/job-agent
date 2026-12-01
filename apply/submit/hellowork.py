"""HelloWork submitter: the apply form at the bottom of an offer page, in
the candidate's signed-in session (apply/submit/login.py).

The signed-in form (relevé le 2026-11-29, fixture
tests/fixtures/hellowork_apply/form_connecte.html):
  - first name, last name, e-mail: prefilled from the account (the e-mail
    is read-only); checked against the profile, the names corrected if
    they differ;
  - CV: a choice among the CVs of the account, or « Utiliser un nouveau CV »,
    a file input that UPLOADS the file to HelloWork as soon as it is chosen
    (a form of its own, auto-submitted). So in dry_run the targeted CV is
    not uploaded: the trial says which file a real run would send;
  - « Personnaliser mon message au recruteur »: the letter, as text (2900
    characters at most), without its place-and-date and subject lines;
  - « Postuler », which also accepts HelloWork's CGU (the candidate's
    account already did; switching to real mode is their decision).

Signed out, the form creates an account (« J'accepte de créer un
compte… », then a one-time code by e-mail): never done here (rule 7); that
form seen means the session is missing or expired → a_completer. A CAPTCHA,
an unknown required field (rule 8) or a missing form → a_completer too.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

from apply.submit.base import Candidate, FieldFill, SubmissionInput, SubmissionResult

logger = logging.getLogger(__name__)

OFFER_URL = re.compile(r"^https://www\.hellowork\.com/fr-fr/emplois/\d+\.html")
FORM_ID = "offer-detail-main-step-form"
MESSAGE_MAX = 2900
# Every field of the signed-in form the submitter knows how to handle (or
# can leave as HelloWork set it). Any other required field stops it.
KNOWN_FIELDS = {"FunnelId", "Firstname", "LastName", "emailReadonly", "Email", "JweHashResume", "ResumeName",
                "uploaderApp", "uploaderType", "upload", "cover-letter-collapse-funnel", "MotivationLetter"}
SIGNED_OUT_MARK = "HasAcceptedCGU"
# « challenges.cloudflare.com/turnstile »: Turnstile loaded by script, no
# widget in the page (Workable, 6703: the send stuck on « Submitting… »).
CAPTCHA_MARKS = ("g-recaptcha", "hcaptcha", "cf-turnstile", "challenges.cloudflare.com/turnstile", "captcha-delivery", "geo.captcha", "datadome",
                 "frc-captcha", "friendlycaptcha", "mtcaptcha", "funcaptcha", "arkoselabs")
CONFIRMATION = re.compile(r"candidature (a bien été |a été |est )?(envoyée|transmise)|merci pour votre candidature",
                          re.IGNORECASE)
COOKIES_REFUSE = "#hw-cc-notice-continue-without-accepting-btn"   # « Continuer sans accepter »


@dataclass
class FormField:
    tag: str
    name: str
    type: str
    required: bool


@dataclass
class FormView:
    """What the apply form asks, read from its HTML (pure, testable)."""
    signed_in: bool
    fields: list[FormField] = field(default_factory=list)
    unknown_required: list[str] = field(default_factory=list)
    cv_choices: list[str] = field(default_factory=list)
    has_message: bool = False

    @property
    def names(self) -> list[str]:
        return [f.name for f in self.fields]


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.fields: list[FormField] = []
        self.options: list[str] = []
        self._in_cv_select = False
        self._in_option = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag in ("input", "select", "textarea") and a.get("name"):
            self.fields.append(FormField(tag, a["name"] or "", a.get("type") or tag, "required" in a))
            self._in_cv_select = tag == "select" and a.get("name") == "JweHashResume"
        elif tag == "option" and self._in_cv_select:
            self._in_option = True
            self.options.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self._in_cv_select = False
        elif tag == "option":
            self._in_option = False

    def handle_data(self, data: str) -> None:
        if self._in_option and self.options:
            self.options[-1] += data.strip()


def read_form(html: str) -> FormView:
    parser = _FormParser()
    parser.feed(html)
    fields = parser.fields
    names = {f.name for f in fields}
    return FormView(
        signed_in=SIGNED_OUT_MARK not in names and "Email" in names,
        fields=fields,
        unknown_required=sorted({f.name for f in fields if f.required and f.name not in KNOWN_FIELDS
                                 and f.type != "hidden"}),
        cv_choices=[o for o in parser.options if o],
        has_message="MotivationLetter" in names,
    )


def captcha_in(html: str) -> str | None:
    low = html.lower()
    return next((m for m in CAPTCHA_MARKS if m in low), None)


def letter_message(letter_text: str) -> str:
    """The letter for the recruiter's message box: from the greeting on.
    Its first two blocks (place and date, subject) belong to a printed
    letter, not to a message. Nothing else changes: the text is the
    validated one."""
    blocks = [b.strip() for b in letter_text.strip().split("\n\n")]
    if len(blocks) > 2 and re.match(r"(Objet|Subject)\b", blocks[1]):
        blocks = blocks[2:]
    return "\n\n".join(blocks)


def cv_upload_name(candidate: Candidate) -> str:
    """The name the recruiter sees, not « cv.pdf »: CV_Prenom_Nom.pdf."""
    raw = f"CV_{candidate.first_name}_{candidate.last_name}"
    ascii_ = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9_-]+", "_", ascii_).strip("_") + ".pdf"


class HelloWorkSubmitter:
    name = "hellowork"

    def can_handle(self, url: str) -> bool:
        return bool(OFFER_URL.match(url))

    def submit(self, application: SubmissionInput, dry_run: bool) -> SubmissionResult:
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        from apply.submit.browser import site_context

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        application.captures_dir.mkdir(parents=True, exist_ok=True)
        captures: list[Path] = []

        def capture(page, label: str, selector: str | None = None) -> None:
            path = application.captures_dir / f"{stamp}-{len(captures) + 1}-{label}.png"
            if selector and page.locator(selector).count():
                page.locator(selector).first.screenshot(path=str(path))
            else:
                page.screenshot(path=str(path), full_page=False)
            captures.append(path)

        def stop(reason: str, **kw) -> SubmissionResult:
            return SubmissionResult("a_completer", reason, captures=captures, **kw)

        with site_context("hellowork") as context:
            page = context.new_page()
            page.goto(application.url, wait_until="domcontentloaded")
            try:
                page.click(COOKIES_REFUSE, timeout=4000)   # the least data shared (privacy rule)
            except PlaywrightTimeout:
                logger.info("HelloWork : pas de bandeau cookies (choix déjà fait dans ce profil)")
            if (mark := captcha_in(page.content())):
                capture(page, "captcha")
                return stop(f"contrôle anti-robot sur la page ({mark}) : jamais contourné")
            page.locator("#postuler").scroll_into_view_if_needed()
            try:
                page.wait_for_selector(f"#{FORM_ID}", timeout=15000)
            except PlaywrightTimeout:
                capture(page, "sans-formulaire")
                return stop("formulaire de candidature introuvable (offre expirée ou page changée)")
            page.wait_for_timeout(1000)
            view = read_form(page.locator("#postuler").inner_html())
            capture(page, "formulaire", "#postuler")
            if not view.signed_in:
                return stop("session HelloWork absente ou expirée (formulaire de création de compte) : "
                            "relancer « python -m apply.submit.login hellowork »", fields_seen=view.names)
            if view.unknown_required:
                return stop("champ obligatoire hors profil : " + ", ".join(view.unknown_required),
                            fields_seen=view.names,
                            question=f"HelloWork demande {', '.join(view.unknown_required)} : que répondre ?")
            if (mark := captcha_in(page.content())):
                return stop(f"contrôle anti-robot dans le formulaire ({mark}) : jamais contourné",
                            fields_seen=view.names)

            filled: list[FieldFill] = []
            cand = application.candidate
            for name, value, source in (("Firstname", cand.first_name, "profil:prénom"),
                                        ("LastName", cand.last_name, "profil:nom")):
                box = page.locator(f'[form="{FORM_ID}"][name="{name}"]')
                if box.input_value().strip() != value:
                    box.fill(value)
                    source += " (corrigé : le compte disait autre chose)"
                filled.append(FieldFill(name, value, source))
            email = page.locator(f'[form="{FORM_ID}"][name="Email"]').input_value().strip()
            same = email.lower() == cand.email.lower()
            filled.append(FieldFill("Email", email, "compte HelloWork, = profil:email" if same
                                    else "compte HelloWork, DIFFÉRENT de profil:email (non modifiable ici)"))

            message = letter_message(application.letter_text)
            if len(message) > MESSAGE_MAX:
                return stop(f"lettre de {len(message)} caractères, HelloWork en accepte {MESSAGE_MAX} : "
                            "elle serait coupée", fields_seen=view.names, filled=filled)
            if view.has_message:
                page.get_by_text("Personnaliser mon message au recruteur").first.click()
                page.locator(f'[form="{FORM_ID}"][name="MotivationLetter"]').fill(message)
                filled.append(FieldFill("MotivationLetter", f"lettre, {len(message)} caractères", "dossier:lettre.txt"))

            cv_name = cv_upload_name(cand)
            if dry_run:
                filled.append(FieldFill("CV", cv_name, "dossier:cv.pdf (téléversé seulement en mode réel : "
                                        "le choisir l'envoie aussitôt à HelloWork)"))
                capture(page, "rempli", "#postuler")
                return SubmissionResult("essai", "formulaire rempli jusqu'au bouton « Postuler », non cliqué",
                                        fields_seen=view.names, filled=filled, captures=captures)

            # Real mode: upload the validated CV, check it is the one chosen.
            page.get_by_text("Utiliser un nouveau CV").first.click()
            page.locator('input[type="file"][name="upload"]').set_input_files(
                {"name": cv_name, "mimeType": "application/pdf", "buffer": application.cv_pdf.read_bytes()})
            try:
                page.wait_for_function(
                    "(name) => { const s = document.querySelector('select[name=JweHashResume]');"
                    " return s && s.selectedOptions.length && s.selectedOptions[0].textContent.includes(name); }",
                    arg=cv_name, timeout=30000)
            except PlaywrightTimeout:
                capture(page, "cv-non-pris", "#postuler")
                return stop("le CV ciblé n'a pas été pris en compte par HelloWork : rien n'a été envoyé",
                            fields_seen=view.names, filled=filled)
            filled.append(FieldFill("CV", cv_name, "dossier:cv.pdf (téléversé)"))
            capture(page, "rempli", "#postuler")

            # From the click on, a failure leaves the send uncertain.
            try:
                page.locator(f'button[type="submit"][form="{FORM_ID}"]', has_text="Postuler").click()
                page.wait_for_function("(re) => new RegExp(re, 'i').test(document.body.innerText)",
                                       arg=CONFIRMATION.pattern, timeout=30000)
                text = CONFIRMATION.search(page.inner_text("body"))
                capture(page, "confirmation")
                return SubmissionResult("envoyee", "page de confirmation détectée", fields_seen=view.names,
                                        filled=filled, captures=captures,
                                        proof={"confirmation": text.group(0) if text else "",
                                               "capture": captures[-1].name, "url": page.url})
            except Exception as exc:
                logger.exception("HelloWork : pas de confirmation après « Postuler »")
                try:
                    capture(page, "apres-clic")
                except Exception:
                    logger.exception("HelloWork : capture après clic impossible")
                return SubmissionResult("incertain", f"« Postuler » cliqué, aucune confirmation lue "
                                        f"({type(exc).__name__})", fields_seen=view.names, filled=filled,
                                        captures=captures)

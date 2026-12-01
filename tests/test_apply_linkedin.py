"""apply/submit/linkedin.py offline (session 32): the employer's address read
from LinkedIn's « Apply » link, and the Easy Apply dialog on a synthetic
page (tests/fixtures/linkedin_apply/, file:// URLs, Chrome installed): the
trial stops before « Submit application » and discards, the real run
uploads the renamed CV, unticks « Follow », sends and reads the
confirmation. No network, no database; a throwaway browser profile.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apply.identity import load_identity
from apply.profile import Profile
from apply.submit.answers import AnswerMemory, norm
from apply.submit.base import Candidate, SubmissionInput, SubmissionResult
from apply.submit.browser import profile_dir
from apply.submit.linkedin import LinkedInSubmitter, employer_url, phone_country, question_options
from apply.submit.form import FormField

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "linkedin_apply"
EXAMPLE = load_identity(Path(__file__).resolve().parent.parent / "apply" / "identity.example.yaml")
CAND = Candidate("Camille", "Exemple", "camille@example.test", "+33 6 00 00 00 00")
SITE = "test_linkedin"
failures = 0


def check(label: str, got, expected) -> None:
    global failures
    ok = got == expected
    failures += 0 if ok else 1
    print(f"[{'OK' if ok else 'FAIL'}] {label}: {got!r}" + ("" if ok else f"  (attendu {expected!r})"))


def test_pure() -> None:
    sub = LinkedInSubmitter()
    check("LinkedIn : une offre, pas une recherche ni un autre site",
          [sub.can_handle(u) for u in ("https://www.linkedin.com/jobs/view/4485084851/",
                                       "https://fr.linkedin.com/jobs/view/123", "https://www.linkedin.com/feed/",
                                       "https://evil.test/https://www.linkedin.com/jobs/view/1")],
          [True, True, False, False])
    check("adresse de l'employeur lue dans le lien « Apply »",
          (employer_url("https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fapply%2Eworkable%2Ecom%2Fj%2FD6&urlhash=x"),
           employer_url("https://careers.example.com/1"), employer_url("https://www.linkedin.com/jobs/view/1"),
           employer_url(None)),
          ("https://apply.workable.com/j/D6", "https://careers.example.com/1", None, None))
    check("indicatif selon le numéro", (phone_country("+33 6 00 00 00 00"), phone_country("+41 79 000 00 00")),
          ("France (+33)", "Switzerland (+41)"))
    check("options d'une liste : sans « Select an option »",
          question_options(FormField("k", "select", "x", True, ["Select an option", "Yes", "No"])), ("Yes", "No"))


class FakeAts:
    """The generic submitter, replaced: records the address it was given."""
    def __init__(self) -> None:
        self.urls: list[tuple[str, bool]] = []

    def can_handle(self, url: str) -> bool:
        return url.startswith("https://")

    def submit(self, application: SubmissionInput, dry_run: bool) -> SubmissionResult:
        self.urls.append((application.url, dry_run))
        return SubmissionResult("essai", "rempli sur 1 étape(s)")


def no_model(*a):
    """The model, abstaining on every question (a profile that says nothing)."""
    return {"structured_output": {"answers": []}}


def run(tmp: Path, page: str, dry_run: bool, answers: dict[str, str] | None = None, ats=None):
    folder = tmp / f"{page.replace('.html', '')}_{'essai' if dry_run else 'reel'}"
    folder.mkdir(exist_ok=True)
    (folder / "cv.pdf").write_bytes(b"%PDF-1.4 cv")
    (folder / "lettre.pdf").write_bytes(b"%PDF-1.4 lettre")
    app = SubmissionInput(job_id=1, url=(FIXTURES / page).as_uri(), title="Data Scientist", company="Acme",
                          cv_pdf=folder / "cv.pdf", letter_pdf=folder / "lettre.pdf",
                          letter_text="Lyon, le 1er décembre\n\nMadame, Monsieur,\n\nTexte.", candidate=CAND,
                          captures_dir=folder / "captures", zone="suisse_romande", answers=answers or {})
    sub = LinkedInSubmitter(identity_loader=lambda: EXAMPLE, runner=no_model, memory=AnswerMemory(tmp / "m.yaml"),
                            site=SITE, profile_loader=lambda: Profile(facts=[], tone_rules={}), ats=ats)
    return sub.submit(app, dry_run)


def test_browser(tmp: Path) -> None:
    fake = FakeAts()
    r = run(tmp, "offre_externe.html", dry_run=True, ats=fake)
    check("lien employeur : le soumetteur générique prend l'adresse, en essai",
          (fake.urls, r.outcome, r.filled[0].value), ([("https://apply.example.com/j/ABC123", True)], "essai",
                                                      "https://apply.example.com/j/ABC123"))

    r = run(tmp, "offre_simplifiee.html", dry_run=True)
    check("simplifiée : questions inconnues → posées, rien envoyé",
          (r.outcome, [q["question"] for q in r.questions]),
          ("questions", ["Are you legally authorized to work in Switzerland?",
                         "How many years of work experience do you have with Python?", "English level"]))
    filled = {f.name: (f.value, f.source) for f in r.filled}
    check("contact du compte vérifié, indicatif choisi, CV renommé pas encore téléversé",
          (filled.get("Email address", ("",))[0], filled.get("Phone country code", ("",))[0],
           filled.get("CV")), ("camille@example.test", "France (+33)",
                               ("CV_Camille_Exemple.pdf", "dossier:cv.pdf (téléversé seulement en mode réel)")))

    given = {norm("Are you legally authorized to work in Switzerland?"): "Yes",
             norm("How many years of work experience do you have with Python?"): "4",
             norm("English level"): "Professional"}
    r = run(tmp, "offre_simplifiee.html", dry_run=True, answers=given)
    filled = {f.name: (f.value, f.source) for f in r.filled}
    check("essai : jusqu'à « Submit application », non cliqué",
          (r.outcome, r.reason), ("essai", "rempli sur 4 étape(s), « Submit application » non cliqué"))
    check("essai : prétentions annuelles en CHF depuis l'identité, réponses du candidat, lettre non demandée",
          (filled.get("What is your expected annual salary (CHF)?"), filled.get("English level"),
           any("Cover letter" in n for n in filled)),
          (("90000", "profil:pretentions"), ("Professional", "candidature"), False))
    check("essai : « suivre l'entreprise » décoché", filled.get("Follow Acme to stay up to date with their page.",
                                                                 ("",))[0], "non coché")

    r = run(tmp, "offre_simplifiee.html", dry_run=False, answers=given)
    filled = {f.name: (f.value, f.source) for f in r.filled}
    check("réel : CV renommé téléversé, envoyée avec la confirmation de LinkedIn",
          (filled.get("CV"), r.outcome, (r.proof or {}).get("confirmation")),
          (("CV_Camille_Exemple.pdf", "dossier:cv.pdf"), "envoyee", "Your application was sent"))


def main() -> None:
    test_pure()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            test_browser(Path(tmp))
        finally:
            shutil.rmtree(profile_dir(SITE), ignore_errors=True)
    print(f"{'Tous les' if not failures else failures} cas {'passés' if not failures else 'en échec'}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

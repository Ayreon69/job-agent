"""What every submitter shares: what it receives, what it returns.

A submitter knows one channel (HelloWork, an ATS, e-mail...). It gets a
validated dossier and fills the site's form with it; in dry_run it stops
just before the final click. Everything it typed is listed with where the
value comes from (profile, dossier, an answer of the candidate), so the
trace shows what was submitted in the candidate's name and why.

Outcomes, and what they mean for the candidature (apply/submit/run.py):
  - essai: dry_run finished, form filled, nothing sent; status unchanged.
  - envoyee: sent, with a proof (confirmation detected + capture).
  - a_completer: stopped before sending (CAPTCHA, account required,
    out-of-profile question, form not understood); the candidate finishes.
  - questions: stopped on questions the profile does not settle (rule 8),
    nothing sent; the candidature stays validee and the questions go to
    Telegram; the candidate's answers resume the run.
  - incertain: the final click was made but no confirmation came: maybe
    sent, maybe not. The candidature becomes a_completer with that reason
    and is never retried automatically (it could apply twice).
In dry_run the status never changes, whatever the outcome: the trial only
shows what a real run would do (a CAPTCHA seen in dry_run is worth knowing).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal, Protocol

Outcome = Literal["essai", "envoyee", "a_completer", "incertain", "questions"]


@dataclass(frozen=True)
class Candidate:
    """Only what a form may ask and the profile states (identity.yaml)."""
    first_name: str
    last_name: str
    email: str
    phone: str


@dataclass(frozen=True)
class SubmissionInput:
    job_id: int
    url: str                 # where to apply (the offer page, or the ATS link)
    title: str
    company: str | None
    cv_pdf: Path
    letter_pdf: Path
    letter_text: str
    candidate: Candidate
    captures_dir: Path       # applications/<job_id>/captures/
    zone: str = "rhone_alpes"  # the offer's geography_zone (address, tone)
    answers: dict[str, str] = field(default_factory=dict)  # earlier answers of the candidate (rule 8)
    found_on: str | None = None   # jobs.source: where the agent found the offer (linkedin, jobup, hellowork)


@dataclass
class FieldFill:
    name: str                # the field's name or label on the page
    value: str               # what was typed (a file: its name)
    source: str              # profil:email, dossier:lettre, reponse:<question>...


@dataclass
class SubmissionResult:
    outcome: Outcome
    reason: str
    fields_seen: list[str] = field(default_factory=list)
    filled: list[FieldFill] = field(default_factory=list)
    captures: list[Path] = field(default_factory=list)
    proof: dict | None = None
    question: str | None = None   # rule 8: what to ask the candidate
    questions: list[dict] = field(default_factory=list)   # [{question, options}] still to answer
    answers: dict | None = None   # how each question was answered, and from what
    retryable: bool = True        # a_completer: may the candidate relaunch it? False when a rerun cannot
                                  # help or could send twice (e.g. the site already shows it sent)

    def to_trace(self) -> dict:
        """JSON for applications.trace (paths relative to the dossier)."""
        data = asdict(self)
        data["captures"] = [p.name for p in self.captures]
        return data


class Submitter(Protocol):
    name: str      # also the switch to keep it in trials: SUBMIT_TRIAL_ONLY=hellowork,...

    def can_handle(self, url: str) -> bool: ...   # an e-mail channel will get "mailto:<address>"

    def submit(self, application: SubmissionInput, dry_run: bool) -> SubmissionResult: ...

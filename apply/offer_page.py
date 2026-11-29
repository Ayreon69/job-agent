"""Is an offer still online, and through which channel does one apply?

Checked right before a dossier is generated (ADR-015): the Phase 0 sample
(session 27) had 29 expired offers out of 100 still active in the database,
24 of them on HelloWork. Archiving waits 30 days without a sighting
(ADR-007), so the database alone can't tell.

Plain HTTP, no browser. Phase 0 showed all three sources render this
server-side:
- HelloWork serves an expired offer with HTTP 200 and the sentence
  « Cette offre d'emploi chez X n'est plus disponible », and no
  `id="postuler"` anchor. A live offer has the anchor; whether its form is
  HelloWork's own or a link to the employer's site is only known once the
  form frame loads, which needs a browser (left to the HelloWork submitter).
- jobup answers 404, or redirects away from /emplois/detail/, for an
  expired offer. A live one embeds its own `applicationOptions` in the first
  query of the page state: method FORMULAR (jobup's form) or EXTERNAL with
  `externalUrl`. Other cards on the page carry empty `applicationOptions`.
  The page also contains « n'est plus disponible » in a translation table,
  so that sentence means nothing on jobup.
- LinkedIn's guest endpoint marks a closed offer `closed-job`. It answers
  429/999 when it has had enough: liveness is then unknown, never guessed.

The parse_* functions take HTML and are tested on fixtures; fetch_* do the
network call.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger(__name__)

Liveness = Literal["en_ligne", "expiree", "inconnue"]
Channel = Literal["hellowork", "jobup", "externe", "email", "linkedin_offsite", "linkedin_easy_apply", "inconnu"]

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/128.0 Safari/537.36")
LINKEDIN_PAUSE_SECONDS = 3.0

# ATS families recognised from a destination URL (Phase 0 list, trimmed to
# the ones a destination URL can show).
ATS_PATTERNS: list[tuple[str, str]] = [
    ("greenhouse", r"greenhouse\.io"),
    ("lever", r"lever\.co"),
    ("ashby", r"ashbyhq\.com"),
    ("smartrecruiters", r"smartrecruiters\.com"),
    ("teamtailor", r"teamtailor\.com"),
    ("welcomekit", r"welcometothejungle\.com|welcomekit\.co"),
    ("workday", r"myworkdayjobs\.com|myworkday\.com"),
    ("taleo", r"taleo\.net"),
    ("successfactors", r"successfactors\.(?:com|eu)|jobs\.sap\.com|contactrh\.com"),
    ("workable", r"workable\.com"),
    ("recruitee", r"recruitee\.com"),
    ("personio", r"personio\.(?:de|com|ch)"),
    ("softgarden", r"softgarden\.(?:io|de)"),
    ("umantis", r"umantis\.com"),
    ("refline", r"refline\.ch"),
    ("jobvite", r"jobvite\.com"),
    ("icims", r"icims\.com"),
]

_APOSTROPHE = r"(?:'|’|&#39;|&#x27;)"
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_APPLY_CONTEXT_RE = re.compile(r"candidat|postul|\bcv\b|curriculum|apply|application|send|envoy", re.I)
_NOT_APPLY_LOCAL_RE = re.compile(r"^(dpo|privacy|datenschutz|rgpd|gdpr|noreply|no-reply|info|contact|support|webmaster)$", re.I)


@dataclass
class OfferPageStatus:
    liveness: Liveness
    channel: Channel
    destination: str | None = None  # employer URL or e-mail address, when known
    ats: str | None = None
    detail: str = ""


def ats_of(url: str) -> str | None:
    for name, pattern in ATS_PATTERNS:
        if re.search(pattern, url, re.I):
            return name
    return None


def application_emails(description: str | None) -> list[str]:
    """Addresses written in the offer that take applications: an
    application word in the same sentence, before the address, and not a
    privacy or no-reply mailbox. Never a guessed address (brief, rule of the
    e-mail channel)."""
    text = description or ""
    found: set[str] = set()
    for m in _EMAIL_RE.finditer(text):
        if _NOT_APPLY_LOCAL_RE.match(m.group(0).split("@")[0]):
            continue
        # The application word must be in the same sentence as the address.
        before = re.split(r"[.!?\n]\s", text[max(0, m.start() - 120):m.start()])[-1]
        if _APPLY_CONTEXT_RE.search(before):
            found.add(m.group(0))
    return sorted(found)


def parse_hellowork(html: str) -> OfferPageStatus:
    # The company name sits in a link between the two halves of the sentence.
    if re.search(rf"Cette offre d{_APOSTROPHE}emploi[\s\S]{{0,600}}?n{_APOSTROPHE}est plus disponible", html):
        return OfferPageStatus("expiree", "inconnu", detail="HelloWork : « n'est plus disponible »")
    if 'id="postuler"' in html:
        return OfferPageStatus("en_ligne", "hellowork",
                               detail="bouton Postuler présent ; formulaire HelloWork ou lien employeur (vu au soumetteur)")
    raise ValueError("Page HelloWork sans marqueur d'expiration ni ancre #postuler : structure changée ?")


def _first_application_options(html: str) -> dict | None:
    """The first non-empty `applicationOptions` object: the offer's own (the
    detail query comes first in jobup's page state)."""
    for m in re.finditer(r'"applicationOptions":(\{[^{}]*\})', html):
        raw = m.group(1).replace("\\u002F", "/")
        if raw == "{}":
            continue
        # jobup's state is JavaScript, not JSON: `undefined` may appear.
        return json.loads(re.sub(r":undefined\b", ":null", raw))
    return None


def parse_jobup(html: str, final_url: str) -> OfferPageStatus:
    if "/emplois/detail/" not in final_url and "/jobs/detail/" not in final_url:
        return OfferPageStatus("expiree", "inconnu", detail=f"jobup : redirigé vers {final_url}")
    options = _first_application_options(html)
    if options is None:
        raise ValueError("Page jobup détail sans applicationOptions : structure changée ?")
    method = options.get("method")
    if method == "APPLICATION_METHOD.EXTERNAL":
        url = options.get("externalUrl")
        return OfferPageStatus("en_ligne", "externe", destination=url, ats=ats_of(url or ""),
                               detail="jobup : candidature sur le site de l'employeur")
    if method == "APPLICATION_METHOD.FORMULAR":
        return OfferPageStatus("en_ligne", "jobup", detail="jobup : formulaire jobup")
    return OfferPageStatus("en_ligne", "inconnu", detail=f"jobup : méthode {method!r} inconnue")


def parse_linkedin_guest(html: str) -> OfferPageStatus:
    if "closed-job" in html or "No longer accepting applications" in html:
        return OfferPageStatus("expiree", "inconnu", detail="LinkedIn : No longer accepting applications")
    if "offsite" in html:
        return OfferPageStatus("en_ligne", "linkedin_offsite",
                               detail="LinkedIn : candidature externe, lien visible seulement connecté")
    return OfferPageStatus("en_ligne", "linkedin_easy_apply", detail="LinkedIn : candidature simplifiée")


def _get(url: str, accept_language: str) -> tuple[int, str, str]:
    """(status, final URL, body). An HTTP error status is returned, not
    raised; a network failure raises."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": accept_language})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.url, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, url, ""


def check_offer(source: str, url: str, source_id: str, description: str | None) -> OfferPageStatus:
    """Liveness and channel of one offer. An address written in the offer
    turns the channel into `email`, whatever the source's button says."""
    if source == "hellowork":
        status_code, final_url, html = _get(url, "fr-FR,fr;q=0.9")
        if status_code in (404, 410):
            status = OfferPageStatus("expiree", "inconnu", detail=f"HelloWork : HTTP {status_code}")
        elif status_code != 200:
            raise RuntimeError(f"HelloWork a répondu HTTP {status_code} pour {url}")
        else:
            status = parse_hellowork(html)
    elif source == "jobup":
        status_code, final_url, html = _get(url, "fr-FR,fr;q=0.9")
        if status_code in (404, 410):
            status = OfferPageStatus("expiree", "inconnu", detail=f"jobup : HTTP {status_code}")
        elif status_code != 200:
            raise RuntimeError(f"jobup a répondu HTTP {status_code} pour {url}")
        else:
            status = parse_jobup(html, final_url)
    elif source == "linkedin":
        time.sleep(LINKEDIN_PAUSE_SECONDS)
        status_code, _, html = _get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{source_id}", "en-US,en;q=0.9")
        if status_code in (404, 410):
            status = OfferPageStatus("expiree", "inconnu", detail=f"LinkedIn : HTTP {status_code}")
        elif status_code in (429, 999):
            status = OfferPageStatus("inconnue", "inconnu", detail=f"LinkedIn refuse les requêtes (HTTP {status_code})")
        elif status_code != 200:
            raise RuntimeError(f"LinkedIn a répondu HTTP {status_code} pour l'offre {source_id}")
        else:
            status = parse_linkedin_guest(html)
    else:
        raise ValueError(f"Source inconnue : {source!r}")

    emails = application_emails(description)
    if status.liveness != "expiree" and emails:
        status = OfferPageStatus(status.liveness, "email", destination=emails[0], detail=status.detail
                                 + f" ; adresse de candidature dans l'annonce : {emails[0]}")
    logger.info("offre %s (%s) : %s, canal %s — %s", source_id, source, status.liveness, status.channel, status.detail)
    return status

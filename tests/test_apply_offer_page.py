"""Tests for apply/offer_page.py: liveness and channel from page HTML.

Fixtures in tests/fixtures/offer_pages/ are short excerpts of real pages
(session 27): the HelloWork apply anchor, HelloWork's expiry sentence (the
company name sits in a link between its two halves), and the first
`applicationOptions` of a jobup page followed by an empty one from another
card. The jobup fixtures also carry « n'est plus disponible », as the real
pages do in a translation table: it must not mean expired on jobup.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apply.offer_page import (application_emails, ats_of, parse_hellowork, parse_jobup,
                              parse_linkedin_guest)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "offer_pages"
DETAIL = "https://www.jobup.ch/fr/emplois/detail/90de88e0-cebe-436b-9739-f91ae9f874b2/"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_hellowork_live_offer_has_the_apply_anchor() -> None:
    status = parse_hellowork(_read("hellowork_live.html"))
    assert (status.liveness, status.channel) == ("en_ligne", "hellowork"), status


def test_hellowork_expired_offer_is_detected_despite_the_company_link() -> None:
    status = parse_hellowork(_read("hellowork_expired.html"))
    assert status.liveness == "expiree", status


def test_hellowork_unknown_structure_raises() -> None:
    try:
        parse_hellowork("<html><body>Rien de reconnaissable</body></html>")
    except ValueError:
        return
    raise AssertionError("une page sans marqueur doit lever, pas être devinée")


def test_jobup_external_reads_the_offer_own_options() -> None:
    status = parse_jobup(_read("jobup_external.html"), DETAIL)
    assert (status.liveness, status.channel, status.ats) == ("en_ligne", "externe", "smartrecruiters"), status
    assert status.destination and status.destination.startswith("https://jobs.smartrecruiters.com/"), status


def test_jobup_native_form() -> None:
    status = parse_jobup(_read("jobup_native.html"), DETAIL)
    assert (status.liveness, status.channel) == ("en_ligne", "jobup"), status


def test_jobup_redirect_away_from_detail_means_expired() -> None:
    status = parse_jobup(_read("jobup_native.html"), "https://www.jobup.ch/fr/emplois/informatique-telecommunications/")
    assert status.liveness == "expiree", status


def test_linkedin_guest_markers() -> None:
    assert parse_linkedin_guest('<div class="closed-job">No longer accepting applications</div>').liveness == "expiree"
    assert parse_linkedin_guest('<a class="apply-button__offsite-apply-icon-svg">').channel == "linkedin_offsite"
    assert parse_linkedin_guest("<button>Easy Apply</button>").channel == "linkedin_easy_apply"


def test_application_emails_keep_only_addresses_that_take_applications() -> None:
    text = ("Envoyez votre CV à recrutement@acme.ch avant le 10 mai. "
            "Pour vos données personnelles : dpo@acme.ch. Infos générales : hello@acme.ch.")
    assert application_emails(text) == ["recrutement@acme.ch"], application_emails(text)
    assert application_emails(None) == []


def test_ats_of() -> None:
    assert ats_of("https://apply.workable.com/debiopharm/j/8B3589E44F/") == "workable"
    assert ats_of("https://skyguide.contactrh.com/jobs/5040/44591963") == "successfactors"
    assert ats_of("https://www.example.com/careers") is None


def main() -> None:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failures = 0
    for test in tests:
        try:
            test()
            print(f"[OK] {test.__name__}")
        except Exception as exc:  # reported per test, the run fails below
            failures += 1
            print(f"[FAIL] {test.__name__}: {exc!r}")
    print(f"\n{len(tests) - failures}/{len(tests)} tests passés")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

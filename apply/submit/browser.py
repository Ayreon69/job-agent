"""The browser the submitters drive: Google Chrome as installed on the PC,
with a profile of its own per site, kept in `applications/.navigateur/<site>/`
(outside git like every dossier).

The candidate signs in to a site once, by hand, in that profile
(`python -m apply.submit.login <site>`). That login runs Chrome as a plain
program, not driven by Playwright: a driven browser announces itself as
automated and sign-in pages (Google's above all) refuse it. Hiding that
signal would be getting around an anti-robot check, which the project never
does. The submitter then reuses the session; neither the password nor the
session cookie ever passes through this code, the profile folder is the
browser's own.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from apply.prepare import APPLICATIONS_DIR

PROFILES_DIR = APPLICATIONS_DIR / ".navigateur"
CHANNEL = "chrome"   # the same browser for the login and the submitter: a profile is not portable
CHROME_PATHS = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
]


def profile_dir(site: str) -> Path:
    if not site.isidentifier():
        raise ValueError(f"nom de site invalide : {site!r}")
    return PROFILES_DIR / site


def chrome_exe() -> Path:
    for path in CHROME_PATHS:
        if path.is_file():
            return path
    raise RuntimeError("Google Chrome introuvable : l'installer, ou adapter CHROME_PATHS")


@contextmanager
def site_context(site: str, *, headless: bool = True) -> Iterator["BrowserContext"]:  # noqa: F821
    """A persistent browser context on the site's profile. Playwright is
    imported here: the API and the bot's other paths never load it."""
    from playwright.sync_api import sync_playwright

    folder = profile_dir(site)
    folder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(folder), channel=CHANNEL, headless=headless, locale="fr-FR",
            viewport={"width": 1280, "height": 900},
        )
        try:
            yield context
        finally:
            context.close()

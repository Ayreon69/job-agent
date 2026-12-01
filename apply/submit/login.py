"""Sign in to a site once, by hand, in the submitters' browser profile.

    .venv/Scripts/python.exe -m apply.submit.login hellowork

A Chrome window opens on the site, launched as a plain program (not driven
by Playwright, see apply/submit/browser.py): sign in as usual, then close
the window. The session stays in applications/.navigateur/<site>/ and the
submitter reuses it. Nothing here reads or stores the password.
"""

from __future__ import annotations

import argparse
import subprocess

from apply.submit.browser import chrome_exe, profile_dir

START_PAGES = {
    "hellowork": "https://www.hellowork.com/fr-fr/",
    "jobup": "https://www.jobup.ch/fr/",
    "linkedin": "https://www.linkedin.com/login",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Se connecter à un site dans le profil des soumetteurs")
    parser.add_argument("site", choices=sorted(START_PAGES))
    args = parser.parse_args()
    folder = profile_dir(args.site)
    folder.mkdir(parents=True, exist_ok=True)
    print(f"Profil : {folder}")
    print("Connecte-toi dans la fenêtre Chrome qui s'ouvre, puis ferme-la.")
    # A profile of its own (--user-data-dir): a separate Chrome instance,
    # whatever Chrome windows are already open; wait() ends when it closes.
    subprocess.run([str(chrome_exe()), f"--user-data-dir={folder}", "--no-first-run",
                    "--no-default-browser-check", "--new-window", START_PAGES[args.site]], check=False)
    print("Fenêtre fermée : session enregistrée.")


if __name__ == "__main__":
    main()

"""Contact details and fixed CV landmarks: `scoring/profile/identity.yaml`.

Outside git like the rest of the profile, and never sent to the model: a
phone number or an address is not evidence of a skill, and the template
inserts them itself (apply/render.py). The model only writes the parts that
must be tailored to the offer, each tied to a profile chunk.

Format: see `apply/identity.example.yaml`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

IDENTITY_PATH = Path(__file__).resolve().parents[2] / "core" / "scoring" / "profile" / "identity.yaml"
SWISS_ZONES = ("suisse_romande", "suisse_autre")


@dataclass
class Identity:
    data: dict

    def __getitem__(self, key: str):
        return self.data[key]

    def address(self, zone: str) -> dict:
        return self.data["addresses"]["suisse" if zone in SWISS_ZONES else "france"]

    def salary(self, zone: str) -> int | None:
        """Annual gross expectation for the offer's country (€ in France,
        CHF in Switzerland), or None if the candidate set none."""
        value = (self.data.get("salary_expectations") or {}).get("suisse" if zone in SWISS_ZONES else "france")
        return int(value) if value else None

    def seniority_years(self, today: date) -> int:
        """Whole years since the first permanent job's start (the profile
        says « 3,5 ans ou plus selon la date de la candidature »)."""
        year, month = (int(x) for x in str(self.data["experience"][0]["start"]).split("-"))
        return (today.year - year) - (1 if today.month < month else 0)

    @property
    def experience_chunks(self) -> dict[str, list[str]]:
        return {e["key"]: list(e["chunks"]) for e in self.data["experience"]}

    @property
    def title_choices(self) -> list[str]:
        """Titles the current job may carry, one per dossier (the model picks
        the one that fits the offer, never both together). Empty: the fixed
        `title` is used."""
        return list(self.data["experience"][0].get("title_choices") or [])

    @property
    def project_chunks(self) -> list[str]:
        return list(self.data["projects"])

    def numbers_text(self, today: date) -> str:
        """Numbers the dossier may state that come from here, not from the
        profile text: seniority, dates, notice period."""
        parts = [f"{self.seniority_years(today)} ans", str(today.year)]
        parts += [e["dates"]["fr"] + " " + str(e["start"]) for e in self.data["experience"]]
        parts += [d["dates"] for d in self.data["education"]]
        parts += [str(c["year"]) for c in self.data["certifications"]]
        parts += [self.data["availability"]["fr"]]
        return " ".join(parts)


REQUIRED = ("name", "email", "phone", "links", "addresses", "availability", "languages", "experience",
            "projects", "education", "certifications", "nationality")


def load_identity(path: Path = IDENTITY_PATH) -> Identity:
    if not path.is_file():
        raise RuntimeError(f"{path} introuvable : le créer depuis apply/identity.example.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    missing = [k for k in REQUIRED if k not in data]
    if missing:
        raise RuntimeError(f"{path} : clés manquantes {missing}")
    if set(data["addresses"]) != {"france", "suisse"}:
        raise RuntimeError(f"{path} : addresses doit avoir exactement 'france' et 'suisse'")
    return Identity(data)

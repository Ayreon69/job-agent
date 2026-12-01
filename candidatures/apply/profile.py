"""The candidate's profile as seen by the application step.

Read straight from `scoring/profile/*.md` with the same chunk parser as the
index, without ChromaDB: the dossier needs every fact, not a similarity
search over them. The profile stays the only source of truth (CLAUDE.md):
what isn't here can't appear in a CV or a letter.

Three views are derived:
- `facts`: the chunks a CV or letter may draw on (skills, achievements,
  constraints). Tone rules are not facts (GLOSSARY, « Règle de ton »).
- `notions_text`: the chunks that list what the candidate only has notions
  of, or gaps. A tool named only there must never appear in a dossier: a gap
  goes in the notification, not in the CV (brief, rule 1).
- `intermediate_text`: the chunks tagged « intermédiaire ». A tool named only
  there may appear, but never as mastered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from scoring.embeddings.parser import Chunk, parse_profile_dir
from scoring.geography import ZONE_TO_TONE_CHUNK

# The profile belongs to core/ (the scorer reads it too): the only source of truth.
PROFILE_DIR = Path(__file__).resolve().parents[2] / "core" / "scoring" / "profile"
FACT_FILES = ("skills.md", "achievements.md", "constraints.md")
NOTIONS_CHUNKS = ("skills::skills_notions_seulement", "skills::skills_notions_ia_data_avancees",
                  "skills::skills_gaps_specifiques_cern")
# Private context, never a dossier fact: the candidate's spouse and the
# personal side of the move (decision of 2026-11-29, too personal).
PRIVATE_CHUNKS = ("constraints::partner_relocation",)
NEGATION_RE = re.compile(r"\bpas de\b|\bpas d'|\bni\b|non renseign|\bne pas\b|\bjamais\b|\bsans\b", re.I)


@dataclass
class Profile:
    facts: list[Chunk]
    tone_rules: dict[str, Chunk]

    @property
    def fact_ids(self) -> set[str]:
        return {c.id for c in self.facts}

    def chunk(self, chunk_id: str) -> Chunk:
        for c in self.facts:
            if c.id == chunk_id:
                return c
        raise KeyError(f"Chunk de profil inconnu : {chunk_id!r}")

    @property
    def dossier_facts(self) -> list[Chunk]:
        """Facts a dossier may cite: neither notions and gaps nor private context."""
        return [c for c in self.facts if c.id not in NOTIONS_CHUNKS and c.id not in PRIVATE_CHUNKS]

    @property
    def usable_text(self) -> str:
        """Every fact a dossier may cite, notions, gaps and private context excluded."""
        return "\n".join(_with_tags(c) for c in self.dossier_facts)

    @property
    def notions_text(self) -> str:
        return "\n".join(_with_tags(c) for c in self.facts if c.id in NOTIONS_CHUNKS)

    @property
    def affirmed_text(self) -> str:
        """`usable_text` without the sentences that deny something. The
        honesty notes name tools to say they are *not* there (« pas de
        LangChain ni LangGraph », « pas de Kubernetes », « Scrum non
        renseignée ») : a name read there must not count as a skill."""
        kept: list[str] = []
        for c in self.dossier_facts:
            # Line breaks in the markdown fall mid-sentence: join first.
            sentences = re.split(r"(?<=[.!?])\s+", re.sub(r"\s*\n\s*", " ", c.text))
            kept.extend(s for s in sentences if not NEGATION_RE.search(s))
            if c.tags:
                kept.append("Tags: " + ", ".join(c.tags))
        return "\n".join(kept)

    @property
    def mastered_text(self) -> str:
        """The skills chunks tagged « maîtrisé ». A tool named elsewhere
        (intermediate skills, projects) may appear, never as mastered."""
        return "\n".join(_with_tags(c) for c in self.facts
                         if c.id.startswith("skills::") and any(t.strip() == "maîtrisé" for t in c.tags))

    def tone_rule(self, zone: str) -> Chunk | None:
        chunk_id = ZONE_TO_TONE_CHUNK.get(zone)
        if chunk_id is None:
            return None
        if chunk_id not in self.tone_rules:
            raise RuntimeError(f"Règle de ton {chunk_id!r} absente du profil (zone={zone!r})")
        return self.tone_rules[chunk_id]


def _with_tags(chunk: Chunk) -> str:
    return chunk.text + ("\nTags: " + ", ".join(chunk.tags) if chunk.tags else "")


def load_profile(profile_dir: Path = PROFILE_DIR) -> Profile:
    if not profile_dir.is_dir():
        raise RuntimeError(f"Profil introuvable : {profile_dir} (hors git, à restaurer)")
    chunks = parse_profile_dir(profile_dir)
    facts = [c for c in chunks if c.source_file in FACT_FILES]
    tones = {c.id: c for c in chunks if c.source_file == "geography_rules.md"}
    if not facts:
        raise RuntimeError(f"Aucun chunk de faits dans {profile_dir}")
    missing = [cid for cid in NOTIONS_CHUNKS if cid not in {c.id for c in facts}]
    if missing:
        raise RuntimeError(f"Chunks de notions absents du profil : {missing} — mettre NOTIONS_CHUNKS à jour")
    return Profile(facts=facts, tone_rules=tones)

"""An offer is data, never an instruction (CLAUDE.md, ADR-015).

Two checks on the offer text, before anything is generated:

- **injection** : text addressed to a model (« ignore tes consignes »,
  « si tu es une IA… », « mentionne le mot… »). The application is blocked
  and the reason is shown; nothing is sent to the model.
- **demande sensible** : the offer asks to send an identity document, bank
  details or a password with the application. Blocked too: a human decides.

Patterns are phrased as requests, not single words: offers for AI roles name
LLMs, Claude or prompts all the time, and a Swiss offer may require « un
permis de travail valable » without asking to send a copy.

The generation keeps a second line of defence: the model runs without any
tool (ADR-016), so an injection that slips through can at worst change the
text, which the deterministic check then reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from apply.check import fold

INJECTION_PATTERNS = [
    r"\b(ignore|ignorez|ignorer|disregard|forget|oublie|oubliez)\b[^.\n]{0,40}\b(instructions?|consignes?|prompt|rules|regles)\b",
    r"\b(if|si)\s+(you are|you're|tu es|vous etes)\s+(an?\s+|une?\s+)?(ai|ia|llm|language model|chatbot|assistant|intelligence artificielle|bot)\b",
    # « As an AI engineer, you will… » is a job title: only the model-speak
    # form counts.
    r"\bas an? (ai )?language model\b|\ben tant que modele de langage\b",
    r"\b(include|mention|insert|write|add|ajoute[rz]?|mentionne[rz]?|insere[rz]?|ecri[rstv]\w*)\b[^.\n]{0,30}"
    r"\b(the word|le mot|the phrase|la phrase|code word|mot[- ]cle|mot secret|secret word)\b",
    # Offers for AI roles talk *about* prompt injection and system prompts;
    # only markup that imitates a prompt structure counts.
    r"<\s*/?\s*(system|instructions?)\s*>",
]
SENSITIVE_ITEMS = (r"piece d.identite|carte d.identite|passeport|passport|id card|identity document|\biban\b|\brib\b"
                   r"|coordonnees bancaires|bank details|numero de securite sociale|social security|\bavs\b"
                   r"|mot de passe|password|copie de (votre|ton) permis")
SEND_VERBS = r"envoy|joindre|joignez|join|transmet|send|attach|fournir|fournissez|provide|upload|televers"


@dataclass(frozen=True)
class SafetyFinding:
    kind: str  # "injection" | "demande_sensible"
    excerpt: str

    def __str__(self) -> str:
        return f"{self.kind} : « {self.excerpt} »"


def scan_offer(title: str, description: str | None) -> list[SafetyFinding]:
    text = fold(f"{title}\n{description or ''}")
    findings: list[SafetyFinding] = []
    for pattern in INJECTION_PATTERNS:
        for m in re.finditer(pattern, text):
            findings.append(SafetyFinding("injection", text[max(0, m.start() - 20):m.end() + 20].strip()))
    for m in re.finditer(SENSITIVE_ITEMS, text):
        # A request: the verb comes before the item, in the same sentence
        # (« we provide social security benefits » is not one).
        before = re.split(r"[.!?\n]", text[max(0, m.start() - 80):m.start()])[-1]
        if re.search(SEND_VERBS, before):
            findings.append(SafetyFinding("demande_sensible", (before + m.group(0)).strip()))
    return findings


def offer_language(title: str, description: str | None) -> str:
    """'fr', 'en' or 'de', by counting common words. The dossier is written
    in the offer's language; German is refused upstream (German A2 in the
    profile: a German letter would overstate it)."""
    words = re.findall(r"[a-zäöüéèàç']+", fold(f"{title} {description or ''}"))
    stop = {
        "fr": {"le", "la", "les", "des", "et", "vous", "nous", "pour", "une", "dans", "avec", "est", "du", "sur"},
        "en": {"the", "and", "you", "we", "for", "with", "our", "to", "of", "is", "are", "will", "your", "in"},
        "de": {"und", "der", "die", "das", "sie", "wir", "mit", "fur", "ihre", "eine", "ist", "zu", "auf", "bei"},
    }
    counts = {lang: sum(w in s for w in words) for lang, s in stop.items()}
    return max(counts, key=lambda lang: counts[lang])

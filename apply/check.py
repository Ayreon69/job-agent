"""Deterministic check of a generated dossier against the profile (rule 1).

The model rewrites and reorders; it must not add. After every generation,
this module looks for what a model typically adds:

- **nombre** : every number must exist in the profile (or in the derived
  facts computed in Python: seniority, years). « +70 % » when the profile
  says « 10 heures à 35 minutes » fails here.
- **outil** : a tool or technology from `TECH_TERMS` that the usable profile
  doesn't name (Linux, Excel, sentence-transformers…).
- **notion** : a tool the profile names only as a notion or a gap (AWS,
  PyTorch, LangChain…). A gap goes in the notification, never in the CV.
- **niveau** : an intermediate skill presented as mastered (« expert
  FastAPI »).
- **langue** : a language or a level the profile doesn't give.
- **diplome** / **certification** : one the profile doesn't give.
- **mobilite** : in the France zone, any mention of mobility, even negated
  (CLAUDE.md; the analysis may remind it, a CV or letter never says it).
- **fait_entreprise** : the fact about the company must be quoted word for
  word from the offer (ADR-013: no web search, so the offer is the only
  source).

Matching is lexical on purpose: it is predictable, testable and explains
itself (« outil "Linux" absent du profil »). It can miss a paraphrase; it
never invents a failure the reader can't verify.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

TECH_TERMS = [
    # Languages and data tools
    "Python", "SQL", "SAS", "DAX", "Power Query", "VBA", "Java", "Scala", "C++", "C#", "JavaScript", "TypeScript",
    "Rust", "Julia", "MATLAB", "Stata", "SPSS", "PineScript", "Bash", "PowerShell",
    "pandas", "numpy", "scipy", "scikit-learn", "statsmodels", "XGBoost", "LightGBM", "CatBoost",
    "PyTorch", "TensorFlow", "Keras", "Hugging Face", "sentence-transformers", "spaCy", "NLTK", "OpenCV",
    "Whisper", "Gradio", "Streamlit", "Flask", "Django", "FastAPI", "Playwright", "Selenium",
    "BeautifulSoup", "Scrapy", "smtplib", "Brevo",
    # BI and storage
    "Power BI", "Tableau", "Looker", "Qlik", "Excel", "Google Sheets", "Snowflake", "Databricks", "Spark",
    "Hadoop", "BigQuery", "Redshift", "PostgreSQL", "MySQL", "SQL Server", "Oracle", "MongoDB", "SQLite",
    "Elasticsearch", "ChromaDB", "Pinecone", "Weaviate", "Qdrant", "FAISS", "dbt", "Airflow", "Kafka",
    # AI stack
    "LangChain", "LangGraph", "LlamaIndex", "Langfuse", "Ragas", "MLflow", "Kubeflow", "OpenAI", "GPT",
    "Mistral", "Claude", "Gemini", "Llama", "Copilot", "Claude Code", "MCP", "RAG", "fine-tuning",
    "deep learning", "computer vision", "reinforcement learning",
    # Platforms and ops
    "AWS", "Azure", "GCP", "Google Cloud", "Docker", "Kubernetes", "Terraform", "Linux", "Unix", "Git",
    "GitHub", "GitHub Actions", "GitLab", "Jenkins", "CI/CD", "Vercel",
    "Jira", "Confluence", "Scrum", "Kanban", "SAP", "Salesforce",
]

# Matched with their case: as common words (« I excel at »), they mean
# something else.
CASE_SENSITIVE = {"Excel"}

LANGUAGE_WORDS = {
    "francais": "français", "french": "français", "anglais": "anglais", "english": "anglais",
    "allemand": "allemand", "german": "allemand", "deutsch": "allemand", "espagnol": "espagnol",
    "spanish": "espagnol", "italien": "italien", "italian": "italien", "portugais": "portugais",
    "portuguese": "portugais", "arabe": "arabe", "arabic": "arabe", "chinois": "chinois",
    "mandarin": "chinois", "neerlandais": "néerlandais", "dutch": "néerlandais", "russe": "russe",
    "russian": "russe", "japonais": "japonais", "japanese": "japonais",
}
# Levels the profile gives: English B2 (« courant » at work), German A2.
LEVEL_RULES = [
    (r"\b(anglais|english)\W{1,3}(c1|c2|bilingue|bilingual|natif|native|langue maternelle)\b", "anglais au-delà de B2"),
    (r"\b(allemand|german|deutsch)\W{1,3}(courant|fluent|professionnel|professional|b1|b2|c1|c2|bilingue|bilingual)\b",
     "allemand au-delà de A2"),
    (r"\b(c1|c2)\b", "niveau C1/C2"),
]
DEGREE_RULES = [
    r"\bdoctorat\b", r"\bph\.?\s?d\b", r"\bmba\b", r"diplome d.ingenieur", r"engineering degree",
    r"\bingenieur diplome\b", r"\bdut\b", r"\bbts\b", r"grande ecole", r"\bhec\b", r"polytechnique",
]
CERTIFICATION_TERMS = [
    "AWS Certified", "Azure Fundamentals", "AZ-900", "DP-900", "PL-300", "PMP", "PRINCE2", "Scrum Master",
    "PSM", "TOEIC", "TOEFL", "IELTS", "CFA", "FRM", "ITIL", "Six Sigma", "Google Data Analytics",
]
MOBILITY_RE = re.compile(
    r"\bmobilit|\breloc|demenag|\binternational|\bexpatri|\bconjoint|\bepouse\b|\bspouse\b|\bwife\b|\bhusband\b"
    r"|\bsuisse\b|\bswitzerland\b|\bgeneve\b|\bgeneva\b|\blausanne\b|\bemirats\b|\bdubai\b|\betranger\b|\babroad\b|\bvisa\b")
MASTERY_RE = re.compile(r"\b(maitris\w*|expert\w*|avance\w*|advanced|proficien\w*|mastery|senior|confirme\w*)\b")
FRANCE_ZONES = ("rhone_alpes", "autre_france")
# Private life, refused in every zone (decision of 2026-11-29): the spouse,
# the family and the personal reasons for moving never enter a dossier. In
# Switzerland the move is stated as a practical fact (housing available).
PRIVATE_RE = re.compile(r"\bconjoint|\bepouse\b|\bma femme\b|\bmon mari\b|\bwife\b|\bhusband\b|\bspouse\b"
                        r"|\bmy partner\b|\bma famille\b|\bmy family\b|\bcouple\b")


@dataclass(frozen=True)
class Issue:
    kind: str
    value: str
    where: str

    def __str__(self) -> str:
        return f"{self.kind} « {self.value} » ({self.where})"


def fold(text: str) -> str:
    """Lowercase, no accents, typographic apostrophes and spaces unified."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[   ]", " ", text.replace("’", "'")).lower()


def _term_re(term: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w+#])" + re.escape(fold(term)) + r"(?![\w+#])")


def _numbers(text: str) -> set[str]:
    """Numbers, normalised: thousand separators dropped (22 000, 22,000,
    22'000 -> 22000), decimal comma as point (0,89 -> 0.89)."""
    found = set()
    for m in re.finditer(r"\d[\d\s',.]*\d|\d", fold(text)):
        raw = m.group(0).strip().rstrip(".,")
        if re.fullmatch(r"\d{1,3}(?:[\s',.]\d{3})+", raw):
            found.add(re.sub(r"[\s',.]", "", raw))
        else:
            for part in re.split(r"\s+", raw):
                part = part.strip(".,'")
                if part:
                    found.add(part.replace(",", "."))
    return found


@dataclass(frozen=True)
class CheckContext:
    """What the check compares against, built from the profile (see
    apply/profile.py) and from the facts Python derives itself."""
    affirmed: str          # usable profile, negated sentences removed
    notions: str           # notions and gaps only
    mastered: str          # skills tagged « maîtrisé »
    allowed_numbers: frozenset[str]
    zone: str


def allowed_numbers(*texts: str) -> frozenset[str]:
    found: set[str] = set()
    for text in texts:
        found |= _numbers(text)
    return frozenset(found)


def _found(term: str, original: str, folded: str) -> re.Match[str] | None:
    if term in CASE_SENSITIVE:
        return re.search(r"(?<![\w+#])" + re.escape(term) + r"(?![\w+#])", original)
    return _term_re(term).search(folded)


def check_text(text: str, where: str, ctx: CheckContext) -> list[Issue]:
    issues: list[Issue] = []
    folded = fold(text)
    affirmed_f, notions_f, mastered_f = fold(ctx.affirmed), fold(ctx.notions), fold(ctx.mastered)

    for number in sorted(_numbers(text) - ctx.allowed_numbers):
        issues.append(Issue("nombre", number, where))

    seen: set[str] = set()
    for term in TECH_TERMS:
        key = fold(term)
        if key in seen:
            continue
        seen.add(key)
        if not _found(term, text, folded):
            continue
        if _found(term, ctx.affirmed, affirmed_f):
            if not _term_re(term).search(mastered_f):
                for m in _term_re(term).finditer(folded):
                    # Same list item only: « DAX avancé, Tableau » says
                    # nothing about Tableau.
                    left = re.split(r"[,;()·\n.:]", folded[max(0, m.start() - 40):m.start()])[-1]
                    right = re.split(r"[,;()·\n.:]", folded[m.end():m.end() + 40])[0]
                    if MASTERY_RE.search(left) or MASTERY_RE.search(right):
                        issues.append(Issue("niveau", term, where))
                        break
            continue
        issues.append(Issue("notion" if _term_re(term).search(notions_f) else "outil", term, where))

    for word, language in LANGUAGE_WORDS.items():
        if re.search(rf"\b{word}\b", folded) and language not in ("français", "anglais", "allemand"):
            issues.append(Issue("langue", language, where))
    for pattern, label in LEVEL_RULES:
        if re.search(pattern, folded):
            issues.append(Issue("langue", label, where))

    for pattern in DEGREE_RULES:
        m = re.search(pattern, folded)
        if m and not re.search(pattern, affirmed_f):
            issues.append(Issue("diplome", m.group(0), where))
    for cert in CERTIFICATION_TERMS:
        if _term_re(cert).search(folded) and not _term_re(cert).search(affirmed_f):
            issues.append(Issue("certification", cert, where))

    for m in PRIVATE_RE.finditer(folded):
        issues.append(Issue("vie_privee", m.group(0).strip(), where))
    if ctx.zone in FRANCE_ZONES:
        for m in MOBILITY_RE.finditer(folded):
            issues.append(Issue("mobilite", m.group(0).strip(), where))
    return issues


def quote_in_offer(quote: str, offer_text: str) -> bool:
    squash = lambda s: re.sub(r"\s+", " ", fold(s)).strip(" .")  # noqa: E731
    return bool(quote.strip()) and squash(quote) in squash(offer_text)

"""Pydantic request/response models for the API — pure serialization shapes,
no business logic. See orchestrator/agent.py and storage/db.py for the
actual data these mirror.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class HealthChecks(BaseModel):
    mistral_key_present: bool = Field(description="MISTRAL_API_KEY is set and non-empty in the environment — presence only, not validity (a real Mistral call would be needed to verify the key actually works, which /health deliberately avoids)")
    embeddings_loaded: bool | None = Field(description="The sentence-transformers model + ChromaDB client singletons (session 6) were constructed successfully at startup, or null if API_MODE=readonly (Render deployment follow-up) — the check doesn't apply since this deployment mode never loads them by design")
    database_accessible: bool = Field(description="A database connection can be opened and responds to a trivial query")


class HealthResponse(BaseModel):
    status: str = Field(description="'ok' if all checks pass, 'degraded' if any check fails")
    checks: HealthChecks


class MatchItem(BaseModel):
    skill: str
    matched_chunk_summary: str = Field(description="Short justification: which profile chunk grounded this match")


class GapItem(BaseModel):
    skill: str
    note: str = Field(description="Short justification for why this is a confirmed gap")


class OfferSummary(BaseModel):
    id: int
    title: str
    url: str | None = Field(default=None, description="Link to the offer on its source site")
    location: str | None
    company: str | None
    status: str
    score: int | None = Field(default=None, description="Score 0-100, null if not yet analyzed")
    interest_prob: float | None = Field(default=None, description="Owner only. P(interesting) learned from the owner's verdicts (scoring/preference.py), null for judged or archived offers and for zones the model does not learn. Never replaces score.")
    geography_zone: str | None = Field(default=None, description="Zone from check_geography_rules, null if not yet analyzed")
    gaps_count: int | None = Field(default=None, description="Number of confirmed gaps (ScoringResult.gaps via generation's StructuredAnalysis), null if not yet analyzed")
    uncertain_count: int | None = Field(default=None, description="Number of uncertain flags (ScoringResult.uncertain_flags), null if not yet analyzed")
    published_at: str | None = Field(default=None, description="Publication date as scraped from the source offer (jobs.published_at), format varies by source and is not normalized")
    published_at_sortable: str | None = Field(default=None, description="published_at parsed into ISO 8601 (YYYY-MM-DD) so the dashboard can sort chronologically instead of lexicographically across sources' different date formats; null if published_at is missing or in an unrecognized format")
    first_seen_at: str | None = Field(default=None, description="When this offer was first inserted into the database (jobs.scraped_at, ISO 8601 UTC, set once by storage/db.py's upsert_job and never updated afterwards) — i.e. the first time it appeared on the dashboard")
    user_verdict: str | None = Field(default=None, description="Owner only (always null without the owner token). Manual triage decision from the dashboard's swipe UI: 'interessante' | 'peut_etre' | 'pas_interessante', or null if not yet triaged. Never set or influenced by the scoring pipeline — a pure human judgment (storage/db.py's user_verdict column).")
    sector: str | None = Field(default=None, description="Business sector of the offer/company (e.g. 'Assurance', 'Énergie'), extracted by the LLM alongside the requirements (scoring/agent.py's SECTOR_SUGGESTIONS), null if not yet analyzed or undeterminable from the offer text")
    source: str | None = Field(default=None, description="Scraping source ('hellowork' | 'jobup' | 'linkedin')")
    contract_type: str | None = Field(default=None, description="Contract type as worded by the source (e.g. 'CDI', 'Durée indéterminée')")
    salary: str | None = Field(default=None, description="Salary as worded by the source, null if not scraped — not normalized (EUR/an vs CHF/mois)")
    experience: str | None = Field(default=None, description="Required experience as worded by the source (Hellowork only)")
    last_seen_at: str | None = Field(default=None, description="Last time a scraping run still found this offer (jobs.last_seen_at, ISO 8601 UTC)")


class OfferDetailResponse(BaseModel):
    id: int
    title: str
    location: str | None
    company: str | None
    url: str
    status: str
    score: int | None = Field(default=None, description="Score 0-100, null if not yet analyzed")
    interest_prob: float | None = Field(default=None, description="Owner only. P(interesting) learned from the owner's verdicts (scoring/preference.py), null for judged or archived offers and for zones the model does not learn. Never replaces score.")
    geography_zone: str | None = Field(default=None, description="Zone from check_geography_rules, null if not yet analyzed")
    published_at: str | None = Field(default=None, description="Publication date as scraped from the source offer (jobs.published_at), format varies by source and is not normalized")
    published_at_sortable: str | None = Field(default=None, description="published_at parsed into ISO 8601 (YYYY-MM-DD) so the dashboard can sort chronologically instead of lexicographically across sources' different date formats; null if published_at is missing or in an unrecognized format")
    first_seen_at: str | None = Field(default=None, description="When this offer was first inserted into the database (jobs.scraped_at, ISO 8601 UTC)")
    matches: list[MatchItem] = Field(default_factory=list, description="Owner only. Matched skills with grounding, straight from ScoringResult.matches via generation's StructuredAnalysis (session 9 follow-up) — not re-parsed from the markdown")
    gaps: list[GapItem] = Field(default_factory=list, description="Owner only. Confirmed gaps with a short note, straight from ScoringResult.gaps")
    uncertain_flags: list[str] = Field(default_factory=list, description="Owner only. Requirement labels with no reliable RAG match, straight from ScoringResult.uncertain_flags")
    user_verdict: str | None = Field(default=None, description="Owner only (always null without the owner token). Manual triage decision from the dashboard's swipe UI: 'interessante' | 'peut_etre' | 'pas_interessante', or null if not yet triaged")
    sector: str | None = Field(default=None, description="Business sector of the offer/company, extracted by the LLM alongside the requirements, null if not yet analyzed or undeterminable")
    source: str | None = Field(default=None, description="Scraping source ('hellowork' | 'jobup' | 'linkedin')")
    contract_type: str | None = Field(default=None, description="Contract type as worded by the source (e.g. 'CDI', 'Durée indéterminée')")
    salary: str | None = Field(default=None, description="Salary as worded by the source, null if not scraped — not normalized (EUR/an vs CHF/mois)")
    experience: str | None = Field(default=None, description="Required experience as worded by the source (Hellowork only)")
    last_seen_at: str | None = Field(default=None, description="Last time a scraping run still found this offer (jobs.last_seen_at, ISO 8601 UTC)")
    description: str | None = Field(default=None, description="Offer text as scraped from the source's detail page (public content, unlike the analysis)")
    gaps_count: int | None = Field(default=None, description="Number of confirmed gaps — public, unlike the gaps list itself")
    uncertain_count: int | None = Field(default=None, description="Number of uncertain flags — public")
    analysis_markdown: str | None = Field(default=None, description="Owner only. Null if the offer hasn't been analyzed, or was analyzed before analyses were stored in the database")
    orchestrator_trace: dict | None = Field(default=None, description="Owner only. Orchestrator's own decision trace (session 5)")
    scoring_trace: dict | None = Field(default=None, description="Owner only. Scoring agent's RAG decision trace (session 3)")
    generation_trace: dict | None = Field(default=None, description="Owner only. Generation agent's decision trace (session 4)")


class AnalyzeRequest(BaseModel):
    offer_id: int = Field(description="ID of an offer already present in the database (from a prior scraper run)")


class AnalyzeResponse(BaseModel):
    offer_id: int
    status: str = Field(description="'analyse', 'a_valider_geographie', or 'echec'")
    analysis_markdown: str | None = Field(default=None, description="Null if status='echec'")
    trace_summary: list[str] = Field(description="Human-readable list of the orchestrator's own decisions — not the full nested scoring/generation traces (see GET /offers/{id} for those)")
    error: str | None = Field(default=None, description="Full exception context if status='echec', null otherwise")


class VerdictRequest(BaseModel):
    verdict: str | None = Field(description="'interessante' | 'peut_etre' | 'pas_interessante', or null to clear (un-triage) the offer")


class VerdictResponse(BaseModel):
    id: int
    user_verdict: str | None


class OwnerResponse(BaseModel):
    owner: bool = Field(description="The request carries the owner token (Authorization: Bearer <OWNER_TOKEN>)")


class ApplicationSummary(BaseModel):
    """One candidature (storage/applications.py) with its offer. Owner only."""
    job_id: int
    status: str = Field(description="Statut de candidature : brouillon, en_attente, validee, envoyee, a_completer, erreur, ignoree")
    title: str
    company: str | None
    location: str | None
    url: str
    score: int | None
    geography_zone: str | None
    source: str
    offer_archived: bool = Field(description="The offer is no longer seen by the scrapers (archived_at set)")
    channel: str | None = Field(description="Where the candidature would go: hellowork, jobup, externe, email, linkedin_offsite...")
    destination: str | None = Field(description="Employer URL or e-mail address, when known")
    ats: str | None
    lang: str | None
    files_hash: str | None = Field(description="Fingerprint of the CV and letter PDFs; send it back to approve exactly these files")
    prepared_at: str | None
    approved_at: str | None
    approved_via: str | None
    submitted_at: str | None
    response: str = Field(description="Réponse du recruteur : aucune, automatique, entretien, test, refus, offre")
    notes: str | None
    updated_at: str


class ApplicationDetail(ApplicationSummary):
    notif_markdown: str | None = Field(description="Summary for the decision: company fact, gaps, channel, checks")
    letter_text: str | None
    trace: list[dict] = Field(description="Every step recorded for this candidature, oldest first")
    proof: dict | None = Field(description="Proof of sending: {mode: manuel, declaration, files_hash} for a manual send")


class ApprovalRequest(BaseModel):
    files_hash: str = Field(description="files_hash of the dossier the owner was shown; 409 if it changed since")


class SentRequest(BaseModel):
    """The owner sent the dossier themself and says what proves it."""
    proof_note: str = Field(min_length=5, max_length=1000,
                            description="What proves the sending: confirmation e-mail, reference, page...")
    submitted_on: date | None = Field(default=None, description="Day it was sent, if not today (Europe/Paris)")

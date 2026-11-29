"""FastAPI wrapper: the dashboard, read access to the offers, and the
orchestrator (session 5) over HTTP.

Pure exposition, no new decision logic: every endpoint calls into
orchestrator/ or storage/db.py as-is. If a decision needs to change, it
belongs in orchestrator/agent.py, not here.

Run locally:
    uvicorn api.main:app --reload
    (from the job-agent/ directory, with .venv activated; DATABASE_URL,
    OWNER_TOKEN and MISTRAL_API_KEY come from .env, loaded by storage.db)

API_MODE: "full" (default — local dev, docker-compose) or "readonly" (the
deployed dashboard). Render's free tier caps at 512MB RAM; the "full"
container measured ~749MB at rest (sentence-transformers + torch, loaded for
POST /analyze). "readonly" trades /analyze away — scoring is GitHub
Actions' job — and never imports that stack: torch's C extension is loaded
the moment its module is imported, before anything is instantiated, so the
orchestrator import is deferred to inside /analyze rather than done at the
top of this file.

Owner access (session 20): the database is now shared and persistent, so
writes and personal content need a gate. OWNER_TOKEN is a secret the owner
pastes once into the dashboard, which then sends it as
"Authorization: Bearer <token>". With it: record and read verdicts, run
/analyze, and see an offer's analysis (matches, gaps, written analysis,
traces). Without it: offers, scores and counts. Verdicts were public until
session 22: anyone could read which offers the owner had kept.
No OWNER_TOKEN configured on the server means no owner at all.
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from api.schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    ApplicationDetail,
    ApplicationSummary,
    ApprovalRequest,
    HealthChecks,
    HealthResponse,
    OfferDetailResponse,
    OfferSummary,
    OwnerResponse,
    SentRequest,
    VerdictRequest,
    VerdictResponse,
)
from storage import applications as apps
from storage.db import USER_VERDICTS, close_pool, connect, open_pool, parse_published_at, set_user_verdict

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

VALID_API_MODES = ("full", "readonly")
API_MODE = os.environ.get("API_MODE", "full").strip().lower()
if API_MODE not in VALID_API_MODES:
    logger.warning("API_MODE=%r inconnu, repli sur 'full' (valeurs valides: %s)", API_MODE, VALID_API_MODES)
    API_MODE = "full"


def _load_embeddings() -> None:
    # Load the embedding model + ChromaDB client eagerly at startup rather
    # than lazily on the first /analyze request (session 6 follow-up): the
    # first construction of SentenceTransformerEmbeddingFunction pays ~12s of
    # HuggingFace Hub HEAD requests (verifying the local model cache is
    # current), even though chromadb caches the actual model weights
    # process-wide afterwards. Paying that cost here means the FIRST real
    # request is as fast as every subsequent one, not ~12s slower.
    from scoring.embeddings.index import get_client, get_embedding_function

    t0 = time.monotonic()
    get_embedding_function()
    get_client()
    logger.info("Modèle d'embeddings chargé au démarrage en %.2fs", time.monotonic() - t0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Connections to the database are reused from here on (storage/db.py's
    # open_pool). Without DATABASE_URL the app still starts, as before:
    # /health then reports the database as unreachable.
    try:
        open_pool()
    except RuntimeError as exc:
        logger.warning("Pool de connexions non ouvert : %s", exc)

    try:
        if API_MODE == "readonly":
            logger.info("API_MODE=readonly — modèle d'embeddings/ChromaDB non chargés (POST /analyze désactivé)")
        else:
            _load_embeddings()
        yield
    finally:
        close_pool()


app = FastAPI(
    title="job-agent API",
    description=(
        "Wraps the existing scoring -> generation orchestrator (sessions 3-5) over HTTP. "
        "Never submits a candidacy: nothing is sent without an explicit human approval (ADR-015)."
    ),
    version="0.2.0",
    lifespan=lifespan,
)

# GET /offers is ~510 KB of JSON for ~900 offers, and the dashboard's CSS/JS
# another ~200 KB: all text, sent uncompressed until now. Responses under
# 1 KB are left alone (compressing them saves nothing).
app.add_middleware(GZipMiddleware, minimum_size=1024)

STATIC_DIR = Path(__file__).parent / "static"

# Dashboard (session 9): a static HTML/JS page consuming the endpoints below
# client-side — no server-side templating, no JS build step. Mounted at
# /static (not /) so it doesn't shadow the API routes.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# StaticFiles sends ETag/Last-Modified but no Cache-Control, which lets
# browsers apply heuristic caching: after a deploy, a visitor could keep
# running the previous dashboard's JS modules/CSS for hours (seen during the
# session-16 redesign). "no-cache" still caches — it just revalidates
# against the ETag on every load, which is a cheap 304 when nothing changed.
@app.middleware("http")
async def revalidate_static(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


# ---------------------------------------------------------------------
# Owner access
# ---------------------------------------------------------------------

def is_owner(authorization: str | None = Header(default=None)) -> bool:
    """True when the request carries "Bearer <OWNER_TOKEN>". Read from the
    environment on every call (not at import) so a test or a redeploy with a
    new token never sees a stale value. compare_digest: the comparison takes
    the same time wherever the first wrong character is, so response timing
    can't be used to guess the token one character at a time."""
    expected = os.environ.get("OWNER_TOKEN", "").strip()
    if not expected or not authorization:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return secrets.compare_digest(token.strip().encode(), expected.encode())


def require_owner(owner: bool = Depends(is_owner)) -> None:
    if not owner:
        raise HTTPException(
            status_code=401,
            detail="Réservé au propriétaire : jeton absent ou invalide.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.get("/owner", response_model=OwnerResponse)
def owner_status(owner: bool = Depends(is_owner)) -> OwnerResponse:
    """Lets the dashboard check a pasted token before storing it."""
    return OwnerResponse(owner=owner)


# ---------------------------------------------------------------------
# Offers
# ---------------------------------------------------------------------

def _iso_utc(value: datetime | None) -> str | None:
    """timestamptz -> "2026-10-21T11:58:36Z", whatever the session's time zone."""
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# Sorting jobs.published_at's raw strings lexicographically mixes Hellowork's
# "DD/MM/YYYY" and jobup.ch's French "DD mois AAAA" (e.g. "12 juillet" sorts
# before "13 juin"). parse_published_at (storage/db.py, shared with
# storage/cleanup.py) turns it into a real date; published_at itself keeps
# being shown as-is (its exact source wording is still useful to see).
def _published_at_sortable(raw: str | None) -> str | None:
    parsed = parse_published_at(raw)
    return parsed.isoformat() if parsed else None


OFFER_COLUMNS = (
    "id, title, location, company, url, status, published_at, scraped_at, last_seen_at, user_verdict, "
    "score, geography_zone, sector, gaps_count, uncertain_count, source, contract_type, salary, experience, "
    "interest_prob"
)


def _summary_fields(row: dict, owner: bool) -> dict:
    return {
        "id": row["id"], "title": row["title"], "location": row["location"], "company": row["company"],
        "url": row["url"], "status": row["status"], "score": row["score"],
        "geography_zone": row["geography_zone"], "sector": row["sector"],
        "gaps_count": row["gaps_count"], "uncertain_count": row["uncertain_count"],
        "published_at": row["published_at"], "published_at_sortable": _published_at_sortable(row["published_at"]),
        "first_seen_at": _iso_utc(row["scraped_at"]), "last_seen_at": _iso_utc(row["last_seen_at"]),
        # The owner's own triage: never sent to a visitor.
        "user_verdict": row["user_verdict"] if owner else None, "source": row["source"],
        # Learned from that triage, so just as private.
        "interest_prob": row["interest_prob"] if owner else None,
        "contract_type": row["contract_type"], "salary": row["salary"], "experience": row["experience"],
    }


def _fetch_dicts(conn, sql: str, params: tuple = ()) -> list[dict]:
    cursor = conn.execute(sql, params)
    names = [column.name for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


@app.get("/health", response_model=HealthResponse)
def health(response: Response) -> HealthResponse:
    """Distinguishes "the process is up" from "the pipeline is actually
    configured correctly" (session 7 follow-up): a container with a missing
    MISTRAL_API_KEY used to look healthy while every /analyze failed.

    None of the checks makes an LLM call — this endpoint must stay cheap to
    poll:
      - mistral_key_present: presence only, not validity.
      - embeddings_loaded: the session-6 singleton's state, read WITHOUT
        constructing it; None in API_MODE=readonly, where the model is never
        loaded by design (importing scoring.embeddings.index would pull
        torch into a process that's specifically avoiding it).
      - database_accessible: a connection opens and answers SELECT 1.

    200 when every applicable check passes, 503 otherwise: monitoring
    (Docker's HEALTHCHECK, Render's poller) acts on the status code, and a
    200 with "degraded" in the body would be ignored by anything checking
    for a 2xx.
    """
    mistral_key_present = bool(os.environ.get("MISTRAL_API_KEY", "").strip())

    if API_MODE == "readonly":
        embeddings_loaded = None
    else:
        from scoring.embeddings.index import is_initialized

        embeddings_loaded = is_initialized()

    try:
        with connect() as conn:
            conn.execute("SELECT 1")
        database_accessible = True
    except Exception:
        logger.exception("Base de données injoignable")
        database_accessible = False

    checks = HealthChecks(
        mistral_key_present=mistral_key_present,
        embeddings_loaded=embeddings_loaded,
        database_accessible=database_accessible,
    )
    # embeddings_loaded=None (readonly mode) is "not applicable", not "failed".
    required_checks = [mistral_key_present, database_accessible]
    if embeddings_loaded is not None:
        required_checks.append(embeddings_loaded)
    all_ok = all(required_checks)
    response.status_code = 200 if all_ok else 503

    return HealthResponse(status="ok" if all_ok else "degraded", checks=checks)


def _owner_cache_headers(response: Response, owner: bool) -> None:
    """The same URL answers differently with the owner token: a shared
    cache must key on it (Vary), and never keep the owner's version."""
    response.headers["Vary"] = "Authorization"
    if owner:
        response.headers["Cache-Control"] = "private, no-store"


@app.get("/offers", response_model=list[OfferSummary])
def list_offers(response: Response, owner: bool = Depends(is_owner)) -> list[OfferSummary]:
    """Every active offer, without description or analysis (see GET
    /offers/{id}). user_verdict is filled for the owner only. Archived
    offers (not seen by any scraping run for 30 days, storage/cleanup.py)
    are left out."""
    with connect() as conn:
        rows = _fetch_dicts(conn, f"SELECT {OFFER_COLUMNS} FROM jobs WHERE archived_at IS NULL ORDER BY id")
    _owner_cache_headers(response, owner)
    return [OfferSummary(**_summary_fields(row, owner)) for row in rows]


@app.get("/offers/{offer_id}", response_model=OfferDetailResponse)
def get_offer(offer_id: int, response: Response, owner: bool = Depends(is_owner)) -> OfferDetailResponse:
    """One offer with its description. For the owner, also their verdict
    and the analysis as stored by the last pipeline run (matches, gaps,
    uncertain flags, written analysis, the three traces) — null/empty if it
    hasn't been analyzed, or was analyzed before analyses were stored in the
    database (session 20). An archived offer still answers here.
    404 if offer_id doesn't exist.
    """
    with connect() as conn:
        rows = _fetch_dicts(conn, f"SELECT {OFFER_COLUMNS}, description FROM jobs WHERE id = %s", (offer_id,))
        if not rows:
            raise HTTPException(status_code=404, detail=f"Offre {offer_id} introuvable")
        analysis = None
        if owner:
            found = _fetch_dicts(
                conn,
                "SELECT matches, gaps, uncertain_flags, analysis_markdown, orchestrator_trace, "
                "scoring_trace, generation_trace FROM analyses WHERE job_id = %s",
                (offer_id,),
            )
            analysis = found[0] if found else None

    detail = {**_summary_fields(rows[0], owner), "description": rows[0]["description"]}
    if analysis:
        detail.update(analysis)
    _owner_cache_headers(response, owner)
    return OfferDetailResponse(**detail)


@app.post("/offers/{offer_id}/verdict", response_model=VerdictResponse, dependencies=[Depends(require_owner)])
def set_offer_verdict(offer_id: int, request: VerdictRequest) -> VerdictResponse:
    """Record (or clear) the owner's own triage decision for an offer — the
    dashboard's swipe UI. Pure human judgment: never read, computed, or
    influenced by the scoring/generation pipeline. Available in both
    API_MODE values (a plain database write, no model or LLM involved).

    401 without the owner token, 404 if offer_id doesn't exist, 422 if
    verdict isn't one of storage.db.USER_VERDICTS or null.
    """
    if request.verdict is not None and request.verdict not in USER_VERDICTS:
        raise HTTPException(
            status_code=422,
            detail=f"verdict invalide {request.verdict!r}, attendu un de {USER_VERDICTS} ou null",
        )

    with connect() as conn:
        exists = conn.execute("SELECT 1 FROM jobs WHERE id = %s", (offer_id,)).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail=f"Offre {offer_id} introuvable")
        set_user_verdict(conn, offer_id, request.verdict)

    return VerdictResponse(id=offer_id, user_verdict=request.verdict)


# ---------------------------------------------------------------------
# Candidatures (ADR-015) — owner only: everything here is personal.
# ---------------------------------------------------------------------

def _application_fields(row: dict) -> dict:
    fields = {name: row[name] for name in ApplicationSummary.model_fields if name in row}
    fields["offer_archived"] = row["archived_at"] is not None
    for name in ("prepared_at", "approved_at", "submitted_at", "updated_at"):
        fields[name] = _iso_utc(row[name])
    return fields


def _application_row(conn, job_id: int) -> dict:
    rows = _fetch_dicts(
        conn,
        f"SELECT {apps.LIST_COLUMNS}, a.notif_markdown, a.letter_text, a.trace, a.proof "
        "FROM applications a JOIN jobs j ON j.id = a.job_id WHERE a.job_id = %s",
        (job_id,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail=f"Aucune candidature pour l'offre {job_id}")
    return rows[0]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


@app.get("/applications", response_model=list[ApplicationSummary], dependencies=[Depends(require_owner)])
def list_applications(response: Response) -> list[ApplicationSummary]:
    """Every candidature with its offer, most recently changed first."""
    with connect() as conn:
        rows = apps.list_applications(conn)
    _no_store(response)
    return [ApplicationSummary(**_application_fields(row)) for row in rows]


@app.get("/applications/{job_id}", response_model=ApplicationDetail, dependencies=[Depends(require_owner)])
def get_application(job_id: int, response: Response) -> ApplicationDetail:
    with connect() as conn:
        row = _application_row(conn, job_id)
    _no_store(response)
    return ApplicationDetail(**_application_fields(row), notif_markdown=row["notif_markdown"],
                             letter_text=row["letter_text"], trace=row["trace"], proof=row["proof"])


# The CV and letter as rendered on the candidate's PC (apply/render.py). The
# content comes from a model fed with an offer, i.e. from outside: served
# with a CSP that forbids any script, frame or external load, on top of the
# sandboxed iframe the dashboard puts it in.
_DOSSIER_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'"


@app.get("/applications/{job_id}/{document}.html", response_class=HTMLResponse,
         dependencies=[Depends(require_owner)], include_in_schema=False)
def application_document(job_id: int, document: str) -> HTMLResponse:
    column = {"cv": "cv_html", "lettre": "letter_html"}.get(document)
    if column is None:
        raise HTTPException(status_code=404, detail=f"Document inconnu : {document}")
    with connect() as conn:
        row = conn.execute(f"SELECT {column} FROM applications WHERE job_id = %s", (job_id,)).fetchone()
    if row is None or row[0] is None:
        raise HTTPException(status_code=404, detail=f"Pas de {document} pour l'offre {job_id}")
    return HTMLResponse(row[0], headers={"Cache-Control": "private, no-store", "Content-Security-Policy": _DOSSIER_CSP,
                                         "X-Content-Type-Options": "nosniff"})


@app.post("/applications/{job_id}/approve", response_model=ApplicationSummary, dependencies=[Depends(require_owner)])
def approve_application(job_id: int, request: ApprovalRequest) -> ApplicationSummary:
    """The « Postuler » button (ADR-015): validates exactly the dossier the
    owner was shown (files_hash). Nothing is sent from here: a submitter
    picks validated candidatures up later (phase 4). 404 without a
    candidature, 409 if it is not en_attente or the dossier changed."""
    with connect() as conn:
        _application_row(conn, job_id)
        try:
            apps.approve(conn, job_id, via="dashboard", files_hash=request.files_hash)
        except apps.ApplicationConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        row = _application_row(conn, job_id)
    logger.info("Candidature %d validée depuis le dashboard", job_id)
    return ApplicationSummary(**_application_fields(row))


@app.post("/applications/{job_id}/ignore", response_model=ApplicationSummary, dependencies=[Depends(require_owner)])
def ignore_application(job_id: int) -> ApplicationSummary:
    """« Ignorer »: the owner declines, and withdraws a validation not yet
    acted on. 404 without a candidature, 409 once sent or already ignored."""
    with connect() as conn:
        _application_row(conn, job_id)
        try:
            apps.ignore(conn, job_id, via="dashboard")
        except apps.ApplicationConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        row = _application_row(conn, job_id)
    logger.info("Candidature %d ignorée depuis le dashboard", job_id)
    return ApplicationSummary(**_application_fields(row))


@app.post("/applications/{job_id}/sent", response_model=ApplicationSummary, dependencies=[Depends(require_owner)])
def mark_application_sent(job_id: int, request: SentRequest) -> ApplicationSummary:
    """« Marquer comme envoyée »: the owner applied themself, after
    validating (or when a submitter left it a_completer), and records what
    proves it. 404 without a candidature, 409 from any other status, 422 for
    a date in the future or before the dossier."""
    with connect() as conn:
        _application_row(conn, job_id)
        try:
            apps.mark_sent(conn, job_id, via="dashboard", proof_note=request.proof_note,
                           submitted_on=request.submitted_on)
        except apps.ApplicationConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        row = _application_row(conn, job_id)
    logger.info("Candidature %d marquée envoyée depuis le dashboard", job_id)
    return ApplicationSummary(**_application_fields(row))


@app.post("/analyze", response_model=AnalyzeResponse, dependencies=[Depends(require_owner)])
def analyze(request: AnalyzeRequest) -> AnalyzeResponse:
    """Run the orchestrator (scoring -> generation) on one offer already in
    the database; the analysis is stored like in a batch run. Synchronous:
    at least three real LLM calls plus local RAG lookups, several seconds to
    ~30s — set an HTTP client timeout of at least 60s. No job queue on
    purpose (ROADMAP.md session 6).

    Disabled in API_MODE=readonly: 503 rather than crashing on an unloaded
    embedding model / OOM under Render's 512MB. 503, not 409: it isn't a
    conflict with the resource's state, it's a permanent characteristic of
    this deployment (scoring is GitHub Actions' job).
    """
    if API_MODE == "readonly":
        raise HTTPException(
            status_code=503,
            detail=(
                "Scoring désactivé sur ce déploiement (API_MODE=readonly) — le pipeline "
                "scoring/génération est géré par GitHub Actions (voir ROADMAP.md session 8), "
                "pas par ce déploiement en lecture seule. Consultez GET /offers et "
                "GET /offers/{id} pour les résultats déjà calculés."
            ),
        )

    with connect() as conn:
        rows = _fetch_dicts(
            conn, "SELECT id, title, location, description, company, url FROM jobs WHERE id = %s", (request.offer_id,)
        )
    if not rows:
        raise HTTPException(status_code=404, detail=f"Offre {request.offer_id} introuvable")

    from orchestrator.agent import process_offer

    result = process_offer(rows[0])
    return AnalyzeResponse(
        offer_id=result.offer_id,
        status=result.status,
        analysis_markdown=result.analysis_markdown,
        trace_summary=list(result.trace.decisions),
        error=result.trace.error,
    )

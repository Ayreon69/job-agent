"""Scoring agent: evaluate a scraped job offer against the user profile.

Decision loop:
  1. check_geography_rules(offer.location) — deterministic, no RAG (see
     scoring/geography.py). Runs before anything else because the geography
     verdict conditions the tone rules to fetch next.
  2. If zone == "inconnu", flag_uncertain("géographie") but keep scoring —
     a missing geography match must not block the rest of the pipeline.
  3. search_profile on the *zone name*, not the offer's raw location text, to
     fetch the matching tone rule chunk(s) from geography_rules.md.
  4. Extract the offer's key requirements (skills, seniority) via the LLM.
     Each requirement has a composite display label (grouped, capped to
     MAX_SKILLS) AND a list of atomic elements it bundles together (e.g. the
     individual standards inside "gouvernance QMS (ISO 13485, FDA 21 CFR Part
     820, EU MDR)"). Grouping is for display only.
  5. search_profile runs on each ATOM separately (n_results >= 3), never on
     the composite label — a composite sentence can find a passable-looking
     match as a whole even when none of its individual parts are actually
     covered by the profile. If any single atom's best distance exceeds the
     dynamic noise threshold (get_noise_threshold(), correctif post-session
     9 — see scoring/embeddings/index.py), flag_uncertain(requirement_label):
     one weak link is enough, even if other atoms of the same requirement
     matched well.
  6. Ask the LLM to produce the final structured verdict from all the
     gathered context (geography verdict, tone chunks, matched achievements,
     honest gaps, uncertain flags).

Every RAG query this loop makes is recorded in a DecisionTrace so the
reasoning can be audited after the fact, not just the final score.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from scoring.embeddings.parser import Chunk
from scoring.embeddings.index import get_noise_threshold, get_profile_chunk, search_profile_with_scores
from scoring.geography import GeographyVerdict, check_geography_rules
from scoring.llm import call_llm_json

logger = logging.getLogger(__name__)

# Seuil de bruit RAG (correctif post-session 9) : lu dynamiquement à chaque
# score_offer() plutôt qu'une constante figée — get_noise_threshold() lit la
# baseline recalculée à chaque build de l'index (voir
# scoring/embeddings/index.py) sur le profil et le modèle d'embedding
# ACTUELS, avec repli automatique sur l'ancien seuil fixe (0.75, la valeur
# calibrée en session 2 sur un profil de 31 chunks) si aucune baseline n'est
# disponible. Lu une fois par appel plutôt qu'au niveau module : un rebuild
# d'index en cours de vie du process (rare mais possible, ex. via
# scoring.embeddings.build lancé à côté d'un process API long-vécu) doit se
# refléter au prochain scoring sans redémarrage.

# Règle de ton par zone, lue par son id (session 26). Avant, une recherche
# sémantique sur une requête par zone : elle ne renvoyait jamais la règle
# romande ni la règle UAE (en base, 285 analyses romandes et 200 UAE écrites
# sous la règle Suisse alémanique, 22 romandes sous la règle Lyon). La zone
# est déjà déterministe (ADR-001) : chercher sa règle par similarité ne
# pouvait qu'ajouter de l'erreur. "inconnu" n'a pas de règle.
ZONE_TO_TONE_CHUNK = {
    "rhone_alpes": "geography_rules::rule_lyon_no_mobility",
    "autre_france": "geography_rules::rule_lyon_no_mobility",
    "suisse_romande": "geography_rules::rule_switzerland_mobility",
    "suisse_autre": "geography_rules::rule_switzerland_other_mobility",
    "uae_gcc": "geography_rules::rule_uae_middle_east",
}


def fetch_tone_chunk(zone: str) -> Chunk | None:
    """The zone's tone rule, or None for "inconnu". A zone mapped to a chunk
    the index doesn't have is a broken profile: raise, never guess."""
    chunk_id = ZONE_TO_TONE_CHUNK.get(zone)
    if chunk_id is None:
        return None
    chunk = get_profile_chunk(chunk_id)
    if chunk is None:
        raise RuntimeError(f"Règle de ton {chunk_id!r} absente de l'index (zone={zone!r}) : reconstruire l'index ?")
    return chunk


@dataclass
class RagQueryLog:
    step: str
    query: str
    n_results: int
    results: list[dict] = field(default_factory=list)  # [{"id", "distance", "source_file"}]
    conclusion: str = ""


@dataclass
class DecisionTrace:
    offer_id: int
    geography_verdict: GeographyVerdict | None = None
    rag_queries: list[RagQueryLog] = field(default_factory=list)
    uncertain_flags: list[str] = field(default_factory=list)
    # Matches the final LLM produced without profile evidence behind them
    # (see _ground_matches) — kept in the trace for audit, not in the result.
    dropped_matches: list[str] = field(default_factory=list)

    def log_rag(self, step: str, query: str, n_results: int, results, conclusion: str) -> None:
        entry = RagQueryLog(
            step=step,
            query=query,
            n_results=n_results,
            results=[
                {"id": chunk.id, "distance": round(dist, 4), "source_file": chunk.source_file}
                for chunk, dist in results
            ],
            conclusion=conclusion,
        )
        self.rag_queries.append(entry)
        logger.info(
            "[offer %s] RAG step=%s query=%r n_results=%d -> %s | conclusion=%s",
            self.offer_id,
            step,
            query,
            n_results,
            entry.results,
            conclusion,
        )

    def flag_uncertain(self, label: str) -> None:
        self.uncertain_flags.append(label)
        logger.info("[offer %s] flag_uncertain(%r)", self.offer_id, label)


@dataclass
class ScoringResult:
    offer_id: int
    score: int
    geography_zone: str
    geography_priority_rank: int | None
    matches: list[dict]
    gaps: list[dict]
    uncertain_flags: list[str]
    reasoning_summary: str
    sector: str | None
    trace: DecisionTrace


def _validate_items(items: list, required_keys: set[str]) -> list[dict]:
    """Keep only well-formed {key: str, ...} dicts, dropping anything the LLM
    produced outside the requested schema (e.g. a bare {"some sentence": ""}).
    """
    valid = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if not required_keys.issubset(item.keys()):
            continue
        if any(not isinstance(item[k], str) or not item[k].strip() for k in required_keys):
            continue
        valid.append(item)
    return valid


GEOGRAPHY_RULES_SOURCE = "geography_rules.md"


def _fetch_geography_tone_chunks(trace: DecisionTrace, zone: str) -> list[str]:
    chunk = fetch_tone_chunk(zone)
    if chunk is None:
        # zone == "inconnu": no tone rule applies, nothing to fetch.
        return []
    # Kept under the "geography_tone" step so trace readers (replay.py) keep
    # telling it apart from requirement searches. Distance 0: read by id.
    trace.log_rag("geography_tone", f"id:{chunk.id}", 1, [(chunk, 0.0)], "lu par id selon la zone, sans recherche")
    return [chunk.text]


MAX_SKILLS = 10

# Suggested sector labels (not a hard enum): given as guidance in the
# extraction prompt below so the LLM converges on a small, consistent set of
# French labels for the dashboard's "Secteur" filter, rather than fragmenting
# into near-duplicates ("Assurance" vs "Assurances" vs "Secteur assurance")
# across 100+ independently-classified offers. The LLM may still propose a
# short custom label when none of these genuinely fit — see the prompt.
SECTOR_SUGGESTIONS = [
    "Énergie", "Finance", "Assurance", "Secteur public", "Agroalimentaire",
    "Industrie", "Santé", "Conseil / ESN", "Technologie / IT",
    "Distribution / Retail", "Transport / Logistique", "Immobilier",
    "Télécom", "Média / Communication",
]


def _extract_requirements(offer_title: str, offer_description: str) -> dict:
    """Ask the LLM to pull out key requirements from the raw offer text.

    Each requirement is a composite label (for display / grouping, capped to
    MAX_SKILLS) plus its "atoms": the individual technical items it bundles
    together (e.g. distinct standards/tools mentioned in the same sentence).
    Matching runs on the atoms, not the composite label — see _search_requirement.

    Also asks for the offer/company's business sector in the same call (zero
    extra LLM cost — the full description is already being read here) rather
    than a separate classification pass. This is a classification of the
    OFFER's own text, not a claim about the candidate's profile, so it's
    outside the scope of CLAUDE.md's honesty rule about never fabricating
    candidate skills — but it's still a judgment call the LLM can get wrong
    or be unable to make, hence "sector: null" is an explicit allowed value.
    """
    # Neutre sur le métier (correctif session 21) : présenté comme extracteur
    # d'offres « data/IA », le LLM renvoyait skills=[] sur une offre hors
    # métier (infirmier·ère, comptable...), et le scoring continuait sans
    # aucun extrait du profil — le LLM final inventait alors les matches.
    # Les exigences d'un métier sans rapport doivent être extraites comme les
    # autres : c'est leur absence de match dans le profil qui fait baisser le
    # score, pas leur absence de la liste.
    system_prompt = (
        "Tu extrais les exigences clés d'une offre d'emploi, quel que soit le métier. "
        "Une offre hors data/IA (soins, comptabilité, électricité, vente...) a des "
        "exigences comme les autres : diplômes, certifications, expériences métier, "
        "outils — extrais-les telles quelles, ne renvoie jamais une liste vide si l'offre "
        "décrit le poste. Réponds en JSON "
        f"strict avec les clés: skills (liste d'AU PLUS {MAX_SKILLS} objets), "
        "seniority (chaîne libre décrivant le niveau d'expérience demandé, ou null si "
        "non précisé), role_focus (\"ia_agents_llm\" si le poste est orienté "
        "agents/LLM/RAG, \"data_classique\" si c'est un poste data/analyse/BI/ML, "
        "\"hors_data\" si le cœur du métier n'est pas la donnée), sector (le secteur d'activité de "
        "l'entreprise ou de l'offre, en français, ou null si le texte ne permet vraiment "
        "pas de le déterminer). "
        f"Pour sector, choisis de préférence un libellé parmi: {', '.join(SECTOR_SUGGESTIONS)}. "
        "Si aucun ne correspond réellement, propose un libellé court (2-3 mots) plutôt que "
        "d'en forcer un — mais ne réponds null que si le texte ne donne vraiment aucun indice "
        "(nom d'entreprise, domaine métier décrit, type de client mentionné...). "
        "Chaque objet de skills doit avoir EXACTEMENT les clés: "
        "\"label\" (le libellé composite lisible regroupant les variantes proches d'une "
        "même compétence, ex: 'gouvernance et gestion des données QMS (ISO 13485, FDA 21 "
        "CFR Part 820, EU MDR)') et \"atoms\" (liste des éléments techniques atomiques qui "
        "composent ce libellé, chacun recherchable indépendamment, ex: [\"ISO 13485\", "
        "\"FDA 21 CFR Part 820\", \"EU MDR\", \"gouvernance des données QMS\"] — si le "
        "libellé ne regroupe qu'un seul élément, atoms contient cet unique élément)."
    )
    user_prompt = f"Titre: {offer_title}\n\nDescription:\n{offer_description[:3000]}"
    result = call_llm_json(system_prompt, user_prompt)
    raw_skills = (result.get("skills") or [])[:MAX_SKILLS]

    skills = []
    for item in raw_skills:
        if not isinstance(item, dict):
            continue
        label = item.get("label")
        atoms = item.get("atoms") or []
        if not isinstance(label, str) or not label.strip():
            continue
        atoms = [a for a in atoms if isinstance(a, str) and a.strip()]
        if not atoms:
            atoms = [label]
        skills.append({"label": label, "atoms": atoms})
    result["skills"] = skills

    sector = result.get("sector")
    result["sector"] = sector.strip() if isinstance(sector, str) and sector.strip() else None

    return result


NO_REQUIREMENTS_FLAG = "exigences de l'offre"


# Part minimale des mots significatifs d'un matched_chunk_summary qui doivent
# figurer dans les chunks profil récupérés pour CETTE offre. Calibré en
# session 21 sur les données réelles : 1 640 matches stockés (minimum 0,38,
# 1er centile 0,61, médiane 0,91) contre les 6 matches inventés de l'offre
# 6786 (0,08 à 0,47). À 0,5 : les 6 inventés écartés, 3 réels sur 1 640
# aussi, eux-mêmes douteux (« Technicien ES avec expérience en
# microtechnique »...). Marge étroite côté inventés (0,47) : calibré sur
# peu d'exemples négatifs, à revoir quand le rapport d'évaluation en
# signalera d'autres.
MIN_GROUNDING_OVERLAP = 0.5

_GROUNDING_STOPWORDS = {
    "et", "de", "des", "du", "la", "le", "les", "un", "une", "en", "pour", "dans",
    "avec", "sur", "au", "aux", "ou", "par", "est", "son", "ses", "via", "qui",
    "que", "plus", "dont", "the", "and", "of", "to", "in", "for", "with",
}
_WORD_RE = re.compile(r"[a-zàâäéèêëïîôöùûüçœ0-9]+")


def grounding_overlap(summary: str, evidence_text: str) -> float | None:
    """Share of the summary's significant words (> 2 letters, not a stop
    word) found in the evidence text, as substrings so that plural and
    singular forms meet ("requête" in "requêtes"). None if the summary has
    no significant word at all."""
    words = [w for w in _WORD_RE.findall(summary.lower()) if len(w) > 2 and w not in _GROUNDING_STOPWORDS]
    if not words:
        return None
    evidence = evidence_text.lower()
    return sum(1 for w in words if w in evidence) / len(words)


def _ground_matches(trace: DecisionTrace, matches: list[dict], evidence_chunks: list[str]) -> list[dict]:
    """Keep only matches whose justification is written from the profile
    chunks this loop actually retrieved (correctif session 21).

    The final LLM is told not to invent, but nothing checked it: with no
    chunk in its context, it filled matches with a made-up profile (offer
    6786). A match is a claim about the candidate, so its
    matched_chunk_summary must be backed by the retrieved text — at least
    MIN_GROUNDING_OVERLAP of its significant words. The "skill" label is
    deliberately not checked: it is the LLM's wording of the OFFER's
    requirement, or of the profile's skill, both legitimately (a first
    version compared labels and dropped 6 real matches on offer 6600).
    Anything dropped is logged and kept in the trace, never silently lost.
    """
    evidence = "\n".join(evidence_chunks)
    kept: list[dict] = []
    for match in matches:
        overlap = grounding_overlap(match["matched_chunk_summary"], evidence)
        if overlap is not None and overlap >= MIN_GROUNDING_OVERLAP:
            kept.append(match)
            continue
        trace.dropped_matches.append(match["skill"])
        logger.warning(
            "[offer %s] match %r écarté : justification non ancrée dans les chunks récupérés (recouvrement %s < %.2f)",
            trace.offer_id,
            match["skill"],
            "nul" if overlap is None else f"{overlap:.2f}",
            MIN_GROUNDING_OVERLAP,
        )
    return kept


def _search_requirement(trace: DecisionTrace, label: str, atoms: list[str], noise_threshold: float) -> tuple[list[str], bool]:
    """search_profile on each atomic element of a (possibly composite) requirement.

    Matching granularity is deliberately finer than display granularity: a
    composite label like "gouvernance QMS (ISO 13485, FDA 21 CFR Part 820, EU
    MDR)" can find a mediocre-but-passable match as a whole sentence even when
    none of its individual standards are actually covered by the profile. One
    weak atom is enough to flag the whole requirement uncertain — a good match
    on one atom must not hide the absence of a match on another.
    """
    matched_chunks: list[str] = []
    worst_distance = 0.0
    any_uncertain = False

    for atom in atoms:
        results = search_profile_with_scores(atom, n_results=3)
        best_distance = min((dist for _c, dist in results), default=1.0)
        worst_distance = max(worst_distance, best_distance)

        if best_distance > noise_threshold or not results:
            trace.log_rag(
                "requirement_atom", f"[{label}] {atom}", 3, results,
                "aucun match fiable -> flag_uncertain",
            )
            any_uncertain = True
            continue

        trace.log_rag(
            "requirement_atom", f"[{label}] {atom}", 3, results,
            f"best_distance={best_distance:.4f}, match retenu",
        )
        # A tone rule is not evidence of a skill: the top 3 for "comptabilité"
        # once included the Swiss relocation rule, and the LLM backed a
        # match with it (offer 5895, session 21). Tone chunks reach the final
        # prompt through their own step.
        matched_chunks.extend(
            chunk.text for chunk, _dist in results if chunk.source_file != GEOGRAPHY_RULES_SOURCE
        )

    if any_uncertain:
        trace.flag_uncertain(label)
        return matched_chunks, True

    return matched_chunks, False


def score_offer(
    offer_id: int, title: str, location: str, description: str, source: str | None = None
) -> ScoringResult:
    trace = DecisionTrace(offer_id=offer_id)

    # 0. Seuil de bruit lu une fois par offre (pas au niveau module — voir
    #    commentaire plus haut) : reflète la baseline calculée au dernier
    #    build de l'index (profil + modèle actuels), avec repli automatique
    #    sur l'ancien seuil fixe si aucune baseline n'est disponible.
    noise_threshold = get_noise_threshold()
    logger.info("[offer %s] seuil de bruit utilisé: %.4f", offer_id, noise_threshold)

    # 1. Géographie en premier, avant tout appel RAG.
    geo_verdict = check_geography_rules(location, source)
    trace.geography_verdict = geo_verdict
    logger.info("[offer %s] geography verdict: %s", offer_id, geo_verdict)

    # 2. Zone inconnue : on flag mais on continue le scoring.
    if geo_verdict.zone == "inconnu":
        trace.flag_uncertain("géographie")

    # 3. Chunks de ton géographique, via le nom de zone, pas le texte brut de l'offre.
    tone_chunks = _fetch_geography_tone_chunks(trace, geo_verdict.zone)

    # 4. Extraction des exigences clés de l'offre.
    requirements = _extract_requirements(title, description or "")
    skills = requirements.get("skills", []) or []
    seniority = requirements.get("seniority")
    role_focus = requirements.get("role_focus")
    sector = requirements.get("sector")
    logger.info("[offer %s] extracted requirements: %s", offer_id, requirements)
    if not skills:
        # Même avec le prompt neutre, une description vide ou illisible peut
        # ne rien donner : on le dit, et le contexte final le dit aussi.
        trace.flag_uncertain(NO_REQUIREMENTS_FLAG)

    # 5. Une recherche RAG séparée par élément atomique de chaque exigence
    #    (le libellé composite ne sert qu'à l'affichage, voir _search_requirement).
    requirement_context: dict[str, list[str]] = {}
    requirement_uncertain: dict[str, bool] = {}
    for skill in skills:
        label = skill["label"]
        chunks, uncertain = _search_requirement(trace, label, skill["atoms"], noise_threshold)
        requirement_context[label] = chunks
        requirement_uncertain[label] = uncertain

    # 6. Arbitrage final par le LLM à partir de tout le contexte rassemblé.
    system_prompt = (
        "Tu es l'agent de scoring d'un outil de recherche d'emploi. Évalue la pertinence "
        "d'une offre pour le candidat à partir UNIQUEMENT du contexte fourni (réalisations, "
        "règles de ton, compétences). Ne jamais inventer une compétence ou une expérience "
        "non présente dans le contexte. Si une compétence de l'offre n'a aucun match dans "
        "le profil, elle doit apparaître UNIQUEMENT comme un gap honnête, jamais aussi comme "
        "un match — une compétence ne peut pas être listée à la fois dans matches et dans gaps. "
        "Un match n'est possible QUE pour une compétence listée ci-dessous avec des chunks "
        "profil ; matched_chunk_summary reprend ce que disent ces chunks, avec leurs mots, "
        "rien d'autre. Sans chunk profil, pas de match. "
        "La localisation ne change pas le score : le candidat vise la Suisse et Rhône-Alpes "
        "sans préférence notable, et la zone ne sert qu'aux règles de ton. Ne pénalise ni ne "
        "favorise une offre pour sa zone ou une règle de ton. "
        "Quand le profil couvre le cœur d'une compétence mais pas un détail précis de "
        "l'exigence, sépare les deux : un match pour la partie couverte, un gap pour le "
        "seul détail manquant, nommé précisément (ex: gap « refonte d'un modèle de données "
        "existant », pas gap « Power BI »). La note d'un gap ne doit jamais contredire les "
        "chunks : n'écris pas « aucun match » pour une compétence que les chunks documentent. "
        "Réponds en JSON strict avec les clés: score (entier 0-100), matches (liste "
        "d'objets avec EXACTEMENT les clés \"skill\" et \"matched_chunk_summary\", chaînes de "
        "caractères non vides), gaps (liste d'objets avec EXACTEMENT les clés \"skill\" et "
        "\"note\", chaînes de caractères non vides — jamais d'autre forme d'objet), "
        "reasoning_summary (2-3 phrases expliquant le score)."
    )

    context_parts = [
        f"OFFRE: {title}\nLocalisation brute: {location}\n",
        f"Verdict géographique: zone={geo_verdict.zone}, "
        f"mobility_signal_allowed={geo_verdict.mobility_signal_allowed}\n",
    ]
    if tone_chunks:
        context_parts.append("Règles de ton applicables:\n" + "\n---\n".join(tone_chunks))
    if seniority:
        context_parts.append(f"Séniorité demandée: {seniority}")
    if role_focus:
        context_parts.append(f"Orientation du poste: {role_focus}")

    for skill, chunks in requirement_context.items():
        if requirement_uncertain[skill]:
            if chunks:
                context_parts.append(
                    f"Compétence '{skill}' — le profil couvre une partie de cette exigence "
                    "(extraits ci-dessous), mais AU MOINS UN élément précis n'a AUCUN match "
                    "fiable. Ne classe PAS toute la compétence en gap : ce que les extraits "
                    "couvrent va dans matches ; seul l'élément précis non couvert va dans gaps, "
                    "nommé explicitement (jamais le libellé entier de la compétence). Ne pas "
                    "considérer l'élément manquant comme acquis :\n"
                    + "\n---\n".join(chunks)
                )
            else:
                context_parts.append(f"Compétence '{skill}' — AUCUN match fiable dans le profil (gap potentiel).")
        else:
            context_parts.append(f"Compétence '{skill}' — chunks profil trouvés:\n" + "\n---\n".join(chunks))
    if not requirement_context:
        context_parts.append(
            "AUCUNE exigence n'a pu être extraite de l'offre : aucun extrait du profil du "
            "candidat n'est disponible. matches doit être une liste vide ; le score ne peut "
            "s'appuyer que sur l'adéquation visible entre l'intitulé/la description et un "
            "profil data/IA, sans rien supposer du parcours du candidat."
        )

    context_parts.append(f"Description complète de l'offre:\n{(description or '')[:3000]}")

    user_prompt = "\n\n".join(context_parts)
    verdict = call_llm_json(system_prompt, user_prompt)

    matches = _validate_items(verdict.get("matches", []), {"skill", "matched_chunk_summary"})
    gaps = _validate_items(verdict.get("gaps", []), {"skill", "note"})

    # Une compétence ne doit jamais apparaître à la fois en match et en gap :
    # en cas de désaccord du LLM avec lui-même, le gap l'emporte (posture prudente,
    # cohérente avec la règle d'honnêteté du CLAUDE.md — ne jamais présenter comme
    # acquis ce qui est signalé ailleurs comme manquant).
    gap_skills = {g["skill"] for g in gaps}
    matches = [m for m in matches if m["skill"] not in gap_skills]
    matches = _ground_matches(trace, matches, [chunk for chunks in requirement_context.values() for chunk in chunks])

    result = ScoringResult(
        offer_id=offer_id,
        score=verdict.get("score", 0),
        geography_zone=geo_verdict.zone,
        geography_priority_rank=geo_verdict.priority_rank,
        matches=matches,
        gaps=gaps,
        uncertain_flags=list(trace.uncertain_flags),
        reasoning_summary=verdict.get("reasoning_summary", ""),
        sector=sector,
        trace=trace,
    )
    logger.info("[offer %s] final score=%d gaps=%d uncertain=%d", offer_id, result.score, len(result.gaps), len(result.uncertain_flags))
    return result


def trace_to_json(trace: DecisionTrace) -> str:
    """Serialize a DecisionTrace to a readable JSON string, for audit."""
    return json.dumps(
        {
            "offer_id": trace.offer_id,
            "geography_verdict": (
                {
                    "zone": trace.geography_verdict.zone,
                    "priority_rank": trace.geography_verdict.priority_rank,
                    "mobility_signal_allowed": trace.geography_verdict.mobility_signal_allowed,
                    "matched_keyword": trace.geography_verdict.matched_keyword,
                    "match_method": trace.geography_verdict.match_method,
                }
                if trace.geography_verdict
                else None
            ),
            "rag_queries": [
                {
                    "step": q.step,
                    "query": q.query,
                    "n_results": q.n_results,
                    "results": q.results,
                    "conclusion": q.conclusion,
                }
                for q in trace.rag_queries
            ],
            "uncertain_flags": trace.uncertain_flags,
            "dropped_matches": trace.dropped_matches,
        },
        ensure_ascii=False,
        indent=2,
    )

# Documentation technique — job-agent

> Documentation de référence, à jour au 2026-10-21 (session 20 : passage à Postgres). Complète `CLAUDE.md` (contexte
> métier et règles à ne jamais enfreindre) et `ROADMAP.md` (journal détaillé
> session par session, avec tous les tests réels effectués). Ce document a un
> objectif différent : donner une vue d'ensemble complète et compréhensible de ce
> qui existe, comment ça marche, et pourquoi c'est construit ainsi — pour
> quelqu'un qui reprend le projet à froid, y compris l'auteur lui-même dans six
> mois.

## Sommaire

1. [Objectif du projet](#1-objectif-du-projet)
2. [Vue d'ensemble de l'architecture](#2-vue-densemble-de-larchitecture)
3. [Stack technique](#3-stack-technique)
4. [Le pipeline, étape par étape](#4-le-pipeline-étape-par-étape)
5. [Module par module](#5-module-par-module)
6. [Règles métier critiques](#6-règles-métier-critiques)
7. [Déploiement](#7-déploiement)
8. [Automatisation (GitHub Actions)](#8-automatisation-github-actions)
9. [Tests](#9-tests)
10. [Décisions techniques et pourquoi](#10-décisions-techniques-et-pourquoi)
11. [Limites connues](#11-limites-connues)
12. [État actuel des données](#12-état-actuel-des-données)
13. [Commandes utiles](#13-commandes-utiles)
14. [Glossaire](#14-glossaire)

---

## 1. Objectif du projet

Agent de recherche d'emploi automatisé, avec un double objectif assumé dès le
départ (voir `CLAUDE.md`) :

1. **Outil fonctionnel** : scraper des offres réelles, les scorer par rapport à
   un profil candidat, générer une analyse de candidature honnête, puis
   préparer la candidature (CV et lettre ciblés). Rien ne part vers un
   système externe sans un geste humain explicite et tracé sur l'offre
   (ADR-015).
2. **Vecteur d'apprentissage** : chaque brique (RAG, agents LLM, orchestration,
   API, Docker, CI/CD) est un objectif pédagogique en soi, pas seulement un
   moyen. C'est pourquoi le projet évite délibérément les frameworks lourds
   (pas de LangChain) et implémente le RAG "à la main" avec une vraie
   indexation vectorielle plutôt qu'un simple prompt full-context.

Le profil ciblé est celui de l'utilisateur : Data Analyst/Scientist 3,5+ ans
d'expérience, cherchant en Suisse romande et à Lyon, avec une légère
préférence pour la Suisse (voir §6). Les Émirats ne sont plus une cible
depuis la session 25.

## 2. Vue d'ensemble de l'architecture

**Deux dossiers (session 33).** `core/` porte le job agent de base
(`scraper/`, `scoring/`, `generation/`, `orchestrator/`, `api/`, `storage/`,
le profil dans `core/scoring/profile/`) : c'est lui qui tourne en CI et sur
Render. `candidatures/` porte l'automatisation (`apply/`, `apply/submit/`,
`bot/`, les données dans `candidatures/applications/`) : seulement sur le PC
du candidat. `candidatures/` importe `core/` (base, profil), jamais
l'inverse. Les chemins de modules cités plus bas (`storage/db.py`,
`apply/prepare.py`…) se lisent dans leur dossier.

Les imports ne portent pas le nom du dossier (`from storage.db import …`,
`from apply.prepare import …`) : les deux dossiers sont des **racines de
sources** sur le chemin Python. Localement, le fichier
`.venv/Lib/site-packages/job_agent.pth` les ajoute, en chemins relatifs
(`../../../core`, `../../../candidatures`), donc indépendants de
l'emplacement du dépôt ; à recréer si le `.venv` est recréé. En CI
`PYTHONPATH=core`, dans Docker `PYTHONPATH=/app/core:/app/candidatures`.
Pourquoi pas `from core.storage…` : des centaines d'imports et de chaînes
`python -m` à réécrire pour le même résultat, et un risque de casse sans
gain fonctionnel.

Le projet est un pipeline linéaire en 4 étapes, orchestré par un cinquième
module qui prend de vraies décisions sur le déroulement (re-scraping,
statuts, gestion d'échec) plutôt que d'enchaîner les étapes sans condition.
Une API HTTP et un dashboard web exposent le résultat en lecture, et un
workflow GitHub Actions programme l'exécution quotidienne.

```mermaid
flowchart TD
    subgraph Sources["Sources d'offres"]
        HW["Hellowork.com<br/>(France / Rhône-Alpes)"]
        JU["jobup.ch<br/>(Suisse romande)"]
        LI["LinkedIn, sans compte<br/>(Suisse romande ; Émirats en pause)"]
    end

    HW -->|scraper/hellowork.py| SCR
    JU -->|scraper/jobup.py| SCR
    LI -->|scraper/linkedin.py| SCR
    SCR["scraper/run.py<br/>Playwright + HTTP<br/>doublons entre sources écartés"] --> DB[("Postgres (Neon)<br/>jobs + analyses")]

    subgraph Profil["Profil candidat (source de vérité)"]
        MD["scoring/profile/*.md<br/>(compétences, réalisations,<br/>contraintes, règles géo)"]
    end
    MD -->|scoring/embeddings/build.py| CHROMA[("ChromaDB<br/>index vectoriel local")]

    DB -->|"status='nouveau'"| ORCH["orchestrator/agent.py<br/>process_offer()"]

    ORCH -->|"1. offre trop courte ?"| RESCRAPE["re-scraping ciblé<br/>(fetch_job_detail)"]
    RESCRAPE -.-> ORCH

    ORCH --> GEO["scoring/geography.py<br/>check_geography_rules()<br/>(déterministe, hors RAG)"]
    GEO --> SCORE["scoring/agent.py<br/>score_offer()"]
    SCORE <-->|"recherche par atome"| CHROMA
    SCORE -->|"2 appels LLM"| MISTRAL["API Mistral<br/>(scoring/llm.py)"]

    SCORE --> GEN["generation/analysis.py<br/>generate_analysis()"]
    GEN <-->|"chunk de ton"| CHROMA
    GEN -->|"1 appel LLM"| MISTRAL

    GEN --> STATUS{"3. statut final"}
    STATUS -->|zone connue| ANALYSE["status = analyse"]
    STATUS -->|zone inconnue| VALID["status = a_valider_geographie"]
    STATUS -->|exception| ECHEC["status = echec"]

    ANALYSE --> OUT["table analyses<br/>matches, gaps, analyse rédigée<br/>3 traces JSON"]
    VALID --> OUT
    ECHEC --> OUT
    OUT --> DB

    DB --> API["api/main.py<br/>FastAPI"]
    API --> DASH["api/static/<br/>dashboard web"]
    API -.->|"POST /analyze<br/>(mode full uniquement)"| ORCH

    CRON["GitHub Actions<br/>cron quotidien 06:00 UTC"] --> SCR
    CRON --> ORCH

    RENDER["Render.com<br/>API_MODE=readonly"] -.->|déploiement auto| API
```

**Principe directeur** : chaque module a une responsabilité unique et ne
recalcule jamais ce qu'un module précédent a déjà décidé. Par exemple, la
génération d'analyse ne redétermine jamais la zone géographique — elle
consomme telle quelle celle produite par le scoring, qui lui-même ne la
recalcule jamais après l'avoir obtenue de `check_geography_rules`.

## 3. Stack technique

| Composant | Techno | Rôle | Statut pédagogique |
|---|---|---|---|
| Scraping | Playwright (sync API), `urllib` pour LinkedIn | Hellowork + jobup.ch + LinkedIn | déjà maîtrisé |
| Stockage offres | Postgres hébergé (Neon, tier gratuit), `psycopg` 3 | tables `jobs` + `analyses`, hors du dépôt git | nouveau (SQL déjà maîtrisé) |
| Indexation profil | ChromaDB (client persistant local) | RAG sur le profil candidat | **objectif d'apprentissage central** |
| Embeddings | `sentence-transformers` (`paraphrase-multilingual-mpnet-base-v2`), local | vectorisation, gratuit/offline | nouveau |
| LLM | API Mistral (`ministral-14b-latest`, surchargeable par `MISTRAL_MODEL`) | extraction d'exigences, scoring, génération | déjà maîtrisé (usage), nouveau (agentique) |
| Orchestration | boucle Python + dataclasses, pas de framework | décisions de pipeline | nouveau |
| API | FastAPI + uvicorn | HTTP sur l'orchestrateur | nouveau |
| Frontend | HTML/CSS/JS vanilla | dashboard de consultation | — (délibérément simple) |
| Packaging | Docker (`python:3.11-slim`) | déploiement reproductible | nouveau |
| CI/CD | GitHub Actions (cron + `workflow_dispatch`) | scraping/scoring quotidien | nouveau |
| Hébergement | Render.com (tier free) | dashboard public en lecture seule | nouveau |

Toutes les commandes du projet utilisent l'environnement virtuel dédié
`job-agent/.venv` (voir §10 pour pourquoi un venv séparé du reste de la
machine est nécessaire).

## 4. Le pipeline, étape par étape

Pour une offre donnée, du scraping à l'analyse finale :

1. **Scraping** (`scraper/`) — Playwright visite les pages de résultats de
   recherche puis chaque page de détail, extrait titre/entreprise/lieu/
   description/salaire/date, et insère en base via `upsert_job` (pas de
   doublon au re-scraping grâce à `UNIQUE(source, source_id)`) — si l'offre
   existe déjà, ses champs scrapés sont rafraîchis avec les valeurs de ce
   run, `status`/`user_verdict`/`scraped_at` restant intacts, voir §5.1).
   Pour jobup.ch, une offre republiée sous un nouvel identifiant est
   reconnue et rattachée à sa ligne existante au lieu d'être réinsérée
   (voir « Republications jobup » en §5.1). Une offre déjà stockée depuis
   une autre source n'est pas stockée une seconde fois (« Doublons entre
   sources », §5.1). LinkedIn (§5.1bis) passe par de simples requêtes HTTP.

2. **Indexation du profil** (`scoring/embeddings/`) — étape indépendante,
   relancée à chaque changement des fichiers `scoring/profile/*.md` : parse
   les fichiers en chunks (un chunk = une section `## chunk: nom`), les
   vectorise, reconstruit entièrement la collection ChromaDB, et recalcule
   la **baseline de bruit** (voir §5.3) utilisée pour distinguer un vrai
   match d'un bruit de fond.

3. **Orchestration** (`orchestrator/agent.py::process_offer`) — pour chaque
   offre au statut `nouveau` :
   - **Décision 1** : si le texte de l'offre (titre + description) fait
     moins de 300 caractères, tente un re-scraping ciblé de l'URL déjà en
     base avant de scorer (une offre trop courte n'a pas assez de matière
     pour un scoring fiable), avec le scraper de la source de l'offre,
     déduite du domaine de l'URL (avant la session 19, toujours celui de
     Hellowork, qui ne trouvait rien sur une page jobup).
   - La file `nouveau` est traitée par **priorité géographique** puis par
     ordre d'arrivée (`orchestrator/run.py::load_new_offers`), la zone étant
     calculée par les mêmes règles déterministes que le scoring.
   - **Scoring** (`scoring/agent.py::score_offer`, détaillé en §5.2).
   - **Décision 2** : si la zone géographique déterminée est `inconnu`, le
     pipeline continue quand même (scoring + génération), mais le statut
     final est `a_valider_geographie` plutôt que `analyse` — un humain doit
     vérifier manuellement plutôt que de faire confiance silencieusement à
     un ton par défaut.
   - **Génération** (`generation/analysis.py::generate_analysis`, §5.4).
   - **Décision 3** : toute exception (LLM, réseau, parsing) est capturée,
     tracée intégralement (stack trace complète), l'offre est marquée
     `echec`, et le batch continue avec l'offre suivante plutôt que de
     planter entièrement.

4. **Persistance des résultats** (`orchestrator/agent.py::process_offer`) —
   le statut final, l'analyse (matches/gaps/uncertain_flags fidèles au
   `ScoringResult`, markdown rédigé) et les trois traces (orchestrateur,
   scoring, génération) sont écrits dans la table `analyses`, dans la même
   transaction que le statut (§5.1). Jusqu'à la session 20, c'étaient des
   fichiers dans `orchestrator/runs/`, jamais sortis du runner de CI.

5. **Consultation** (`api/` + `api/static/`) — l'API FastAPI lit Postgres ;
   le dashboard affiche les offres, et le détail de l'analyse au seul
   propriétaire (jeton, §5.6).

## 5. Module par module

### 5.1 `storage/db.py` — schéma Postgres

Base Postgres hébergée chez Neon (tier gratuit, région Francfort) depuis la
session 20, chaîne de connexion dans `DATABASE_URL`. Trois tables (la
troisième, `applications`, est décrite plus bas) :

```sql
CREATE TABLE jobs (
    id integer GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    source text NOT NULL,           -- 'hellowork' | 'jobup' | 'linkedin'
    source_id text NOT NULL,        -- id natif à la source
    url text NOT NULL,
    title text NOT NULL,
    company text, location text, contract_type text,
    salary text, experience text, description text,
    published_at text,              -- format brut, varie selon la source
    scraped_at timestamptz NOT NULL DEFAULT now(),  -- 1ère apparition, jamais réécrit
    last_seen_at timestamptz DEFAULT now(),         -- dernier scraping où l'offre est réapparue
    status text NOT NULL DEFAULT 'nouveau' CHECK (status IN (...)),
    user_verdict text CHECK (user_verdict IN (...)),  -- tri manuel dashboard, voir plus bas
    score integer, geography_zone text, sector text,  -- résumé public du scoring
    gaps_count integer, uncertain_count integer,
    UNIQUE (source, source_id)
);

CREATE TABLE analyses (            -- contenu personnel, servi au seul propriétaire
    job_id integer PRIMARY KEY REFERENCES jobs (id) ON DELETE CASCADE,
    matches jsonb, gaps jsonb, uncertain_flags jsonb,
    analysis_markdown text,
    orchestrator_trace jsonb, scoring_trace jsonb, generation_trace jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);
```

La séparation suit la frontière public/privé : `jobs` contient ce que la
démo publique peut montrer (l'offre, le score, les compteurs), `analyses` ce
qui parle du candidat (points forts, écarts détaillés, analyse rédigée,
traces). `ON DELETE CASCADE` : supprimer une offre supprime son analyse.
`jobs.archived_at` (session 22) : une offre plus vue depuis 30 jours est
archivée, pas supprimée. Elle sort de `GET /offers` et de la file du batch
mais garde sa ligne, son score, son verdict et son analyse ; revue par une
collecte, elle redevient active (`upsert_job`, `refresh_job`, `mark_seen`
remettent `archived_at` à `NULL`).
**`applications`** (session 28, ADR-015) : la candidature à une offre, une
ligne par offre, privée comme `analyses`. `apply/prepare.py` l'écrit depuis
le PC du candidat (dossier prêt ou échec), l'API la fait passer à `validee`
ou `ignoree`. Elle garde le HTML du CV et de la lettre pour le dashboard ;
les PDF restent sur le PC (`applications/<job_id>/`), liés par `files_hash`
(sha256 des deux PDF). Colonnes principales :

| Colonne | Rôle |
|---|---|
| `status` | Statut de candidature : `brouillon`, `en_attente`, `validee`, `envoyee`, `a_completer`, `erreur`, `ignoree` |
| `dedup_key` | Entreprise et intitulé normalisés : jamais deux candidatures au même poste, toutes sources confondues. Une entreprise inconnue ou anonyme ne prouve pas un doublon. |
| `channel`, `destination`, `ats`, `lang` | Où la candidature irait (`offer_page.py`) et sa langue |
| `files_hash`, `approved_hash` | Empreinte du dossier courant, et celle que le geste humain a validée |
| `approved_at`, `approved_via` | Le geste humain (`dashboard`, `telegram`, `opt_out`), les deux ensemble ou aucun |
| `submitted_at`, `proof` | L'envoi et sa preuve (phase 4) |
| `response`, `response_at`, `followup_at` | Réponse du recruteur et relance (phase 5) |
| `trace` | Chaque transition ajoutée en fin de liste, pour relire ce qui a été fait au nom du candidat |

Les contraintes SQL tiennent les invariants : pas de `validee` sans
`approved_at`, pas d'`envoyee` sans preuve ni date d'envoi. Toutes les
transitions passent par `storage/applications.py` :

```
(aucune) ──prepare──▶ en_attente ──approve──▶ validee ──(phase 4)──▶ envoyee
              └─échec─▶ erreur                    └──mark_sent──▶ envoyee
en_attente / validee / a_completer / erreur ──ignore──▶ ignoree
validee / a_completer ──mark_sent──▶ envoyee   (envoi fait par le candidat)
```

- `approve` n'accepte que le `files_hash` du dossier affiché : un dossier
  régénéré entre-temps n'est pas validé par un clic sur l'ancien (409).
- Toute régénération retire la validation (retour à `en_attente`, tracé
  `validation_annulee`).
- Une candidature `envoyee` n'est jamais réécrite.
- `mark_sent` : le candidat a envoyé lui-même le dossier validé. La preuve
  est sa déclaration (`{"mode": "manuel", "declaration", "files_hash"}` :
  mail de confirmation, référence…), la date est celle du jour à Paris ou
  un jour passé, jamais avant la préparation du dossier.

L'orchestrateur écrit le statut final et l'analyse **dans la même
transaction** (`save_analysis`) : une offre au statut `analyse` a toujours
son analyse en base.

`status` prend 4 valeurs : `nouveau` (pas traité), `analyse` (succès),
`a_valider_geographie` (succès mais zone incertaine), `echec` (exception —
voir la trace orchestrateur pour le détail). La contrainte `UNIQUE(source,
source_id)` est scopée par source, donc deux offres de sources différentes
avec le même `source_id` numérique ne se percutent jamais.

`user_verdict` (`interessante` | `peut_etre` | `pas_interessante` | `NULL`)
est un jugement **manuel** de l'utilisateur, saisi depuis le dashboard (tri
façon swipe, §5.6) — jamais lu, calculé ni influencé par le pipeline de
scoring/génération, une donnée strictement humaine.

`last_seen_at`, contrairement à `scraped_at` (figé à la première apparition
pour toujours) et à `published_at` (date affichée par la source, qui peut
être republiée/rafraîchie sur une offre encore active — confirmé en direct
sur une offre Hellowork réelle dont la date affichée avait changé un mois
après le premier scraping), est **rafraîchi à chaque fois qu'une offre déjà
connue réapparaît dans un scraping** (`upsert_job`, §5.1 plus bas). C'est le
seul signal fiable de "cette offre est probablement encore active" —
utilisé par `storage/cleanup.py` pour décider quoi archiver.

`init_db()` crée les tables si elles n'existent pas, et ajoute les colonnes
arrivées depuis (`ALTER TABLE … ADD COLUMN IF NOT EXISTS`, aujourd'hui
`archived_at`) : le scraper, le nettoyage et l'orchestrateur l'appellent au
démarrage, donc le premier run de CI migre la base. L'API ne l'appelle pas :
**la base doit être migrée avant de déployer une API qui lit une nouvelle
colonne.** Les migrations de
colonnes de l'époque SQLite ont disparu avec le passage à Postgres :
`storage/migrate_from_sqlite.py` a importé les 913 offres de l'ancien
`jobs.db` (identifiants conservés, horodatages convertis en UTC). 16 lignes
héritées n'ont pas de `last_seen_at` (colonne nullable pour elles) :
`storage/cleanup.py` ne les archive jamais, décision laissée ouverte.

**Pool de connexions (session 22).** Ouvrir une connexion à Neon coûte un
aller-retour TCP + TLS + authentification, mesuré à 260-350 ms par requête
HTTP. L'API ouvre un pool au démarrage (`open_pool()`, `psycopg_pool`) et
`connect()` y emprunte alors une connexion déjà ouverte. Réglages :
`min_size=0` et `max_idle=120` (aucune connexion gardée quand personne
n'utilise l'API, pour ne pas tenir éveillé le compute Neon, qui se suspend
après 5 minutes), `check` à l'emprunt (une connexion fermée par Neon
pendant sa suspension est remplacée au lieu de faire échouer la requête).
Les scripts batch gardent leurs connexions à l'unité : ils en ouvrent une
poignée, à des minutes d'intervalle.

`connect()` ouvre une transaction courte : commit en sortie de bloc,
rollback sur exception. La base étant distante, le scraper n'en garde plus
une ouverte pendant toute la collecte : chaque étape (requête Hellowork, lot
jobup, LinkedIn) commite dès que ses offres sont stockées.

**`upsert_job`** ne fait plus un simple `INSERT OR IGNORE` (comportement
jusqu'à la session 14) : si l'offre existe déjà (`source`+`source_id`), ses
**champs scrapés** (`url`, `title`, `company`, `location`, `contract_type`,
`salary`, `experience`, `description`, `published_at`) sont rafraîchis avec
les valeurs de ce run, ainsi que `last_seen_at` — le scraper revisite déjà
la page de détail à chaque run, y compris pour les offres déjà connues
(voir `scraper/hellowork.py`/`jobup.py`), cette donnée fraîche n'était
auparavant tout simplement pas persistée. Correctif motivé par un cas réel
signalé par l'utilisateur : le tableau du dashboard affichait une date de
publication figée à la première visite, alors que l'offre était republiée
avec une date plus récente sur le site source (voir §8 pour le détail
complet). **`status`, `user_verdict` et `scraped_at` (première apparition)
ne sont en revanche jamais touchés** — ce sont des données propres à ce
projet (statut du pipeline, jugement humain, historique), pas des données
scrapées, un re-scraping ne doit jamais les écraser silencieusement.
Cette mise à jour vit dans `refresh_job(conn, job_id, job)`, qui réécrit
aussi `source_id`/`url` pour le cas suivant. Depuis la session 20,
`upsert_job` fait insertion ou rafraîchissement en une seule requête
(`INSERT … ON CONFLICT (source, source_id) DO UPDATE … RETURNING (xmax = 0)`,
`xmax = 0` signalant une ligne tout juste insérée) : un aller-retour réseau
au lieu de deux.

**Republications jobup (session 18).** jobup.ch attribue un **nouvel UUID
à chaque (re)publication** d'une offre, l'ancien répondant ensuite 404/410
(vérifié en direct sur les 61 lignes des 28 groupes de doublons trouvés en
base). Causes observées : flux ATS d'employeurs (SmartRecruiters pour
Talan/Nexthink) qui recréent l'annonce, agences d'intérim qui republient
tous les quelques jours (nouvelle date, parfois « (H/F) » ajouté au
titre), et doubles imports (deux UUID vivants pointant vers la même URL
ATS). Avec une clé `(source, source_id)` seule, chaque republication
devenait une nouvelle ligne `nouveau`, rescorée par Mistral : 38 lignes en
trop sur 185 offres jobup au 2026-09-26.

`scraper/jobup.py::is_same_offer(a, b)` décide si deux offres sont la même
annonce ; toutes les conditions doivent tenir, et toute preuve manquante
vaut « pas la même » :

| Critère | Pourquoi |
|---|---|
| Titre normalisé identique (accents, ponctuation et marqueurs `(H/F)`, `(h/f/x)`, `(m/w/d)` neutralisés — rien d'autre) | « Senior » vs « Principal Data and Applied Scientist » ont des descriptions similaires à 0,967 : seul le titre les distingue |
| Même lieu | |
| Même entreprise **si les deux sont connues** | Les lignes antérieures au correctif `9e5a3e6` ont « Offre pertinente ? » comme entreprise : traité comme inconnu |
| Descriptions présentes et similaires ≥ 0,85 (`difflib` sur les mots) | Mesuré : même annonce 0,889 à 1,0 (jobup régénère son résumé IA et sa traduction par UUID) ; autres postes du même employeur ≤ 0,79 ; deux vrais postes « Technicien qualité » à Neuchâtel (deux clients d'agence) : 0,20 |

`published_at` ne fait **pas** partie de la clé : il change sur la moitié
des republications réelles (ex. 14 → 22 septembre, description identique à
l'octet près).

`scraper/run.py::store_jobup_jobs` applique la règle au moment du stockage
— c'est là que le jumeau déjà en base (souvent déjà scoré) est visible —
en deux passes pour ne pas dépendre de l'ordre des résultats : d'abord les
`source_id` déjà connus (rafraîchis, marqués « vus ce run ») ; puis les
inconnus, comparés à toutes les lignes jobup. Sans correspondance → insertion.
Correspondance vue ce run → **alias** (l'annonce est vivante sous un autre
UUID déjà rafraîchi), rien n'est écrit. Correspondance non vue ce run →
**republication** : la ligne est re-pointée vers le nouvel UUID
(`refresh_job`), `status`, score et `user_verdict` conservés, donc aucun
nouvel appel Mistral. S'il existe plusieurs lignes correspondantes
(doublons antérieurs), celle qui porte un `user_verdict` est prioritaire,
puis la plus récemment vue. `run_jobup` collecte désormais toutes les
requêtes avant de stocker, pour que « vu ce run » couvre tout le run.

Les doublons stockés avant ce correctif se fusionnent avec
`python -m scraper.merge_jobup_duplicates` (même règle ; garde la ligne
avec verdict, sinon celle encore en ligne sur jobup, sinon la plus récemment
vue ; `--dry-run` pour lister sans supprimer).

**Doublons entre sources (session 19).** Sur la première collecte LinkedIn
(199 offres), 14 étaient déjà en base depuis jobup (FIA, Nexthink, Talan,
Vaudoise, Swissquote…). `is_same_offer` ne s'applique pas tel quel : les
lieux s'écrivent différemment (« Paudex » / « Paudex, Vaud, Switzerland »),
les noms d'entreprise aussi (« FIA – Fédération Internationale de
l'Automobile » / « FEDERATION INTERNATIONALE DE L'AUTOMOBILE »), et jobup
traduit en français les offres rédigées en anglais : la même offre Nexthink
ne ressemble plus qu'à 0,12 à son original LinkedIn, contre 0,86 à 0,96 pour
les jumeaux restés dans la même langue. `scraper/cross_source.py` exige donc
titre normalisé identique et même lieu (même ville, ou même zone ciblée),
puis :

| Cas | Décision |
|---|---|
| Entreprise connue des deux côtés | Même entreprise (égale ou contenue dans l'autre) → même offre, quelle que soit la langue. Décidable sur la carte de recherche, avant de charger la page de détail. |
| Entreprise inconnue d'un côté (lignes jobup avec l'artefact « Offre pertinente ? ») | Descriptions similaires ≥ 0,85 exigées. « Senior AI Engineer » Chaberton (LinkedIn) contre celui de Nexthink (jobup, entreprise inconnue) : 0,02 → séparés. |

Une offre reconnue n'est simplement **pas stockée** : la ligne existante
n'est pas touchée. La vérification s'applique à toute nouvelle offre, quelle
que soit la source (`_store_jobs`, `store_jobup_jobs`), donc aussi à une
offre jobup qui arrive après sa jumelle LinkedIn. Risque accepté : une même
entreprise qui publierait deux postes distincts au titre identique, au même
endroit, chacun sur un site différent.

### 5.1bis `scraper/linkedin.py` — LinkedIn sans compte

LinkedIn sert sa recherche d'offres aux visiteurs non connectés via deux
adresses qui renvoient des fragments HTML simples, lisibles sans navigateur
(`urllib` de la bibliothèque standard) :

- recherche : `jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=…&location=…&f_TPR=r2592000&start=0,10…`
  (10 cartes par appel ; `location` en texte libre, résolu par LinkedIn) ;
- détail : `jobs-guest/jobs/api/jobPosting/<id>` (description, type de
  contrat, niveau, salaire quand l'employeur l'affiche).

Par défaut : « data scientist », « data analyst », « AI engineer » × Genève,
Vaud, Dubaï, Abu Dhabi, 2 pages chacune, offres des 30 derniers jours.
Rhône-Alpes reste le rôle de Hellowork (`--linkedin-location Lyon` pour
l'ajouter). Constats de la reconnaissance :

- `f_JT` (type de contrat) est **ignoré** sans connexion : les stages sont
  écartés côté code, d'abord sur le titre (sans requête), puis sur les
  critères « Employment type » / « Seniority level » de la page de détail ;
- les offres réservées aux ressortissants du Golfe (« UAE Nationals
  Only », « Emirati Talent ») sont écartées sur le titre ;
- les lieux sont en anglais (« United Arab Emirates » seul, « Geneva
  Metropolitan Area ») : `scoring/geography.py` a été complété, et passé en
  correspondance par mot entier (en sous-chaîne, « Suisse romande » tombait
  en Émirats via « oman », et « Crolles » en Suisse romande via « rolle »).

**Volume volontairement bas.** Les conditions d'utilisation de LinkedIn
interdisent la collecte automatisée ; le module ne reçoit jamais
d'identifiants (une session connectée automatisée est le moyen le plus sûr
de faire restreindre le compte de l'utilisateur). Pause de 2 à 4,5 s entre
deux requêtes, page de détail chargée **seulement pour les offres jamais
vues** (les autres sont marquées vues via `storage/db.py::mark_seen`), et le
premier refus (HTTP 429 ou 999) arrête LinkedIn pour la journée en gardant
ce qui a été collecté. `scraper/run.py` lance LinkedIn en dernier et isole
ses erreurs : les autres sources ne perdent rien si LinkedIn refuse l'IP du
runner GitHub.

### 5.2 `scoring/` — l'agent de scoring

Trois fichiers, trois responsabilités distinctes :

**`scoring/geography.py`** — classification géographique **déterministe**,
volontairement hors RAG. Le RAG sémantique s'était montré incapable de
distinguer fiablement Suisse romande et Suisse alémanique (une requête
piège "Zurich, environnement suisse-allemand" faisait remonter la règle
romande en premier). Le matching se fait par mots-clés de ville connue en
priorité, puis code département (Rhône-Alpes uniquement), puis abréviation
cantonale suisse (`VD`/`NE`/`GE`/`FR`/`VS`) en repli, et enfin la source :
une offre jobup sans signal français ou étranger est romande (session 25).
Retourne un
`GeographyVerdict` (zone, rang de priorité, autorisation du signal de
mobilité, méthode de match utilisée) — voir `check_geography_rules_spec.md`
pour la spec formelle et `core/tests/test_geography.py` pour les 51 cas testés.

**`scoring/llm.py`** — client Mistral minimal, deux fonctions
(`call_llm`/`call_llm_json`). Gère un contournement d'un bug d'empaquetage
du wheel PyPI `mistralai` (import top-level cassé, fallback vers le chemin
interne `mistralai.client.sdk.Mistral`), et un retry à backoff exponentiel
(2s/4s/8s, 3 tentatives) ciblé strictement sur les erreurs HTTP 429 — toute
autre erreur (401, JSON malformé) remonte immédiatement sans retry inutile. Quand la
réponse 429 porte `x-ratelimit-remaining-req-minute: 0` (quota de la minute
épuisé), l'attente passe à 61 s : depuis novembre 2026 le tier gratuit est
à 2 requêtes par minute (`x-ratelimit-limit-req-minute: 2`), et 2+4+8 s
d'attente échouaient toutes (19 offres en `echec` dans le batch du 10/11).

**`scoring/agent.py`** — la boucle de décision principale
(`score_offer`) :

1. Lit le seuil de bruit RAG dynamique (`get_noise_threshold()`, §5.3).
2. Appelle `check_geography_rules` — zone géographique déterminée avant
   tout appel RAG.
3. Si zone `inconnu` : `flag_uncertain("géographie")` sans bloquer la suite.
4. Lit la règle de ton de la zone **par son id** (`ZONE_TO_TONE_CHUNK`,
   session 26), sans recherche sémantique ; aucune pour `inconnu`. Une
   règle absente de l'index lève une erreur au lieu d'en deviner une autre.
5. Demande au LLM d'extraire les exigences clés de l'offre (max 10, chacune
   avec un libellé composite d'affichage **et** ses éléments atomiques —
   voir encadré ci-dessous), et le **secteur d'activité** de l'offre/entreprise
   dans le même appel (zéro coût LLM additionnel — la description complète
   est déjà lue à cette étape). Le prompt propose une liste de secteurs
   courants (`SECTOR_SUGGESTIONS` : Énergie, Finance, Assurance, Secteur
   public, Agroalimentaire, Industrie, Santé, Conseil/ESN, Technologie/IT,
   Distribution/Retail, Transport/Logistique, Immobilier, Télécom, Média/
   Communication) pour limiter la fragmentation du filtre du dashboard,
   avec repli sur un libellé court proposé librement si aucun ne convient
   vraiment, ou `null` si le texte ne donne vraiment aucun indice.
6. Pour chaque exigence, recherche RAG **par atome individuel** (pas sur le
   libellé composite groupé), avec seuil de bruit appliqué atome par atome.
7. Arbitrage final par le LLM à partir de tout le contexte rassemblé
   (matches, gaps, seuils dépassés) → score 0-100, matches, gaps,
   résumé du raisonnement.

> **Pourquoi la recherche par atome et pas par phrase composite ?** Une
> phrase longue comme *"gouvernance et gestion des données QMS (ISO 13485,
> FDA 21 CFR Part 820, EU MDR)"* peut trouver un match RAG passable sur
> l'ensemble de la phrase même si aucune des normes citées individuellement
> n'a de vrai équivalent dans le profil — le bruit d'un élément se cache
> dans la longueur de la phrase. La recherche par atome applique le
> principe du **maillon faible** : un seul atome sans match fiable suffit à
> flaguer toute l'exigence incertaine, même si d'autres atomes de la même
> exigence ont bien matché. Un cas réel (offre 24, ISO 13485) a confirmé
> que cette granularité fine détecte un gap que la recherche composite
> manquait silencieusement.

Garde-fous appliqués à la sortie du LLM (`_validate_items`) : tout objet
hors du schéma strict attendu (`{"skill": ..., "matched_chunk_summary":
...}` pour un match, `{"skill": ..., "note": ...}` pour un gap) est
supprimé plutôt que gardé tel quel. Une compétence ne peut jamais
apparaître à la fois en `matches` et en `gaps` — en cas de contradiction,
le gap l'emporte (posture prudente, cohérente avec la règle d'honnêteté).

**Ancrage des matches (session 21).** Un match est une affirmation sur le
candidat : il doit pointer vers une preuve que la boucle a réellement
récupérée. `_ground_matches` ne garde un match que si au moins
`MIN_GROUNDING_OVERLAP` (0,5) des mots significatifs de son
`matched_chunk_summary` figurent dans les chunks profil récupérés pour
cette offre (`grounding_overlap`) ; les autres sont écartés, journalisés et
listés dans la trace (`dropped_matches`). Seuil calibré sur les données :
1 640 matches stockés (1er centile 0,61, médiane 0,91) contre les 6 matches
inventés de l'offre 6786 (0,08 à 0,47) ; à 0,5, 3 matches réels sur 1 640
sont écartés, eux-mêmes douteux. Le libellé `skill` n'est pas comparé : une
première version le faisait et a écarté 6 vrais matches sur l'offre 6600,
nommés avec les mots du profil plutôt que ceux de l'offre.
L'extraction des exigences est neutre sur le métier (`role_focus` accepte
`hors_data`) : présentée comme extracteur d'offres « data/IA », elle
renvoyait une liste vide sur les offres hors métier, et le LLM final notait
alors sans aucun chunk du profil en inventant les matches (offre 6786,
infirmier·ère, notée 85 avec un diplôme d'infirmier fictif). Si l'extraction
reste vide, `flag_uncertain("exigences de l'offre")` et le contexte final
impose `matches` vide.
Les chunks de `geography_rules.md` (`GEOGRAPHY_RULES_SOURCE`) ne comptent
jamais comme preuve d'une exigence, même s'ils remontent dans le top 3
d'une recherche : une règle de ton n'est pas une compétence. Sans ce
filtre, la règle de relocalisation suisse a servi de preuve à un match
« comptabilité » (offre 5895). Les règles de ton arrivent au prompt final
par leur propre étape.

### 5.2bis `scoring/eval/` — évaluation du scoring contre les verdicts

`python -m scoring.eval.run [--out rapport.md] [--top-k 10]` compare les
scores stockés aux verdicts du dashboard (`jobs.user_verdict`) et affiche
un rapport markdown. Lecture seule : rien n'est re-scoré, aucun verdict
n'est touché. La vérité de référence est toujours un jugement humain : un
agent évalué contre sa propre opinion ne peut que se donner raison.

- **AUC stricte** (intéressante contre pas intéressante) : probabilité
  qu'une offre jugée intéressante ait un score plus haut qu'une offre
  rejetée, égalités comptées pour moitié. C'est la statistique U de
  Mann-Whitney divisée par `n_pos × n_neg`, calculée par les rangs. Pas de
  seuil à choisir, insensible à la proportion de positifs. `peut_etre` est
  exclu (l'AUC « large » le compte comme positif, pour comparaison).
- **Intervalle bootstrap à 95 %** (percentile, 2 000 rééchantillonnages
  stratifiés par classe, graine fixe) : avec quelques dizaines de verdicts,
  l'estimation ponctuelle ne dit presque rien seule. Rapport « non
  concluant » sous 10 verdicts par classe.
- **Seuils** (60, 70, 80) : précision (parmi les offres jugées au-dessus du
  seuil) et rappel (part des offres intéressantes gardées).
- **Couverture par tranche de score** : la file « Trier » du dashboard est
  triée par score décroissant, donc les verdicts s'accumulent en haut. Une
  tranche sans verdict est une tranche où les ratés de l'agent (offre
  intéressante mal notée) sont invisibles, et le rappel est surestimé
  d'autant : le rapport le signale.
- **Désaccords à relire** : seulement les offres impliquées dans au moins
  une paire mal ordonnée (rejetée notée au moins aussi haut que la moins
  bien notée des intéressantes, et inversement). C'est le matériau à lire
  avant de toucher un prompt.
- **Par zone géographique** : AUC et intervalle par zone, la zone la plus
  jugée en premier.

`python -m scoring.eval.replay --sample 30 --out replay.jsonl` (ou
`--ids ...`) rejoue le code de scoring **actuel** sur des offres déjà jugées,
sans rien écrire, et compare ancien et nouveau score sur les mêmes offres
(AUC avant/après, écart moyen, matches écartés par l'ancrage). C'est la
moitié « avant/après » de la boucle : un changement de prompt se mesure sur
un échantillon apparié avant de toucher les scores stockés. Deux appels
Mistral par offre.

### 5.3 `scoring/embeddings/` — indexation et recherche vectorielle

**`parser.py`** — découpe chaque fichier `scoring/profile/*.md` sur les
headers `## chunk: nom`, extrait la ligne `Tags: ...`, produit un `Chunk`
avec un id `nom_fichier::nom_chunk`.

**`index.py`** — construit la collection ChromaDB (`build_index`) et
expose la recherche par similarité (`search_profile`/
`search_profile_with_scores`). Deux mécanismes clés :

- **Singletons thread-safe** pour le modèle d'embedding et le client
  ChromaDB (double-checked locking) — évite de repayer ~12s de vérification
  du cache HuggingFace Hub à chaque appel de `search_profile` (constaté :
  jusqu'à des dizaines d'appels par offre). Chargés explicitement au
  démarrage de l'API (`lifespan`), pas paresseusement au premier appel.
- **Seuil de bruit dynamique** (`get_noise_threshold`) : plutôt qu'une
  constante figée, `build_index` interroge la collection fraîchement
  construite avec 5 requêtes hors-sujet volontairement variées (cuisine,
  météo, sport, actualités, jardinage — `NOISE_PROBE_QUERIES`), calcule la
  **médiane** de leurs meilleures distances (médiane, pas moyenne, pour
  résister à un probe aberrant), et persiste cette baseline dans
  `chroma/noise_baseline.json`. Le seuil utilisé au scoring est
  `médiane × 0.85` (marge de sécurité empirique). Repli automatique sur
  l'ancien seuil fixe (0.75) si le fichier de baseline est absent/corrompu
  — jamais de crash pour un fichier de métadonnées manquant. Ce mécanisme
  s'adapte automatiquement si le profil grossit ou si le modèle
  d'embedding change, sans recalibration manuelle.

Modèle d'embedding : `paraphrase-multilingual-mpnet-base-v2` (remplace le
modèle par défaut de ChromaDB, `all-MiniLM-L6-v2`, jugé trop faible en
français et incapable de séparer nettement un vrai match du bruit sur du
texte RH bruité — voir ROADMAP session 2). Empiriquement, un vrai match
tombe autour de 0.33-0.65 de distance cosinus, le bruit autour de 0.75-0.85.

### 5.4 `generation/analysis.py` — génération de l'analyse markdown

`generate_analysis(result, offer_title, offer_description, company_name)`
transforme un `ScoringResult` en analyse markdown structurée à 4 sections
fixes : **Résumé du matching**, **Gaps et incertitudes**, **Questions
d'entretien probables**, **Angle de candidature**.

Points clés :
- Ne recalcule **jamais** la géographie — consomme `result.geography_zone`
  tel quel.
- Lit la règle de ton par la même `fetch_tone_chunk` que le scoring, pour
  que scoring et génération s'accordent sur la même règle pour une même
  zone.
- `web_search(company_name)` : **stub désactivé**, décision assumée pour ne
  jamais fabriquer de contexte entreprise non vérifié (règle d'honnêteté du
  CLAUDE.md). Appelé et tracé quand l'offre est jugée trop courte/générique
  (< 300 caractères), retourne toujours `None`.
- Le prompt distingue explicitement un **gap confirmé** (compétence
  constatée absente) d'un **flag incertain** (aucun match RAG fiable, ce
  qui n'est pas la même chose qu'une absence confirmée) — cette nuance doit
  survivre jusqu'au texte généré, jamais diluée.
- **Mobilité en zone France** : l'analyse ne doit jamais suggérer de
  mettre la mobilité en avant dans la candidature. Le prompt vise plus
  strict, le silence total (le mot et ses synonymes interdits sous toute
  forme), et `core/tests/test_generation.py` contrôle ce silence : marge de
  sécurité. Une négation (« éviter toute mention de mobilité ») n'est plus
  une violation depuis la session 26 : seul le candidat lit l'analyse,
  rien ne part chez un recruteur.
- **Sortie structurée sans second appel LLM** (`StructuredAnalysis`,
  correctif post-session 9) : `matches`/`gaps`/`uncertain_flags` sont
  reconstruits **en Python** directement depuis `ScoringResult`, pas
  re-extraits du markdown généré par un second appel LLM. Un LLM qui
  "réextrairait" la structure depuis sa propre sortie textuelle
  réintroduirait exactement le risque de divergence que cette approche
  élimine — zéro coût, zéro latence additionnelle, divergence
  structurellement impossible plutôt que simplement non observée.
  `StructuredAnalysis` porte aussi `sector` (copié tel quel depuis
  `ScoringResult.sector`, lui-même extrait par `scoring/agent.py`, §5.2) —
  persisté dans `structured_analysis_<id>.json` aux côtés des autres champs,
  lu par l'API via `.get("sector")` plutôt que `[...]` pour rester
  rétrocompatible avec les fichiers écrits avant l'ajout de ce champ.
  `scoring/backfill_sector.py` (script autonome, `python -m
  scoring.backfill_sector`) classe rétroactivement le secteur des offres
  déjà scorées sans relancer tout le pipeline (pas de RAG, pas de nouvel
  arbitrage géographique/scoring) : un seul appel LLM léger par offre,
  patché directement dans `structured_analysis_<id>.json` — idempotent,
  relançable après un échec de rate limit sans redemander aux offres déjà
  classées.

### 5.5 `orchestrator/` — la couche de décision de haut niveau

Voir §4 pour les 3 décisions. Point notable : `orchestrator/agent.py` ne
contient **aucun code qui envoie ou soumet quoi que ce soit à un système
externe** — il s'arrête après avoir produit le markdown et mis à jour le
statut en base. L'envoi d'une candidature relève d'un autre module, et
seulement après validation (ADR-015).

`orchestrator/run.py` est le point d'entrée CLI, avec un mode offre unique
(`--offer-id N`) et un mode batch (toutes les offres `nouveau`), plus un
délai configurable entre offres (`--delay-seconds`, défaut 2s) pour éviter
de saturer le rate limit Mistral en traitement par lot.

### 5.6 `api/` — l'API HTTP et le dashboard

**`api/main.py`** expose 12 endpoints, en pure exposition de ce que
l'orchestrateur produit déjà (aucune nouvelle logique métier) — à
l'exception de `POST /offers/{id}/verdict` et des trois gestes sur une
candidature, qui écrivent un jugement humain, jamais un résultat de
pipeline :

| Endpoint | Rôle |
|---|---|
| `GET /health` | 3 vérifications sans appel réseau : clé Mistral présente, modèle d'embeddings chargé, base accessible. `200` si tout passe, `503` sinon. |
| `GET /offers` | Liste légère des offres actives (statut, score, zone, secteur, dates, compteurs gaps/incertains, source, contrat, salaire, expérience, lien, `last_seen_at`) pour le dashboard. `user_verdict` pour le propriétaire seulement (`null` sinon). Les offres archivées n'y figurent pas. |
| `GET /offers/{id}` | Détail : description de l'offre, secteur, compteurs. Pour le propriétaire seulement : `user_verdict`, matches/gaps/uncertain_flags, markdown, 3 traces JSON. Répond aussi pour une offre archivée. 404 seulement si l'`offer_id` n'existe pas. |
| `GET /owner` | `{"owner": true/false}` : le jeton envoyé est-il celui du propriétaire ? Utilisé par le dashboard avant de garder un jeton collé. |
| `POST /offers/{id}/verdict` | Propriétaire seulement (401 sinon). Enregistre (ou efface, `verdict: null`) le tri manuel. Simple écriture en base, disponible dans les deux `API_MODE`. |
| `POST /analyze` | Propriétaire seulement. Relance le pipeline complet sur une offre déjà en base. Synchrone (~30-90s), désactivé (503) en mode `readonly`. |
| `GET /applications` | Propriétaire seulement. Les candidatures avec leur offre (statut, canal, empreinte, dates). |
| `GET /applications/{id}` | Propriétaire seulement. Une candidature : notification, lettre en texte, trace. |
| `GET /applications/{id}/cv.html`, `…/lettre.html` | Propriétaire seulement. Le document tel que généré, servi avec une CSP sans script (`default-src 'none'`). |
| `POST /applications/{id}/approve` | Propriétaire seulement. « Postuler » : `en_attente` → `validee`, avec le `files_hash` du dossier affiché (409 s'il a changé ou si le statut ne s'y prête pas). N'envoie rien. |
| `POST /applications/{id}/ignore` | Propriétaire seulement. « Ignorer », retire aussi une validation pas encore suivie d'un envoi. |
| `POST /applications/{id}/sent` | Propriétaire seulement. « Marquer comme envoyée » : `validee` ou `a_completer` → `envoyee`, avec ce qui prouve l'envoi et le jour (409 depuis un autre statut, 422 pour une preuve vide ou une date hors période). |

Depuis la session 22 : les réponses de plus de 1 Ko sont compressées
(`GZipMiddleware` : `GET /offers` passe de ~510 Ko à ~60 Ko sur le réseau) ;
les deux `GET /offers…` portent `Vary: Authorization` (la même URL répond
différemment avec le jeton) et, pour le propriétaire,
`Cache-Control: private, no-store`.

**Accès propriétaire (session 20)** — la base étant désormais partagée et
persistante, une écriture anonyme sur la démo publique modifierait les
vraies données. `OWNER_TOKEN` (variable d'environnement) est un secret que
le propriétaire colle une fois dans le dashboard ; il est ensuite envoyé en
`Authorization: Bearer <jeton>`. Comparaison en temps constant
(`secrets.compare_digest`), réponse propriétaire en
`Cache-Control: private, no-store`. Sans `OWNER_TOKEN` configuré côté
serveur, personne n'est propriétaire.

**Mode `API_MODE` (`full` | `readonly`)** — décision née d'une contrainte
réelle de déploiement (Render 512MB max) : en mode `readonly`, les imports
de `torch`/`chromadb`/`sentence-transformers` sont différés à l'intérieur
même des handlers (pas au niveau module), pour que le simple fait
d'importer `api.main` ne charge jamais ces bibliothèques en mémoire. Mesuré
concrètement : ~58MB RAM au repos en `readonly` contre ~750-920MB en
`full`. Utile pour comprendre pourquoi certains imports dans `api/main.py`
sont placés à l'intérieur des fonctions plutôt qu'en haut de fichier — ce
n'est pas un oubli, c'est la source réelle de l'économie mémoire.

**`api/static/`** (session 9, refondu en session 17) — dashboard en
HTML/CSS/JS vanilla, sans framework ni étape de build : des modules ES
natifs (`js/main.js` en point d'entrée) servis tels quels par `StaticFiles`.
Choix délibéré pour un outil personnel mono-utilisateur : rien à compiler,
rien à mettre à jour, et le déploiement reste « copier le dossier ».
`Cache-Control: no-cache` est ajouté sur `/static` (middleware dans
`api/main.py`) pour qu'un déploiement ne laisse pas un navigateur sur
l'ancienne version des modules.

Routage par hash (`#/`, `#/offres`, `#/trier`, `#/selection`,
`#/candidatures`, `#/coulisses`), avec le détail d'une offre ouvert dans un tiroir adressable
(`#/offres?offre=4478`) — le bouton retour le ferme, et un lien vers une
offre précise peut être partagé.

| Fichier | Rôle |
|---|---|
| `js/api.js` | Appels `fetch` aux endpoints, avec le jeton propriétaire (gardé en `localStorage`) en `Authorization: Bearer`. |
| `js/store.js` | Liste des offres en mémoire, `setVerdict` optimiste (annulé si le serveur refuse), « nouveau depuis ta dernière visite », doublons probables, offres absentes des dernières collectes. |
| `js/format.js` | Libellés, dates (mêmes formats que `storage/db.py::parse_published_at`), nettoyage d'affichage (titres sans « H/F », entreprise manquante, bruit de l'encart IA de jobup dans les descriptions). |
| `js/charts.js` | Graphiques SVG faits main : arrivées par jour, distribution des scores, zones, secteurs, salaires, radar. |
| `js/drawer.js` | Tiroir de détail d'une offre. |
| `js/views/*.js` | Une vue par page. |

Les pages :

- **Brief** — ce qui a changé depuis la dernière visite (horodatage de la
  visite précédente gardé en `localStorage`), un radar des offres en
  attente (distance au centre = 100 − score), les meilleures offres
  encore à trier, et le marché en chiffres. Le score affiché est toujours
  le score brut du pipeline : les paliers 80/65/50 ne servent qu'à la
  lecture, rien n'est repondéré côté client.
- **Offres** — recherche plein texte (insensible aux accents), filtres
  (avis, zone, secteur, source, score minimum, nouveautés), tri,
  navigation clavier (`j`/`k`, `Entrée`, `1`/`2`/`3` pour donner un avis).
  Les doublons probables (même intitulé nettoyé, même lieu, même
  entreprise quand elle est connue) sont signalés `×n` et peuvent être
  repliés — signalés, jamais fusionnés : ce peut être deux postes réels.
- **Trier** — la pile de cartes façon swipe (Pointer Events : souris,
  tactile, stylet ; `←`/`↑`/`→`, `Z` pour annuler). Chaque carte montre un
  extrait de l'offre. Après une décision sur une offre qui a des doublons,
  un toast propose d'appliquer le même avis — jamais appliqué sans clic.
- **Sélection** — tableau par avis, glisser-déposer entre colonnes pour
  changer d'avis, export CSV (séparateur `;` et BOM pour Excel fr, avec
  des colonnes vides « Candidature envoyée le » / « Notes » pour suivre
  ses démarches) ou copie Markdown. Une alerte signale les offres gardées
  qui n'apparaissent plus dans les collectes depuis 3 jours (mesuré par
  rapport au dernier passage du scraper, pas à « maintenant ») : elles
  seront archivées à 30 jours par `storage/cleanup.py` (elles quittent le
  dashboard mais restent en base avec leur verdict).
- **Candidatures** (session 28, propriétaire seulement : l'onglet n'apparaît
  qu'avec le jeton, la page répond sinon par une invite à déverrouiller) —
  les dossiers préparés, « À décider » en tête. Pour chacun : la
  notification (fait sur l'entreprise, écarts, canal), le CV et la lettre
  au format A4 dans un cadre `srcdoc` sans script, l'historique. «
  Postuler » demande deux clics (le premier arme le bouton) et renvoie le
  `files_hash` affiché ; rien n'est envoyé d'ici. Une fois validée, la
  candidature propose le lien de candidature et « Marquer comme envoyée »
  (ce qui prouve l'envoi, et le jour) ; une candidature envoyée affiche sa
  date et sa preuve.
- **Coulisses** — le pipeline expliqué avec ses vrais chiffres, le rythme
  de collecte jour par jour (les pannes s'y voient comme des trous),
  l'état de `GET /health`, et les trois règles non négociables.

Transverses : palette de commandes (`Ctrl+K`), aide des raccourcis (`?`),
thème clair/sombre (suit le système, forçable), barre d'onglets en bas
d'écran sur mobile. Mode propriétaire (cadenas de l'en-tête, ou la palette) :
le jeton collé est vérifié par `GET /owner` avant d'être gardé, puis débloque
le tri et le détail de l'analyse (points forts, écarts, incertains). Sans
lui, seuls les compteurs sont visibles et le tiroir le dit.

### 5.7 `apply/` — le dossier de candidature (phases 1 et 2)

Candidature semi-automatique (`docs/prompts/candidature-semi-auto.md`,
ADR-015, ADR-016) : préparer le **dossier** d'une offre et le soumettre à la
décision du candidat. Rien n'est envoyé. Les fichiers restent dans
`applications/<job_id>/` (hors git) ; depuis la phase 2, une ligne
`applications` (§5.1) au statut `en_attente` porte le HTML du CV et de la
lettre et leur empreinte, pour la vue Candidatures du dashboard. C'est la
seule écriture en base : l'offre et l'analyse sont lues en `READ ONLY`.

| Option | Effet |
|---|---|
| `--job-id N` | Un dossier. Refusé si un autre dossier vivant existe pour le même poste (`dedup_key`). |
| `--pending [--limit K]` | Toutes les offres éligibles sans candidature, meilleur score d'abord. Un échec n'arrête pas le lot. |
| `--force` | Refaire un dossier `en_attente`, `validee` ou `ignoree` (la validation est retirée). Une candidature `envoyee` n'est jamais refaite. |
| `--local` | Fichiers seulement, aucune ligne en base (essais). |

Un échec de génération écrit une ligne `erreur` avec les problèmes du
contrôle dans la trace ; elle se reprépare sans `--force`.

```
python -m apply.prepare --job-id N | --pending
  portes : offre active, zone rhone_alpes ou suisse_romande, score >= 80,
           pas jugée « pas intéressante », pas d'injection (safety.py),
           langue fr ou en, offre encore en ligne (offer_page.py)
  generate.py : claude -p isolé → JSON contraint par schéma
                → contrôle du dossier (check.py) → 1 relance au plus
  render.py   : Jinja2 → HTML → PDF (Edge via Playwright)
  → cv.pdf, lettre.pdf, lettre.txt, dossier.json, trace.json, notif.md
```

| Module | Rôle |
|---|---|
| `offer_page.py` | Offre encore en ligne ? Canal de candidature (HelloWork, jobup natif, site employeur et ATS, e-mail écrit dans l'offre, LinkedIn). Requête HTTP simple, pas de navigateur. |
| `safety.py` | Motifs d'injection et demandes de pièces sensibles (passeport, IBAN…) dans l'offre ; langue de l'offre. 0 alerte sur les 1 199 offres en base (mesuré). |
| `profile.py` | Vues dérivées du profil : faits utilisables, notions et gaps à part, faits **affirmés** (phrases niées retirées : « pas de LangChain » ne vaut pas compétence), compétences tagguées « maîtrisé ». |
| `identity.py` | `scoring/profile/identity.yaml` (hors git, modèle : `apply/identity.example.yaml`) : coordonnées, dates, diplômes, chunks de chaque expérience. Jamais envoyé au modèle. |
| `check.py` | Contrôle déterministe d'un texte : nombre, outil, notion, niveau (« avancé » seulement si le profil le dit), langue, diplôme, certification, mobilité en zone France. |
| `generate.py` | Prompt, schéma JSON, appel `claude -p`, contrôle de chaque champ. |
| `render.py` + `templates/` | Gabarit calqué sur les CV 2026 : une colonne, texte réel, lisible par un ATS. |

**Pourquoi le modèle ne rend pas de HTML.** Il remplit un schéma : bandeau,
profil, points clés, puces d'expérience et de projet **chacune liée à son
chunk**, lignes de compétences, lettre, citation de l'entreprise. Les
coordonnées, dates, diplômes et certifications viennent d'`identity.yaml`.
Le modèle ne peut donc pas se tromper d'adresse ni inventer un diplôme dans
l'en-tête, et chaque puce se vérifie contre une source précise.

**Le contrôle** (`check_dossier`) refuse :
- un nombre absent du profil, et pour une puce un nombre absent de **son**
  chunk ;
- un outil non affirmé (une notion est signalée comme telle) ;
- un niveau non affirmé, une langue, un diplôme ou une certification absents
  du profil ;
- la mobilité en zone France, et dans toutes les zones la vie privée
  (conjoint, famille) : en Suisse, la lettre dit seulement que le logement
  est déjà disponible, et le chunk `constraints::partner_relocation`
  n'est jamais envoyé au modèle ;
- une citation d'entreprise qui n'est pas mot pour mot dans l'offre ;
- une lettre hors 250-400 mots ou pas dans la langue de l'offre ;
- une formule creuse ;
- une ligne de compétences « langues » ou « certifications », et une
  signature dans la formule finale (le gabarit affiche et signe déjà).

Les problèmes repartent au modèle une fois ; au second échec,
`GenerationError` et `echec.json`, jamais de correction silencieuse.

**Isolation de `claude -p`** (ADR-016) : dossier temporaire vide, aucun outil
(`--tools ""`), `--strict-mcp-config`, pas de session enregistrée, pas de
commande slash. Une consigne cachée dans une offre ne peut changer que du
texte, que le contrôle relit ensuite.

**PDF.** Les puces sont en ligne, jamais en position absolue : Chromium
peint les éléments positionnés en dernier, et le texte extrait (ce que lit
un ATS) mettait alors toutes les listes en fin de document. Sous Windows,
Edge imprime le PDF : le headless shell embarqué par Playwright plante sur
le PC du candidat (données ICU manquantes).

### 5.8 `bot/` — le bot Telegram (phase 3, sur le PC)

Le bot tourne **sur le PC du candidat**, en long polling (`getUpdates`) :
rien n'est exposé sur Internet, aucun secret n'est posé sur Render, et les
dossiers (`applications/<job_id>/`) ne quittent le PC que sous forme des deux
PDF envoyés dans le chat du propriétaire. Un clic fait PC éteint attend chez
Telegram (24 h) et est traité au démarrage suivant. Une tâche Windows
(« job-agent bot Telegram ») le lance sans fenêtre (`pythonw -m bot.run`)
une minute après l'ouverture de session et le relance s'il s'arrête ; un
verrou (`applications/.bot.lock`) empêche deux bots de tourner à la fois.

| Module | Rôle |
|---|---|
| `telegram.py` | Client minimal de l'API Bot (httpx, pas de bibliothèque, ADR-005). Le jeton est dans chaque URL : les URL ne sont jamais journalisées (logger `httpx` forcé à WARNING) et les erreurs ne citent que la méthode. |
| `messages.py` | La notification (intitulé, entreprise, lieu, score, 2 points forts, écarts, canal, accroche, alerte d'injection), le récap, les boutons. Tout ce qui vient d'une offre ou du modèle est échappé (mode HTML). |
| `core.py` | La logique, testable sans réseau : notifier, décider, planifier. |
| `run.py` | La boucle : `getUpdates` (30 s), traitement, planification. Journal : `applications/bot.log` (tournant, 2 Mo). |
| `setup.py` | Aide unique : `python -m bot.setup` liste qui a écrit au bot (pour `TELEGRAM_CHAT_ID`), `--test` envoie un message d'essai. |

**Notifier.** Chaque dossier `en_attente` est envoyé une fois par version
(`files_hash`) : les deux PDF, puis le message à boutons ✅ Postuler / ❌
Ignorer / 🔗 Voir l'offre. Avant l'envoi, le bot recalcule l'empreinte des
PDF du disque : si ce ne sont pas ceux de la base, rien ne part (on ne
montre jamais d'autres fichiers que ceux qu'un clic validerait). L'envoi est
tracé (`notif_telegram` dans `trace`), un dossier régénéré est renotifié.

**Décider.** Le bouton porte l'action, l'offre et les 32 premiers caractères
de `files_hash` (64 octets au plus). ✅ demande une confirmation (« Valider
ce CV et cette lettre » / « Annuler ») : un appui de travers sur le
téléphone ne valide rien. Un bouton d'une version périmée est refusé et
retiré. Seul le compte de `TELEGRAM_CHAT_ID` est écouté ; tout autre
message ou bouton est ignoré et journalisé. Après validation, le message
rappelle que rien n'est parti et donne le lien pour candidater.

**Planifier.** À 10 h (après la collecte de 8 h), le lot du jour : jusqu'à
5 dossiers (`apply.prepare.run_batch`, un appel `claude -p` chacun), dans
un fil à part pour que les clics restent traités pendant ce temps. PC
allumé plus tard : le lot est rattrapé le jour même. À 19 h, un récap (lot
du jour, candidatures par statut, réponses, relances). `/preparer` lance le
lot à la demande, `/recap` envoie le récap.

**Neon.** Le tier gratuit facture le temps où la base est éveillée : le bot
ne la lit qu'au démarrage, après un lot et quand le propriétaire agit,
jamais à chaque tour de boucle.

### 5.9 `apply/submit/` — les soumetteurs (phase 4, sur le PC)

Un soumetteur remplit le formulaire d'un canal avec un dossier **validé**.
Interface commune (`base.py`) : `can_handle(url)` et
`submit(application, dry_run) -> SubmissionResult`. Chaque valeur tapée est
listée avec sa source (`profil:email`, `dossier:lettre.txt`…), avec les
champs vus et les captures : c'est la trace de ce qui a été soumis au nom du
candidat (`applications.trace`).

| Module | Rôle |
|---|---|
| `run.py` | Garde-fous, choix du soumetteur, mode, enregistrement. `python -m apply.submit.run --job-id N [--essai]`. |
| `hellowork.py` | Formulaire de candidature HelloWork, session connectée. |
| `jobup.py` | Formulaire de candidature jobup.ch (offres sans lien externe), session connectée. |
| `ats.py` | Soumetteur générique des sites externes (ATS des employeurs) : champs lus dans la page, sources choisies par `claude -p`, valeurs posées par Python, plusieurs étapes. |
| `form.py` | Lecture et remplissage d'un formulaire quelconque : champs marqués `data-ja-key`, boutons, erreurs visibles, cases stylées, listes cachées, adresses à suggestions. |
| `answers.py` | Réponses aux questions d'un formulaire : candidat, mémoire commune, profil cité et contrôlé, sinon question sur Telegram. |
| `browser.py` | Chrome installé, un profil par site dans `applications/.navigateur/<site>/` (hors git). |
| `login.py` | `python -m apply.submit.login hellowork` (ou `jobup`, `linkedin`) : Chrome lancé **normalement** (pas piloté), le candidat se connecte et ferme la fenêtre. |
| `linkedin.py` | Offres LinkedIn (session 32) : lien employeur lu puis soumetteur ATS, ou candidature simplifiée pas à pas. |

**Garde-fous, avant d'ouvrir un navigateur.** Candidature `validee`,
fichiers identiques aux validés en base (`approved_hash`) et sur disque (un
essai avant notification tourne aussi sur un dossier `en_attente`, sur ses
fichiers du moment) ;
aucune candidature au même poste déjà `envoyee` ; un soumetteur connaît le
canal, sinon « envoi à la main » ; en mode réel, plafond `SUBMIT_DAILY_CAP`
(10) d'envois automatiques par jour. Neon n'est pas tenu ouvert pendant que
le navigateur travaille.

**Essai puis envoi (session 32, révision de l'ADR-015).** Tout dossier dont
le canal a un soumetteur est d'abord **essayé** avant sa notification :
formulaire rempli jusqu'au bouton d'envoi, captures, pas de clic final,
statut inchangé (événement `essai_soumission`, mode essai, lié au
`files_hash`). Les questions sans réponse sont posées avant la notification,
puis l'essai recommence. La notification joint les captures et liste chaque
valeur saisie avec sa source (prétentions comprises) ; le ✅ envoie alors
pour de vrai, seulement si l'essai a rempli le formulaire sur ces mêmes
fichiers (`trial_passed`). L'envoi réel rejoue l'essai : la correspondance
des champs et les réponses choisies sont gardées dans
`applications/<offre>/essai.json` (`TrialMemo`), le modèle n'est pas
rappelé. Sans essai réussi (dossier validé sur le dashboard), la course est
un essai suivi d'un bouton 📨 « Envoyer » (`envoi_demande`).
`SUBMIT_TRIAL_ONLY` (`.env`, par soumetteur ou `ats:<domaine>`) garde un
soumetteur ou un site en essai seul. Issues en réel : `envoyee` (page de confirmation + capture, sinon
refusé), `a_completer` (bloqué avant l'envoi), `incertain` (clic fait, pas
de confirmation) qui devient `a_completer` avec la raison et n'est **jamais**
relancé, pour ne pas postuler deux fois.

**Resoumission.** Un `a_completer` laissé par un soumetteur **avant** son
clic final (CV non pris, session expirée, champ inconnu…) peut repasser au
soumetteur, une fois la cause corrigée : bouton « 🔁 Resoumettre » sous le
compte rendu, ou `/soumettre <offre>`. `retry_blocker` (storage) décide :
dernier passage = `soumission_a_completer` en réel, fichiers toujours ceux
validés, pas exclu par le soumetteur (`retryable=False`, par exemple jobup
qui affiche déjà la candidature envoyée). Jamais après un envoi incertain.
La candidature repasse `validee` (événement `resoumission`, avec le geste
et la raison précédente) puis le soumetteur tourne, avec tous ses
garde-fous.

**HelloWork.** Sans connexion, le formulaire crée un compte (case CGU puis
code par mail) : jamais fait, vu comme « session expirée » → `a_completer`.
Connecté : prénom, nom, email pré-remplis par le compte (comparés au
profil), message au recruteur = la lettre à partir de la formule d'appel
(2900 caractères au plus), CV ciblé téléversé sous `CV_Prenom_Nom.pdf`. Ce
téléversement part chez HelloWork dès le choix du fichier : en essai il
n'est **pas** fait, le compte rendu dit quel fichier partirait. « Postuler »
vaut acceptation des CGU HelloWork. CAPTCHA, champ obligatoire inconnu
(règle 8) ou formulaire absent → `a_completer`. Pourquoi Chrome lancé
normalement pour la connexion : un navigateur piloté s'annonce comme
automatisé et les pages de connexion le refusent ; masquer ce signal serait
contourner un contrôle anti-robot.

**jobup.** Le formulaire (`/fr/application/create/<uuid>/`) se décrit
lui-même dans l'état React de la page (`application/definition`) : champs,
obligatoires, questions oui/non de l'employeur. `read_form` le lit ; un
champ obligatoire inconnu → `a_completer`. Le compte fournit identité,
permis de travail et disponibilité : un écart de téléphone ou un permis
vide → `a_completer`, jamais deviné. Code postal pris selon la zone de
l'offre. Lettre limitée à 2500 caractères. En essai, le CV du compte reste
en place ; en réel, il est remplacé par `CV_Prenom_Nom.pdf`. « Continuer »
mène à la page de relecture (brouillon côté jobup, rien d'envoyé) : l'essai
va jusque-là et capture, puis s'arrête avant « Envoyer la candidature ».
Si jobup affiche déjà « Candidature envoyée » pour l'offre (envoi fait
depuis le compte, hors agent) : `a_completer` avec cette raison, jamais
`envoyee` (la preuve n'est pas celle du soumetteur) ; le candidat vérifie
et marque l'envoi lui-même.

**ATS générique** (`ats.py`, `form.py`). Pour les offres qui renvoient vers
le site de l'employeur (hors LinkedIn, HelloWork et jobup, qui ont leurs
soumetteurs). Le bot suit « Postuler » (deux fois au plus, nouvel onglet
compris) jusqu'à un formulaire, refuse les cookies facultatifs et ignore
les boutons de connexion tierce (« Postuler via LinkedIn »). Puis, page
par page (6 au plus) :

1. `form.py` lit les champs dans le navigateur (libellé, type, obligatoire,
   options) et les marque `data-ja-key`. Champ mot de passe, contrôle
   anti-robot (reCAPTCHA, hCaptcha, Turnstile, FriendlyCaptcha…) →
   `a_completer`, jamais contourné.
2. `claude -p` reçoit cette description, **sans aucune valeur**, et associe
   chaque champ à une **source** d'une liste fermée : coordonnée du profil
   (`prenom`, `email`, `adresse`, `date_naissance`…), `provenance` (le site
   où l'offre a été trouvée, depuis `jobs.source`), `cv`, `lettre_pdf`,
   `lettre_texte`, `question`, `consentement_obligatoire` /
   `consentement_facultatif`, `ignorer`. La page est une donnée : une
   consigne qui s'y trouve ne s'applique pas.
3. Python contrôle l'association (type compatible avec la source) et pose
   lui-même les valeurs, puis les relit sur la page. Une case obligatoire
   est cochée, une facultative jamais. Un fichier obligatoire non reconnu,
   une lettre plus longue que le champ (jamais tronquée), une valeur que la
   page ne garde pas → `a_completer`. La date de naissance
   (`identity.yaml`, hors git) prend le format du champ : ISO pour un
   sélecteur, sinon celui du libellé (jj.mm.aaaa, JJ/MM/AAAA, MM/DD/YYYY),
   sinon l'usage de la zone (points en Suisse). Un champ d'adresse à
   suggestions (`role=combobox`) prend la **suggestion choisie** qui porte
   les mêmes numéros (rue, code postal) : tapée seule, l'adresse laisse
   vides les champs cachés (ville, code postal) et le site jette la
   candidature sans rien dire. Aucune suggestion correspondante →
   `a_completer`.
4. Page remplie, relue : contrôle anti-robot apparu, connexion demandée
   une fois l'email saisi (compte existant), erreur affichée →
   `a_completer`, avant tout clic.
5. « Suivant » s'il y en a un, sinon le bouton d'envoi : en essai, arrêt là
   (« bouton … non cliqué ») ; un fichier n'est jamais téléversé en essai.

Après le clic d'envoi, le bot attend une confirmation jusqu'à 16 s et note
la réponse du site à la requête du formulaire (statut, début du texte).
Confirmation lue → `envoyee`. Sinon, si le site a **accepté la requête du
formulaire lui-même** (statut < 400, pas une requête de statistiques), sans
erreur affichée, et que le formulaire est revenu vide (l'email n'y est
plus) → `envoyee`, preuve « formulaire accepté puis vidé » avec la réponse
et la capture : preuve plus faible qu'une confirmation, admise parce que
certains sites n'en affichent aucune (un envoi à la main y montre la même
chose). Sinon → envoi incertain.

**Questions du formulaire** (règle 8, `answers.py`). Pour chaque question :
réponse donnée par le candidat pour cette candidature
(`applications.answers`), sinon mémoire commune
(`scoring/profile/answers.yaml`, hors git, même question vue ailleurs),
sinon `claude -p` propose une option **en citant mot pour mot** un chunk du
profil. Python vérifie la citation (présente dans le chunk, liée à la
question) ; refuse toute réponse du modèle à une question de situation
personnelle (résidence, permis, salaire, disponibilité, mobilité) ; et
n'accepte un « Oui » que si la question passe `apply/check.py` (un outil
absent du profil ou non « maîtrisé » ne passe pas). Le reste devient
l'issue `questions` : statut inchangé, événement `questions_posees`, une
question par message Telegram avec ses options en boutons. Chaque réponse
est gardée (`reponse_candidat`, mémoire commune) ; la dernière relance le
soumetteur dans le même mode. Une question à texte libre (sans options) ou
à plus de 8 options se répond en tapant (réponse forcée Telegram), jamais
par le modèle. La mémoire commune ne garde jamais le salaire, redemandé à
chaque offre.

**Bot.** Un dossier avec soumetteur n'est notifié qu'après son essai (un
navigateur à la fois, dans un fil à part). La notification dit d'avance ce
que fera ✅ : envoi réel via le soumetteur, ou envoi à la main (essai arrêté,
CAPTCHA, compte obligatoire, pas de soumetteur). Après ✅ confirmé, l'envoi
part dans un fil à part ; le compte rendu (valeurs, sources, issue) et les
captures arrivent dans le chat. `/soumettre <offre>` lance un dossier validé
sur le dashboard : essai puis 📨, ou envoi direct si un essai a déjà réussi.

**LinkedIn (`linkedin.py`, session 32, révision de l'ADR-015).** Session du
candidat (`python -m apply.submit.login linkedin`). Sur la page de l'offre :
- « Apply » vers l'employeur : un lien `linkedin.com/safety/go/?url=…`,
  dont l'adresse est lue sans clic ; le soumetteur ATS prend la suite (son
  propre profil de navigateur). La notification montre l'adresse.
- « Easy Apply » : une fenêtre `<dialog>` à étapes (contact, CV,
  questions, relecture ; parfois tout sur une page). Coordonnées du compte
  vérifiées contre `identity.yaml` (jamais modifiées), indicatif choisi
  s'il est vide, CV adapté téléversé sous le nom `CV_Prenom_Nom.pdf` (en
  réel seulement : un téléversement arrive chez LinkedIn tout de suite),
  lettre seulement si la fenêtre l'exige, « Follow » décoché, autres champs
  traités comme questions (`answers.py`). L'essai s'arrête avant « Submit
  application » et supprime le brouillon (« Discard »). Preuve d'envoi :
  le message de confirmation de LinkedIn.
- Au plus 5 candidatures simplifiées envoyées par jour (en plus de
  `SUBMIT_DAILY_CAP`). Checkpoint, CAPTCHA ou reconnexion : `a_completer`.

**Prétentions salariales.** `salary_expectations` d'`identity.yaml` (hors
git) : un montant annuel brut par pays (€ en France, CHF en Suisse). Il
répond aux questions de salaire annuelles (texte libre, ou l'option dont la
fourchette le contient ; source `profil:pretentions`) et s'affiche dans la
notification. Une question mensuelle ou horaire reste posée au candidat.

## 6. Règles métier critiques

Ces règles viennent de `CLAUDE.md` et **conditionnent tout le pipeline** —
elles ne sont jamais réinventées ailleurs dans le code :

- **Zones et score** (session 25) : la zone ne change pas le score. Suisse
  et Lyon sont équivalentes ; la légère préférence pour la Suisse ne joue
  que sur l'ordre de la file du batch (`ZONE_CONFIG.priority_rank` : Suisse
  romande 1, Rhône-Alpes 2, Suisse autre 3, France hors Rhône-Alpes 4,
  UAE 5). Les Émirats ne sont plus collectés (`scraper/linkedin.py`,
  `UAE_LOCATIONS`), mais les offres déjà en base restent.
- **Séparation stricte du signal de mobilité par géographie** :
  - Lyon/France : jamais de mobilité suggérée dans la candidature (un
    rappel de ne pas en parler est permis).
  - Suisse : mobilité personnelle mentionnable.
  - UAE/Moyen-Orient : ouverture à la relocalisation explicite et assumée.
  Implémentée dans `scoring/profile/geography_rules.md` (règles de ton) et
  appliquée par le prompt de `generation/analysis.py`.
- **Honnêteté non négociable** : jamais de fabrication ni d'exagération de
  compétence. Un gap doit être signalé explicitement plutôt que masqué. Le
  score doit refléter un jugement honnête, pas une optimisation cosmétique.
  Implémentée à plusieurs niveaux : `scoring/profile/skills.md` distingue
  explicitement "maîtrisé" de "notions seulement" ; `_validate_items`
  filtre les sorties LLM malformées ; le prompt de génération interdit
  explicitement d'inventer une compétence absente des matches fournis.
- **Validation par geste explicite** (session 27, ADR-015) : rien ne part
  vers un système externe sans un geste humain enregistré sur l'offre (✅
  Telegram ou bouton « Postuler »). Un verdict n'est pas une validation.
  Tout soumetteur fait un essai avant la notification, et le ✅ n'envoie
  que si cet essai a rempli le formulaire sur les mêmes fichiers (session
  32). `envoyee` exige une preuve, et un CAPTCHA ou un contrôle anti-robot
  donne `a_completer`, sans contournement.
- **CV et lettre sans mobilité en France** : contrairement à l'analyse, ils
  n'en parlent pas du tout, pas même en négation.

## 7. Déploiement

Deux chemins de déploiement distincts, pour deux usages différents :

**Docker local / self-hosted** (`docker/Dockerfile`,
`docker-compose.yml`) — mode `full` : image `python:3.11-slim`, PyTorch
CPU-only installé explicitement depuis l'index dédié PyTorch (sinon `pip`
résout par défaut la variante CUDA, ~9GB de bibliothèques NVIDIA inutiles
ici puisque l'inférence tourne sur CPU), dépendances verrouillées via
`docker/requirements-lock.txt` (un `pip freeze` figé de l'environnement
local qui a résolu le conflit `opentelemetry` entre `chromadb` et
`mistralai`, voir §10), Playwright/Chromium avec ses libs système Debian,
modèle `sentence-transformers` pré-téléchargé au build. Taille finale :
~6.6GB (poids incompressible du stack RAG local + Chromium). Les données
sont dans Postgres (`DATABASE_URL` du `.env`) ; un seul volume nommé
(`chroma`) garde l'index entre deux redémarrages, et
`docker/entrypoint.sh` le construit au premier démarrage si le volume est
neuf.

**Render.com** (`render.yaml`) — mode `readonly` : sert uniquement le
dashboard et les endpoints de lecture, en lisant Postgres en direct (les
verdicts du propriétaire y sont écrits aussi). Ne charge jamais le modèle
d'embeddings ni ChromaDB (~58MB RAM au repos, tient largement dans le tier
gratuit 512MB). Redéploiement automatique sur chaque push de code ; une
offre analysée par la CI apparaît sans redéploiement. Le tier `free`
Render met le service en veille après 15 min d'inactivité (cold start
~30-50s au réveil, propre à l'infrastructure Render).

## 8. Automatisation (GitHub Actions)

`.github/workflows/scrape-and-score.yml` — exécution Python directe (pas
Docker : un runner GitHub jetable n'a pas besoin de l'isolation que Docker
apporterait, et builder/puller ~6.6GB n'apporterait rien de spécifique
ici). Cron quotidien à 06:00 UTC (~08:00 Paris) + déclenchement manuel
(`workflow_dispatch`). Enchaîne : build de l'index ChromaDB (reconstruit à
chaque run depuis les fichiers source versionnés, jamais persisté
lui-même) → scraper (Hellowork + jobup.ch + LinkedIn, rafraîchit `last_seen_at` pour
toute offre déjà connue qu'il retrouve) → **archivage des offres
obsolètes** (`storage/cleanup.py`, voir ci-dessous) → orchestrateur batch
(`--max-minutes 50` : plus de nouvelle offre une fois le budget dépensé, la
file reprend au run suivant) → rattrapage des scores manquants. Chaque étape
écrit directement dans Postgres (secret `DATABASE_URL`) ; le workflow ne
commite plus rien.
LinkedIn fait partie du scraper par défaut depuis la session 19 ; s'il
refuse l'IP du runner, l'étape réussit quand même avec les deux autres
sources (voir §5.1bis).

**`storage/cleanup.py`** (`python -m storage.cleanup [--days 30]
[--dry-run]`) archive toute offre dont `last_seen_at` dépasse le seuil
(30 jours par défaut) : `archived_at` est rempli, rien n'est supprimé.
Jusqu'à la session 22 le script supprimait les lignes, et les verdicts avec
elles — or ces verdicts sont la vérité de référence de `scoring/eval`. Le
choix de `last_seen_at` plutôt que `published_at` (essayé en premier, puis
abandonné) est délibéré et vérifié en conditions réelles : `published_at`
est la date affichée par la source, que certains sites republient/
rafraîchissent sur une offre encore active (constaté directement — une
offre Hellowork scrapée le 13/07 affichait "Publiée le 12/08" un mois plus
tard) — elle ne reflète donc pas fiablement si une offre est toujours en
ligne. **Décision assumée : aucune protection pour les offres déjà triées**
(`user_verdict` non pris en compte) — une offre marquée "intéressante" est
archivée comme n'importe quelle autre une fois le seuil dépassé.

**Persistance dans Postgres, plus par commit** (session 20) — de la session
8 à la 19, le bot committait `storage/jobs.db` après chaque étape. Simple,
mais : l'historique git grossissait d'un binaire de plusieurs Mo plusieurs
fois par jour, les verdicts posés sur la démo Render (écrits dans la copie
du conteneur) disparaissaient au redéploiement suivant, et les analyses
restaient sur le runner. Une base hébergée règle les trois ; chaque offre y
est écrite dès qu'elle est traitée, donc un run tué par un timeout ne perd
au pire que l'offre en cours.

`permissions: contents: read` : le workflow n'écrit plus dans le dépôt.

## 9. Tests

| Fichier | Couvre |
|---|---|
| `core/tests/test_geography.py` | `check_geography_rules` — 28 cas (11 de la spec, 6 ajoutés session 11 pour jobup.ch/Suisse romande, 11 en session 19 : correspondance par mot entier et formats de lieu LinkedIn) |
| `core/tests/test_generation.py` | Structure du markdown généré (4 sections, ordre), garde-fou anti-fabrication (chevauchement lexical entre `matched_chunk_summary` et le profil source), absence de vocabulaire de mobilité en zone France, fidélité `StructuredAnalysis` ↔ `ScoringResult` |
| `core/tests/test_llm_retry.py` | Mécanique du retry/backoff sur 429, en mock (5 cas déterministes : succès après 2 échecs, épuisement, 401 non retenté, timing exact du backoff, quota de la minute épuisé → attente de 61 s) |
| `core/tests/test_llm_retry_live.py` | Preuve du retry contre un **vrai** rate limit Mistral (20 appels réels en rafale serrée) — pas un test à lancer en routine (consomme du vrai quota API) |
| `core/tests/test_jobup_parsing.py` | Extraction de l'entreprise des cartes jobup (`_card_company`) sur des textes de cartes réels |
| `core/tests/test_linkedin_parsing.py` | Cartes de recherche et pages de détail LinkedIn sur du HTML réel (`core/tests/fixtures/linkedin/`, scripts retirés) : id, URL canonique, entités HTML, contrat/niveau traduits, salaire, description structurée en lignes, filtres stage/ressortissants |
| `core/tests/test_cross_source.py` | Doublons entre sources (§5.1) sur les paires réelles de la première collecte LinkedIn (FIA, Talan, Nexthink traduit, piège Chaberton), comparaison des lieux, et 5 scénarios de stockage dans les deux sens sur un schéma Postgres jetable |
| `core/tests/test_jobup_dedup.py` | Republications jobup (§5.1) : normalisation des titres, `is_same_offer` sur des descriptions réelles (cas limite 0,891, Senior vs Principal, même intitulé mais autre poste), et 5 scénarios `store_jobup_jobs` sur un schéma Postgres jetable (re-pointage qui garde score/verdict, alias vivant, nouvelle offre vue deux fois, postes distincts, doublons antérieurs) |
| `core/tests/test_storage.py` | `storage/db.py` (upsert insertion/rafraîchissement, champs jamais écrasés, `mark_seen`, contrainte de statut, analyse remplacée puis supprimée en cascade), requête du nettoyage, archivage (offre, verdict et analyse conservés ; réactivation par `upsert_job`, `mark_seen`, `refresh_job`), import SQLite (ids, horodatages UTC, séquence, refus sans `--replace`) |
| `core/tests/test_eval_metrics.py` | `scoring/eval/metrics.py`, sans base : AUC par les rangs contre la définition par paires (200 tirages avec égalités), valeurs connues, bootstrap reproductible, seuils, bornes des tranches, désaccords limités aux paires mal ordonnées, avertissements du rapport |
| `core/tests/test_scoring_grounding.py` | Garde-fou d'ancrage de `scoring/agent.py`, hors ligne (LLM et RAG simulés, le faux LLM final invente des matches) : recouvrement lexical (pluriels, mots vides), seuil exact, match nommé avec les mots du profil gardé, match inventé écarté, règle de ton jamais retenue comme preuve, extraction vide → aucun match + drapeau d'incertitude + consigne dans le prompt |
| `candidatures/tests/test_apply_offer_page.py` | Offre en ligne ou expirée et canal, sur des extraits de pages réelles (`candidatures/tests/fixtures/offer_pages/`) : HelloWork, jobup natif et externe, e-mail de candidature dans l'offre |
| `candidatures/tests/test_apply_check.py` | Contrôle du dossier et `safety.py` sur un profil synthétique : nombres, outils, notions, phrases niées, niveaux, langues, mobilité, injections |
| `candidatures/tests/test_apply_render.py` | `identity.py` et le gabarit HTML sur l'identité fictive d'exemple : libellés fr/en, échappement du contenu du modèle, adresse selon la zone, lettre texte |
| `candidatures/tests/test_apply_generate.py` | `generate.py` avec un faux `claude` : dossier conforme, chiffre d'un autre chunk, mauvais chunk, notion, citation inventée, lettre trop courte ou dans la mauvaise langue, relance avec retour puis succès, deux échecs → erreur |
| `candidatures/tests/test_applications.py` | `storage/applications.py` sur un schéma jetable : clé de doublon (entreprise anonyme jamais doublon), dossier préparé, validation liée à l'empreinte, régénération qui retire la validation, envoi manuel (refusé avant validation, preuve vide, date future ou antérieure au dossier), `envoyee` jamais réécrite, échec qui garde une validation, contraintes SQL |
| `candidatures/tests/test_apply_prepare.py` | `apply/prepare.py` de bout en bout avec faux `claude`, fausse page d'offre et faux PDF : ligne `en_attente` et empreinte, doublon entre sources, portes (score, zone, injection), `--force` après validation, échec tracé puis repréparé, `envoyee` jamais refaite, `--local`, `--pending` |
| `candidatures/tests/test_bot.py` | `bot/` sans réseau (faux client Telegram, schéma jetable, horloge simulée) : boutons de 64 octets au plus, échappement, notif seulement si les PDF locaux sont la version en base et une fois par version, autre compte ignoré, ✅ en deux temps, version périmée refusée, validation `telegram` liée à l'empreinte, ❌, lot de 10 h et dossiers notifiés, `/preparer` pendant un lot, récap de 19 h unique, lot rattrapé le lendemain à 22 h |
| `core/tests/test_api.py` | Les deux vues de l'API : public (compteurs, pas d'analyse) contre propriétaire (analyse, `no-store`), verdicts 401/200/422/404, `/analyze` 401 puis 503 en lecture seule, candidatures (401 sans jeton, CSP sans script, 409 sur une empreinte périmée ou une double validation, Ignorer, Marquer comme envoyée : 409 avant validation, 422, preuve servie, ni second envoi ni Ignorer ensuite), aucun propriétaire sans `OWNER_TOKEN` |
| `candidatures/tests/test_apply_submit.py` | `apply/submit/run.py`, HelloWork et jobup sur des pages synthétiques (`candidatures/tests/fixtures/`) : garde-fous, essai sans clic, réel avec preuve, questions puis reprise, réponses tapées, resoumission |
| `candidatures/tests/test_apply_linkedin.py` | Soumetteur LinkedIn sur des pages synthétiques (`candidatures/tests/fixtures/linkedin_apply/`) : adresse de l'employeur lue dans le lien, fenêtre « Easy Apply » à étapes (essai sans envoi, questions, prétentions, « Follow » décoché, CV renommé téléversé puis confirmation en réel) |
| `candidatures/tests/test_apply_ats.py` | Soumetteur ATS sur des pages synthétiques (`candidatures/tests/fixtures/ats_apply/`, servies par fichier ou par un serveur local) et un faux modèle : compatibilité source/type, plan de remplissage, consentements, date de naissance au format du champ, mode réel par site, questions, deux étapes, connexion et anti-robot, adresse à suggestions, site sans confirmation (accepté puis vidé → `envoyee`, erreur → incertain) |

Les tests qui ont besoin d'une base créent chacun un schéma Postgres jetable
(`core/storage/testdb.py`) : sur `TEST_DATABASE_URL` si défini, sinon sur un
Postgres embarqué démarré par `pgserver` (`pip install pgserver`, sans
Docker). Ils ne touchent jamais aux tables du schéma public.

Pas de test des sélecteurs DOM de `scraper/` (testés
manuellement contre les sites réels à chaque session, documenté dans
`ROADMAP.md`) ni pour `orchestrator/agent.py` en isolation (testé de bout
en bout via des runs réels sur des offres synthétiques + réelles,
également documentés dans `ROADMAP.md`).

## 10. Décisions techniques et pourquoi

Les décisions sont désormais consignées une par une dans
[`docs/adr/`](docs/adr/README.md) (contexte, options écartées,
conséquences). Résumé des plus susceptibles de surprendre quelqu'un qui
lit le code sans avoir lu tout `ROADMAP.md` :

- **Environnement virtuel dédié (`job-agent/.venv`)** : `chromadb` et
  `mistralai` ont des exigences `opentelemetry` mutuellement incompatibles.
  Un environnement Python global partagé avec d'autres projets casse
  l'import de l'un ou l'autre selon l'ordre d'installation. Toujours
  utiliser `job-agent/.venv/Scripts/python.exe`, jamais le Python global.
- **Fallback d'import `mistralai`** (`scoring/llm.py`) : le wheel PyPI
  `mistralai==2.6.0` n'expose pas `Mistral` depuis le package racine — bug
  d'empaquetage upstream, pas un problème d'environnement. Contourné par un
  `try/except` vers `mistralai.client.sdk.Mistral`.
  Le même fallback fonctionne identiquement en conteneur Docker.
- **Géographie hors RAG** : la similarité sémantique ne peut pas fiablement
  distinguer "Genève" de "Zurich" (les deux sont "la Suisse" pour un
  embedding) — remplacé par du matching déterministe par mots-clés/codes
  postaux, plus lent à écrire mais prévisible et testable exhaustivement.
- **Granularité atomique du matching RAG** (§5.2) : chercher sur le
  libellé composite d'une exigence peut masquer l'absence de match sur un
  de ses éléments constitutifs. La recherche par atome individuel, avec la
  règle du maillon faible, est plus coûteuse en appels RAG (locaux, donc
  gratuits) mais détecte des gaps que l'ancienne approche manquait
  silencieusement.
- **Seuil de bruit RAG dynamique, pas une constante** (§5.3) : recalculé à
  chaque build d'index depuis 5 requêtes hors-sujet, avec repli sur
  l'ancien seuil fixe (0.75) si la baseline est indisponible. S'adapte
  automatiquement à la taille du profil et au modèle d'embedding, plutôt
  que de devoir être recalibré manuellement à chaque changement.
- **Singletons pour le modèle d'embeddings** : la première construction de
  `SentenceTransformerEmbeddingFunction` dans un process paie ~12s de
  vérification HTTP du cache HuggingFace Hub. Un singleton thread-safe
  garantit que ce coût n'est payé qu'une fois par process, pas à chaque
  recherche RAG (dizaines par offre).
- **`API_MODE=readonly`** : la vraie source d'économie mémoire n'est pas un
  blocage de façade sur l'endpoint, mais l'endroit où l'import Python a
  lieu — `torch` se charge en mémoire dès l'import du module, avant toute
  instanciation. Les imports lourds sont donc différés à l'intérieur des
  handlers, exécutés seulement hors mode `readonly`.
- **Zéro appel LLM pour la sortie structurée** (`StructuredAnalysis`,
  §5.4) : l'information existait déjà dans `ScoringResult` — la construire
  en Python plutôt que de la re-extraire du markdown via un second appel
  LLM élimine structurellement le risque de divergence entre le score
  affiché et le texte généré.
- **Docker : PyTorch CPU-only installé séparément** : un `pip install`
  naïf du même pin de version résout par défaut la variante CUDA dans
  l'image Debian slim, même si l'environnement local avait résolu la
  variante CPU — ~9GB de bibliothèques NVIDIA inutiles pour un projet qui
  n'utilise jamais le GPU. Installé explicitement depuis l'index CPU-only
  officiel de PyTorch pour lever l'ambiguïté.
- **Dédoublonnage jobup au stockage, pas avant le fetch des détails**
  (§5.1) : la page de résultats donne titre/entreprise/lieu/date, mais pas
  de quoi distinguer une republication d'un second vrai poste au même
  intitulé — seule la description le permet (0,20 contre ≥ 0,889 sur les
  cas réels). Et la plupart des jumeaux sont en base depuis un run
  précédent, pas dans le même run. Le coût évité est l'appel Mistral, pas
  le chargement de la page de détail (déjà refait à chaque run pour
  rafraîchir les offres connues).
- **Postgres hébergé plutôt que SQLite commité** (§8, session 20) : même
  langage SQL, mais une base que la CI, l'API déployée et le poste local
  lisent et écrivent tous en direct. Neon parce que son tier gratuit suffit
  (0,5 Go), qu'il se met en veille sans perdre les données et se réveille
  en environ une seconde. `timestamptz` plutôt que du texte pour les dates,
  `jsonb` pour les listes de l'analyse, contraintes `CHECK` sur les statuts.
- **Accès propriétaire par jeton** (§5.6) : un seul utilisateur, donc pas de
  comptes ni de mots de passe — un secret partagé entre le serveur et un
  navigateur suffit, et il ne protège que les écritures et le contenu
  personnel ; le reste de la démo reste public.

## 11. Limites connues

Non exhaustif — voir `ROADMAP.md` pour le détail complet de chaque
limite, avec son contexte de découverte :

- LinkedIn (§5.1bis) repose sur des adresses publiques non documentées,
  que LinkedIn peut modifier ou fermer, et ses conditions d'utilisation
  interdisent la collecte automatisée : volume volontairement bas, jamais
  de compte. Les plages d'IP des runners GitHub sont souvent refusées : la
  collecte LinkedIn peut n'aboutir qu'en local.
- Doublons entre sources (§5.1) : tant qu'une ligne jobup porte encore
  l'artefact « Offre pertinente ? », une offre traduite par jobup n'est pas
  reconnue (l'entreprise manque et les descriptions diffèrent par la
  langue) et reste stockée deux fois.
- `POST /analyze` est synchrone (bloque ~30-90s), pas de file de tâches en
  arrière-plan — acceptable pour un usage personnel mono-utilisateur,
  deviendrait un problème sous charge concurrente.
- Le garde-fou anti-fabrication des tests (`core/tests/test_generation.py`) est
  un contrôle de cohérence lexicale basique (chevauchement de mots-clés),
  pas une vérification sémantique — ne détecterait pas une justification
  qui réutilise des mots du profil dans un sens détourné.
- Le score et les matches/gaps dépendent entièrement du jugement du LLM
  sur la pertinence sémantique des chunks retrouvés — pas de garde-fou
  supplémentaire équivalent à la séparation géographique déterministe.
- Image Docker à ~6.6GB — poids jugé incompressible pour ce stack
  (sentence-transformers + Chromium + torch CPU) sans tentative de build
  multi-stage à ce jour.
- `docker/requirements-lock.txt` est un `pip freeze` figé manuellement, pas
  de mécanisme automatique de synchronisation avec `requirements.txt`.
- Dédoublonnage jobup (§5.1) : le seuil 0,85 est calibré sur 31 groupes
  réels, pas sur un corpus étiqueté. Volontairement prudent : une
  republication dont le titre change au-delà des marqueurs de genre (ex.
  « Ingénieur Développeur logiciel » → « … (machines) », descriptions à
  0,996) reste une ligne distincte, et donc un scoring de plus.
- Le score d'une même annonce varie d'un scoring à l'autre : sur les
  doublons jobup scorés séparément, jusqu'à 23 points d'écart pour un texte
  quasi identique (« Développeur .Net API » : 45 et 68). C'est un bruit
  propre au LLM, que le dédoublonnage rend moins visible mais ne corrige
  pas.

## 12. État actuel des données

Au 2026-10-21, la base contient **913 offres** (909 `analyse`, 4 `echec`) :
409 de LinkedIn, 322 de jobup.ch, 182 de Hellowork. Les analyses détaillées
ne sont conservées que depuis la session 20 : celles produites avant par la
CI n'ont jamais quitté le runner, il n'en reste que les compteurs.

## 13. Commandes utiles

Toujours depuis `job-agent/`, avec l'environnement virtuel dédié.

```bash
# Scraper (les trois sources par défaut ; --source both = Hellowork + jobup)
.venv/Scripts/python.exe -m scraper.run

# LinkedIn seul, en ajoutant Lyon aux lieux
.venv/Scripts/python.exe -m scraper.run --source linkedin --linkedin-location Genève --linkedin-location Lyon

# Scraper une seule source, avec une requête personnalisée
.venv/Scripts/python.exe -m scraper.run --source jobup --query "data engineer" --pages 2

# Reconstruire l'index ChromaDB (après modification de scoring/profile/*.md)
.venv/Scripts/python.exe -m scoring.embeddings.build

# Scorer + générer l'analyse d'une seule offre
.venv/Scripts/python.exe -m orchestrator.run --offer-id 7

# Traiter toutes les offres au statut 'nouveau'
.venv/Scripts/python.exe -m orchestrator.run --delay-seconds 2

# Fusionner les offres jobup stockées sous plusieurs identifiants (§5.1)
.venv/Scripts/python.exe -m scraper.merge_jobup_duplicates --dry-run

# Évaluer les scores stockés contre les verdicts du dashboard (lecture seule)
.venv/Scripts/python.exe -m scoring.eval.run --out eval_report.md

# Rejouer le scoring actuel sur 30 + 30 offres jugées, sans écrire (avant/après)
.venv/Scripts/python.exe -m scoring.eval.replay --sample 30 --out replay.jsonl

# Lancer l'API + dashboard en local
.venv/Scripts/python.exe -m uvicorn api.main:app --reload
# puis ouvrir http://127.0.0.1:8000

# Importer l'ancien jobs.db dans une base Postgres vide (une seule fois, §5.1)
.venv/Scripts/python.exe -m storage.migrate_from_sqlite jobs-latest.db --dry-run

# Lancer les tests hors ligne (Postgres jetable : pgserver ou TEST_DATABASE_URL)
for t in storage api jobup_dedup cross_source geography jobup_parsing linkedin_parsing llm_retry eval_metrics scoring_grounding preference; do .venv/Scripts/python.exe core/tests/test_$t.py; done
for t in apply_offer_page apply_check apply_render apply_generate applications apply_prepare bot apply_submit apply_ats apply_linkedin; do .venv/Scripts/python.exe candidatures/tests/test_$t.py; done

# Préparer le dossier de candidature d'une offre (local : CV, lettre, notif.md)
.venv/Scripts/python.exe -m apply.prepare --job-id 8081
# Préparer tous les dossiers éligibles (écrit des lignes applications en_attente)
.venv/Scripts/python.exe -m apply.prepare --pending --limit 5

# Bot Telegram (§5.8) : relier le bot une fois, puis le lancer en console
.venv/Scripts/python.exe -m bot.setup
.venv/Scripts/python.exe -m bot.run

# Docker (mode full, local)
docker compose up -d
```

## 14. Glossaire

Déplacé dans [`GLOSSARY.md`](GLOSSARY.md), à la racine : une seule source
pour le vocabulaire du projet, avec les ambiguïtés encore ouvertes.

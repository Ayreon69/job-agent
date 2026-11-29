# Architecture Decision Records

Un ADR explique **pourquoi** une décision a été prise, pour qu'on ne la défasse
pas sans le savoir (la clôture de Chesterton : ne pas retirer une barrière
avant de savoir pourquoi elle a été posée). Le *quoi* est dans le code et dans
`DOCUMENTATION.md`, le vocabulaire dans `GLOSSARY.md`.

## Quand en écrire un

Une décision mérite un ADR si au moins deux de ces critères tiennent :

- elle **surprend** quelqu'un qui lit le code sans contexte ;
- il y avait un **vrai compromis** (une option raisonnable a été écartée) ;
- elle est **coûteuse à défaire** (données, déploiement, schéma).

L'agent **propose** un ADR et attend l'accord avant de l'écrire.

## Format

`NNN-titre-court.md`, numéro croissant, jamais réutilisé. Un ADR dépassé n'est
pas supprimé : son statut passe à « Remplacée par ADR-NNN ».
Modèle : [`000-modele.md`](000-modele.md).

## Index

| # | Décision | Statut |
|---|---|---|
| [001](001-geographie-deterministe.md) | Géographie déterministe, hors RAG | Acceptée |
| [002](002-recherche-par-atome.md) | Recherche RAG par atome, règle du maillon faible | Acceptée, nuancée en session 23 |
| [003](003-seuil-de-bruit-dynamique.md) | Seuil de bruit recalculé à chaque index | Acceptée |
| [004](004-sortie-structuree-en-python.md) | Sortie structurée reconstruite en Python | Acceptée |
| [005](005-pas-de-framework-agentique.md) | Pas de framework agentique, vrai RAG vectoriel | Acceptée |
| [006](006-postgres-neon.md) | Postgres hébergé (Neon) plutôt que SQLite commité | Acceptée |
| [007](007-archiver-sur-last-seen.md) | Archiver sur `last_seen_at`, ne jamais supprimer | Acceptée |
| [008](008-api-mode-readonly.md) | `API_MODE=readonly` par imports différés | Acceptée |
| [009](009-jeton-proprietaire.md) | Accès propriétaire par jeton unique | Acceptée |
| [010](010-dedoublonnage-au-stockage.md) | Dédoublonnage jobup au stockage | Acceptée |
| [011](011-ancrage-des-matches.md) | Ancrage lexical des matches | Acceptée |
| [012](012-preference-re-classement.md) | La préférence re-classe sans filtrer, réentraînée à chaque run | Acceptée, pas déployée |
| [013](013-web-search-desactive.md) | Recherche web sur l'entreprise désactivée | Acceptée |
| [015](015-validation-par-geste-explicite.md) | Une candidature ne part que sur un geste humain explicite | Acceptée |
| [016](016-generation-par-claude-code.md) | CV et lettre générés par Claude Code non interactif, sur le PC | Acceptée |

# ADR-006 — Postgres hébergé (Neon) plutôt que SQLite commité

- **Statut** : Acceptée
- **Date** : 2026-10-21 (session 20)

## Contexte

De la session 8 à la 19, la CI committait `storage/jobs.db` après chaque
étape : l'historique git grossissait de plusieurs Mo par jour, les verdicts
posés sur la démo Render disparaissaient au redéploiement suivant, et les
analyses restaient sur le runner.

## Décision

Une base Postgres hébergée chez Neon (tier gratuit, Francfort), lue et écrite
en direct par la CI, l'API déployée et le poste local.

## Conséquences

- Chaque offre est écrite dès qu'elle est traitée : un timeout ne perd que
  l'offre en cours.
- **La base doit être migrée avant de déployer une API qui lit une nouvelle
  colonne** (l'API n'appelle pas `init_db()`). À l'inverse, `scraper.run`,
  `storage.cleanup` et `orchestrator.run` appellent `init_db()` : lancés
  depuis une branche, ils migrent Neon.
- Pool de connexions côté API (`min_size=0`) pour laisser Neon se suspendre.

# ADR-010 — Dédoublonnage jobup au stockage

- **Statut** : Acceptée
- **Date** : 2026-09-26 (session 18)

## Contexte

jobup.ch attribue un nouvel UUID à chaque republication : 38 lignes en trop
sur 185 offres jobup, chacune rescorée par Mistral. La page de résultats ne
suffit pas à distinguer une republication d'un second vrai poste au même
intitulé ; seule la description le permet (0,20 contre ≥ 0,889 sur les cas
réels). Et le jumeau est le plus souvent en base depuis un run précédent.

## Décision

`store_jobup_jobs` compare au moment du stockage (titre normalisé, lieu,
entreprise si connue, descriptions similaires à ≥ 0,85). En cas de
republication, la ligne existante est re-pointée, avec score et verdict
conservés. `published_at` ne fait pas partie de la clé.

## Conséquences

- Le coût évité est l'appel Mistral, pas le chargement de la page de détail.
- Seuil prudent, calibré sur 31 groupes réels : une republication dont le
  titre change vraiment reste une ligne distincte.

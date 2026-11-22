# ADR-007 — Archiver sur `last_seen_at`, ne jamais supprimer

- **Statut** : Acceptée
- **Date** : 2026-08-20 (session 14) ; suppression remplacée par l'archivage en session 22

## Contexte

Il faut sortir du dashboard les offres qui ne sont plus en ligne.
`published_at` ne le dit pas : une offre Hellowork scrapée le 13/07 affichait
« Publiée le 12/08 » un mois plus tard. Jusqu'à la session 22, le nettoyage
supprimait les lignes, et les verdicts avec elles. Or les verdicts sont la
vérité de référence de `scoring/eval`.

## Décision

`storage/cleanup.py` archive (`archived_at`) toute offre non **vue** depuis
30 jours. Rien n'est supprimé, et une offre revue redevient active.

## Options écartées

- `published_at` comme critère : republié par les sites.
- Suppression : détruit les verdicts.
- Protéger les offres déjà jugées : écarté, une offre intéressante mais
  disparue est archivée comme les autres.

## Conséquences

La base grossit sans fin (acceptable au volume actuel). 16 lignes héritées
sans `last_seen_at` ne sont jamais archivées (décision laissée ouverte).

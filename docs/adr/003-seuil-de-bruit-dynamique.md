# ADR-003 — Seuil de bruit recalculé à chaque index

- **Statut** : Acceptée
- **Date** : 2026-07-12 (correctif post-session 9)

## Contexte

Un seuil fixe (0,75) dépend du modèle d'embedding et de la taille du profil :
à chaque changement, il faudrait le recalibrer à la main.

## Décision

`build_index` interroge l'index neuf avec 5 requêtes hors sujet (cuisine,
météo, sport, actualités, jardinage), prend la **médiane** des meilleures
distances (elle résiste à une requête aberrante) et l'enregistre dans
`chroma/noise_baseline.json`. Seuil = médiane × 0,85. Repli sur 0,75 si le
fichier manque.

## Conséquences

- S'adapte seul au profil et au modèle.
- Le facteur 0,85 est empirique.
- Un fichier manquant ne fait jamais planter le scoring.

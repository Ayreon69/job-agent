# ADR-004 — Sortie structurée reconstruite en Python

- **Statut** : Acceptée
- **Date** : 2026-07-12 (correctif post-session 9)

## Contexte

Le dashboard a besoin de `matches` / `gaps` / `uncertain_flags` sous forme
structurée. Les réextraire du markdown généré, par un second appel LLM,
pouvait faire diverger la structure affichée et le texte.

## Décision

`StructuredAnalysis` est recopiée en Python depuis `ScoringResult`. Le
markdown est un rendu, jamais une source.

## Options écartées

- Second appel LLM d'extraction : coût, latence, et divergence possible.

## Conséquences

La divergence est structurellement impossible. Toute nouvelle donnée
structurée doit naître dans `ScoringResult`, pas dans le prompt de génération.

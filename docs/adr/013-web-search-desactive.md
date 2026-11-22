# ADR-013 — Recherche web sur l'entreprise désactivée

- **Statut** : Acceptée
- **Date** : 2026-07-11 (session 4)

## Contexte

Une offre courte ou générique donne peu de matière à l'analyse. Chercher
l'entreprise sur le web aiderait, mais un contexte non vérifié glisserait des
faits inventés dans l'analyse (règle d'honnêteté du `CLAUDE.md`).

## Décision

`generation/analysis.py::web_search` est un stub : appelé et tracé quand
l'offre est courte, il renvoie toujours `None`.

## Conséquences

Le point d'extension existe et la trace montre quand il aurait servi. Le
brancher demande une décision (et un ADR) sur la vérification des sources.

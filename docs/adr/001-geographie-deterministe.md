# ADR-001 — Géographie déterministe, hors RAG

- **Statut** : Acceptée
- **Date** : 2026-07-11 (session 3, complétée en sessions 11 et 19)

## Contexte

La zone d'une offre décide de sa priorité et de la règle de ton (mobilité
interdite en France, permise en Suisse, assumée aux UAE). Une recherche
sémantique dans les règles de ton ne distinguait pas la Suisse romande de la
Suisse alémanique : la requête piège « poste basé à Zurich, environnement
suisse-allemand » remontait la règle romande en premier (session 2).

## Décision

`scoring/geography.py::check_geography_rules` classe la zone par règles
déterministes : ville connue, puis département (Rhône-Alpes), puis abréviation
cantonale. Correspondance par **mot entier**. La zone est calculée une seule
fois et consommée telle quelle par tous les modules en aval.

## Options écartées

- RAG sur les règles de ton : imprévisible sur ce cas précis.
- Laisser le LLM déduire la zone : ni testable, ni reproductible.

## Conséquences

- Testable exhaustivement (`tests/test_geography.py`).
- Une ville absente des listes tombe à côté. Bug connu de la session 24 : des
  communes genevoises et vaudoises (Meyrin, Carouge, Pully…) sont classées
  `autre_france`. Ajouter une ville, c'est ajouter un test.
- En sous-chaîne, « Suisse romande » tombait en UAE via « oman », d'où le
  mot entier (session 19).

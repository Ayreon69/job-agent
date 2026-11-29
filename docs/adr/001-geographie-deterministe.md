# ADR-001 — Géographie déterministe, hors RAG

- **Statut** : Acceptée
- **Date** : 2026-07-11 (session 3, complétée en sessions 11, 19, 25 et 26)

## Contexte

La zone d'une offre décide de sa priorité et de la règle de ton (mobilité
interdite en France, permise en Suisse, assumée aux UAE). Une recherche
sémantique dans les règles de ton ne distinguait pas la Suisse romande de la
Suisse alémanique : la requête piège « poste basé à Zurich, environnement
suisse-allemand » remontait la règle romande en premier (session 2).

## Décision

`scoring/geography.py::check_geography_rules` classe la zone par règles
déterministes : ville connue, puis département (Rhône-Alpes), puis abréviation
cantonale. Correspondance par **mot entier**. Depuis la session 25, la source
de l'offre sert de dernier indice : une offre jobup (interrogé sur Genève, Vaud
et Neuchâtel seulement) sans signal français ou étranger est romande. La zone
est calculée une seule fois et consommée telle quelle par tous les modules en
aval. Depuis la session 26, la règle de ton est lue **par son id** selon la
zone (`scoring/agent.py::ZONE_TO_TONE_CHUNK`), pour le scoring comme pour la
génération. Jusque-là, une recherche sémantique sur le nom de la zone ne
renvoyait jamais la règle romande ni la règle UAE.

## Options écartées

- RAG sur les règles de ton : imprévisible sur ce cas précis.
- Laisser le LLM déduire la zone : ni testable, ni reproductible.

## Conséquences

- Testable exhaustivement (`tests/test_geography.py`).
- Une ville absente des listes tombe à côté. Session 24 : 79 offres jobup
  de communes genevoises, vaudoises et neuchâteloises (Meyrin, Carouge,
  Pully…) étaient classées `autre_france`. Corrigé en session 25 par la
  liste et le repli jobup. Hors jobup, une commune inconnue tombe encore à
  côté : ajouter une ville, c'est ajouter un test.
- Une commune suisse homonyme d'une commune française (Aubonne, Lavigny,
  Boussens, Saint-Blaise) n'est pas dans la liste : seul le repli jobup la
  rend romande.
- En sous-chaîne, « Suisse romande » tombait en UAE via « oman », d'où le
  mot entier (session 19).

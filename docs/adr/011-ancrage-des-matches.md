# ADR-011 — Ancrage lexical des matches

- **Statut** : Acceptée
- **Date** : 2026-11-12 (correctif de la session 21)

## Contexte

L'offre 6786 (infirmier·ère) a été notée 85 avec un diplôme d'infirmier
inventé : l'extraction renvoyait une liste vide sur ce poste hors métier, et
le LLM final notait sans aucune preuve. Sur l'offre 5895, une règle de ton
suisse a servi de preuve à un match « comptabilité ».

## Décision

Un match n'est gardé que si au moins 50 % des mots significatifs de son
`matched_chunk_summary` figurent dans les chunks réellement récupérés. Les
règles de ton ne comptent jamais comme preuve. Si l'extraction est vide :
aucun match, et un flag incertain.

## Options écartées

- Comparer aussi le libellé `skill` : a écarté 6 vrais matches sur
  l'offre 6600, nommés avec les mots du profil.

## Conséquences

Seuil calibré : 3 matches réels sur 1 640 écartés (eux-mêmes douteux) contre
les 6 inventés. C'est un contrôle lexical, pas sémantique.

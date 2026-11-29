# ADR-012 — La préférence re-classe sans filtrer, réentraînée à chaque run

- **Statut** : Acceptée, pas encore déployée (voir ROADMAP, session 24)
- **Date** : 2026-11-22 (sessions 23-24)

## Contexte

Le score LLM mesure l'adéquation des compétences, pas le type de poste que le
candidat veut lire : AUC de 0,89, mais à ≥ 70 seules 60 % des offres jugées
sont intéressantes.

## Décision

`scoring/preference.py` : TF-IDF du titre + score LLM, régression logistique
apprise sur les verdicts. Elle produit `interest_prob`, rangée **à côté** du
score, jamais à sa place. Réentraînée à chaque run (~1 s), sans modèle
enregistré. Les offres UAE sont exclues de l'apprentissage.

## Options écartées

- Filtrer sur la pertinence : un type de poste jamais vu serait masqué.
- Ajouter la description : du bruit (AUC 0,93 contre 0,946 pour le titre seul).
- Enregistrer le modèle : risque de modèle périmé, aucun gain.

## Conséquences

- AUC de 0,89 à 0,95-0,96 (validation croisée et offres récentes).
- Tri par groupes au dashboard (`byRelevance`), car 229 des 287 offres en
  attente sont aux UAE, sans probabilité.
- Ne dit rien sur `suisse_autre` (aucune donnée).

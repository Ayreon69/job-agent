# ADR-009 — Accès propriétaire par jeton unique

- **Statut** : Acceptée
- **Date** : 2026-10-21 (session 20)

## Contexte

Avec une base partagée et persistante, une écriture anonyme sur la démo
publique modifierait les vraies données. Il n'y a qu'un utilisateur réel.

## Décision

Un secret `OWNER_TOKEN`, collé une fois dans le dashboard, envoyé en
`Authorization: Bearer` et comparé en temps constant. Il protège les
écritures et le contenu personnel ; le reste de la démo reste public. Sans
`OWNER_TOKEN` côté serveur, personne n'est propriétaire.

## Options écartées

- Comptes et mots de passe : disproportionné pour un seul utilisateur.

## Conséquences

Les réponses propriétaire portent `Cache-Control: private, no-store` et
`Vary: Authorization`. Toute nouvelle donnée personnelle (par exemple
`interest_prob`) doit être servie au seul propriétaire.

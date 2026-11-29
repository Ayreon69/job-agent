# ADR-008 — `API_MODE=readonly` par imports différés

- **Statut** : Acceptée
- **Date** : 2026-07-13 (session 10)

## Contexte

Le tier gratuit de Render limite la mémoire à 512 Mo. `torch` se charge dès
l'import du module, avant toute instanciation : bloquer l'endpoint ne
suffisait pas.

## Décision

En `readonly`, les imports de `torch`, `chromadb` et `sentence-transformers`
sont faits **dans les handlers**, jamais en haut de `api/main.py`.

## Conséquences

- ~58 Mo au repos en `readonly` contre ~750-920 Mo en `full`.
- Remonter un import lourd en tête de fichier « par propreté » casse le
  déploiement Render. Ce n'est pas un oubli de style.

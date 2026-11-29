# ADR-002 — Recherche RAG par atome, règle du maillon faible

- **Statut** : Acceptée, nuancée en session 23 (voir `GLOSSARY.md`, ambiguïté 5)
- **Date** : 2026-07-11 (correctif post-session 3)

## Contexte

Une exigence composite (« gouvernance QMS (ISO 13485, FDA 21 CFR Part 820,
EU MDR) ») trouvait un match RAG passable sur la phrase entière alors
qu'aucune des normes citées n'avait d'équivalent dans le profil : le bruit se
cachait dans la longueur de la phrase. Cas réel : offre 24.

## Décision

Le LLM extrait chaque exigence avec ses **atomes**. La recherche RAG et le
seuil de bruit s'appliquent atome par atome. Un atome sans match fiable suffit
à signaler l'exigence.

## Options écartées

- Recherche sur le libellé composite : rate des gaps en silence.

## Conséquences

- Plus de requêtes RAG par offre (locales, donc gratuites).
- Depuis la session 23, une couverture partielle donne un match pour la
  partie couverte et un gap ciblé sur le seul détail manquant, au lieu d'un
  gap entier.

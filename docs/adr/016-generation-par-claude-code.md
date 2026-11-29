# ADR-016 — CV et lettre générés par Claude Code en mode non interactif, sur le PC

- **Statut** : Acceptée
- **Date** : 2026-11-29 (session 27)

## Contexte

Le scoring appelle Mistral par API (tier gratuit, 2 requêtes par minute ;
réponses HTTP 402 depuis le 2026-11-25). Un CV et une lettre envoyés à un
recruteur demandent une meilleure qualité de rédaction que l'analyse, que
seul le candidat lit. Le candidat veut utiliser son abonnement Claude, pas
une API payée au jeton. Le texte d'une offre n'est pas fiable : une
injection dans une offre ne doit pouvoir déclencher aucune action.

## Décision

La génération appelle `claude -p` (Claude Code en mode non interactif,
authentifié par l'abonnement) :

- sans outils (`--tools ""`) et sans serveur MCP ;
- depuis un dossier temporaire vide ;
- avec une sortie JSON imposée par un schéma (`--json-schema`), relue et
  validée en Python (ADR-004) ;
- Sonnet en effort moyen par défaut, comparé à Haiku en effort élevé sur
  5 offres avant de figer le choix.

La sortie passe ensuite le contrôle déterministe contre le profil (outils,
compétences, diplômes, chiffres, langues). En cas d'échec : une nouvelle
tentative, puis un échec explicite. Cela ne tourne que sur le PC du
candidat.

## Options écartées

- Mistral par API : quota très bas, et 402 depuis le 2026-11-25.
- L'API Anthropic : payée au jeton, alors que l'abonnement existe.
- `claude --bare` : il n'accepte qu'une clé API, pas l'abonnement.
- La génération dans GitHub Actions : le dépôt est public, ses logs aussi,
  et il faudrait y placer le jeton de l'abonnement.
- Un framework agentique : non (ADR-005), un appel par document suffit.

## Conséquences

- Les candidatures ne se préparent que PC allumé.
- La génération consomme les limites d'usage de l'abonnement (le volume est
  faible : environ 2 offres au-dessus de 80 par jour avant la panne).
- Le code dépend des options de la CLI : vérifier la version au démarrage
  et échouer clairement si une option manque.
- Le scoring garde son propre LLM : ce choix est séparé.

## Suivi (2026-11-29)

A/B sur 5 offres en ligne (détail : ROADMAP, session 27). Les deux modèles
restent honnêtes ; Sonnet écrit plus naturellement, Haiku est plus
énumératif et maladroit, pour un coût estimé environ 10 fois moindre et une
durée presque double. **Sonnet en effort moyen retenu par défaut**
(décision du candidat). Haiku reste disponible : `--model haiku --effort high`.

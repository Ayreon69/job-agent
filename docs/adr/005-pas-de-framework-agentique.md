# ADR-005 — Pas de framework agentique, vrai RAG vectoriel

- **Statut** : Acceptée
- **Date** : 2026-07-10 (cadrage initial)

## Contexte

Le projet a un double objectif : un outil réel **et** l'apprentissage du RAG
et de l'orchestration d'agents. Un framework (LangChain…) cache justement ce
qu'il faut comprendre.

## Décision

Boucle Python, dataclasses et function calling, sans framework. RAG avec une
vraie indexation (ChromaDB, embeddings locaux), pas un prompt « tout le profil
en contexte ».

## Options écartées

- LangChain / LlamaIndex : opaques pour l'objectif pédagogique.
- Profil complet dans le prompt : plus simple, mais n'apprend rien et ne
  tient pas si le profil grossit.

## Conséquences

Plus de code à maintenir (retries, traces, validation des sorties), mais
chaque décision de l'agent est lisible dans les traces.

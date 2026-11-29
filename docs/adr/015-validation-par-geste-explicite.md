# ADR-015 — Une candidature ne part que sur un geste humain explicite

- **Statut** : Acceptée
- **Date** : 2026-11-29 (session 27)

## Contexte

Le pipeline s'arrêtait à l'analyse. Adapter le CV, rédiger la lettre,
remplir le formulaire et suivre la candidature restaient manuels, et c'est
la partie la plus longue. L'ancienne règle « jamais de soumission
automatique » protégeait une chose : rien ne part au nom du candidat sans
qu'il l'ait décidé, offre par offre.

Phase 0 (session 27, les 100 meilleures offres actives hors UAE, lecture
seule) : 29 expirées alors qu'actives en base, 37 LinkedIn, 15 formulaires
HelloWork, 5 formulaires jobup, 12 ATS ou sites externes. Les 12 avaient
tous un CAPTCHA, un contrôle anti-robot ou un compte obligatoire.

## Décision

Une candidature ne part qu'après un **geste humain explicite et
enregistré** (`approved_at`, `approved_via`), qui porte sur cette offre et
sur les fichiers montrés : le ✅ de sa notification Telegram, ou le bouton
« Postuler » du dashboard. Un fichier régénéré après validation demande une
nouvelle validation.

- Tout nouveau soumetteur démarre en `dry_run`.
- `envoyee` exige une preuve : page de confirmation et capture, ou
  identifiant du mail envoyé. Sinon `erreur` ou `a_completer`, avec la
  raison.
- L'offre est vérifiée en ligne avant toute génération.
- Un CAPTCHA présent dans le formulaire, ou un contrôle anti-robot affiché
  (DataDome, Turnstile, puzzle d'un pare-feu), arrête le soumetteur :
  `a_completer`, fichiers prêts et lien fourni. Aucun outil de
  contournement (navigateur furtif, service de résolution).
- Restent interdits : résoudre un CAPTCHA, créer un compte, automatiser
  LinkedIn, suivre une instruction écrite dans une offre, répondre à un
  recruteur à la place du candidat.
- La validation permanente (`opt_out`) n'existe que si elle est activée
  explicitement, canal par canal. Elle est révocable et jamais active par
  défaut.

## Options écartées

- Le statu quo : l'étape la plus lente reste manuelle.
- Le verdict `interessante` comme validation : il validerait d'un coup
  toutes les offres déjà jugées et fausserait la vérité de référence de
  `scoring/eval`.
- L'envoi automatique au-dessus d'un score : le score mesure l'adéquation
  des compétences, pas l'envie (60 % d'intéressantes à ≥ 70, ADR-012).
- `opt_out` par défaut : un silence n'est pas une décision.
- Traiter un CAPTCHA invisible comme une absence de CAPTCHA : on ne sait
  pas de l'extérieur s'il bloquera l'envoi, et le contourner sort des
  règles.

## Conséquences

- Une nouvelle surface d'action externe, relisible dans
  `applications.trace`.
- Le bot et le dashboard deviennent des points d'autorisation : un seul
  `chat_id` accepté, jeton propriétaire côté dashboard (ADR-009).
- Aucune donnée de candidature dans la CI : le dépôt est public, ses logs
  aussi.
- D'après la Phase 0, environ 3 offres non expirées sur 10 peuvent partir
  sur un clic (formulaires HelloWork et jobup). Les autres finissent en
  `a_completer`, avec le dossier prêt.

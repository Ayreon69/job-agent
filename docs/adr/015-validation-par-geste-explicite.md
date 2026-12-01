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
  LinkedIn (levé sous conditions, révision du 2026-12-01), suivre une instruction écrite dans une offre, répondre à un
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

## Révision (2026-12-01, session 32) : l'essai avant la notification

Décision du candidat : n'avoir rien d'autre à faire que valider dans
Telegram. Le passage en réel site par site (`SUBMIT_REAL`), après un
premier essai validé à part, demandait deux gestes par site et laissait
les sites nouveaux en essai.

- Tout dossier dont le canal a un soumetteur est d'abord **essayé** sur le
  site, avant la notification : formulaire rempli jusqu'au bouton d'envoi,
  captures, rien envoyé (`essai_soumission`, mode essai, lié au
  `files_hash`). Les questions sans réponse sont posées avant la
  notification.
- La notification montre l'essai : captures jointes, chaque valeur saisie
  avec sa source, les prétentions salariales. Le ✅ est donné en voyant ce
  qui sera soumis : c'est lui le geste, et il envoie pour de vrai.
- Le ✅ n'envoie que si l'essai a rempli le formulaire **sur ces mêmes
  fichiers** (`trial_passed`). Sinon (essai arrêté, CAPTCHA, compte
  obligatoire, pas de soumetteur), le ✅ valide les PDF et l'envoi reste
  à la main, comme avant.
- Un dossier validé ailleurs (dashboard) sans essai réussi : la course est
  un essai, puis le bouton 📨 « Envoyer » (geste tracé `envoi_demande`).
- Remplace « Tout nouveau soumetteur démarre en `dry_run` » : tout
  soumetteur fait un essai avant chaque notification.
  `SUBMIT_TRIAL_ONLY` garde un soumetteur ou un site en essai seul : le
  coupe-circuit du candidat quand un site se comporte mal.
- Inchangés : un geste par offre, `envoyee` exige une preuve, plafond
  quotidien, CAPTCHA → `a_completer`, jamais de contournement.

Option écartée : envoyer sans essai préalable dès le ✅. Le candidat
validerait des valeurs qu'il n'a pas vues (une prétention, une réponse à
une question), et une erreur de remplissage partirait en son nom.

## Révision (2026-12-01, session 32) : LinkedIn

Décision du candidat : LinkedIn porte la majorité des offres retenues (44
sur 75 en 30 jours) ; il accepte le risque d'une automatisation de son
compte, encadrée. « Automatiser LinkedIn » sort donc des interdits, aux
conditions suivantes :

- Session du candidat, ouverte une fois à la main dans un Chrome lancé
  normalement (`python -m apply.submit.login linkedin`) ; le soumetteur ne
  tape jamais de mot de passe et n'est jamais furtif.
- Lien vers le site de l'employeur : l'adresse est lue dans le lien, sans
  clic ; le soumetteur générique fait le reste.
- Candidature simplifiée : essai jusqu'avant « Submit application », puis
  brouillon supprimé ; CV adapté téléversé sous le nom du candidat en réel
  seulement ; lettre seulement si la fenêtre l'exige ; « suivre
  l'entreprise » décoché ; coordonnées du compte vérifiées, jamais
  modifiées.
- Au plus 5 candidatures simplifiées envoyées par jour.
- Toute vérification de LinkedIn (checkpoint, CAPTCHA, reconnexion) arrête
  le soumetteur : `a_completer`.

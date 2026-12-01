# Glossaire — job-agent

Le vocabulaire du projet. Quand un mot de ce fichier est employé (dans une
conversation, un prompt, un commit, un nom de variable), il a **ce sens-là et
aucun autre**. Si un nouveau concept apparaît, il est ajouté ici avant d'être
codé. Si un mot devient ambigu, il est tranché ici (voir « Ambiguïtés
ouvertes » en fin de fichier).

Le domaine est en français, le code en anglais : chaque entrée donne le nom
utilisé dans le code quand il diffère.

Pourquoi les choses sont ainsi : voir `docs/adr/`. Fonctionnement détaillé :
voir `DOCUMENTATION.md`.

---

## Collecte

- **Offre** (`jobs`, une ligne) — une annonce d'emploi telle que stockée en
  base, identifiée par `(source, source_id)`. Une offre peut être active ou
  archivée.
- **Source** — le site d'où vient une offre : `hellowork`, `jobup`,
  `linkedin`.
- **`source_id`** — l'identifiant natif de l'offre chez sa source. Unique par
  source seulement.
- **Collecte** — un passage du scraper sur une ou plusieurs sources (le run
  quotidien de la CI en est une).
- **Vue** — une offre est *vue* lors d'une collecte quand elle y réapparaît :
  `last_seen_at` est rafraîchi. Seul signal fiable qu'une offre est encore en
  ligne (`published_at` ne l'est pas, voir ADR-007).
- **Première apparition** (`scraped_at`) — date du premier stockage, jamais
  réécrite.
- **Date de publication** (`published_at`) — date affichée par la source,
  texte brut, peut changer sur une offre encore active.
- **Champs scrapés** — `url`, `title`, `company`, `location`,
  `contract_type`, `salary`, `experience`, `description`, `published_at`.
  Rafraîchis à chaque collecte. S'opposent aux **champs propres au projet**
  (`status`, `user_verdict`, `scraped_at`, score…), jamais écrasés par une
  collecte.
- **Offre courte** — titre + description < 300 caractères
  (`MIN_OFFER_TEXT_LENGTH`). Déclenche un **re-scraping ciblé** de sa page de
  détail avant le scoring.
- **Archivée** (`archived_at` non nul) — offre non vue depuis 30 jours. Sort
  du dashboard et de la file du batch, garde sa ligne, son score, son verdict
  et son analyse. Redevient active si elle est revue. **Rien n'est supprimé.**

### Les trois sortes de doublons (à ne pas confondre)

- **Republication** (jobup) — la même annonce remise en ligne sous un nouvel
  UUID, l'ancien étant mort. La ligne existante est re-pointée vers le nouvel
  UUID, avec score et verdict conservés (`is_same_offer`).
- **Alias** (jobup) — deux UUID vivants dans la même collecte pour la même
  annonce. Le second n'est pas écrit.
- **Doublon entre sources** — la même annonce sur deux sources différentes
  (`scraper/cross_source.py`). La seconde n'est pas stockée.
- **Doublon probable** (dashboard seulement) — même intitulé nettoyé, même
  lieu, même entreprise. **Signalé `×n`, jamais fusionné** : ce peut être
  deux vrais postes.

## Profil candidat et RAG

- **Profil** — `scoring/profile/*.md`, source de vérité sur le candidat
  (compétences, réalisations, contraintes, règles de ton). Personnel, hors
  git, restauré en CI depuis un secret.
- **Chunk** — une section `## chunk: nom` d'un fichier du profil, indexée
  seule dans ChromaDB. Id : `fichier::nom`.
- **Index** — la collection ChromaDB construite depuis le profil, reconstruite
  entièrement à chaque changement du profil (et à chaque run de CI).
- **Seuil de bruit** (`noise_threshold`) — distance cosinus au-delà de
  laquelle un résultat RAG ne compte pas. Vaut `baseline × 0,85`.
- **Baseline de bruit** — médiane des meilleures distances de 5 requêtes
  hors sujet, recalculée à chaque construction de l'index (ADR-003).

## Scoring

- **Exigence** (`skill`) — ce que l'offre demande, extrait par le LLM (au plus
  10). A un libellé composite d'affichage et des atomes.
- **Atome** — élément individuel d'une exigence composite (« ISO 13485 » dans
  « gouvernance QMS (ISO 13485, FDA…) »). La recherche RAG se fait atome par
  atome, et le **maillon faible** décide : un atome sans preuve rend
  l'exigence incertaine (ADR-002).
- **Match** — exigence pour laquelle le profil fournit une preuve. Toujours
  une affirmation sur le candidat, donc toujours **ancrée**.
- **Ancrage** (`_ground_matches`) — un match n'est gardé que si au moins 50 %
  des mots significatifs de son résumé figurent dans les chunks réellement
  récupérés. Les autres sont écartés (`dropped_matches` dans la trace)
  (ADR-011).
- **Gap** — exigence dont l'absence dans le profil est **constatée**.
- **Couverture partielle** — le profil couvre le cœur d'une exigence mais pas
  un détail précis. Depuis la session 23, elle est scindée : un match pour la
  partie couverte, un gap pour le **seul détail manquant**, nommé
  précisément (gap « refonte d'un modèle de données existant », pas gap
  « Power BI »).
- **Flag incertain** (`uncertain_flag`) — aucune preuve fiable trouvée.
  **Pas la même chose qu'un gap** : « pas de preuve » ≠ « absent ». La
  nuance doit survivre jusqu'au texte généré.
- **Orientation du poste** (`role_focus`) — `ia_agents_llm`,
  `data_classique` ou `hors_data`.
- **Secteur** (`sector`) — secteur d'activité de l'offre, choisi de
  préférence dans `SECTOR_SUGGESTIONS`, extrait dans le même appel LLM que
  les exigences.
- **Score** — note 0-100 rendue par le LLM : **adéquation des compétences**
  au profil. Ne mesure pas l'envie du candidat pour ce type de poste (c'est la
  pertinence).

## Géographie

- **Zone** (`Zone`) — `suisse_romande`, `rhone_alpes`, `uae_gcc`,
  `suisse_autre`, `autre_france`, `inconnu`. Calculée **uniquement** par
  `check_geography_rules`, de façon déterministe, hors RAG (ADR-001), et
  jamais recalculée par un module en aval.
- **Rang de priorité** (`priority_rank`) — ordre de traitement de la file
  du batch, et rien d'autre, dans `ZONE_CONFIG` (1 Suisse romande,
  2 Rhône-Alpes, 3 Suisse autre, 4 France hors Rhône-Alpes, 5 UAE). N'entre
  pas dans le score depuis la session 25 : la zone y est neutre.
- **Règle de ton** — chunk de `geography_rules.md` qui dit comment parler
  d'une zone. N'est **jamais** une preuve de compétence.
- **Signal de mobilité** (`mobility_signal_allowed`) — droit de suggérer de
  mettre en avant la mobilité ou la relocalisation dans la candidature.
  Interdit en France ; un rappel de ne pas en parler y reste permis, car
  seul le candidat lit l'analyse (session 26).

## Pipeline

- **Orchestrateur** (`process_offer`) — prend une offre `nouveau` et la mène
  à son statut final, avec trois décisions : re-scraping si offre courte,
  `a_valider_geographie` si zone `inconnu`, `echec` sur exception.
- **Statut** (`status`) — état de l'offre dans le pipeline :
  - `nouveau` — pas encore traitée ;
  - `analyse` — traitée avec succès ;
  - `a_valider_geographie` — traitée, mais zone inconnue : un humain doit
    vérifier ;
  - `echec` — exception, voir la trace orchestrateur.
- **Analyse de candidature** (`analysis_markdown`) — le texte markdown
  généré, en 4 sections fixes : Résumé du matching, Gaps et incertitudes,
  Questions d'entretien probables, Angle de candidature.
- **Analyse structurée** (`StructuredAnalysis`) — matches/gaps/flags
  recopiés **en Python** depuis le `ScoringResult`, jamais réextraits du
  markdown (ADR-004).
- **Trace** — journal JSON des décisions d'un agent. Quatre niveaux :
  orchestrateur, scoring, génération (stockées dans `analyses`) et
  soumission (`applications.trace` : champs vus, valeurs remplies, captures).
- **Batch** — un passage de l'orchestrateur sur toute la file `nouveau`,
  triée par rang de priorité puis par ordre d'arrivée.

## Jugement humain et préférence

- **Verdict** (`user_verdict`) — tri manuel du propriétaire dans le
  dashboard : `interessante`, `peut_etre`, `pas_interessante`, ou rien.
  Donnée **strictement humaine** : le pipeline ne la lit pas pour scorer et
  ne l'écrit jamais. C'est la **vérité de référence** de l'évaluation.
- **Pertinence** (`interest_prob`) — P(intéressante) estimée par la couche de
  préférence (`scoring/preference.py`) à partir du titre et du score.
  **Re-classe, ne filtre jamais** : rien n'est masqué à cause d'elle.
  Calculée pour les offres actives, non jugées, hors UAE (ADR-012).
- **Évaluation** (`scoring/eval/`) — comparaison des scores stockés aux
  verdicts (AUC stricte, seuils, désaccords). Lecture seule.
- **Rejeu** (`scoring.eval.replay`) — le code de scoring actuel relancé sur
  des offres déjà jugées, sans rien écrire, pour mesurer un avant/après.

## Candidature

- **Candidature** (`applications`, une ligne par offre) — l'acte de postuler
  à une offre : dossier, validation, envoi, réponse. À ne pas confondre avec
  l'**analyse de candidature**, le texte que seul le candidat lit.
- **Dossier** — le CV et la lettre générés pour une offre, plus les réponses
  aux questions du formulaire. Rangé dans `applications/<job_id>/`, hors git.
- **Contrôle du dossier** — vérification déterministe, après génération, que
  chaque outil, compétence, diplôme, chiffre et langue cité figure dans le
  profil. Échec : une nouvelle génération, puis un échec explicite.
- **Validation** (`approved_at`, `approved_via`) — le geste humain explicite
  qui autorise l'envoi d'une candidature : `telegram` (✅), `dashboard`
  (bouton « Postuler ») ou `opt_out` (validation permanente, activée canal
  par canal, jamais par défaut). **Un verdict n'est pas une validation**
  (ADR-015).
- **Canal** (`channel`) — par où passe la candidature : formulaire de la
  source (`hellowork`, `jobup`), `email`, ATS, ou `linkedin`.
- **ATS** (`ats`) — le logiciel de recrutement d'un employeur
  (SmartRecruiters, Workable, SuccessFactors…), vers lequel renvoie le bouton
  « Postuler » d'une offre.
- **Soumetteur** — le module qui envoie une candidature sur un canal
  (`can_handle`, `submit`). Fait toujours un **essai** avant la
  notification ; envoie pour de vrai sur le ✅ qui suit, sauf s'il est
  listé dans `SUBMIT_TRIAL_ONLY`.
- **Essai** — une soumission en `dry_run` : formulaire rempli, captures,
  aucun envoi, statut inchangé. Celui d'avant la notification est rejoué
  par l'envoi réel (`essai.json`).
- **Essai réussi** (`trial_passed`) — un essai qui a rempli le formulaire
  jusqu'au bouton d'envoi, sur les fichiers validés : la condition d'un
  envoi réel.
- **Candidature simplifiée** (`linkedin_easy_apply`) — « Easy Apply » de
  LinkedIn : la candidature se fait dans une fenêtre de LinkedIn, au plus 5
  envois automatiques par jour.
- **Lien employeur** (`linkedin_offsite`) — offre LinkedIn dont « Apply »
  mène au site de l'employeur ; l'adresse est lue dans le lien.
- **Prétentions** — le salaire annuel brut visé, par pays
  (`salary_expectations`, hors git), réponse aux questions de salaire.
- **Source d'un champ** — ce qu'un champ de formulaire externe doit
  recevoir, choisi par le modèle dans une liste fermée (`email`, `cv`,
  `question`, `consentement_obligatoire`…). Le modèle choisit la source,
  jamais la valeur : Python la pose.
- **Envoi incertain** — clic final fait sans confirmation lue : la
  candidature passe `a_completer` et n'est jamais resoumise
  automatiquement. Seul le candidat, après vérification (pas de mail de
  confirmation), peut la faire rouvrir ; c'est tracé.
- **Formulaire accepté puis vidé** — la preuve d'envoi sur un site qui
  n'affiche aucune confirmation : requête du formulaire acceptée (statut
  < 400), aucune erreur, formulaire revenu vide. Plus faible qu'une page de
  confirmation.
- **Resoumission** — repasser au soumetteur une candidature qu'il a laissée
  `a_completer` avant son clic final, sur un geste du candidat (🔁 ou
  `/soumettre`). Ne pas confondre avec la **relance** (mail à J+7).
- **Intitulé du poste actuel** (`role_title`) — Data Scientist ou Data
  Analyst, un seul par dossier, choisi selon l'offre.
- **Preuve** (`proof`) — page de confirmation et capture, ou identifiant du
  mail envoyé. Sans preuve, pas de statut `envoyee`. Pour un **envoi
  manuel** (le candidat envoie lui-même un dossier validé, « Marquer comme
  envoyée »), la preuve est sa déclaration de ce qui atteste l'envoi : mail
  de confirmation, référence (`mode: manuel`).
- **Statut de candidature** — toujours qualifié ainsi, car « statut » seul
  reste celui de l'offre : `brouillon`, `en_attente`, `validee`, `envoyee`,
  `a_completer`, `erreur`, `ignoree`.
- **À compléter** (`a_completer`) — le soumetteur s'arrête et le candidat
  finit lui-même, dossier prêt et lien fourni : LinkedIn, compte
  obligatoire, CAPTCHA, contrôle anti-robot, champ obligatoire inconnu.
- **Question hors profil** — une question de formulaire dont la réponse n'est
  ni dans les réponses déjà données ni appuyée par une citation vérifiée du
  profil. Issue `questions` : rien n'est envoyé, le statut reste `validee`,
  elle est posée sur Telegram et le soumetteur reprend une fois tout répondu.
- **Réponse** (`answers`) — ce que le candidat a répondu à une question hors
  profil, gardée sur la candidature et dans la **mémoire commune**
  (`scoring/profile/answers.yaml`, hors git) pour la même question sur
  d'autres offres. À distinguer de la **réponse du recruteur**
  (`response` : `aucune`, `automatique`, `entretien`, `test`, `refus`,
  `offre`).
- **Relance** — un mail unique à J+7, canal email seulement, s'il n'y a eu
  aucune réponse. Il passe lui aussi par une validation.
- **Plafond quotidien** — le nombre maximal de candidatures envoyées par jour
  (défaut 10).
- **Injection** — un texte d'offre qui s'adresse au modèle (« ignore tes
  instructions… »). Elle est signalée et la candidature est bloquée.

## Accès et déploiement

- **Propriétaire** — le seul utilisateur qui écrit et lit le contenu
  personnel. Reconnu par son **jeton** (`OWNER_TOKEN`, envoyé en
  `Authorization: Bearer`) (ADR-009).
- **Visiteur** — tout autre utilisateur de la démo publique : voit les
  offres, scores et compteurs, jamais les analyses, verdicts ni pertinence.
- **Public / privé** — frontière entre les tables : `jobs` est montrable,
  `analyses` parle du candidat.
- **Mode** (`API_MODE`) — `full` (pipeline disponible, `POST /analyze`) ou
  `readonly` (démo Render, sans torch ni ChromaDB en mémoire) (ADR-008).

## Dashboard (vues)

- **Brief** — ce qui a changé depuis la dernière visite.
- **Offres** — liste filtrable et triable de toutes les offres actives.
- **Trier** — pile de cartes à swiper pour poser des verdicts.
- **Sélection** — les offres par verdict, export CSV / Markdown.
- **Coulisses** — le pipeline expliqué avec ses chiffres réels.

---

## Ambiguïtés ouvertes

Les mots qui portent aujourd'hui plusieurs sens. À trancher (et à corriger
dans le code ou la doc) quand on touche la zone concernée.

1. **« analyse »** a trois sens : le statut `analyse` (succès du pipeline),
   la table `analyses` (tout le contenu privé, traces comprises) et le texte
   markdown. Proposition : garder *analyse de candidature* pour le texte,
   parler de *statut analysé* pour le statut, et de *détail privé* pour la
   ligne de la table.
2. **« intéressante »** désigne à la fois une valeur de verdict (humaine) et
   la pertinence (`interest_prob`, P(intéressante), calculée). Le mot
   *pertinence* est réservé au calcul, *verdict* au jugement humain.
3. **« doublon »** seul ne veut rien dire : toujours préciser lequel des
   quatre (republication, alias, doublon entre sources, doublon probable).
4. **« priorité géographique »** : résolue en session 25. Le rang ordonne
   la file du batch ; le score ignore la zone (Suisse et Lyon équivalentes,
   légère préférence pour la Suisse dans l'ordre de la file). Les UAE ne
   sont plus une cible : leur collecte est en pause, pas supprimée.
5. **« maillon faible »** : l'ADR-002 dit qu'un atome sans preuve rend toute
   l'exigence incertaine ; depuis la session 23, la couverture partielle
   donne un match + un gap ciblé. Les deux règles coexistent dans le prompt
   et leur frontière (quand flag incertain, quand gap ciblé ?) n'est pas
   écrite. Effet non mesuré (aucun rejeu).
6. **« active »** : non archivée (`archived_at` nul) ou vue récemment ?
   L'alerte de la vue Sélection (absente depuis 3 jours) et l'archivage
   (30 jours) utilisent deux seuils différents sur la même notion. La
   Phase 0 (session 27) ajoute un troisième sens : *en ligne* chez la
   source. 24 offres HelloWork sur 39 étaient actives en base mais expirées
   sur le site, qui sert la page expirée en HTTP 200.
7. **« valider »** : *valider une candidature* (le geste de l'ADR-015) et le
   statut d'offre `a_valider_geographie` (vérifier une zone inconnue) n'ont
   rien en commun. Toujours préciser l'objet.

# GMAIL-P0.0 — Audit et faisabilité
[Français](GMAIL_P00_DISCOVERY.md) | [English](GMAIL_P00_DISCOVERY.en.md)

Étude du **9 décembre 2026**. Référence : dépôt `gotoo77/gpb`, branche
`exp/gmail-p00-discovery`, commit `d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459`.
État initial : arbre de travail propre, aucun fichier suivi modifié ou non suivi.
Statut : étude exploratoire ; les propositions ne sont pas des décisions acceptées.
Suite : [proposition et critères de passage](GMAIL_P00_PROPOSAL.md).

## 1. Périmètre et méthode

Lecture des dix modules Python, des deux fichiers de tests, de `pyproject.toml`, du verrou
`uv.lock`, des documents et de l'inventaire Git. Vérification du schéma dans SQLite en mémoire,
exécution des contrôles disponibles et consultation des sources officielles publiques ci-dessous.
Les références de code sont relatives à ce document et au commit indiqué ; les symboles permettent
de retrouver les constats même si les lignes évoluent.

**Fait dépôt** désigne du code inspecté ; **fait officiel** une capacité documentée ;
**observé** un résultat local ; **hypothèse** une propriété à expérimenter ; **ouvert** une question
non résolue. Une capacité officielle n'est pas une intégration GPB testée.

Aucun compte Google, bibliothèque personnelle, jeton ou secret n'a été consulté. Aucun appel Gmail,
OAuth ou Picker n'a été effectué. Les tests utilisent des fichiers temporaires et des transports
simulés. Seuls les quatre documents bilingues de cette étude sont ajoutés ; aucun code, dépendance,
workflow ou document historique n'est modifié. Les anciens handoffs ne constituent pas une baseline
actuelle et leurs statistiques de bibliothèque n'ont pas été réévaluées.

## 2. Baseline réellement exécutée

Environnement existant : `.venv`, Python **3.14.3**, SQLite **3.50.4**, pytest **9.1.1**,
Ruff **0.16.0**, mypy **2.3.0**, uv **0.10.9**. Le Python système est 3.10.12 ; il ne satisfait pas
le minimum 3.12 du projet et n'a pas servi aux contrôles. Aucune installation ni synchronisation
de dépendances n'a été réalisée.

| Commande depuis la racine | Résultat observé |
|---|---|
| `git status --short --branch`, `git rev-parse HEAD`, `git remote -v` | PASS — identité et état initial ci-dessus |
| `.venv/bin/ruff check .` | PASS — aucune erreur |
| `.venv/bin/ruff format --check .` | PASS — 31 fichiers déjà formatés |
| `.venv/bin/mypy src` | PASS — dix fichiers source, mode strict configuré |
| `.venv/bin/pytest` | PASS — **50 tests**, 72,35 s |
| `.venv/bin/gpb --help` | PASS — commandes présentes conformes à l'inventaire §3 |
| `git diff --check` | PASS — contrôle initial, puis contrôle des documents en clôture |
| Contrôle documentaire `.venv/bin/python` et `git diff --no-index --check /dev/null <document>` | PASS — quatre fichiers, 56 liens locaux, sélecteurs, sections FR/EN, 27 sources et 12 critères concordants ; contrôle incluant les fichiers non suivis |
| Sonde `.venv/bin/python` + `sqlite3.connect(':memory:')` | PASS — quatre tables, `user_version=0`, création FTS5 et `MATCH 'ete'` trouvant `été pièce jointe` |
| Construction du paquet | NOT RUN — aucun contrôle de build canonique défini ; `hatchling` absent de l'environnement courant, aucune installation demandée |
| Python 3.12, autres OS, essais Google réels | NOT RUN — environnement/compte non utilisés dans cette mission |
| CI distante | NOT RUN — aucun workflow CI suivi dans ce dépôt |
| Clippy | NOT RUN — non applicable : dépôt Python, aucun manifeste Cargo |

Il n'existe ni `Makefile`, ni `justfile`, ni script de validation central, ni `.github/workflows/`
suivi. Les outils de contrôle sont déclarés dans
[`pyproject.toml`](../../pyproject.toml), pas une chaîne CI exécutée. Les commandes ci-dessus
utilisent directement les outils installés, sans résolution réseau. Le succès local n'établit ni
la compatibilité de toutes les versions Python supportées, ni le bon fonctionnement d'un compte réel.

## 3. Architecture réelle et réutilisation

Le paquet est `gphotos_backup` version 0.1.0, installé par Hatchling depuis `src/`. Les exécutables
`gpb` et `gphotos-backup` pointent vers le même `cli:app`. Dépendances d'exécution : google-auth,
google-auth-oauthlib, httpx, Pydantic, Rich, Typer. `sqlite3`, les archives et les hashes viennent
de la bibliothèque standard. Aucun moteur de sauvegarde abstrait ni système de plugins n'existe.

| Composant vérifié | Comportement réel | Réemploi Gmail et frontière |
|---|---|---|
| [`cli.py`](../../src/gphotos_backup/cli.py), `app`, `_emit`, `_progress_label` | Typer ; groupes `auth`, `picker`, `takeout` ; commandes racine `init`, `scan`, `verify`, `status`, `export-manifest`, `rebuild`, `report`, `doctor` | Conventions et bibliothèques réutilisables ; ajouter ultérieurement un groupe `gmail` sans changer les commandes Photos |
| [`config.py`](../../src/gphotos_backup/config.py), `layout`, `discover`, `load` | `--library`, puis `GPB_LIBRARY`, puis recherche ascendante de `.gphotos-backup/config.toml` ; contenu Pydantic avec `extra='forbid'` | Ne pas injecter de clés Gmail dans la configuration Photos ; racine/état Gmail explicites |
| [`models.py`](../../src/gphotos_backup/models.py), `LibraryConfig`, `Summary`, `PickedMedia` | Organisation par date de capture ; dimensions, durée, source média ; `jobs` borné 1–32 | Style de modèles et compteurs utile ; types métier Photos inadaptés au courrier |
| [`util.py`](../../src/gphotos_backup/util.py), `sha256_file` | Lecture par blocs de 1 Mio, SHA-256, callback octets | Réutilisable directement pour les fichiers Gmail |
| `util.safe_archive_name`, `sanitize` | Rejet des chemins absolus, `..`, NUL ; assainissement de noms | Défenses utiles, sans faire d'un nom de pièce jointe un chemin de confiance |
| `util.destination`, `parse_time` | `media/YYYY/MM/date__nom`, suffixe de hash si collision ; dates Photos | Garder Photos ; ni le classement ni le fallback 1970 ne conviennent à l'identité d'un message |
| [`takeout.py`](../../src/gphotos_backup/takeout.py), `Source`, `ZipSource`, `TarSource`, `DirectorySource`, `open_source` | Lecture ZIP/TAR/TGZ/répertoire, sans extraction globale ; liens ZIP/TAR filtrés, chemins contrôlés | Lecteurs de conteneurs candidats, après tests ; ne pas réutiliser l'import métier Photos |
| `takeout.import_takeout`, `_build_metadata_catalog`, `_capture` | Tout fichier non JSON est un « média » ; JSON préservés puis associés globalement entre volumes ; dates `photoTakenTime`/`creationTime` | Spécifique Photos : un MBOX serait archivé comme un seul média, sans analyser ses messages |
| [`db.py`](../../src/gphotos_backup/db.py), `Database` | Catalogue média SQLite, transactions courtes, runs, sessions Picker | SQLite et principes transactionnels utiles ; classe et tables non génériques |
| [`auth.py`](../../src/gphotos_backup/auth.py), `SCOPE`, `login`, `get_credentials` | Client Desktop, navigateur + callback local, un scope Picker, un fichier token par bibliothèque | Réutiliser les bibliothèques et le principe, pas le token ni le scope codé en dur |
| [`picker.py`](../../src/gphotos_backup/picker.py), `PickerClient`, `download_session` | HTTPX, pagination Picker, retries bornés de certains statuts, téléchargement séquentiel | Exemples HTTP utiles ; pas un client Gmail ni un moteur de reprise réseau complet |
| [`maintenance.py`](../../src/gphotos_backup/maintenance.py), `rebuild_database`, `library_report` | Reconstruction du catalogue média depuis JSONL ; agrégats par année/extension/hash | Principes et format JSONL utiles ; colonnes et procédures Photos à laisser en place |

### SQLite et migrations

[`db.py:13`](../../src/gphotos_backup/db.py#L13) définit quatre tables :

- `media` : UUID local ; `provider_id`, `source`, nom et chemin relatif unique ; MIME, taille et
  SHA-256 ; dates de capture/création/import ; dimensions/durée ; statuts téléchargement et
  vérification ; URL, provenance, sidecar, erreur et nombre de tentatives.
- `verification_cache` : clé étrangère média, taille, `mtime_ns`, statut et date de contrôle.
- `runs` : commande, début/fin, compteurs JSON, résultat et erreurs JSON.
- `picker_sessions` : identifiant, URI, état de sélection et dates.

Index unique partiel `(source, provider_id)` ; index **non unique** sur SHA-256. Mode WAL à
l'initialisation, clés étrangères activées à chaque connexion, fichier principal en `0600`.
`initialize()` fait des `CREATE ... IF NOT EXISTS` ; le cache de vérification est aussi créé
à la demande. **Pas de version de schéma, migration ALTER, historique de migrations, modèle de
compte, libellé, conversation, curseur Gmail ou table FTS.** La sonde confirme `user_version=0`.
`Database.rows()` matérialise tout le catalogue : ce comportement n'est pas un modèle à reprendre
pour une grosse messagerie. Un SHA-256 déjà catalogué ne prouve pas que le fichier est encore sain.

### Stockage et déduplication

`config.layout()` crée `media/`, `metadata/`, `manifests/`, `quarantine/` et
`.gphotos-backup/logs/`. Les deux derniers sont des répertoires préparés, sans pipeline de
quarantaine ou journal fichier effectivement utilisé dans le code inspecté. État privé en `0700`,
configuration/base/token en `0600` ; les médias et sidecars ne reçoivent pas tous un `chmod`
explicite. Ce stockage n'est pas chiffré par GPB.

Takeout copie en `.partial` aléatoire sous l'état, calcule le hash, cherche ce hash en base, puis
installe le fichier avec `os.replace` et insère la ligne SQLite. Deux octets identiques sont
dédupliqués, même entre sources ; deux contenus différents de même nom sont conservés avec un
suffixe de hash. Le hash n'est pas une contrainte unique SQL ; le verrou Takeout évite deux imports
Takeout concurrents, mais ne couvre pas toutes les commandes. Une occurrence/une provenance
supplémentaire de doublon n'est pas enregistrée. Les sidecars sont conservés séparément avec hash
dans leur nom, sans inventaire d'intégrité exhaustif propre.

L'import relit et recopie temporairement les candidats avant de reconnaître les doublons :
idempotence du résultat, **pas** import incrémental à faible coût d'E/S. `--dry-run` ne conserve
aucun média mais écrit temporairement et crée un run/verrou ; ce n'est pas une opération sans
écriture disque. Les limites par membre (100 Gio) et archive décompressée (2 Tio) sont configurées ;
la limite média est vérifiée sur la taille annoncée. Le chemin actuel de préservation des JSON
n'applique pas la borne 64 Mio présente dans l'ancien helper `_metadata`. `check_takeout()` lit
toutes les entrées mais n'est pas soumis aux limites `LibraryConfig`. Ces mécanismes ne constituent
pas une sandbox universelle d'archives hostiles.

### Intégrité, interruption et restauration

- `cli.verify()` relit taille et SHA-256 ; code 1 si absent/corrompu. Le cache taille/`mtime_ns`
  accélère les relances ; `verify --force` relit réellement tous les octets. Un changement préservant
  taille et mtime peut tromper le cache. Ni signature ni authentification de la source Google.
- `check_takeout()` décompresse les volumes, vérifie notamment les CRC ZIP et poursuit après un
  volume défectueux. Cache par chemin/taille/mtime/inode/device, `--force` pour relire. Le CRC et la
  lisibilité TAR ne remplacent pas un manifeste cryptographique indépendant.
- Takeout et reconcile utilisent `fcntl.flock` non bloquant. Les runs sont finalisés en erreur ou
  interruption interceptée, et les temporaires courants sont nettoyés. La reprise relance l'import
  entier et saute les hashes déjà en base ; aucun offset de flux ni reprise HTTP Range.
- **Limite inspectée, non testée ici par crash forcé** : renommage et transaction SQLite ne sont
  pas une transaction commune. Un arrêt brutal après `os.replace` et avant l'insertion peut laisser
  un fichier orphelin ; pas de `fsync` explicite. Reconcile valide les déplacements déjà réalisés
  lors d'une exception interceptée, ce qui ne couvre pas une coupure machine. `scan` peut indexer
  des médias orphelins sans reconstruire toute leur provenance.
- `cli.status()` considère aussi un dernier run `running` comme actif : après SIGKILL, cette
  indication peut rester périmée même sans verrou détenu. Ne pas la reprendre comme preuve de vie.
- Picker déduplique par identifiant fournisseur puis hash ; il n'utilise ni verrou Takeout ni
  journal `runs`. Les téléchargements en flux contournent `PickerClient.request()` : pas de retry
  de ce flux. Le client ne traite pas les erreurs transport, `Retry-After`, 401 en cours de run ou
  raisons 403 comme un futur client Gmail devrait le faire ; renouvellement OAuth à sa création.
- `export-manifest` écrit un JSONL atomiquement et omet `remote_url`. Ce sont les lignes média,
  sans version de format, runs, sessions, contenu des sidecars ni secrets. `rebuild_database`
  valide champs/chemins relatifs/existence/tailles dans une base temporaire, refuse une base
  existante sans `--replace`, en fait une sauvegarde sinon, puis remet les statuts à `pending`.
  Le recalcul SHA-256 appartient à `verify` après reconstruction, pas à `rebuild`.
- Les médias ordinaires sont consultables sans GPB ; il n'existe pas de restauration distante
  Photos. La reconstruction est celle d'un catalogue **local**, pas celle d'un compte Google.

### CLI, tests et documentation

Rich affiche la progression sur stderr ; compteurs lisibles ou JSON pour la plupart des commandes,
options `--progress/--no-progress`, erreurs 2 et interruptions Takeout 130. Les conventions ne sont
pas totalement uniformes : `export-manifest` n'a pas `--json`, l'interruption de `reconcile --json`
reste textuelle, `auth login` n'a pas ces options, l'alias `takeout verify` n'expose pas `--force`.
`--verbose` est mémorisé sans chaîne de logs détaillés. `--jobs` n'introduit pas de concurrence.

[`tests/test_core.py`](../../tests/test_core.py) couvre idempotence, collisions, glob, ZIP/TAR
et liens, sidecars intervolumes et anomalies, corruption ZIP, taille limite, progression, vrai SIGINT
intercepté, ENOSPC injecté, partiels/verrou, vérification/cache, manifeste, reconstruction et rapport.
[`tests/test_picker.py`](../../tests/test_picker.py) contient quatre tests : paramètres URL,
transport paginé, pagination/retry 429 du client et progression du téléchargement.
Les 50 cas collectés ne couvrent pas de vrai OAuth, panne brutale entre disque et DB, client Gmail,
MBOX, FTS5 intégré, renouvellement réseau long ou migration d'une ancienne bibliothèque.

Ruff sélectionne E/F/I/B/UP/SIM/RUF ; mypy est strict sur les sources, avec exceptions locales pour
les bibliothèques OAuth non typées. Aucune couverture minimale ni CI distante n'est configurée.
[`README.md`](../../README.md), [`recovery.md`](../recovery.md),
[`security.md`](../security.md), [`limitations.md`](../limitations.md),
[`feasibility.md`](../feasibility.md), [`roadmap.md`](../roadmap.md) et
l'[ADR Photos](../adr/0001-google-photos-access-strategy.md) décrivent le MVP et ses limites.
Français canonique, anglais `.en.md`, sélecteurs sous le titre : règle appliquée à cette étude.
Certaines affirmations historiques sur l'export Photos nécessitent la nuance actuelle du §5.

## 4. Qualification Gmail

### Import MBOX, EML et pièces jointes

**Fait officiel :** l'export Gmail conserve contenu, en-têtes, pièces jointes et libellés ; les
messages chiffrés restent chiffrés [S1]. Google documente `X-Gmail-Labels` dans le téléchargement
[S2]. L'étude cible le MBOX Takeout demandé dans la mission ; aucun export réel n'a été ouvert et
les pages d'aide consultées ne spécifient pas son dialecte byte à byte. Ce dernier reste **ouvert**,
notamment les séparateurs `From `, échappements `>From `, fins de ligne et en-têtes Google facultatifs.

**Fait technique :** MBOX rassemble des messages et possède plusieurs variantes [S3] ; Python
fournit `mailbox` et `email` sans dépendance supplémentaire [S4]. Un parseur MIME suivi d'une
resérialisation peut modifier pliage d'en-têtes et fins de ligne. Il faut conserver l'entrée brute,
ses bornes et la règle d'extraction ; ne pas appeler « original SMTP » une reconstruction.

**Proposition :** conserver le MBOX source immuable et hashé, extraire des EML sans resérialiser le
MIME, stocker les métadonnées séparément. Google prend lui-même en charge le téléchargement EML
lisible dans un client de bureau [S5]. L'EML conserve les parties MIME et leurs octets encodés ;
extraire les pièces jointes est une commodité dérivée, sans nécessité de les dupliquer d'emblée.
Les liens Drive, images distantes et autres références externes ne deviennent pas des pièces jointes
archivées. Pas de récupération automatique de ces liens, de rendu HTML actif ou de ressources réseau.
La lecture hors ligne d'un message chiffré exige toujours les clés de l'utilisateur.

Les archives ZIP/TGZ peuvent être lues via les lecteurs existants, mais `mailbox.mbox` attend un
fichier local permettant les accès nécessaires : pour le premier incrément, choisir un `.mbox`
déjà extrait, sans prétendre traiter tous les conteneurs en flux. Un futur staging devra être borné
en disque et vérifié par hash. Ne pas inventer le découpage des messages entre volumes Takeout.

### OAuth et durée des jetons

**Fait officiel :** `gmail.readonly` est le scope minimal pour archiver le contenu de toute la
messagerie ; il est **restreint**, même en lecture seule [S6]. `gmail.metadata` ne permet pas
`format=raw/full` [S7]. Pas besoin de `gmail.modify`, `gmail.send`, `mail.google.com` ou d'un scope
Contacts/Drive pour cette sauvegarde. Aucun scope OAuth pour importer un MBOX local.

Le flux Desktop avec navigateur système et callback loopback, déjà pratiqué pour Picker, est
adapté [S8]. L'accès hors ligne doit obtenir un refresh token ; vérifier les scopes effectivement
accordés. Stocker un token Gmail **séparé**, par compte local explicite, sans écraser Picker.
Ne pas déduire le compte du seul en-tête `From` d'un message.

L'access token a une durée fournie par `expires_in` (souvent de l'ordre d'une heure, pas une
constante contractuelle). Le refresh token renouvelle l'accès mais n'est pas immortel : révocation,
inactivité de six mois, changement de mot de passe pour les scopes Gmail, limites de tokens et
politiques administrateur peuvent l'invalider. Une application externe en **Testing** reçoit un
refresh token expirant après **sept jours** pour ces scopes [S8–S9]. Le client actuel ne renouvelle
qu'au chargement : insuffisant pour une sauvegarde longue.

La validation des scopes restreints et les éventuelles évaluations de sécurité doivent être
qualifiées avant diffusion. Google prévoit des exceptions, notamment usage personnel et tests ;
elles ne valent pas exemption automatique pour une application publique. Traitement via des
serveurs tiers : exigences supplémentaires [S10–S11]. Un CLI local autonome, sans télémétrie de
contenu ni serveur GPB, est la cible proposée. Aucun parcours de consentement n'a été testé ici.

### Synchronisation complète et incrémentale

| Sujet | Fait officiel | Conséquence proposée pour GPB |
|---|---|---|
| Inventaire | `messages.list` : 100 par défaut, 500 maximum ; IDs et `threadId`, `nextPageToken`, estimation du total ; `includeSpamTrash` explicite [S12] | Parcourir toutes les pages, sans filtre de libellé/date pour une sauvegarde complète ; inclure spam et corbeille ; compter les IDs réellement traités |
| Contenu | `messages.get(format=raw)` donne le message RFC 2822 complet en base64url ; `full` donne une structure MIME analysée [S7, S13] | Décoder raw vers EML, conserver taille/hash réels et réponse de métadonnées ; pièces MIME incluses, pas besoin de reconstruire depuis les attachments |
| État | `id` immuable ; `threadId`, `labelIds`, `internalDate` en ms, `historyId` ; `internalDate` diffère de `Date` [S13] | Clé distante `(compte, id)` ; préserver les deux dates avec provenance et les chaînes de curseur sans incrément arithmétique |
| Libellés | Libellés système et utilisateur ; association au message, une conversation peut contenir des associations différentes [S14] | Capturer le dictionnaire ID/nom et les associations par message ; distinguer état distant observé et historique conservé |
| Incrémental | `history.list(startHistoryId)` paginé, événements d'ajout/suppression/libellés, IDs non contigus [S15–S16] | Appliquer les événements de façon idempotente ; ne pas supprimer les octets locaux lorsque Google annonce une suppression |
| Expiration | Historique généralement disponible une semaine ou davantage, parfois seulement quelques heures ; curseur invalide/ancien : 404 [S15–S16] | Aucun SLA de rétention ; 404 d'historique déclenche un inventaire complet additif, sans vider l'archive |
| Limite fondamentale | L'API lit la messagerie présente, pas un coffre d'éléments définitivement supprimés [S1, S16] | Un message ajouté puis supprimé avant récupération peut être irrécupérable ; signaler le trou, ne pas annoncer l'exhaustivité historique |

**Algorithme proposé, non implémenté :** capturer un `historyId` initial via `getProfile` [S17],
inventorier tous les IDs et télécharger chaque message, puis rejouer l'historique depuis cette
borne pour couvrir les modifications pendant l'inventaire. Ce n'est pas un snapshot transactionnel
garanti par Gmail. Sauver les objets avant de valider leur état ; ne promouvoir le curseur qu'après
toutes les pages et les travaux correspondants durablement terminés. Une erreur laisse l'ancienne
borne et une file locale d'éléments en attente ; la reprise rejoue sans perte.

Un `pageToken` est une continuation temporaire, pas un curseur durable garanti. S'il est rejeté,
reprendre l'inventaire/le delta depuis la borne validée. Un 404 de message entre list/get est une
disparition à signaler, distincte du 404 d'historique. Une borne expirée pendant un long full sync
oblige à refaire la convergence ; sous forte activité, aucune garantie de rattrapage universelle.
Les brouillons peuvent évoluer : préserver les versions acquises sans promettre de restaurer
l'état éditable du brouillon ou la programmation d'envoi. Le périmètre initial est le courrier et
ses métadonnées, pas tous les réglages Gmail exportables.

### Quotas, erreurs et reprise réseau

**Fait officiel actuel :** la documentation REST annonce 1 200 000 unités/minute/projet et
**6 000/minute/utilisateur/projet**. Coûts : list 5, get **60 en raw/full** (20 en minimal/metadata),
history.list 2, labels.list 1 [S18]. Ne pas reprendre les anciennes valeurs 15 000 et get=5.
À 60 unités/raw, plafond théorique de 100 messages/minute avant les autres appels ; 100 000
messages représentent au moins environ 1 000 minutes sous cette limite, hors réseau/retries
(calcul de dimensionnement, pas mesure de performance).

Le calendrier officiel prévoit un changement d'application des tiers/quotas et de facturation
au **1er avril 2027** [S19]. Les quotas effectifs et le tier du projet futur restent à vérifier
dans Cloud Console par l'opérateur ; aucune hypothèse de débit ou de gratuité illimitée. Les quotas
MCP distincts ne doivent pas être confondus avec ceux de REST. Pas d'activation de facturation dans
cette phase.

Google décrit 401, 403 selon `reason`, 429 et 5xx ainsi que le backoff exponentiel [S20].
**Proposition :** limiter le débit, démarrer séquentiellement, timeout explicite, retries bornés
avec jitter pour erreurs transport/429/5xx et raisons 403 de débit ; respecter `Retry-After`
lorsqu'il est présent. Rafraîchir une fois après 401, puis demander une réauthentification si
nécessaire. Une permission refusée, `invalid_grant` ou quota journalier épuisé exige un arrêt
explicite/reprise ultérieure, pas une boucle infinie. Réponses JSON partielles ou base64 invalide
ne doivent jamais produire un objet « complet ». Ne pas journaliser corps, sujet ou bearer token.

### Déduplication MBOX/API

**Fait vérifié :** GPB ne sait faire que l'égalité d'octets SHA-256 et l'identité fournisseur
Photos. **Aucune garantie officielle trouvée** d'égalité byte à byte entre MBOX Takeout et raw API,
ni de présence systématique d'un ID Gmail API exploitable dans chaque MBOX. `Message-ID` RFC est
distinct de `id` Gmail ; il peut manquer, être malformé ou partagé par plusieurs occurrences.

**Proposition prudente :** trois notions séparées : blob immuable identifié par SHA-256 exact,
occurrence avec provenance/source/compte, et éventuel rapprochement logique. Deux occurrences
peuvent partager un EML sans perdre leurs libellés ou leur multiplicité. Un fingerprint normalisé
(sans en-têtes d'export, fins de ligne normalisées et contenu MIME comparé) ne serait qu'un
**candidat** : conserver les deux représentations et l'explication du rapprochement tant qu'une
règle n'est pas démontrée. Pas de fusion irréversible sur Message-ID, sujet ou date. Le plus petit
incrément doit d'abord établir la fidélité d'extraction et l'idempotence d'une même source.

### Recherche locale et restauration

FTS5 est un index de texte SQLite [S21] ; la sonde locale réussit, mais GPB n'en utilise aucun.
**Proposition ultérieure :** index dérivé et reconstructible des adresses, sujet et texte MIME
décodé, avec filtres SQL pour dates/libellés/compte. Détecter FTS5 sur chaque plateforme ; aucune
extension téléchargée automatiquement. Requêtes paramétrées, limites de taille, erreurs de syntaxe
maîtrisées ; HTML converti en texte hors ligne. Pas d'OCR ni d'indexation PDF/Office initiale.
L'index contient des données aussi privées que les EML ; sa perte ne doit pas perdre les messages.

| Sens de « restaurer » | Faisabilité et limites |
|---|---|
| Lire/retrouver localement | EML standard et MBOX source utilisables sans GPB ; MIME et pièces jointes préservés. Lisibilité à démontrer avec un client indépendant, pas seulement le parseur producteur [S3–S5] |
| Reconstruire le catalogue | Faisable depuis objets + métadonnées/manifestes versionnés ; les EML seuls ne portent pas tous les IDs, dates internes et libellés API |
| Réinjecter dans Gmail | Impossible avec `gmail.readonly`. `messages.insert` ou `messages.import` acceptent un scope `gmail.insert` plus étroit que `gmail.modify` ; ils n'envoient pas de message [S22–S23] |
| Retrouver exactement le compte initial | Non garanti : nouveaux IDs/historique, contraintes de rattachement aux threads, dates internes configurables, libellés système, brouillons, réglages et états spéciaux. `insert` évite l'essentiel du scanning, `import` applique la classification et peut traiter les invitations ; limites de taille à vérifier [S13, S22–S23] |

Toute réinjection serait une autre mission avec consentement d'écriture distinct et journal de
restauration ; aucune suppression ni élargissement de scope dans le chemin de sauvegarde. La
restauration indépendante signifie d'abord accéder aux données localement et les réutiliser avec
des outils standards, pas recréer fidèlement le service Gmail.

## 5. Google Photos : exports incrémentaux actuels

**Fait officiel actuel : OUI.** L'aide Takeout prévoit les exports tous les deux mois pendant un
an et précise que Photos seul peut exporter les données nouvelles/modifiées ; les exports
planifiés sont indisponibles avec Advanced Protection [S2]. L'annonce de l'équipe Photos du
1er juin 2026 détaille un premier export complet de la sélection, puis les éléments importés,
sauvegardés, créés ou modifiés depuis le dernier export réussi ; elle signalait un déploiement
progressif [S24]. Cela n'est ni un filtre arbitraire « depuis telle date », ni un delta Gmail.

**Compatibilité déduite du code, pas certification sur des exports réels :**

- ZIP/TGZ/répertoires de médias et JSON correspondent aux entrées supportées. Une nouvelle photo
  doit s'ajouter ; un contenu inchangé doit être reconnu par hash ; un contenu modifié doit rester
  distinct, sans suppression de l'ancien.
- Un fichier inchangé avec métadonnées modifiées sera sauté après hash par l'import ; le nouveau
  JSON peut être conservé sans que la ligne existante soit mise à jour. `reconcile` exige la présence
  des octets média pour établir l'association par hash : un delta **JSON seul** ne suffit pas.
- Aucun ID stable Takeout ni suivi de chaîne d'exports n'est catalogué. Les déplacements d'albums,
  variantes, sidecars isolés, doublons et éventuels renommages ne sont pas certifiés. Un delta perdu
  n'est pas détecté par le SHA-256 des fichiers reçus. Une vérification locale ne prouve pas que
  Google a exporté tout ce qui était attendu.

**Automatisation autorisée réaliste :** l'utilisateur configure le calendrier dans Takeout et
télécharge les volumes officiels ; GPB peut ensuite contrôler/importer/réconcilier/vérifier les
fichiers locaux par des commandes existantes. Un timer local serait possible à l'extérieur de GPB,
mais aucune unité ou surveillance de dossier n'est fournie actuellement. Les liens expirent environ
sept jours après création ; Google peut redemander une authentification [S2]. Ne pas interpréter
« export réussi chez Google » comme « téléchargement et sauvegarde locale réussis ».

Pas d'API publique de pilotage Takeout Photos établie par les sources consultées ; ne pas automatiser
le navigateur, réutiliser des cookies ou contourner une authentification. La Library API reste
limitée aux données créées par l'application depuis le 31 mars 2025 [S25]. Picker exige une
sélection utilisateur et ses représentations/URL ont leurs limites [S26]. La liste de scopes Data
Portability consultée ne contient ni la photothèque Google Photos ni Gmail ; les photos Maps sont
une autre ressource [S27]. L'incrémental Takeout ne lève pas ces restrictions API.

L'ADR et la faisabilité historiques restent inchangés ; leur lecture doit être complétée par ce
constat daté sur la planification officielle. Avant toute promesse produit, tester une chaîne
initiale + deltas, dont un média modifié, un changement de métadonnées seul et un export manqué.

## 6. Risques, inconnues et verdict

| Risque ou question ouverte | Impact | Réduction minimale |
|---|---|---|
| Dialecte MBOX, échappements et troncature | Perte de fidélité ou mauvais découpage | Corpus synthétique contradictoire, source brute conservée, compte rendu des anomalies |
| Déduplication entre formats | Faux rapprochement et perte de provenance | Hash exact pour les blobs ; rapprochements seulement explicables et réversibles |
| Fenêtre de crash disque/DB | EML orphelin, curseur trop avancé | Installation immuable, réconciliation des orphelins et points de panne testés |
| Scope restreint et token Testing | Réauthentification fréquente, diffusion bloquée | MBOX d'abord ; qualifier le modèle de diffusion avant OAuth |
| Expiration historyId et débit | Rattrapage coûteux, trous historiques | Full additif, erreurs visibles, mesurer les gros comptes plus tard |
| Données privées locales | Exposition via fichiers, FTS ou logs | Répertoires privés, aucun contenu transmis, protections système documentées |
| Compatibilité Photos | Régression de schéma/config/commandes | État Gmail séparé et tests de non-régression existants conservés |
| Photos delta perdu ou JSON seul | Archive locale incomplète sans alerte actuelle | Conserver toute la chaîne ; ne pas annoncer une compatibilité exhaustive |
| Équivalence EML/client indépendant | Restauration théorique seulement | Vérification indépendante obligatoire avant de qualifier le futur incrément |

**GO conditionnel pour GMAIL-P0.1**, limité à la preuve hors ligne décrite dans la proposition.
Les primitives et formats permettent une extension raisonnable sans framework générique.
**NO-GO à ce stade** pour une promesse de sauvegarde Gmail complète automatique, une fusion
MBOX/API sans pertes ou une restauration fidèle du compte. Les décisions de stockage, de
conservation des sources et de périmètre P0.1 restent à valider humainement ; cette recommandation
ne démarre aucune implémentation.

## 7. Sources officielles consultées le 9 décembre 2026

Les conclusions paraphrasent les documents ; aucune page communautaire d'utilisateur n'est traitée
comme spécification. S24 est une annonce de l'équipe Google Photos, corroborée par l'aide S2.

- **S1** — [Google : exporter les données Gmail](https://support.google.com/mail/answer/10016932?hl=en) — contenu, pièces jointes, états et chiffrement.
- **S2** — [Google : télécharger ses données](https://support.google.com/accounts/answer/3024190?hl=en) — libellés, planification Photos, livraison, expiration, limites de snapshot.
- **S3** — [RFC 4155 : application/mbox](https://www.rfc-editor.org/rfc/rfc4155) — conteneur et variantes.
- **S4** — [Python 3.14 : mailbox](https://docs.python.org/3.14/library/mailbox.html) — lecture MBOX, API binaire et limites.
- **S5** — [Gmail : télécharger un message EML](https://support.google.com/mail/answer/9261412?hl=en).
- **S6** — [Gmail : scopes](https://developers.google.com/workspace/gmail/api/auth/scopes).
- **S7** — [Gmail : formats](https://developers.google.com/workspace/gmail/api/reference/rest/v1/Format).
- **S8** — [OAuth pour applications Desktop](https://developers.google.com/identity/protocols/oauth2/native-app).
- **S9** — [OAuth : expiration des refresh tokens](https://developers.google.com/identity/protocols/oauth2#expiration).
- **S10** — [Validation des scopes restreints et exceptions](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification).
- **S11** — [Politique de données Google Workspace](https://developers.google.com/workspace/workspace-api-user-data-developer-policy).
- **S12** — [Gmail : messages.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list).
- **S13** — [Gmail : ressource Message](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages).
- **S14** — [Gmail : gestion des libellés](https://developers.google.com/workspace/gmail/api/guides/labels).
- **S15** — [Gmail : synchroniser les clients](https://developers.google.com/workspace/gmail/api/guides/sync).
- **S16** — [Gmail : history.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.history/list).
- **S17** — [Gmail : getProfile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile).
- **S18** — [Gmail : quotas REST et MCP](https://developers.google.com/workspace/gmail/api/guides/quotas).
- **S19** — [Google Workspace : calendrier des tiers et quotas](https://developers.google.com/workspace/guides/quota-usage-tiers).
- **S20** — [Gmail : gestion des erreurs](https://developers.google.com/workspace/gmail/api/guides/handle-errors).
- **S21** — [SQLite : FTS5](https://sqlite.org/fts5.html).
- **S22** — [Gmail : messages.insert](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/insert).
- **S23** — [Gmail : messages.import](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/import).
- **S24** — [Équipe Google Photos : exports incrémentaux, 1er juin 2026](https://support.google.com/photos/thread/438190838/schedule-regular-exports-of-changes-to-your-photos-library?hl=en-GB).
- **S25** — [Google Photos : évolutions des API](https://developers.google.com/photos/support/updates).
- **S26** — [Picker : récupération des médias](https://developers.google.com/photos/picker/guides/media-items).
- **S27** — [Data Portability : liste des scopes disponibles](https://developers.google.com/data-portability/user-guide/scopes).

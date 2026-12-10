# GMAIL-P0.3a — Acquisition API et archive locale

[Français](GMAIL_P03A_ACQUISITION.md) | [English](GMAIL_P03A_ACQUISITION.en.md)

## Mandat et acquis

Branche imposée `exp/gmail-p03-acquisition`, baseline exacte
`a4b2836ab1f7355b7e728005e53570ef3f10283b`, arbre initial propre : vérifiés avant modification.
Travail local, données fictives uniquement, aucun accès agent au compte, à la configuration privée,
aux tokens réels, aux archives ou aux téléchargements de l'opérateur. Aucun commit/push/PR/merge.
Photos, dépendances, lock et CI inchangés ; aucun import du parseur MBOX en production.

P0.2 a qualifié le consentement et GET profile réels par l'opérateur, 77 tests OAuth et les CI
push/PR. Le renouvellement distant reste **NOT RUN** et la PR #2 n'est pas intégrée.
Les fonctions `login/status/check/logout` sont conservées ; `AccessToken` partage seulement
la validation des credentials et le refresh via `Store`, verrou, scope exact, transport fixe et
persistance atomique. `check` conserve sa politique sans retry, sans interprétation du profil.
Les nouvelles requêtes utilisent un lecteur HTTP borné distinct du comportement historique.

P0.1 a prouvé des principes sur un dialecte MBOX synthétique figé, avec plafonds et coûts de
relecture explicites. Ni son contrat, ni son schéma, ni sa restauration Thunderbird synthétique
ne prouvent la fidélité de Gmail réel ou de cette nouvelle archive API.

## Commandes et identité

```sh
gpb gmail init --archive /chemin/prive/archive-api
gpb gmail sync --archive /chemin/prive/archive-api --limit 20
gpb gmail sync --archive /chemin/prive/archive-api --all
gpb gmail verify --archive /chemin/prive/archive-api --json
gpb gmail report --archive /chemin/prive/archive-api --json
```

Exemples pour une future intervention opérateur, **NON exécutés sur des données réelles**.
Le smoke test futur porte sur `init`, `sync --limit 20`, `verify` et `report`, après revue.
`--all` illustre la syntaxe ; ce document n'autorise pas une sauvegarde complète réelle.
`init`, `status`, `verify`, `report` sont locaux ; seul `sync` autorise ici l'acquisition.
`sync` exige exactement `--limit N` (entier strictement positif) ou `--all`, avant tout réseau.
Pas de chemin par défaut, d'expansion `~`, de résolution de symlink ou de dépendance à
`GPB_LIBRARY`. Fournir un chemin absolu Linux hors dépôt, dont le parent existe.
`init` accepte uniquement une racine absente ou entièrement vide. Il refuse toute réinitialisation.
Les archives Photos, MBOX P0.1 et API sont séparées, y compris les archives imbriquées.
Le refus du dépôt couvre aussi une installation wheel : dépôt de travail courant et ancêtres
du chemin cible portant les marqueurs `.git` et `src/gphotos_backup`, sans lecture de config Git.

Au premier sync, GET profile fournit `emailAddress`. L'adresse est stockée uniquement dans
SQLite privé et comparée **exactement**, sensible à la casse, sans trim, normalisation,
conversion d'alias ou rapprochement de comptes. Un changement est refusé avant list/get et avant
mutation du catalogue existant. L'adresse peut évoluer : une décision opérateur ultérieure est
nécessaire ; aucun contournement automatique n'est fourni. Le refresh du token peut avoir eu lieu
avant cette comparaison ; il ne modifie pas le catalogue de l'archive.

## Contrat réseau et octets

Scope unique : `https://www.googleapis.com/auth/gmail.readonly`. Outre le POST OAuth de refresh,
seuls GET profile, messages.list et messages.get avec `format=RAW` existent. Hôtes et chemins
fixes, ID opaques bornés à 1 024 caractères ASCII alphanumériques, `_` ou `-`, validés puis encodés
comme segment URL ; jamais utilisés comme chemins locaux. Aucun consentement implicite,
endpoint libre, proxy hérité, redirection ou journal HTTP brut. Téléchargement séquentiel.

Chaque page demande `maxResults=100`, **`includeSpamTrash=true`**, sans requête ni filtre de label :
le balayage comprend spam et corbeille. Toutes les continuations sont suivies, même après une page
vide ; les doublons sont reconnus dans SQLite. Les cycles sont détectés par empreinte des tokens
de chaque tentative. Tokens opaques ASCII imprimables, au plus 4 096 caractères. Les pages et
réponses incohérentes sont refusées. `resultSizeEstimate` est validé mais n'est jamais un total
exact, un objectif de progression ou une preuve de couverture.

Bornes par requête : délai HTTPX de 15 s par opération réseau et deadline Linux totale de 45 s
par échange GET/refresh. Corps JSON profile/list/erreur : 1 Mio ; réponse RAW JSON : 46 Mio ;
réponse OAuth de l'acquisition : 65 536 octets ; EML décodé : **32 Mio**. Les corps sont lus par
blocs de 64 Kio avec contrôle de Content-Length et du volume effectivement lu. La compression
HTTP est refusée **avant décompression**, même si le serveur ignore `Accept-Encoding: identity`.
Il n'existe donc pas de décompression sans borne ; un encodage compressé produit une erreur.
Ces plafonds sont une politique locale, pas une affirmation de taille maximale Gmail.

Base64url strict, avec padding canonique complet ou sans padding ; alphabet, longueur,
bits de padding et sortie non vide contrôlés. Les octets décodés sont stockés exactement,
sans parsing/rendu MIME ou HTML, changement LF/CRLF, réencodage ou téléchargement séparé des
pièces jointes. Un dépassement devient une erreur comptée, jamais une omission silencieuse.
`sizeEstimate` n'est pas utilisé comme preuve de taille exacte.

HTTP 429, 5xx, erreurs de transport et 403 portant les raisons `rateLimitExceeded`,
`userRateLimitExceeded`, `quotaExceeded` : au plus trois retries, backoff 1/2/4 s, Retry-After
numérique ou date ramené entre 0 et 30 s. Un 401 autorise au plus un refresh puis une nouvelle
tentative par GET ; un refresh déjà nécessaire au début de ce GET consomme ce droit. Aucun retry
d'une erreur permanente. Le POST de refresh reste unique par renouvellement. Les tests injectent
l'attente, sans délai réel. Un GET message 404 signifie disparu/inaccessible et reste un échec.
Un scan n'est jamais un snapshot atomique.

## Stockage et transactions

Linux seulement : répertoires 0700, fichiers 0600, UID vérifié. Tous les composants sont ouverts
sans suivre les liens symboliques ; fichiers non réguliers refusés. `dir_fd`, `O_NOFOLLOW`,
publication par hardlink exclusif sur le même filesystem et `flock` non bloquant sont requis.
Les processus coopérants conservent l'inode du verrou ; ne jamais supprimer `.lock` pendant usage.
Les lecteurs prennent un verrou partagé sans créer/modifier de fichier. Un écrivain prend le
verrou exclusif pour tout le sync. SQLite est ancré au descripteur du répertoire via `/proc/self/fd`.
Les primitives supposent un filesystem Linux local, l'accès exclusif de l'opérateur et l'absence
d'écrivain hostile du même UID. Windows, DrvFS, montage réseau et coupure électrique non qualifiés.

```text
objects/sha256/<2 premiers caractères>/<sha256>.eml
.gpb-gmail/catalog.sqlite3
.gpb-gmail/.lock
.gpb-gmail/tmp/<temporaire aléatoire>
```

SQLite possède `application_id`, `user_version=1`, DDL vérifié et `foreign_keys=ON`. Une version
ou un schéma inconnu est refusé avant ouverture en écriture. Tables minimales : `account`,
`objects`, `versions`, `runs`, `items` (réservations/progression), `observations`, `pages`.
Les métadonnées conservent seulement les champs présents `id`, `threadId`, `labelIds`,
`internalDate`, `historyId`. Chaque observation conserve séparément la provenance GET RAW,
la métadonnée list disponible et sa date locale ; aucun nom de label n'est revendiqué.
L'historyId est une observation, jamais un curseur de synchronisation avancé.

L'en-tête SQLite est contrôlé sans effet de bord ; WAL et ses fichiers annexes sont refusés
avant toute ouverture SQLite. Un journal de rollback en attente entraîne `recovery_required`
pour verify/report, sans mutation. Sync inspecte d'abord schéma/compte en lecture immuable,
compare le profil distant, puis autorise la récupération transactionnelle SQLite normale.
Il recontrôle schéma/compte et recalcule le run à reprendre après récupération. Cela suppose
le schéma fixe et l'absence de changement local du compte, invariants de cette version.

Identité physique = SHA-256 des octets EML. Association = `(ID Gmail, SHA-256)` ; deux IDs aux
mêmes octets donnent deux versions associées et un objet. Un même Message-ID RFC n'entraîne
aucune fusion. Un même ID Gmail aux octets modifiés ajoute une version, conserve l'ancienne
et enregistre une nouvelle observation. Les variations de métadonnées sont également conservées.
Une absence distante ne supprime aucune association, observation ou donnée locale. Aucun GC.

L'EML temporaire est écrit, flush/fsync, publié sans écrasement puis relu pour vérifier taille
et SHA-256. Un objet déjà présent est lui aussi relu avant association. Le commit SQLite publie
ensemble objet logique, version, observation et acquisition réussie, après l'installation physique.
Un crash entre installation et commit laisse un orphelin détectable et réutilisable si exact.
Les temporaires abandonnés sont signalés ; aucune réparation ni suppression automatique.
L'échec d'un init peut laisser une racine partielle, refusée à la réinitialisation : diagnostic
et décision opérateur nécessaires, sans nettoyage destructif implicite.

## Limite, reprise et couverture

`--limit N` plafonne les **IDs distincts réservés pour ce run**, connus ou nouveaux pour l'archive.
La réservation est durable avant GET : un échec/404 ou une interruption pendant GET consomme
son emplacement ; les retries du même ID n'en consomment pas davantage. Le listing peut lire
d'autres IDs sans les réserver ni télécharger, notamment pour retrouver un emplacement inachevé.
Aucun run limité ne déclare une couverture complète, même s'il atteint la fin des pages avant N.

Un run `running` laissé par crash, `interrupted` ou `incomplete` est repris avec exactement le
même mode et la même limite. Sinon `resume_mode_mismatch` survient avant réseau. Nouvelle tentative,
pagination depuis le début : aucun ancien page token n'est réutilisé. Seuls les IDs déjà validés
**dans ce run** sont sautés après rehash local ; les autres réservations sont réessayées. Les
nouveaux IDs ne prennent jamais les places réservées, même si l'ordre distant a changé.
Une réservation inachevée introuvable garde le run incomplet (`unresolved_reservations` si pending),
sans dépassement de N ni faux succès. Il n'y a pas de commande d'abandon automatique en P0.3a.
Exception de chronologie : en présence d'un journal, le mode est contrôlé après vérification
du profil et récupération, car l'état apparent avant rollback ne constitue pas un état commité.

Après un run terminal `limited` ou `complete`, le sync suivant démarre un nouveau scan et
retélécharge également les IDs connus. Une reprise n'est donc pas une nouvelle synchronisation.
Les acquisitions déjà commitées restent accessibles après interruption.

| État | Sens |
| --- | --- |
| `running` | Run durable en cours ; après crash, candidat à reprise |
| `interrupted` | Annulation utilisateur gérée ; code CLI 130 |
| `incomplete` | Erreur, réservation non résolue ou parcours interrompu par échec ; code 1 |
| `limited` | Run explicitement limité sans échec, couverture limitée ; code 0 |
| `complete` | Parcours non limité jusqu'à fin des pages, sans échec ; code 0 |

`complete` n'est ni une exhaustivité absolue à un instant donné, ni une autorisation de purge.
Les erreurs avant création/reprise d'un run (credentials, profile, compte, chemin, verrou)
échouent sans créer un faux résultat d'acquisition.

## Vérification, rapport et progression

`verify` recalcule hashes/tailles de tous les objets, contrôle intégrité SQLite, DDL, clés étrangères,
associations et observations, métadonnées et provenance, compte, états/limites des runs, fichiers
manquants/altérés/orphelins/inattendus, temporaires et symlinks. Aucun contenu, ID ou chemin privé
n'est affiché. Un run inachevé ou une incohérence donne un statut non nul. `report` décrit
objets, messages distincts, versions, octets uniques, dernier run, couverture et compteurs d'erreurs ;
il résume le catalogue et ne certifie pas son intégrité physique. `purge_ready=false` toujours.

`sync`, `verify` et `report` exposent `--progress/--no-progress`, phase, position globale et ordinal
d'élément sans ID personnel ; activité visible pendant les attentes réseau. En mode `--all`,
le dénominateur reste inconnu. `--json` désactive les animations et garde stdout JSON et stderr
vides de données privées. Les erreurs sont catégorisées sans exception/réponse brute.

## Reconstruction et étapes futures — bloquantes

Stratégie minimale **proposée**, dédiée API : manifeste portable versionné en JSONL, en-tête
format/version/compte privé, enregistrements objets (hash/taille/chemin canonique), associations
ID/version, observations et provenance, runs/réservations. Export depuis une transaction cohérente,
bornes de ligne/record, clés uniques, publication exclusive privée et empreinte de l'ensemble.
Reconstruction dans une destination neuve : valider intégralement schéma/relations et chemins,
recalculer tous les SHA-256 et tailles, reconstruire sans l'ancien SQLite, puis vérifier et
publier atomiquement. Préserver les états incomplets, sans les convertir en couverture complète.
Ne pas réutiliser le manifeste MBOX dont l'identité repose sur source/rang/enveloppe.

Implémentation export/rebuild et validation indépendante : **NOT RUN**, différées à P0.3b,
**bloquantes pour GO sauvegarde complète réelle et purge**. Copie indépendante et restauration
Thunderbird de l'archive API : **NOT RUN**, également bloquantes. Un verify local ne les remplace pas.
P0.3a n'ajoute ni FTS, web, Takeout réel, ordonnanceur, parallélisme, upload, watch/history,
suppression distante ou locale. Arrêt après P0.3a ; aucune implémentation P0.3b/P0.4.

## Qualification locale

Fichiers modifiés : `src/gphotos_backup/cli.py`, `src/gphotos_backup/gmail_auth.py`.
Ajouts : `src/gphotos_backup/gmail_api.py`, `gmail_archive.py`, `gmail_sync.py` ;
`tests/test_gmail_acquisition.py`, `test_gmail_archive.py`, `test_gmail_resources.py`,
`gmail_resource_worker.py` ; ce document et sa traduction anglaise.

Baseline : `uv sync --locked --dev`, Ruff lint/format et les deux contrôles mypy PASS ;
127 tests production PASS (50 Photos + 77 OAuth), 117 expérimentaux PASS et 1 skip A12 attendu.
Toutes les validations utilisent HOME/XDG/cache synthétiques sous `/tmp`. La garde sockets
existante est conservée, vérifiée dans les nouveaux tests et réinstallée dans les workers.
Les tests HTTP utilisent exclusivement MockTransport et des réponses fictives.

Campagne dédiée ressources API : **3 PASS** (crash réel de processus + 32/128 Mio), 151,26 s.
Messages uniques de 1 Mio, génération à la demande dans un transport fictif qui libère ses
buffers à la fermeture ; interruption après la moitié des installations puis reprise du même run.
La RSS est le maximum Linux du processus neuf, runtime et fixtures compris. Les volumes disque
sont les sommes des tailles logiques finales, pas les blocs alloués ni un pic temporaire.

| Volume EML | RSS maximale, Kio | Disque final, octets | Première moitié, s | Reprise, s | GET de reprise |
| --- | ---: | ---: | ---: | ---: | ---: |
| 33 554 432 octets (32 messages) | 86 548 | 33 615 872 | 19,097567 | 17,782600 | 16 |
| 134 217 728 octets (128 messages) | 86 548 | 134 356 992 | 47,660531 | 47,783565 | 64 |

La mémoire observée ne croît pas avec les octets cumulés sur ces deux points. La reprise relit
les objets validés et retélécharge les réservations restantes ; son temps comprend ces E/S,
la pagination et les commits, sans promesse de débit réseau. Budget testé : RSS <128 Mio pour
ces workers à messages de 1 Mio. Décodage réel de 32 Mio accepté et de 32 Mio + 1 octet refusé
dans un test séparé ; ce cas n'est pas couvert par le budget mémoire des workers. Les plafonds
JSON sont aussi exercés à bornes réduites injectées et avec des flux adverses ; le refresh refuse
une réponse réelle de 65 537 octets, les scopes supplémentaires, la compression et le JSON invalide,
sans modifier l'ancien token. Non mesurés :
pic disque instantané, millions d'IDs, campagne API 1 Gio, vrai réseau et toutes les plateformes.

Anomalies corrigées pendant qualification : rétention des buffers par ByteStream dans les faux
flux (preuve isolée sans GPB : 134 656 758 octets retenus avant GC, 1 145 882 après), refus du dépôt
en installation wheel, ordre historique validation/refresh/phases de check, journal SQLite chaud
et effets de bord WAL. Aucun budget ni test existant n'a été affaibli. Le build initial a échoué
sur la résolution DNS du Python de build ; une autorisation dédiée a permis son téléchargement
avec HOME/XDG/cache synthétiques. Le build ultérieur en sandbox a réussi.

| Commande réellement exécutée | Résultat |
| --- | --- |
| `uv sync --locked --dev` | PASS |
| `uv run --no-sync ruff check .` | PASS |
| `uv run --no-sync ruff format --check .` | PASS — 71 fichiers |
| `uv run --no-sync mypy src` | PASS — 14 fichiers |
| `MYPYPATH=src uv run --no-sync mypy --explicit-package-bases src experiments/gmail_p01a` | PASS — 28 fichiers |
| `uv run --no-sync python -m pytest tests -rs` | En cours — 234 tests collectés |
| `uv run --no-sync python -m pytest experiments/gmail_p01a -rs` | PASS — 117 PASS, 1 skip A12 attendu, 475,48 s |
| `uv build` | PASS — sdist et wheel, après l'échec DNS initial résolu |
| `uv run --no-sync gpb gmail --help` | PASS |
| `git diff --check` | PASS — recontrôle final à effectuer |
| `git status --short --branch`, `git rev-parse HEAD` | PASS — branche/HEAD inchangés, périmètre attendu |

Contrôles supplémentaires PASS : fichiers Photos/expérimentaux, 77 tests OAuth historiques,
garde réseau, CI, dépendances et lock non modifiés ; neuf nouveaux fichiers audités, aucun gros
artefact ni secret identifié ; modules présents dans le wheel, aucun EML/token/SQLite embarqué ;
sélecteurs et liens bilingues valides. Une revue de code séparée a relevé la frontière du dépôt
en installation wheel ; les régressions ont été ajoutées et passent. La passe de qualification
finale inclut les corrections supplémentaires de journal chaud et WAL ; les attentes d'E/S
synchrones rendent ses durées variables.

Verdict de revue P0.3a : en attente de la suite production finale.

Renouvellement OAuth réel P0.2, CI distante P0.3a, vraie boîte, sauvegarde complète, copie
indépendante, manifeste/reconstruction API, restauration réelle et A12 manuel : **NOT RUN**.
Clippy : **NOT RUN**, non applicable à ce dépôt Python, aucun code/manifeste Rust modifié.

Sources officielles consultées le 9 décembre 2026 :
[list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list),
[get](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get),
[Message/RAW](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages),
[profile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile),
[synchronisation](https://developers.google.com/workspace/gmail/api/guides/sync).

## Actualisation de qualification finale

Les résultats suivants remplacent les statuts historiques correspondants :

- Suite production finale : 234 tests PASS.
- Ruff lint et format : PASS.
- Mypy production : PASS.
- Acquisition API sur une boîte Gmail réelle : parcours complet,
  aucun échec ni élément en attente.
- Vérification intégrale de l'archive réelle : PASS.
- Rapport local sur archive réelle : PASS.

Deux fichiers parasites suffixés `:OECustomProperty`, compatibles
avec des métadonnées Windows matérialisées sous WSL, ont été détectés
par le vérificateur puis mis en quarantaine hors de l'archive.
La vérification suivante a confirmé l'absence d'incohérence.
Aucun contrôle de sécurité n'a été modifié.

Éviter de parcourir les objets EML de l'archive depuis
l'Explorateur Windows.

La couverture complète reste celle du parcours API observé,
et non celle d'un instantané exhaustif garanti.

Reconstruction portable, copie indépendante, restauration réelle,
CI distante et autorisation de purge : non validées.
`purge_ready=false` reste obligatoire.

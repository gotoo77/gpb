# GMAIL-P0.0 — Proposition minimale et décision de passage
[Français](GMAIL_P00_PROPOSAL.md) | [English](GMAIL_P00_PROPOSAL.en.md)

9 décembre 2026. **Proposition, soumise à validation humaine.**
Référence : `gotoo77/gpb`, `exp/gmail-p00-discovery`,
`d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459`, état initial propre.
Les faits, la baseline et les sources sont détaillés dans
l'[audit GMAIL-P0.0](GMAIL_P00_DISCOVERY.md). Aucun élément ci-dessous n'est implémenté.

## 1. Recommandation

**GO conditionnel pour GMAIL-P0.1 : une preuve hors ligne de conservation MBOX → EML et de
récupération indépendante.** Elle doit lever les incertitudes sur les octets, la multiplicité
des messages et les interruptions avant de connecter un compte Google.

Le premier incrément ne doit ni implémenter OAuth, ni synchroniser Gmail, ni fusionner des
messages entre Takeout et API. Un résultat négatif sur la fidélité d'extraction reste utile :
conserver le MBOX brut et revoir le contrat avant d'étendre le produit.

**NO-GO** pour annoncer dès maintenant une archive Gmail exhaustive en continu ou une restauration
exacte de compte. Les APIs rendent un import et un rattrapage possibles, mais ne garantissent pas
la récupération de ce qui a disparu avant lecture. La restauration distante demande un autre
scope et un autre consentement. Voir les [sources S6–S23 de l'audit](GMAIL_P00_DISCOVERY.md#7-sources-officielles-consultées-le-9-décembre-2026).

## 2. Alternatives étudiées

| Option | Avantages | Coûts et limites | Avis proposé |
|---|---|---|---|
| MBOX uniquement, index à côté | Format source conservé, peu de transformations, sans OAuth | Accès unitaire et reprise plus difficiles ; dépend du dialecte et d'un gros fichier | Garder comme source de référence, insuffisant seul pour la cible EML |
| MBOX source + objets EML + petit catalogue Gmail séparé | Indépendance des fichiers, intégrité unitaire, coexistence avec Photos ; aucune dépendance nouvelle nécessaire a priori | Occupe plus de disque ; exige un contrat précis d'extraction et de provenance | **Recommandée**, d'abord sur corpus synthétique |
| API d'abord | IDs stables par compte, libellés et delta historyId | OAuth restreint, quotas, erreurs, expiration, aucun historique des messages déjà perdus ; rapprochement Takeout toujours non résolu | À différer après la preuve locale |
| IMAP d'abord | Protocole répandu, outils existants | OAuth Gmail IMAP demande le large scope `mail.google.com` selon la liste officielle des scopes restreints ; sémantique dossiers/libellés et reprise à qualifier | Écartée pour les permissions minimales de sauvegarde [liste Google](https://support.google.com/cloud/answer/13464325) |
| Étendre `media` ou créer un moteur multi-fournisseurs | Réemploi apparent de DB/CLI | Couplage des migrations, identités et commandes Photos ; abstraction prématurée | Écartée : contraire à l'absence de régression et de sur-ingénierie |

Ces avis ne constituent pas un choix humain enregistré. Il n'est pas nécessaire de rebaptiser le
paquet ou les exécutables pour expérimenter Gmail.

## 3. Invariants et conséquences concrètes

| Invariant | Contrat proposé, vérifiable |
|---|---|
| Aucune régression Photos | Aucun renommage de répertoire/table/config/token Photos ; empreintes des fichiers d'une bibliothèque témoin inchangées après les commandes Gmail ; suite Photos maintenue |
| Aucune suppression distante | Sauvegarde API limitée aux endpoints GET nécessaires et à `gmail.readonly` ; aucun appel modify/trash/delete/send ; aucun scope d'écriture |
| Aucune propagation des suppressions | Une disparition distante devient une observation, jamais un `unlink` local ; conserver les objets et les associations historiques |
| Aucune transmission à un tiers | Import, vérification, recherche et consultation hors ligne ; seule connexion Google explicite pour la future acquisition ; aucun contenu, index ou secret dans télémétrie/IA/logs externes |
| Permissions minimales | Zéro OAuth pour MBOX ; plus tard un token Gmail indépendant, scope readonly seulement ; droits privés pour EML, métadonnées, DB et temporaires |
| Bibliothèques existantes | Gmail utilise son propre sous-répertoire/état ; les commandes Photos ne découvrent pas ses objets sous `media/` ; aucune migration Photos automatique |
| Imports idempotents | Même source + même occurrence déjà validée : aucun EML ni enregistrement supplémentaire ; même blob dans plusieurs occurrences : un objet, toutes les provenances |
| Intégrité vérifiable | Hash des octets stockés et taille pour chaque objet et source ; contrôle intégral disponible ; cache présenté comme optimisation, jamais équivalent au rehash |
| Restauration indépendante | EML lisibles dans un client indépendant, source MBOX conservée, manifeste/métadonnées ouverts et versionnés ; reconstruction sans ancienne DB |
| Pas de sur-ingénierie | Modules Gmail explicites, sqlite3/email/mailbox/hashlib existants ; ni framework, ni service, ni bus d'événements, ni abstraction multi-cloud |

## 4. Architecture cible minimale, à développer progressivement

Ajouter ultérieurement des modules sous `src/gphotos_backup/gmail/` : lecture MBOX, stockage et
catalogue, commandes ; un client API seulement à l'étape dédiée. Réutiliser `util.sha256_file` et
les bibliothèques Typer/Rich/Pydantic/HTTPX. Ne pas transformer les helpers privés Takeout/Picker
en framework commun pour obtenir ce réemploi. Le catalogue et le téléchargement Photos restent
propriétaires de leurs modules actuels.

Un groupe futur `gpb gmail` reçoit une racine d'archive explicite `--archive PATH`. Pour une
bibliothèque existante, l'utilisateur peut choisir `<bibliothèque>/gmail` ; pour un usage Gmail
seul, un autre répertoire. Ne pas appeler `gpb init` Photos pour initialiser Gmail ni modifier
`GPB_LIBRARY`. Aucun des exemples de ce document n'est une commande disponible aujourd'hui.

```text
archive-gmail/
  sources/<sha256>.mbox                 # source immuable conservée
  objects/sha256/<préfixe>/<sha256>.eml  # représentation brute extraite, immuable
  metadata/                            # observations et provenance portables
  manifests/                           # inventaires versionnés JSON/JSONL
  .gpb-gmail/
    state.sqlite3                      # catalogue dédié et reconstructible
    partials/                          # écritures incomplètes
    import.lock                        # verrou propre à Gmail
```

La disposition exacte est **proposée** ; pas de migration ni réorganisation de Photos. Les noms
d'objet sont des hashes, pas des sujets, adresses ou noms MIME fournis par un message. Répertoire
privé `0700`, fichiers sensibles `0600` ; pas de chiffrement applicatif ajouté au premier incrément.
Le chiffrement du disque reste une protection de l'environnement utilisateur.

### Objets, occurrences et métadonnées

Le schéma conceptuel initial peut se limiter à quatre tables Gmail :

- `sources` : SHA-256 source, taille, chemin, format et version du contrat d'extraction.
- `objects` : SHA-256 exact de l'EML, chemin, taille, statut de vérification.
- `occurrences` : source + rang/bornes de l'entrée, objet lié, provenance, enveloppe MBOX,
  en-têtes d'export bruts et métadonnées analysées avec leurs anomalies.
- `runs` : commande, phases, compteurs, erreurs et résultat.

Une contrainte d'occurrence empêche le doublon à la relance ; le hash déduplique uniquement le
stockage. Deux entrées identiques d'un même MBOX doivent rester deux occurrences. Un autre export
du même message peut ajouter une provenance sans doubler le blob. Ni `Message-ID` ni un hash de
corps ne sont une clé unique de message logique. Ne pas prétendre reconnaître qu'une autre source
est le même compte à partir des adresses dans les en-têtes.

Quand l'API sera introduite, compléter avec l'identité du compte local et la clé unique
`(compte, message_id)`, `threadId`, `historyId`, `internalDate`, état de synchronisation et
libellés ID/nom/associations. Les champs absents d'un MBOX restent inconnus, sans inventer des IDs
Google. Le rapprochement logique ambigu entre API et MBOX peut rester non résolu ; garder les
deux EML est préférable à une fusion qui perd des données.

Ne pas créer dès P0.1 un historique relationnel de tous les événements Gmail. Des observations
portables par import suffisent d'abord ; l'API ajoutera son état quand les cas d'usage l'exigeront.
Versionner le schéma Gmail dès son introduction (`PRAGMA user_version`) et refuser une version
inconnue sans modifier le disque. Ne pas appliquer ce mécanisme rétroactivement à Photos.

Les métadonnées doivent conserver `Date` brute et parsée séparément, Message-ID/References/
In-Reply-To, adresses, sujet, labels d'export bruts et libellés analysés quand leur interprétation
est sûre. Pour l'API, ajouter la date interne et le dictionnaire de libellés. Un dictionnaire de
labels courant ne remplace pas l'observation ancienne d'un nom renommé ou supprimé. Les chaînes
compliquées de `X-Gmail-Labels` restent brutes avec anomalie plutôt que découpées arbitrairement.

### Fidélité, écriture et reprise

L'autorité de conservation est le MBOX source inchangé, puis l'EML extrait selon un contrat
documenté. Exclure l'enveloppe `From ` du fichier EML ; préciser le traitement de l'échappement
et des séparateurs de fin. Ne jamais analyser puis resérialiser les messages pour produire
l'archive. La bibliothèque `mailbox` est candidate, pas une garantie byte à byte : P0.1 doit
vérifier ce qu'elle normalise. Si le contrat échoue, arrêter la promotion et garder la source.

Ordre envisagé : verrou Gmail ; identifier et figer la source ; écrire un temporaire et son hash ;
installer l'objet sans écraser un objet différent ; écrire métadonnées et occurrence ; valider la
transaction ; seulement ensuite avancer la position de reprise. Aucun objet incomplet n'est
déclaré complet. Au redémarrage, détecter les objets installés mais non catalogués et reprendre
la finalisation ou les signaler ; ne pas les supprimer automatiquement. Le verrou doit couvrir
toutes les écritures concurrentes au catalogue Gmail.

Un renommage atomique n'est pas une transaction avec SQLite. Tester les pannes avant/après
installation et commit ; distinguer interruption interceptée et arrêt brutal. La tenue à une
coupure électrique n'est pas acquise sans stratégie de flush/fsync testée. Pour P0.1, une relance
qui reparcourt la source et reconnaît les occurrences validées suffit ; un index d'offset persistant
optimisé n'est pas obligatoire. Les positions ne sont réutilisables que pour une source inchangée.

Le manifeste versionné doit inventorier sources, objets, occurrences et liens de métadonnées,
avec hashes/tailles et chemins relatifs contrôlés, sans secrets. Il doit suffire, avec les fichiers,
à reconstruire le catalogue et ses associations. FTS5, caches, tokens et curseur courant ne sont
pas nécessaires pour lire les messages. Ne pas considérer le manifeste Photos actuel comme
capable de reconstruire ces entités.

### API et recherche : étapes ultérieures seulement

La proposition de full sync puis delta, les erreurs, quotas et limites de `historyId` sont
décrits dans l'[audit §4](GMAIL_P00_DISCOVERY.md#4-qualification-gmail). Conserver le dernier
curseur entièrement validé ; rejouer en cas d'échec et faire un full additif après expiration.
Ne jamais conclure à l'exhaustivité parce que `resultSizeEstimate` égale un compteur local.

FTS5 serait un index jetable de texte décodé, pas le stockage du courrier. Son absence sur une
plateforme ne doit pas bloquer l'archivage ; signaler l'indisponibilité de recherche. Ne pas
construire un navigateur HTML, indexer les pièces Office/PDF ou récupérer des liens externes au
premier incrément. La sonde FTS5 locale de P0.0 ne démontre ni les performances ni un moteur intégré.

## 5. Plus petit incrément technique : GMAIL-P0.1

**Objectif :** produire une preuve reproductible hors ligne sur données synthétiques, à partir
d'un fichier MBOX local déjà extrait. Un unique chemin d'import, une vérification intégrale et
un manifeste/récit de récupération suffisent. Aucun OAuth, REST, archive ZIP/TGZ, moteur FTS ou
restauration distante dans cet incrément. L'exposition CLI définitive peut attendre le résultat
du spike ; toute commande longue exposée doit respecter les conventions ci-dessous.

Corpus proposé : au moins 30 occurrences déterministes couvrant texte, Unicode et en-têtes pliés,
CRLF/LF, corps `From `/`>From `, MIME multipart imbriqué, pièce jointe binaire/base64,
quoted-printable, message attaché `message/rfc822`, absence/collision de Message-ID, octets
identiques répétés, labels changeants/ambigus, encodage inconnu et entrée malformée/tronquée.
Les attentes d'octets et les hashes de pièces jointes viennent du générateur de fixtures ou de
valeurs de référence indépendantes du parseur testé.

Ajouter des couples synthétiques « MBOX avec en-tête d'export » / « raw API sans cet en-tête »
pour démontrer la limite du hash et interdire une fausse fusion. Ils ne prouvent pas le comportement
d'un vrai export Google ; aucune garantie de déduplication interformats n'est nécessaire pour
réussir P0.1. Un essai réel ultérieur nécessitera une autorisation distincte et ne bloque pas cette
preuve locale.

### Critères d'acceptation mesurables

| ID | Mesure exigée pour P0.1 |
|---|---|
| A1 — frontière | Aucun changement de schéma/config/layout/token Photos ; toutes les commandes et les 50 tests actuels restent disponibles et réussissent |
| A2 — source | 100 % des octets source conservés ; SHA-256 avant/après identique ; source non modifiée même en cas d'erreur |
| A3 — fidélité | Pour toutes les entrées valides du corpus : EML conformes aux octets de référence selon le contrat d'extraction ; 100 % des hashes de pièces jointes attendus retrouvés ; aucune resérialisation silencieuse |
| A4 — anomalies | Chaque entrée invalide/ambiguë est comptée et localisable ; aucun succès global présenté comme complet si une entrée n'est pas interprétable ; octets récupérables via la source |
| A5 — idempotence | Réimporter deux fois la même source : zéro objet et zéro occurrence supplémentaire ; les occurrences identiques distinctes du corpus restent distinctes |
| A6 — déduplication | Une copie d'octets identiques utilise un blob unique ; deux Message-ID identiques avec octets différents conservent les deux blobs ; aucune fusion MBOX/API normalisée irréversible |
| A7 — intégrité | Un octet EML modifié, une source modifiée et un objet absent sont chacun détectés par la vérification intégrale ; résultat non nul et JSON exploitable |
| A8 — reprise | Injecter SIGINT/ENOSPC pendant une copie et un arrêt de sous-processus après installation avant commit : relance sans perte d'occurrence validée, doublon ajouté ou objet incomplet déclaré complet |
| A9 — récupération | Dans un répertoire neuf, reconstruire les associations à partir des fichiers/manifeste sans ancienne DB ; retrouver mêmes comptes d'occurrences et hashes ; lecture d'au moins un multipart et extraction d'une pièce jointe dans un client indépendant hors ligne, version et procédure consignées |
| A10 — confidentialité | Zéro requête réseau du spike, aucune donnée réelle, aucun secret ; permissions privées vérifiées ; aucun sujet/corps dans les logs normaux |
| A11 — observabilité | Pour toute CLI exposée : phase, position globale, entrée et octets/compte mesurables ; `--progress/--no-progress`, `--json` sans animation, rapport final avec erreurs et provenance ; code non nul si échec |
| A12 — ressources | Lecture par blocs, aucun chargement du MBOX entier ; essai synthétique 100 Mio puis 1 Gio : RSS maximale inférieure à 256 Mio et ne croissant pas comme le fichier, disque écrit mesuré ; limites d'entrée explicites sans troncature silencieuse |

Les seuils A12 sont des **budgets proposés**, pas des performances mesurées aujourd'hui. La source
et les EML peuvent presque doubler le volume ; un staging ou une copie de sécurité demande encore
de l'espace. Consigner ce coût et l'espace temporaire maximal. Si la bibliothèque standard ne
satisfait pas le budget, réduire le périmètre ou proposer une solution documentée avant d'ajouter
une dépendance. Si le client indépendant n'est pas disponible, A9 reste NOT RUN et l'incrément
ne peut pas être annoncé validé.

## 6. Roadmap bornée et portes de sortie

| Phase | Livrable envisagé | Porte de sortie |
|---|---|---|
| P0.0 — cette étude | Audit et proposition FR/EN, baseline et sources datées | Validation humaine du périmètre suivant ; arrêt de la présente mission |
| P0.1 — preuve locale | MBOX synthétique → EML/source/manifeste, reprise et lecture indépendante | A1–A12 établis, ou résultat négatif documenté et contrat revu |
| P0.2 — import local utilisable | CLI Gmail bornée, ZIP/TGZ et sources multiples si nécessaires, métadonnées/labels, verify/rebuild | Imports répétés et intervolumes sans perte ; restauration locale indépendante et compatibilité Photos démontrées |
| P0.3 — acquisition API complète | OAuth readonly séparé, compte explicite, list/get raw paginé, reprise/quota | Tests HTTP simulés incluant 401/403/429/5xx/transport, panne disque ; essai de compte uniquement après autorisation ; périmètre et trous mesurés |
| P0.4 — delta Gmail | History paginé, convergence pendant full, expiration 404 et rescan additif | Rejouer un delta/panne sans avancer trop tôt ; suppression distante conservant l'archive ; disparition avant get signalée |
| P0.5 — consultation/rapprochement | FTS5 reconstructible, filtres et candidats MBOX/API explicables | Résultats attendus sur corpus ; zéro fusion abusive dans les cas adverses ; absence FTS sans perte d'archive |
| Mission de restauration distante distincte | Étude puis éventuel insert/import avec consentement d'écriture | Validation humaine du scope, des effets et des limites ; jamais une dépendance de la sauvegarde |

Chaque phase nécessite une nouvelle autorisation de travail. Pas de calendrier ni de déploiement
promis. Le packaging existant reste en place. Ne pas mélanger la qualification des exports Photos
incrémentaux avec l'introduction d'OAuth Gmail : ce sont des validations distinctes.

## 7. Risques résiduels et validations humaines

À valider avant P0.1 : choix MBOX+EML, conservation durable du MBOX et coût disque, racine/état Gmail
séparés, contrat d'extraction, budgets de ressources et définition de la restauration locale
indépendante. Ces choix sont proposés ici, pas acceptés au nom de l'utilisateur.

À décider avant l'API : usage personnel avec son propre client OAuth ou distribution publique,
obligations de validation, identité des comptes, fréquence de synchronisation, politique spam/
corbeille et conservation des observations/versions de brouillons. Une éventuelle connexion
réelle et une réinjection exigent leurs autorisations propres. Revalider les quotas et tiers à la
date d'implémentation, notamment le calendrier du 1er avril 2027.

Incertitudes non levées en P0.0 : dialecte exact Takeout réel, encodage des libellés difficiles,
équivalence raw/MBOX, extraction fidèle avec `mailbox`, débit et coût sur gros compte, convergence
après longues interruptions, lecture indépendante d'un corpus produit et comportement des deltas
Photos avec métadonnées seules. Aucune ne doit être présentée comme déjà validée.

## 8. Clôture de GMAIL-P0.0

Baseline : Ruff lint/format **PASS**, mypy **PASS**, pytest **PASS** (50), aide CLI et sonde SQLite/
FTS5 **PASS**. Pas de CI suivie ou de commande canonique agrégée. Build et essais Google **NOT RUN** ;
Clippy **NOT RUN**, non applicable à ce dépôt Python. Détails et versions dans l'audit §2.

Seuls `GMAIL_P00_DISCOVERY.md`, `GMAIL_P00_PROPOSAL.md` et leurs deux traductions `.en.md` sont
créés dans `docs/gmail/`. Contrôles de clôture : `git diff --check`, liens relatifs/sélecteurs et
vérification du périmètre Git **PASS** : quatre fichiers, 56 liens locaux, sources et critères FR/EN
concordants ; aucun fichier suivi modifié. Relecture indépendante : aucune contradiction majeure
ni question bloquante relevée pour préparer le futur plan. Aucun commit, push, changement de dépendance/CI, accès à un compte
ou démarrage de P0.1 n'est effectué.

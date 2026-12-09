# GMAIL-P0.1b — Robustesse, intégrité et récupération
[Français](GMAIL_P01B_RESULT.md) | [English](GMAIL_P01B_RESULT.en.md)

9 décembre 2026. **NO-GO pour préparer P0.2 : A9 n'est pas entièrement validé.**
Les preuves synthétiques d'intégrité, de reprise et de ressources sont positives ; la lecture
fidèle dans un outil indépendant reste non validée. **Aucun PASS global P0.1.** Aucun compte
réel, Takeout réel ou import utilisable en production n'est qualifié.

## 1. Références, garde et baseline

- Branche exigée et conservée : `exp/gmail-p01b-recovery`, arbre initial propre.
- HEAD P0.1a réellement observé : `b11bc26523a311a68f9b34dad6cf9db0de1d372b`.
- Ascendance vérifiée de `37247e9683a8de893f6b589a7223b059c8794804` (P0.0) et
  `d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459` (production).
- Avant toute modification : exactement 13 ajouts depuis la production, correspondant aux
  études P0.0, rapports P0.1a et sept fichiers du spike ; aucun autre changement.
- Lecture des études, rapports, contrats FR/EN, du spike et des tests existants. Baseline :
  **50 tests Photos PASS en 105,45 s**, **24 tests du spike PASS en 59,35 s** ; Ruff lint/format
  et mypy strict src + spike PASS.

Python 3.14.3, SQLite 3.50.4, Linux, environnement `.venv` préexistant. Aucun réseau ni installation.
Le [contrat v1](../../experiments/gmail_p01a/CONTRACT.md), sa traduction et tous les rapports
historiques restent inchangés. Leurs SHA-256 sont ceux consignés dans
[P0.1a](GMAIL_P01A_RESULT.md). La production, les 50 tests Photos, configuration, dépendances,
packaging et CI sont inchangés. Aucun commit, push, merge ou changement de branche.

## 2. R1–R3 : reproductions et corrections

Les tests de régression ont été écrits et observés en échec avant correction.

| Régression | Preuve initiale | Comportement obtenu |
|---|---|---|
| R1 | 13 variantes en échec : quatre offsets séparés, objet NULL/autre objet valide, anomalies d'occurrence, taille d'objet, taille/contrat/état/anomalies source et altération conjointe ; le réimport renvoyait `complete` | Comparaison des preuves persistées au rejeu des octets source ; divergence = refus explicite, inventaire/hash inchangés, aucune réparation silencieuse |
| R2 | Base vide 0600 refusée ; même refus après un vrai SIGKILL à sa création | Base absente/vide ou SQLite sans objets avec version 0 identifiable : initialisation transactionnelle récupérable ; base inconnue/corrompue refusée sans suppression |
| R3 | Version 9 refusée après installation d'un nouveau MBOX : un fichier supplémentaire apparaissait | Précontrôle avant copie, création du verrou ou récupération SQLite ; aucune migration implicite |
| R3, WAL | Trou trouvé en revue puis reproduit : en-tête principal à 1, version effective 9 dans un WAL non checkpointé ; import accepté | Refus explicite des fichiers WAL/SHM et du format WAL, avant ouverture SQLite ; contrôle supplémentaire du `PRAGMA user_version` effectif |

Le catalogue expérimental conserve ses trois tables et `user_version=1`. Il écrit avec le journal
rollback SQLite, pas en WAL. Un catalogue WAL, même légitime, est **hors profil et refusé** ; le
spike ne le checkpoint pas automatiquement. La régression garde une connexion WAL ouverte et
compare tous les fichiers, y compris les auxiliaires, avant/après refus. La revue ciblée du
correctif est favorable.

Les tests P0.1a n'ont pas été modifiés. Deux régressions temporaires d'ordre d'initialisation
ont été corrigées dans le code : un dépassement de source ou une copie incohérente ne crée
toujours pas de catalogue. Aucune attente historique n'a été affaiblie.

## 3. A7 : deux preuves distinctes

[`integrity.py`](../../experiments/gmail_p01a/integrity.py), `verify_archive`, renvoie un objet
structuré sérialisable par `dataclasses.asdict` : `errors`, `orphans`, nombres de sources/objets,
`incomplete_sources` et propriété `ok`.

- **Physique** : présence, fichier régulier sans suivi de lien, taille et SHA-256 de chaque source
  et blob référencé ; relecture intégrale, sans cache.
- **Logique** : contraintes/références SQLite et rejeu de chaque source stabilisée dans un scratch
  privé hors archive. Les offsets, rangs, enveloppes brutes, associations d'objets, tailles,
  anomalies, compte d'occurrences et état source doivent correspondre aux octets.
- **Orphelins** : fichiers non référencés de `sources/`, `objects/`, `partials/`, signalés séparément
  et conservés. Une anomalie d'extraction fidèle au contrat n'est pas une corruption du catalogue.

Un octet altéré à taille constante, un objet manquant, une source altérée et une relation invalide
sont détectés. R1 vérifie également le refus des divergences purement logiques, même lorsque les
blobs sont physiquement sains. Les imports refusent une archive dont les preuves divergent ; ils
ne remplacent pas automatiquement les données erronées.

`Verification.ok` exige absence d'erreur et d'orphelin ; une source avec anomalies connues peut
être cohérente mais reste `incomplete`. La preuve SHA n'authentifie ni Google ni un auteur : un
ensemble source/catalogue entièrement remplacé de façon cohérente n'a pas d'authenticité garantie.

## 4. A8 : protocole et points de panne

Ordre : précontrôle de format/version → verrou exclusif → validation des preuves existantes →
copie/hashes de source → installation exclusive → initialisation si nécessaire → transaction
des occurrences/métadonnées → relectures source/copie → validation du commit.
Les sources et objets finalisés sont immuables par convention et jamais supprimés.

| Point observé dans l'enfant | SIGINT réel | ENOSPC injecté | SIGKILL réel |
|---|---|---|---|
| Pendant une copie par blocs | PASS | PASS | PASS |
| Après création de la base vide | PASS | PASS | PASS |
| Pendant la transaction d'initialisation | PASS | PASS | PASS |
| Après installation de la source | PASS | PASS | PASS |
| Après installation d'un blob, avant catalogue | PASS | PASS | PASS |
| Avant commit des occurrences/métadonnées | PASS | PASS | PASS |

Les 18 combinaisons valident la reprise, l'intégrité de l'entrée, les deux occurrences attendues,
la conservation d'une occurrence précédemment validée quand applicable, les fichiers finalisés
et un réimport sans ajout. Un 19e test tue un import avec anomalies avant commit et retrouve
37 occurrences, 35 valides et les deux anomalies attendues, sans annoncer un import complet.
R2 ajoute une interruption réelle à l'appel système créant la base vide.

Une panne avant commit peut laisser des fichiers installés sans ligne SQLite ; la relance les
rehache et réutilise leur identité exacte. Un SIGKILL peut aussi laisser un temporaire abandonné.
Il est **conservé et signalé** : les occurrences peuvent être récupérées alors que le rapport
global reste `incomplete` à cause d'orphelins. Aucune archive n'est déclarée saine dans ce cas.
Pas de nettoyage destructif automatique pour obtenir artificiellement `complete`.

Le verrou couvre les écritures d'import, et SQLite récupère les journaux rollback compatibles.
Tous les enfants installent leur garde d'audit réseau avant l'import du code expérimental.
Les ENOSPC sont injectés à des frontières nommées, pas obtenus en remplissant un disque réel.
Ce sont des pannes de processus : **aucune promesse de résistance à une coupure électrique**.

## 5. A9 : reconstruction démontrée, lecture indépendante non validée

[`recovery.py`](../../experiments/gmail_p01a/recovery.py) fournit `export_manifest` et
`rebuild_archive`, sans CLI. Manifeste JSON `gpb-synth-recovery`, version 1 : profil de limites,
sources/blobs, chemins relatifs canoniques, SHA-256, tailles, occurrences, enveloppes hexadécimales,
bornes, associations et anomalies. Aucun identifiant ou état Gmail n'est inventé.

La reconstruction copie les fichiers par blocs dans un staging privé, sans ancienne DB ; elle
recrée le catalogue, vérifie les hashes et rejoue les sources pour contrôler les associations.
La publication utilise Linux `renameat2(RENAME_NOREPLACE)` : destination neuve obligatoire,
refus même si un dossier vide concurrent apparaît. Un refus ne modifie ni le bundle source ni
une destination préexistante.

40 tests couvrent notamment perte de DB, sources multiples/objets partagés, anomalies, enveloppe
excessive, références/offsets falsifiés, octets corrompus, clés JSON dupliquées, chemins absolus/
traversées/liens et publication concurrente. Le manifeste est borné à **64 Mio et 100 000 lignes
catalogue cumulées** ; le budget est contrôlé en SQL avant matérialisation des enveloppes.
Les profils sont exacts : une reconstruction étendue exige un argument explicite. L'export
refuse une archive non vérifiée, y compris avec orphelins.

**Lecture indépendante : NOT RUN avec un lecteur adapté.** Aucun client général adapté n'a été
trouvé dans les exécutables/modules locaux inspectés : notamment Thunderbird, mutt/neomutt,
munpack, ripmime, MIME::Parser, Email::MIME, mailparse ou mailparser. Aucune installation.
La recherche est bornée ; elle ne prouve pas l'absence de tout outil possible sur la machine.

Contre-essai hors ligne avec **Git 2.55.0**, parseur MIME C indépendant, dans un dossier privé :

```bash
GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -C "$task_tmp" mailinfo -n \
  "$task_tmp/message.txt" "$task_tmp/extracted.patch" < "$task_tmp/synthetic.eml"
```

Multipart CRLF synthétique avec pièce jointe patch base64 : **FAIL de fidélité**. Le payload
préparé avant encodage fait 142 octets, SHA
`33ae3cbb3bc0a03212b68e2c0ed7476506cceae13ac5ef5636c7dc0601fdbdde` ; le résultat fait 143 octets,
SHA `2877c107559a5c5487b7c5a4716c8289692f8f01743d3483f7cee9f2d1f0281f`.
Git renvoie 0 mais ajoute un LF ; les essais avec 0/1/2/3 LF finaux ajoutent chacun un LF.
L'option `--quoted-cr=strip` ne résout pas ce cas. Aucun octet n'a été retiré pour faire passer
la comparaison. Ce contre-essai n'est pas un défaut d'extraction du spike, mais ne valide pas A9.

Essai opérateur restant : ouvrir hors ligne l'EML synthétique `nested-base64` du corpus P0.1a
dans un outil indépendant, enregistrer sa version et la pièce jointe, puis comparer son SHA-256
à `c4f455ba3bc42b5a57ca3e4b5eb66e51a6a5b6889103b1c28d619ee458835ef3`.
Le parseur Python utilisé dans A3 ne remplace pas cet essai.

## 6. A12 : profil étendu et mesures réelles

| Profil explicite | Source maximum | Entrée encodée maximum | Règles d'extraction |
|---|---:|---:|---|
| `v1`, défaut | 33 554 432 octets | 8 388 608 octets | Contrat historique inchangé |
| `a12-extended/1` | 2 147 483 648 octets | 33 554 432 octets | Mêmes enveloppes, échappements, LF/CRLF, limites de ligne/en-têtes 64 Kio |

Génération par blocs dans le parent, **hors processus mesuré**. Sources exactes de 100 Mio et
1 Gio ; messages de 512 Kio par paires identiques, avec corps et en-têtes distincts entre paires.
Les données ne sont pas dédupliquées avant écriture. Deux autres scénarios utilisent chacun
2 000 petits messages distincts ou 2 000 entrées anormales. Chaque opération mesurée démarre
un processus neuf ; création de sockets et descendants y est refusée par audit Python.

Précontrôle : **637 862 367 232 octets libres**, minimum exigé 8 589 934 592 ; recontrôle avant
chaque scénario. Une insuffisance arrête la campagne en NOT RUN, sans générer le gros corpus.
Mesures ci-dessous : campagne dédiée réussie en **125,93 s** ; durées arrondies à six décimales,
compteurs d'octets/Kio exacts. Aucun résultat n'est une moyenne.

| Corpus | Source, octets | Occurrences / objets | Import, s | Réimport, s | RSS maximale, Kio, import/réimport |
|---|---:|---:|---:|---:|---:|
| 100 Mio | 104 857 600 | 200 / 100 | 3,836744 | 5,314844 | 43 048 / 43 048 |
| 1 Gio | 1 073 741 824 | 2 048 / 1 024 | 36,350412 | 56,736189 | 43 048 / 43 048 |
| Petits uniques | 1 024 000 | 2 000 / 2 000 | 2,320922 | 1,863629 | 43 048 / 43 048 |
| Anomalies | 1 024 000 | 2 000 / 0 | 1,457205 | 1,041249 | 43 048 / 43 048 |

Les quatre réimports ajoutent zéro objet/occurrence. Le dernier scénario conserve ses 2 000
anomalies et reste incomplet. Budget **RSS strictement inférieur à 262 144 Kio** satisfait aux
deux grandes tailles ; aucune croissance proportionnelle observée entre elles. Il s'agit de la
RSS maximale rapportée par Linux pour les processus Python neufs, runtime compris, pas d'une
estimation de mémoire « extraction seule » ou d'une garantie pour tout corpus possible.

| Corpus | Source + EML nouveaux, octets | Volume final archive | Dont SQLite | Pic temporaire échantillonné, import/réimport |
|---|---:|---:|---:|---:|
| 100 Mio | 157 280 900 | 157 391 492 | 110 592 | 104 857 600 / 104 857 600 |
| 1 Gio | 1 610 556 416 | 1 611 392 000 | 835 584 | 1 073 741 824 / 1 073 741 824 |
| Petits uniques | 1 938 000 | 2 908 752 | 970 752 | 917 504 / 457 |
| Anomalies | 1 024 000 | 1 601 536 | 577 536 | 262 144 / 457 |

Le pic temporaire est une **borne inférieure échantillonnée toutes les 20 ms**, incluant partiels,
journal SQLite et scratchs d'audit enregistrés par l'enfant ; pas un maximum physique instantané.
Le volume final exclut le MBOX d'entrée original. Les écritures logiques nouvelles excluent
les candidats doublons et journaux ; au réimport elles valent zéro, mais les E/S restent élevées :

| Corpus / passe | `rchar` | `wchar` | `write_bytes` | `cancelled_write_bytes` |
|---|---:|---:|---:|---:|
| 100 Mio / import | 997 825 736 | 209 873 244 | 209 903 616 | 52 432 896 |
| 100 Mio / réimport | 1 680 233 260 | 314 550 828 | 314 580 992 | 314 576 896 |
| 1 Gio / import | 10 202 045 492 | 2 148 265 044 | 2 148 397 056 | 536 875 008 |
| 1 Gio / réimport | 17 184 966 134 | 3 221 000 220 | 3 221 233 664 | 2 445 283 328 |
| Petits / import | 10 857 674 | 2 967 204 | 10 264 576 | 4 096 |
| Petits / réimport | 512 925 398 | 2 852 028 | 17 416 192 | 17 412 096 |
| Anomalies / import | 9 775 738 | 2 557 588 | 9 854 976 | 8 196 096 |
| Anomalies / réimport | 507 594 902 | 2 852 028 | 17 416 192 | 17 412 096 |

`read_bytes` vaut zéro sur ces passes sauf le réimport 1 Gio : **133 177 344** octets. Cela
reflète notamment le cache système chaud après génération, pas une absence de lectures.
Des scans diagnostics distincts relisent toutes les sources/EML puis parcourent SQLite sans
matérialiser le catalogue :

| Corpus | Relecture source/EML, s | Scan métadonnées, s | Lignes source / objet / occurrence |
|---|---:|---:|---:|
| 100 Mio | 0,459873 | 0,001992 | 1 / 100 / 200 |
| 1 Gio | 4,404954 | 0,004170 | 1 / 1 024 / 2 048 |
| Petits | 0,052090 | 0,005699 | 1 / 2 000 / 2 000 |
| Anomalies | 0,004174 | 0,006958 | 1 / 0 / 2 000 |

Ces scans ne décomposent pas le temps interne de l'import. Les relectures et la croissance des
métadonnées sont mesurées séparément ; le spike privilégie ici la preuve plutôt qu'une reprise
à faible coût d'E/S. Les durées peuvent varier avec le filesystem et les contrôles concurrents.

Message individuel : **9 437 184 octets encodés**, refusé en v1 avec `entry-limit`, accepté en
profil étendu (un EML). Une entrée de **33 554 433 octets encodés** est refusée dans le profil
étendu, sans objet complet et avec source conservée. Le source MBOX correspondant inclut en
plus les 54 octets d'enveloppe. Aucune limite du contrat historique n'a été supprimée.

## 7. Critères A1–A12 et limites

| Critère | Statut | Preuve et portée |
|---|---|---|
| A1 | PASS | Production/tests Photos inchangés ; baseline 50 + 24 ; témoin Photos identique ; Ruff et mypy strict src/spike ; suites étendues exécutées |
| A2 | PASS | Copie source vérifiée, hashes/tailles/stat avant/après, mutations/incohérences refusées ; tests historiques préservés |
| A3 | PASS | Oracle P0.1a indépendant, 35 EML valides et trois pièces jointes ; aucune resérialisation MIME |
| A4 | PASS | Anomalies v1 localisées et préservées, reprise avec anomalies et scénario 2 000 anomalies ; indéterminations du contrat toujours applicables |
| A5 | PASS | Réimports sans objet/occurrence supplémentaire, petits/grands corpus ; multiplicité conservée |
| A6 | PASS | Identités exactes, associations contrôlées par rejeu, pas de fusion Message-ID ou normalisée |
| A7 | PASS | Rehash physique intégral, relations et cohérence logique ; corruption/manquant/R1 détectés, orphelins signalés sans suppression |
| A8 | PASS | 18 points/modes + import anormal et création réelle de base vide ; récupération des occurrences, refus du faux succès si orphelins ; pas de garantie électrique |
| A9 | NOT RUN | Reconstruction/manifeste : tests positifs et adverses réussis ; lecture fidèle avec un outil indépendant adapté non réalisée ; tentative Git FAIL |
| A10 | PASS | Données fictives, temporaires privés hors dépôt, permissions Linux vérifiées, logs sans contenu, gardes réseau parent/enfants |
| A11 | N/A | Aucune CLI produit ; fonctions Python et instrumentation de sous-processus privées, aucun changement de CLI Photos |
| A12 | PASS | 100 Mio/1 Gio réels, cardinalité/anomalies, message >8 Mio et dépassement, processus neufs <256 Mio ; pic temporaire échantillonné explicitement borné |

Les gardes réseau bloquent les événements socket Python ; les workers de ressources interdisent
aussi les descendants. Elles ne constituent ni capture de paquets ni isolation noyau et ne
prouvent rien sur du code natif hostile contournant l'audit. Aucun tel chemin réseau n'est utilisé.
Accès exclusif de l'opérateur supposé ; pas de garantie contre une modification hostile suivie
d'un rétablissement entre observations. Pas de preuve Google réelle, de compatibilité tous OS,
de durabilité à la coupure électrique ou de ressources du rebuild sur un manifeste maximal.

## 8. Reproduction, validation et clôture

Depuis la racine, environnement existant, sans synchroniser/installer de dépendance :

```bash
task_tmp=$(mktemp -d /tmp/gpb-p01b.XXXXXX)
export PYTHONDONTWRITEBYTECODE=1
.venv/bin/ruff check --no-cache .
.venv/bin/ruff format --no-cache --check .
.venv/bin/mypy src --cache-dir "$task_tmp/mypy-src"
MYPYPATH=src .venv/bin/mypy --explicit-package-bases src experiments/gmail_p01a --cache-dir "$task_tmp/mypy"
.venv/bin/pytest -o cache_dir="$task_tmp/cache-photos" --basetemp="$task_tmp/photos"
GPB_A12=1 .venv/bin/python -m pytest experiments/gmail_p01a -s -o cache_dir="$task_tmp/cache-spike" --basetemp="$task_tmp/spike"
git diff --check
```

Sans `GPB_A12=1`, le grand essai est signalé SKIP ; ce mode seul ne valide pas A12. La campagne
dédiée a été exécutée avec activation : **1 PASS**, huit autres tests du module désélectionnés.
Avant la dernière régression WAL, l'ensemble donnait **112 PASS, 1 SKIP en 215,41 s**, complété
par cette campagne ; la sélection R2/R3 comprenant WAL donne **4 PASS**. Les tests Photos de
clôture donnent **50 PASS en 153,52 s**. Ruff lint/format et mypy src (10 fichiers) et src +
spike (24 fichiers) donnent PASS. La validation globale finale activant A12 est consignée à la clôture.

**Validation finale après le correctif WAL : 114 tests du spike PASS en 276,11 s, zéro SKIP**,
avec `GPB_A12=1`. La campagne est ainsi rejouée dans l'ensemble de la suite. Cette seconde
exécution confirme les comptes, les refus et les budgets ; elle n'est pas remplacée par une
moyenne avec la première. RSS maximale rapportée **64 840 Kio** sur chaque import/réimport :

| Corpus, seconde exécution | Import, s | Réimport, s | RSS import/réimport, Kio |
|---|---:|---:|---:|
| 100 Mio | 4,973521 | 4,173760 | 64 840 / 64 840 |
| 1 Gio | 51,209656 | 51,015074 | 64 840 / 64 840 |
| Petits uniques | 2,360996 | 1,597591 | 64 840 / 64 840 |
| Anomalies | 2,080788 | 1,300338 | 64 840 / 64 840 |

Second précontrôle : **634 697 416 704 octets libres**. Les volumes finaux, tailles SQLite,
compteurs et écritures logiques concordent avec la première campagne. Les pics temporaires
échantillonnés restent 100 Mio/1 Gio pour les grands cas ; pour les petits/anomalies, ils valent
1 024 000 octets au premier import et 457 au réimport. Ces différences d'échantillonnage ne sont
pas masquées par une moyenne ni présentées comme des maxima instantanés exacts.

Clippy : **NOT RUN**, non applicable au Python. Build/CI distante : **NOT RUN**, aucun changement
de packaging/CI ou dépendance. Les échecs de reproduction et d'intégration ont été corrigés dans
le périmètre, sans masquer d'avertissement ni modifier les attentes historiques.

Contrôles de clôture **PASS** : branche/HEAD/ascendance, périmètre Git suivi et non suivi,
SHA des contrats, 12 liens locaux, sélecteurs et tableau A1–A12 bilingues, `git diff --check`
et contrôle des nouveaux fichiers non suivis. Les caches générés ont été relocalisés hors dépôt ;
aucun gros artefact ou cache ne reste dans l'expérience.

Fichiers modifiés : uniquement `experiments/gmail_p01a/extractor.py`. Ajouts : `integrity.py`,
`recovery.py`, `resources.py`, `worker_resources.py`, `test_integrity.py`, `test_interruptions.py`,
`test_recovery.py`, `test_resources.py`, `test_robustness.py` dans le même répertoire et les deux
rapports `GMAIL_P01B_RESULT{,.en}.md`. Aucun gros artefact généré dans le dépôt. Les mesures
brutes et corpus d'essai restent dans l'espace temporaire privé ; ils ne sont pas commités.

**NO-GO P0.2** tant qu'A9 n'est pas complété par un essai fidèle avec un lecteur indépendant.
Les autres preuves sont synthétiques et bornées. Validation humaine restante : réaliser cet essai
hors ligne, accepter explicitement les limites observées, puis autoriser une éventuelle mission
suivante. Arrêt après P0.1b ; aucune mise en production ou implémentation P0.2.

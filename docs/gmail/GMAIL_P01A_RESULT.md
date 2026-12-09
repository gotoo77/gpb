# GMAIL-P0.1a — Résultat de la preuve locale MBOX vers EML
[Français](GMAIL_P01A_RESULT.md) | [English](GMAIL_P01A_RESULT.en.md)

9 décembre 2026. **GO pour préparer P0.1b uniquement. Aucun PASS global P0.1.**
Ce spike est une expérience synthétique, pas un import Gmail utilisable en production.
Le [mandat P0.0](GMAIL_P00_PROPOSAL.md) est ici volontairement réduit au périmètre P0.1a.

## État initial et périmètre

- Dépôt `gotoo77/gpb`, branche **inchangée** `exp/gmail-p01a-mbox-fidelity`.
- Production : `d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459`.
- HEAD documentaire effectivement présent : `37247e9683a8de893f6b589a7223b059c8794804`
  (`docs: complete Gmail P0.0 discovery and feasibility`), enfant direct de la production.
- Arbre initial propre. La garde exécutée avant toute écriture a confirmé exactement les
  quatre ajouts `docs/gmail/GMAIL_P00_{DISCOVERY,PROPOSAL}{,.en}.md` depuis la production.
- Lecture des quatre documents P0.0, de la configuration, des modules et tests concernés.
  Baseline avant modification : Ruff lint/format PASS, mypy src PASS, **50 tests PASS en 84,51 s**.

Seuls [`experiments/gmail_p01a/`](../../experiments/gmail_p01a/) et les deux présents documents
sont ajoutés. Aucun changement de `src/`, `tests/`, configuration, CLI, dépendances, verrou,
workflow, schéma/token Photos ou des documents P0.0. Aucun commit/push/changement de branche.
Aucun réseau, compte réel, archive personnelle, secret, OAuth/API, ZIP/TGZ, FTS ou restauration.
Tous les MBOX, EML, SQLite et mesures d'essai sont générés sous des dossiers temporaires privés
hors dépôt. Aucune fixture binaire n'est ajoutée au dépôt.

## Contrat figé avant l'extracteur

Le [contrat v1](../../experiments/gmail_p01a/CONTRACT.md) a été écrit et hashé avant le code
d'extraction. Il n'a pas été modifié pour faire passer les tests.

- Identifiant : `gpb-synth-mboxrd/1` ; **aucune identification au dialecte Takeout réel**.
- SHA-256 du contrat français :
  `ca7f5b156aa0cf6636a971aa0896b7aec323c9f723e12f8061793b5734d30f41`.
- SHA-256 du contrat anglais :
  `4c9fabbf6bca09ddfb55f6acd6711de2b7a5024ff770dbf6d8f2a8f9e0d20941`.

Une entrée commence par l'enveloppe LF exacte
`From fixture@example.invalid Sat Jan 01 00:00:00 2022`, suivie d'un EML puis d'un LF
séparateur supplémentaire, y compris à EOF. Chaque EML utilise exclusivement LF ou CRLF ;
les deux styles peuvent coexister entre entrées. L'extracteur retire l'enveloppe, **un seul**
LF séparateur et **un seul** `>` aux lignes `^>+From `. Rien d'autre n'est normalisé :
en-têtes pliés, espaces, valeurs UTF-8, MIME et lignes vides finales restent identiques.

Exemple purement synthétique : l'EML contenant les lignes `From a`, `>From b`, `>>From c`
est transporté avec `>From a`, `>>From b`, `>>>From c`, puis restitué exactement. Ce vecteur
est aussi écrit littéralement dans un test indépendant du générateur de transport.

Limites : source 32 Mio, entrée encodée 8 Mio, ligne et en-têtes 64 Kio. Les dépassements
observables sont refusés ou donnent un état incomplet localisé, sans EML promu complet.
Les tests de bornes source/entrée/en-têtes abaissent les constantes dans le seul test ; le cas
de ligne/enveloppe excessive utilise réellement plus de 64 Kio. Ce ne sont pas des essais A12.

## Oracle et corpus

[`fixtures.py`](../../experiments/gmail_p01a/fixtures.py) construit les EML attendus **avant**
l'encodage MBOX. Il n'importe jamais l'extracteur. Les pièces jointes existent en octets avant
base64/quoted-printable ; leurs SHA-256 attendus portent sur ces octets, pas sur un résultat
du parseur. L'encodeur MBOX est séparé ; les bornes attendues proviennent de la construction,
pas d'une analyse de la source. Les tests comparent chaque EML complet aux octets de référence.
Le parseur `email` sert seulement à vérifier les pièces jointes du résultat, jamais à produire
ou resérialiser un EML. Il ne constitue pas la preuve de lecture indépendante A9.

Corpus déterministe : **37 occurrences**, **35 valides**, **34 EML distincts**, **trois pièces
jointes attendues**. Les adresses utilisent uniquement `example.invalid`.

| Cas | Preuve obtenue |
|---|---|
| LF/CRLF, Unicode, continuation d'en-tête, lignes vides finales | Égalité complète des octets |
| `From `/`>From `/`>>From ` | Vecteur littéral et extraction exacte dans les deux styles de fin de ligne |
| MIME imbriqué, binaire base64, quoted-printable, `message/rfc822` | Égalité EML et trois hashes de pièces jointes retrouvés |
| Message-ID absent ; même Message-ID avec deux contenus | Conservation des représentations sans fusion sur l'identifiant |
| Deux occurrences aux octets identiques | Deux lignes d'occurrences et un seul objet partagé |
| Labels ambigus/répétés et charset inconnu | En-têtes bruts inchangés ; aucune interprétation destructive |
| Couple « export » / « API-like » synthétique | Même corps et identifiant, mais en-tête d'export supplémentaire : hashes distincts, deux objets |
| En-tête malformé et dernière entrée tronquée | Deux anomalies attendues, source conservée et état incomplet |

Source de référence : **7 886 octets**, SHA-256
`7c27c4d96e553c14c13f7cdc72302076076c1f92c11642f8c37597d1e5a4c949`.
Exemple de hash de pièce jointe binaire avant encodage, puis retrouvé après extraction :
`c4f455ba3bc42b5a57ca3e4b5eb66e51a6a5b6889103b1c28d619ee458835ef3`.

## Choix et résultats observés

La caractérisation de `mailbox.mbox.get_bytes()` **et** `get_file()` sur le Python Linux installé
montre qu'ils laissent les échappements mboxrd. Les CRLF et lignes vides du vecteur sont conservés,
mais les octets ne sont pas encore les EML attendus. Ces API ne sont donc pas utilisées telles
quelles. Une extraction explicite bornée, ligne par ligne, applique uniquement le contrat v1.
Cela ne démontre pas le comportement de toutes les versions Python ni des autres OS.

La source est ouverte comme fichier régulier sans suivre de lien, hashée, copiée par blocs,
comparée à la relecture de l'entrée et à celle de la copie. Identité inode/device, taille,
mtime_ns et ctime_ns sont vérifiées avant/après ; une dernière relecture de l'entrée et de la
copie est imposée avant commit. Tests : mutation après copie avec taille/mtime maintenues,
mutation pendant la phase d'extraction et copie volontairement incohérente. Aucun de ces cas
n'obtient de succès ni d'occurrences validées. Le cas normal laisse l'entrée identique.
Il n'existe pas de garantie contre les modifications adverses suivies d'un rétablissement entre
deux observations ; l'usage suppose que l'opérateur ne modifie pas simultanément la source.

Stockage expérimental : `sources/<sha>.mbox`, `objects/<sha>.eml`, `partials/` et
`state.sqlite3`. Catalogue SQLite **user_version=1**, trois tables `sources`, `objects`,
`occurrences`. Il ne fige pas le modèle de production. Une occurrence est `(source SHA-256, rang)`
avec offsets base 0/fin exclusive, enveloppe brute et anomalies ; le rang commence à 1.
La source suffit à retrouver les octets d'une entrée invalide, qui n'a pas d'objet complet.
L'installation de fichier est exclusive, sans écrasement ; un objet existant est rehashé avant
réemploi. Pas de suppression de source/blob finalisé. Seuls les temporaires sont nettoyés.

| Entrée du corpus principal | Début enveloppe | Début contenu | Début séparateur | Fin | Résultat |
|---|---:|---:|---:|---:|---|
| 36, `bad-header` | 7727 | 7781 | 7800 | 7801 | `headers`, sans objet |
| 37, `truncated` | 7801 | 7855 | 7886 | 7886 | `separator`, sans objet |

Le corpus mixte produit **37 occurrences, 35 valides, 34 objets, deux anomalies**, état
`incomplete`. Le corpus ne contenant que les 35 entrées valides produit `complete` au sens du
contrat v1. Dans les deux cas, **deux réimports supplémentaires ajoutent zéro objet et zéro
occurrence** ; les anomalies gardent leur identité sur le corpus mixte.

Les tests hors contrat couvrent aussi préambule, autre enveloppe, fins de ligne mélangées,
continuation d'en-tête isolée, séparateur manquant, source vide et limites. Une enveloppe excessive
est conservée intégralement dans SQLite par écriture BLOB en blocs depuis la copie stabilisée.
Ce dernier cas a révélé un préfixe tronqué en métadonnées pendant la relecture : test reproduisant
l'échec, correction, puis test réussi et relecture ciblée favorable. Le dialecte n'a pas changé.

**Limite irréductible :** une troncature après une ligne complète suivie d'un séparateur valide
est aussi un message court valide. Un test matérialise cette indétermination. Même limite pour
une frontière `From ` non échappée ressemblant à une enveloppe et pour certains LF finaux.
Ni ces cas, ni toute corruption MIME, ne sont prétendument détectés universellement.

## Confidentialité et isolation

Les tests d'expérience installent un hook d'audit Python refusant les événements `socket.*`.
Un témoin vérifie que la création d'une socket est refusée **avant** sa création ; aucun essai
de connexion réseau n'est effectué. Les imports et la mesure s'exécutent sous cette garde et
n'émettent aucune opération réseau autorisée. Le code de l'extracteur n'utilise aucune bibliothèque
réseau et ne lance aucun sous-processus. Limites : ce n'est ni une capture de paquets ni une
isolation noyau, et la garde ne prouve rien pour du code natif contournant l'audit ou un futur
sous-processus. Aucun de ces chemins n'est utilisé par le spike.

Les permissions de chaque fichier/dossier de sortie sont lues effectivement sur le filesystem
Linux : **0600/0700**, y compris avec `umask(0)` dans le test. Les temporaires sont privés.
L'import n'écrit rien sur stdout/stderr ; le test de mesure n'imprime que des compteurs.
Une bibliothèque Photos synthétique témoin (configuration, SQLite, média) est photographiée
par chemin/mode/hash avant puis après trois imports : **identique octet par octet**.
Aucun module de production n'importe l'expérience ; leur contenu reste celui de la référence.

## Ressources : première mesure, pas validation A12

Essai `test_small_corpus_measurement`, Python 3.14.3, SQLite 3.50.4, dans un processus pytest
Linux, corpus mixte de 7 886 octets. Mesure indicative observée :

| Mesure | Valeur |
|---|---:|
| Durée import | 1,477952 s |
| RSS maximale du processus pytest, runtime et plugins inclus | 54 092 Kio |
| EML uniques conservés | 5 668 octets |
| Source + EML uniques, écritures logiques nouvelles | 13 554 octets, soit environ 1,72 × le MBOX |
| Fichiers conservés dans l'archive, SQLite inclus | 50 418 octets |
| Delta `/proc/self/io` `wchar` | 135 206 octets |
| Delta `/proc/self/io` `write_bytes` | 319 488 octets |

Les compteurs processus incluent temporaires et écritures/journaux SQLite ; les octets logiques
ne les incluent pas. La construction des fixtures et le MBOX d'entrée original sont hors mesure.
Le coût proportionnel est dominé ici par un catalogue minuscule et le protocole de test : aucune
extrapolation de débit, RSS ou ratio disque vers 100 Mio/1 Gio. Aucune tenue à la coupure électrique
ni limite RSS de 256 Mio validée.

## Validation et reproduction

Depuis la racine, avec l'environnement `.venv` déjà installé, sans résolution réseau :

```bash
task_tmp=$(mktemp -d /tmp/gpb-p01a.XXXXXX)
export PYTHONDONTWRITEBYTECODE=1
.venv/bin/ruff check --no-cache .
.venv/bin/ruff format --no-cache --check .
.venv/bin/mypy src --cache-dir "$task_tmp/mypy-src"
MYPYPATH=src .venv/bin/mypy --explicit-package-bases src experiments/gmail_p01a --cache-dir "$task_tmp/mypy-spike"
.venv/bin/pytest -o cache_dir="$task_tmp/cache-existing" --basetemp="$task_tmp/existing"
.venv/bin/python -m pytest experiments/gmail_p01a -o cache_dir="$task_tmp/cache-spike" --basetemp="$task_tmp/spike"
.venv/bin/python -m pytest experiments/gmail_p01a -k small_corpus_measurement -s -o cache_dir="$task_tmp/cache-measure" --basetemp="$task_tmp/measure"
git diff --check
```

Les commandes exécutées pendant l'étude utilisent les mêmes outils/options avec caches sous
`/tmp/gpb-p01a-*` et les dossiers pytest privés par défaut. Utiliser `python -m pytest` pour
l'expérience : l'exécutable `pytest` seul ne place pas nécessairement la racine du dépôt dans
`sys.path` pour ce paquet expérimental non installé. Aucun changement de packaging pour cela.
Clôture : **50 tests existants PASS en 87,60 s**, **24 tests du spike PASS en 44,50 s**,
Ruff lint/format **PASS**, mypy src **PASS** (10 fichiers) et src + spike **PASS** (15 fichiers).

| Critère | Statut P0.1a | Justification et limite |
|---|---|---|
| A1 | PASS | Production et tests existants inchangés ; 50 tests existants ; 24 nouveaux tests explicites ; Ruff lint/format et mypy src + spike strict réussis ; témoin Photos identique |
| A2 | PASS | Source/copie hash et taille identiques ; relectures/stat ; mutation/incohérence refusées dans les cas testés |
| A3 | PASS | 35 EML valides égaux à l'oracle, trois hashes de pièces jointes ; seulement les transformations v1 admises |
| A4 | PASS | Deux anomalies de corpus localisées ; cas hors contrat/bornes testés ; indéterminations documentées ; pas de détection universelle |
| A5 | PASS | Deux réimports supplémentaires : zéro objet/occurrence ajouté, multiplicité conservée, corpus valide et mixte |
| A6 | PASS | 34 blobs exacts, collisions Message-ID distinctes et paire synthétique non fusionnée ; aucune normalisation pour dédupliquer |
| A7 | NOT RUN | Campagne de vérification corruption/manquants réservée à P0.1b ; les rehashes simples de A2/A6 ne constituent pas cette validation |
| A8 | NOT RUN | Pas de SIGINT/ENOSPC/crash aux frontières Gmail ; les tests Photos existants ne prouvent pas la reprise du spike |
| A9 | NOT RUN | Aucun manifeste, reconstruction ni lecture dans un client indépendant ; réservé à P0.1b |
| A10 | PASS | Corpus fictif, garde réseau Python, permissions Linux vérifiées, logs sans contenu ; limites de preuve réseau ci-dessus |
| A11 | N/A | Aucune CLI du spike, seulement API Python appelée par pytest ; aucune commande de production ajoutée |
| A12 | NOT RUN | Petite mesure seulement ; pas de corpus 100 Mio/1 Gio, gros message individuel ou validation du seuil RSS |

Clippy : **NOT RUN**, non applicable au code Python. CI distante/build : **NOT RUN**, aucune
modification de packaging/CI ni dépendance installée. Les premiers échecs de collecte/typage/lint
pendant le développement ont été corrigés sans relaxation des règles. Le test de fidélité a été
observé rouge sur le stub avant implémentation ; le défaut d'enveloppe a aussi été reproduit rouge.

## Fichiers et décision de clôture

Ajouts : `CONTRACT.md`, `CONTRACT.en.md`, `__init__.py`, `fixtures.py`, `extractor.py`,
`conftest.py`, `test_fidelity.py` sous `experiments/gmail_p01a/` ;
`docs/gmail/GMAIL_P01A_RESULT.md` et `GMAIL_P01A_RESULT.en.md`. Les fixtures sont générées par
le code, jamais sauvegardées dans le dépôt. Le diff suivi depuis HEAD reste vide ; depuis la
production il conserve seulement les quatre documents P0.0 déjà approuvés, complétés par ces
neuf nouveaux fichiers non commités. Contrôle de périmètre et de liens à la clôture.

**GO pour préparer P0.1b**, sur ce contrat synthétique et avec ces limites. Aucun blocage restant
pour cette préparation. Le choix du dialecte Takeout réel, la fidélité sur données réelles et la
restauration indépendante ne sont pas établis. L'autorisation et le périmètre de P0.1b restent
à valider humainement : A7/A8/A9/A12, message individuel volumineux et revalidation des autres
critères. Arrêt ici ; aucune mise en production, aucun commit/push et aucun démarrage de P0.1b.

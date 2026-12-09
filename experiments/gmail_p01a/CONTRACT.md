# Contrat d'extraction synthétique v1
[Français](CONTRACT.md) | [English](CONTRACT.en.md)

Identifiant figé avant l'extracteur : **gpb-synth-mboxrd/1**. Expérience P0.1a uniquement,
sans affirmation sur Google Takeout réel. La preuve attendue est l'égalité avec les EML
construits avant leur encodage MBOX, pas une resérialisation MIME.

## Grammaire et transformations

- Une source est la concaténation d'au moins une entrée, sans préambule.
- Chaque enveloppe est exactement `From fixture@example.invalid Sat Jan 01 00:00:00 2022`
  suivie de LF. Toute ligne physique commençant par `From ` délimite une entrée candidate ;
  une autre enveloppe est une anomalie, jamais une extension implicite du dialecte.
- L'EML possède au moins un en-tête `nom: valeur`, des continuations éventuelles commençant
  par espace/tabulation, une ligne vide séparant les en-têtes du corps et une fin de ligne
  finale. Noms d'en-têtes ASCII imprimables hors deux-points ; valeurs brutes conservées.
- Un EML utilise exclusivement LF ou exclusivement CRLF. Deux entrées peuvent choisir des
  styles différents. Pas de CR isolé. Les valeurs UTF-8 sont admises sans normalisation.
- Pour le transport mboxrd, chaque ligne EML commençant par zéro ou plusieurs `>` puis
  `From ` reçoit exactement un `>` supplémentaire. L'extraction retire exactement un `>`
  à chaque ligne correspondant à `^>+From `. Ni les autres lignes ni leurs fins ne changent.
- Après l'EML encodé, un unique LF supplémentaire sépare les entrées, y compris à EOF.
  L'extraction retire exactement ce dernier LF, jamais toutes les lignes vides finales.
- Limites du spike : source 32 Mio, entrée encodée 8 Mio, ligne physique 64 Kio,
  en-têtes 64 Kio. Dépassement = état incomplet/erreur localisée ; jamais troncature acceptée.
  Le grand message individuel et les grands corpus appartiennent à P0.1b.

## Anomalies et indéterminations

Une enveloppe non conforme, un préambule, un séparateur final absent, des en-têtes invalides,
des fins de ligne mélangées ou une limite dépassée sont des anomalies lorsqu'ils sont
observables selon cette grammaire. Chaque entrée candidate garde son rang (base 1), les
offsets source (base 0, fin exclusive), son enveloppe brute et ses codes d'anomalie. Une
entrée invalide n'a pas de blob promu complet ; ses octets restent dans la source conservée.

Un corps coupé après une ligne complète et remplacé par un séparateur valide peut être
indiscernable d'un message plus court. Une ligne `From ` non échappée ressemblant à une
enveloppe peut être indiscernable d'une frontière. Un LF final d'un corps vide peut aussi
masquer l'absence du séparateur. Sans longueur/hash externe de référence, aucune détection
universelle n'est revendiquée. Le spike ne valide pas toute la grammaire MIME, les signatures,
le charset déclaré ou la sémantique de `X-Gmail-Labels`. Ces octets sont conservés sans fusion
ni interprétation destructive. Un état complet ne signifie que conformité à ce contrat borné.

## Conservation et identité

La source est copiée dans un dossier privé hors dépôt, par blocs. Empreinte SHA-256 et taille
avant copie, pendant copie, par relecture de l'entrée après copie et par relecture de la copie
doivent concorder. Identité inode/device, taille, mtime_ns et ctime_ns du descripteur et du
chemin sont comparées avant/après ; une dernière relecture de l'entrée après extraction est
exigée avant commit. Tout désaccord interdit le succès. Pas de garantie face à un écrivain
hostile capable de modifier puis rétablir les octets entre deux observations ; accès exclusif
de l'opérateur supposé. La copie stabilisée est la seule entrée de l'extracteur.

Un blob est identifié par SHA-256 exact de l'EML. Une occurrence est identifiée par
`(sha256 source, rang)` ; mêmes octets à deux rangs = deux occurrences, un blob. Bornes
conservées : début d'enveloppe, début de contenu, début du séparateur et fin de l'entrée.
Les métadonnées sont un catalogue SQLite expérimental `user_version=1`, sans schéma Photos.
L'existence d'un objet ne suffit pas : taille/hash sont contrôlés avant réutilisation.
Installation exclusive, sans écrasement silencieux. Pas de fusion par Message-ID/labels.

Fichiers `0600`, dossiers `0700`, testés effectivement sur Linux. Source et objets finalisés
ne sont jamais supprimés par le spike. Les temporaires non promus sont nettoyés. L'erreur ou
des anomalies peuvent laisser une source et des blobs conservés, sans prétendre à une
transaction commune disque/SQLite. Pas de reprise, restauration, garantie de coupure électrique
ou manifeste P0.1b. Aucun réseau ni CLI ; seuls des appels Python par les tests sont exposés.

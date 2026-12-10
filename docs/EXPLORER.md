# GPB Explorer - première livraison intégrée (lot A)

Base : `51a365a409c8cdfb386153a5c53d479ce1aef4b9`. Conception : GPB v1.2.

## Lancer

Depuis un environnement GPB déjà installé (Linux / WSL) :

```bash
uv run --no-sync gpb explorer \
  --gmail-archive "$HOME/gpb-gmail-archive" \
  --photos-library /chemin/vers/bibliotheque-photos
```

La bibliothèque Photos peut être omise si `GPB_LIBRARY` ou la découverte habituelle GPB
la désigne. Si aucune bibliothèque Photos n'est configurée, Gmail seul fonctionne ; on peut
ajouter la racine Photos au prochain lancement. L'index initial lit les fichiers locaux et
peut prendre du temps. L'URL imprimée est privée et valable pour ce processus ; l'ouvrir
sur la même machine (127.0.0.1). Ne pas la partager, ne pas exposer le port sur le réseau.
Le port par défaut est 8782. Ctrl+C arrête le service. Aucun accès Google n'est réalisé.

Le dossier privé par défaut est `~/.local/share/gpb/explorer`. Il contient `index.sqlite3`
(reconstructible), `organisation.sqlite3` (durable), `roots.json` et les miniatures.
Utiliser `--state-dir` pour une autre paire d'archives. On ne mélange jamais deux racines
ou deux comptes Gmail dans un même état. Il faut sauvegarder `organisation.sqlite3`
et `roots.json` indépendamment : ils ne font pas partie des archives historiques.
Ne pas mettre ce dossier dans le dépôt Git, dans une archive ou sur un emplacement public.
Il n'est pas chiffré par Explorer. La protection au repos dépend du système.

## Fonctions

- Gmail : liste des dernières versions par identité Gmail ; versions antérieures et
  conversations consultables ; catégories et libellés système ; IDs personnalisés non résolus ;
  sujet, corps, expéditeur, destinataires et noms de pièces jointes recherchables.
  HTML réduit à une liste d'éléments de mise en forme inertes ; aucun lien, image distante,
  script ou CSS de message n'est rendu. Les parties binaires simples sont téléchargeables,
  l'EML d'origine reste disponible, les cas MIME imbriqués sont signalés.
- Photos : catalogue Takeout, miniatures à la demande si FFmpeg est disponible, image/vidéo/audio
  selon formats supportés par le navigateur, Range HTTP, export d'originaux et sidecars.
  Les éléments Picker sont volontairement exclus de la galerie généraliste, conformément au
  périmètre v1.2. Les données de capture, description, dimensions et durée sont celles disponibles
  dans le catalogue et les sidecars. Pas d'enrichissement EXIF exhaustif à ce stade.
- Deux domaines : favoris, tags (albums personnels pour Photos), état lu/non lu local Gmail,
  tri, pagination, sélection ZIP sur une page, historique des opérations Takeout, stockage et
  export des éléments volumineux. Les organisations locales survivent à la reconstruction de l'index.
- Les originaux ne sont ni déplacés ni transformés. Les téléchargements EML et les exports
  d'originaux Photos vérifient leur SHA-256. L'aperçu Photos utilise une empreinte stat du fichier
  pour détecter les changements depuis l'indexation ; ce n'est pas un contrôle SHA complet.
  Les exports ZIP comportent un manifeste d'éléments et les hashes des sidecars inclus.

## Recherche

Tous les termes libres sont combinés par AND ; les guillemets groupent une expression.
La recherche est tokenisée par FTS5 unicode61 avec insensibilité aux accents ; ce n'est
pas la syntaxe Gmail complète ni une recherche par sous-chaîne arbitraire. Les opérateurs
inconnus sont refusés. Les tailles utilisent des unités décimales (5M = 5 000 000 octets).
Dates au format AAAA-MM-JJ (before exclusif, after inclusif, référence UTC pour Gmail).

Gmail : `facture guitare`, `from:amazon has:attachment larger:5M`,
`category:promotions`, `subject:"confirmation de commande"`, `label:INBOX`,
`before:2025-01-01`, `version:all`, `is:unread` (état local).

Photos : `vacances type:video larger:20M`, `format:jpg`, `album:Vacances` (tag local),
`minwidth:1920`, `minheight:1080`, `duration:30` (secondes), `date:unknown`.
La recherche de géolocalisation exploite les valeurs de sidecar disponibles, pas un géocodage externe.

## Sécurité et cohérence

Les fichiers dérivés sont hors des racines sources. Snapshot SQLite en lecture seule,
respect du verrou Gmail et import/reconcile Photos, pas de lecture immutable à chaud.
En cas de verrou ou d'échec, la dernière génération publiée reste accessible. L'index
peut être reconstruit avec la maintenance « Reconstruire intégralement » ou `--rebuild`. Ne pas exécuter de mutation
Photos non coopérative (Picker, rebuild ou modification manuelle des fichiers) pendant une
indexation : le protocole de verrouillage unifié relève encore du lot B. Les fichiers
originaux sont ouverts sans symlinks, sous les racines configurées. Le serveur HTTP est
réservé au loopback, URL de session aléatoire, validation Host/Origin et CSP restrictive ;
pas de télémétrie, de requêtes externes ni d'action distante. Processus hostiles du même UID
hors modèle de menace. FFmpeg est facultatif, lancé sans shell, protocoles limités, timeout,
formats explicites, cache plafonné ; ce n'est pas une sandbox complète de décodeurs.

## Limites / critères non encore qualifiés

Ce patch est une première implémentation utilisable des deux Explorers, **pas GPB V1**
ni clôture intégrale du lot A. Il n'ajoute pas les opérations d'acquisition en UI ni les
migrations du lot B. Les albums historiques manquants ne sont pas inventés. Le dictionnaire
Gmail des libellés personnalisés n'est pas encore récupéré. Sélection ZIP sur une page (50
éléments, plafond 512 Mio d'originaux) ; sélection inter-pages et export des très grands lots
à compléter. Pas de preuve de couverture distante, de restauration ou de purge. Les seuils
v1.2 de performances, la lecture de tous codecs et le rendu Windows/WSL restent à qualifier.
L'actualisation reconstruit l'index ; aucune réacquisition réseau, mais pas de réindexation
incrémentale optimisée pour l'instant. Le volume FTS et des caches doit être mesuré sur corpus
réaliste. Un état indexé n'est jamais présenté comme une preuve de sauvegarde intégrale.

## Analyse interactive du stockage

La page Stockage regroupe les dernières versions Gmail par adresse d’expéditeur,
année, catégorie ou présence de pièces jointes détectées. Les catégories ambiguës
ou inconnues sont isolées ; les groupes constituent une partition, pas une somme
de libellés qui se recouvrent. Les 30 plus gros groupes et le reste sont comptés.
Chaque groupe ouvre une recherche exacte triée par taille. Les alias et parties
locales différentes ne sont pas fusionnés ; seul le domaine est normalisé.
Le volume d’un groupe est celui des EML, non celui des pièces jointes seules.
Les volumes de toutes les versions et des contenus uniques restent distincts.
Les années Photos sont également cliquables. Une archive non configurée est
distinguée d’une archive vide. Aucun accès Google ni changement de schéma
d’index n’est nécessaire pour ces fonctions.

## Recherche par correspondant

- `from:adresse@exemple.fr` et `to:adresse@exemple.fr` recherchent une adresse
  exacte dans les en-têtes indexés (To/Cc/Bcc pour les destinataires).
- `with:adresse@exemple.fr` combine expéditeur et destinataires (OU), y compris
  les messages de groupe ; cela ne prouve pas une conversation privée entre deux personnes.
- `sender:adresse@exemple.fr` correspond exactement au groupe d'expéditeur Stockage.
  Les anciens liens `senderkey:` restent valides ; les en-têtes ambigus gardent cette clé.
- `from:amazon` reste une recherche textuelle ; une adresse sans opérateur reste
  une recherche textuelle globale. Domaine insensible à la casse, partie locale préservée,
  aucun regroupement implicite des alias ou des suffixes +tag. Les adresses inhabituelles
  non prises en charge ne sont pas assimilées à une autre adresse.
- Formulaire de correspondant dans Gmail ; liens vers les échanges depuis les en-têtes simples.
  Le filtre est combinable avec la recherche courante. Aucun accès Google ni réindexation.

## Noms des libellés Gmail

Arrêter Explorer puis lancer `gpb gmail labels --archive /chemin/archive` (ajouter
`--state-dir` si nécessaire). Requêtes GET profile et labels uniquement, avec la
portée OAuth readonly existante. Aucune acquisition de message. Le fichier privé
`gmail-labels.json` dans le dossier Explorer est lié au compte et conservé avec
`organisation.sqlite3` lors des sauvegardes. Le nom affiché est le dernier nom
observé, pas nécessairement celui du jour de l'acquisition du mail. Les libellés
non retournés gardent leur dernier nom connu ; les IDs jamais résolus restent
visibles. Aucun appel Google depuis le serveur web ; relancer Explorer sans
`--refresh`. Les filtres continuent à utiliser les IDs, pas les noms modifiables.

## Explorer UX : espace Gmail et sélection multi-page

La vue Gmail utilise trois panneaux, avec navigation par arborescence de libellés,
liste paginée et lecteur HTML neutralisé. Sur petit écran, les panneaux passent en
colonnes empilées. L'ancienne vue tableau reste accessible via `?view=table`.
Les filtres avancés ajoutent des opérateurs à la recherche existante (AND),
sans écriture ni accès Google. La vue Correspondants regroupe les adresses exactes
observées dans From, To, Cc et Bcc ; elle exclut le compte propre si connu mais
ne déduit ni alias ni identité de personne. Le cache mémoire est lié à la génération
de l'index. Le même EML peut contribuer à plusieurs correspondants ; ces volumes
ne sont pas additifs et ne prédisent pas le quota Google.

La sélection Gmail est une liste d'identifiants de versions figés, en mémoire,
commune aux onglets d'une même instance et effacée à la fermeture du serveur.
Ouvrir un message ou changer de page enregistre les cases cochées de la page.
Avant de changer de filtre ou de section, enregistrer explicitement la page.
« Remplacer par les N résultats » remplace la sélection par les résultats du filtre
au moment de la soumission (maximum 50 000), indépendamment des pages affichées.
Les exports portent sur la sélection enregistrée, et non les cases non enregistrées.
Les ZIP sont découpés en lots de 500 messages et 512 Mio d'EML au maximum ; les noms
indiquent la révision de sélection et le numéro du lot. Chaque ZIP contient un
manifeste avec identifiants, tailles et SHA-256 ; les originaux sont vérifiés.
Tous les lots restent disponibles, sans marquage automatique d'export réussi.
La limite 512 Mio concerne les EML, pas les quelques octets d'enveloppe ZIP.
Un changement de génération d'index invalide la sélection ; un changement depuis
un autre onglet exige une actualisation. Aucun retargeting silencieux. Pendant une
publication ou un export, la lecture reste disponible et la sélection est gelée.
La sélection n'est ni une preuve de couverture ni une autorisation de suppression.

La configuration d'affichage persistante, les raccourcis clavier, le suivi des lots
ZIP téléchargés et la sélection multi-page Photos ne sont pas inclus dans cette
livraison. Aucun changement de schéma SQLite, du périmètre OAuth, de la CSP ou
 des originaux. Les données existantes sont réutilisées sans réindexation imposée.

## Modification des filtres graphiques

Les champs renseignés remplacent les critères graphiques du même type (adresse
exacte, dates, taille). Les filtres textuels partiels, comme `from:amazon`,
restent indépendants. Les champs vides conservent les critères existants ; les
croix permettent de retirer chaque terme de la recherche. Les tailles entières
sont exprimées en octets, Ko, Mo ou Go décimaux. Décochez Pièces jointes pour
retirer ce critère. La recherche manuelle conserve sa logique AND.

La politique Referrer-Policy est same-origin : les formulaires locaux conservent
un Origin valide sans communiquer le référent aux sites externes. Le contrôle
strict de Host, Origin, du jeton et de Sec-Fetch-Site reste inchangé.
## Gestionnaire de pièces jointes

Après l'installation de cette évolution, arrêter Explorer et le relancer une fois
avec `--rebuild` (ou utiliser Reconstruire intégralement). L'index dérivé est enrichi
sans toucher aux EML ni aux archives Photos, sans requête Google et sans conserver
les binaires décodés sur disque. La génération précédente est conservée en cas
d'échec de reconstruction. Avant cette reconstruction, le gestionnaire affiche
une demande d'actualisation.

La section **Pièces jointes** permet de filtrer par famille, extension exacte
(insensible à la casse), MIME déclaré, sous-chaîne du nom, adresse exacte du
correspondant, dates et taille décodée minimale (Ko décimaux). La famille repose
sur le MIME déclaré (audio/image/vidéo) et, en complément, sur les extensions
et une liste de types connus : ce n'est pas une identification forensique du
format. Les icônes sont présentes dans le lecteur et la messagerie à trois panneaux.
Les opérateurs Gmail `attachment:audio` et `filename:mp3` portent sur une même
pièce jointe ; `larger:5M` reste la taille de l'EML, pas celle du fichier.
Le lien Pièces jointes de cette recherche conserve les termes, libellés, tags et
favoris Gmail. Les critères de pièce jointe y restent appliqués au fichier lui-même.
La vue fichiers ne couvre que les dernières versions indexées, même si la recherche
Gmail comprend `version:all`. Les anciennes versions restent consultables en EML.

**Tout télécharger (ZIP)** exporte les pièces jointes correspondant aux filtres,
toutes pages confondues. Au-delà de 500 fichiers ou 512 Mio de données décodées,
les ZIP sont découpés en lots à télécharger individuellement. Les noms de ZIP et
les entrées sont numérotés ; les noms sont assainis, l'extension est préservée,
et le manifeste restitue les noms d'origine et références EML. Les SHA-256 des
EML et des données décodées exportées sont vérifiés avant l'envoi du ZIP.
Le filtre Fichiers uniques regroupe par SHA-256 et conserve les occurrences
indexées dans le manifeste ; le représentant exporté est vérifié à l'export,
les autres occurrences sont des références à l'index, pas une nouvelle vérification.
Le POST exige toujours une origine locale exacte. La génération et l'empreinte
de la sélection sont vérifiées : un résultat changé est refusé.

Les aperçus sont réservés aux types MIME audio, image et vidéo explicitement
autorisés ; pas d'aperçu HTML, PDF ou SVG actif. Le navigateur choisit le décodeur ;
les formats non supportés restent téléchargeables. Les volumes affichés sont
les tailles des fichiers décodés, pas le quota Google ni les octets libérables.
Les limitations du parseur MIME existant restent applicables : pièces jointes
multipart imbriquées non extraites, avertissements, bornes EML et nombre de parties.
Une recherche peut compter jusqu'à 100 000 occurrences ; au-delà, affiner les filtres.
Aucun export n'autorise à lui seul la suppression de données distantes.

## Pièces jointes : finition UX A4

Pagination explicite (50/100/250/500), première/précédente/suivante/dernière page,
tri, tableau élargi et actions SVG accessibles. Le panier des pièces jointes est
distinct du panier Gmail et limité à 50 000 éléments. Il est lié à une recherche
exacte et une génération d'index. Navigation, tri, changement de pagination et
Exporter enregistrent les cases courantes ; cliquer Enregistrer avant de modifier
les filtres ou de quitter la section. Une sélection d'une autre recherche reste
conservée mais ne peut pas être exportée comme la sélection de la nouvelle
recherche. Vider explicitement le panier pour en créer un autre.

La fenêtre d'export distingue sélection enregistrée, page courante et tous les
résultats. Les limites 500 fichiers/512 Mio et le manifeste obligatoire restent
identiques. Les lots sont calculés séparément du nombre de pages. Un changement
de panier ou d'index invalide une demande de ZIP de sélection obsolète. La case
Fichiers uniques reste un filtre de recherche ; le choix de classement des ZIP
par dossiers n'est pas ajouté dans cette livraison.

Aperçu en boîte de dialogue native : fermeture par Échap ou bouton, retrait
des médias à la fermeture. Le JS statique est autorisé par son hash CSP exact ;
les protections de session, Host, Origin et same-origin restent inchangées.
Aucune nouvelle dépendance, aucun changement de schéma, aucun --refresh requis.
## Rendu HTML et audit des extensions

`preferences.toml` dans le dossier d'état Explorer (par défaut `~/.local/share/gpb/explorer/`) :

```toml
accept_html_render = true
```

La valeur par défaut est `true` si le fichier ou la clé est absent. Redémarrer Explorer après
modification. Le mode HTML conserve un ensemble fermé de balises et d'attributs de présentation
(couleurs, alignements, tableaux, tailles de police bornées). Les scripts, formulaires, liens
actifs, images et CSS externes restent bloqués. Ce n'est pas un rendu HTML brut ni un moteur CSS
complet ; les images CID ne sont pas incluses. `false` préfère la partie texte MIME, ou le texte
extrait de HTML si elle manque. La recherche et les originaux ne sont pas modifiés par ce réglage.

La famille Code source couvre les extensions courantes de C/C++, Python, Rust, Java, Shell, etc.
Après installation, reconstruire une fois l'index (`--rebuild`) pour reclasser les pièces jointes
existantes. Les fichiers de code ne sont jamais exécutés ni ouverts comme HTML.

Audit agrégé hors ligne, toutes versions indexées et dernières versions distinguées :

```bash
uv run --no-sync python -m gphotos_backup.explorer_audit
uv run --no-sync python -m gphotos_backup.explorer_audit --json
```

Le rapport inclut les occurrences, les SHA-256 distincts par extension, les tailles décodées,
les MIME déclarés et les avertissements d'indexation. Aucun nom de fichier ou correspondant.
Le groupe sans extension inclut les extensions non reconnues par la normalisation existante.
Les parties MIME imbriquées non indexées ne sont pas inventoriées. La somme des uniques par
extension n'est pas un total global dédupliqué. Aucun accès Google ni écriture de l'index.

## Lecteur : HTML / texte et aperçu des pièces jointes

Le réglage `accept_html_render` de `preferences.toml` choisit l'affichage initial.
Les radios HTML / Texte brut changent immédiatement le rendu du message, sans
requête supplémentaire ; le choix est mémorisé pour l'onglet et la session
courante lorsque `sessionStorage` est disponible. Un nouveau serveur utilise le
réglage par défaut. Les deux représentations sont produites par une seule analyse
MIME. Le HTML demeure filtré ; aucune ressource externe ni script du mail n'est
exécuté. Le script fixe de GPB est toujours autorisé par son empreinte CSP.

La vue mail (détail et trois panneaux) utilise le même aperçu en modale que la
section Pièces jointes pour les MIME audio, vidéo et image autorisés. La fermeture
libère le média. L'intégrité est vérifiée par le même endpoint local existant.
Les autres formats restent téléchargeables, sans rendu HTML ou PDF arbitraire.
Aucun changement d'index, d'archive ou d'accès Google.

## Reclassification locale

Explorer arrêté, `uv run --no-sync python -m gphotos_backup.explorer_reclassify --dry-run`
affiche les changements prévus. Sans `--dry-run`, le module prend le verrou Explorer,
reclasse les extensions/MIME existants dans une copie SQLite privée, vérifie les
comptages et `quick_check`, puis publie atomiquement. Aucun EML lu, aucun appel
Google, pas de changement de la date d’indexation, de l’organisation locale ni des
octets des pièces jointes. Un espace temporaire de l’ordre de la taille de l’index
est nécessaire. Le module refuse un index non compatible, désynchronisé ou occupé.
L’indexation incrémentale reste une évolution distincte.

## GPB-INDEX-P01 : actualisation incrémentale Gmail

Après une acquisition Gmail locale, arrêter Explorer et lancer :

```bash
uv run --no-sync python -m gphotos_backup.explorer_incremental --dry-run
uv run --no-sync python -m gphotos_backup.explorer_incremental
```

L'option `--state-dir` désigne un autre état Explorer déjà initialisé. Les racines
sont relues depuis `roots.json` et contrôlées contre l'index et leurs identités
sur disque. Aucune requête Google, acquisition ou modification d'EML. Cette
commande exige le verrou exclusif de l'état Explorer ; elle utilise le snapshot
SQLite coopératif existant du catalogue Gmail. Dans un état mixte, les tables
Photos restent inchangées. Depuis P02, le bouton Actualiser et `--refresh` intègrent cette commande.

Le calcul inspecte les métadonnées de toutes les versions et observations du
catalogue local. Une version est identifiée par la paire message Gmail / SHA-256
EML, avec le même classement des observations que la reconstruction complète.
Les nouvelles versions utilisent le même parseur, contrôle de hash, insertion
FTS et extraction de pièces jointes que la reconstruction. Pour les anciennes
versions, les rowid FTS et métadonnées MIME sont conservés ; date, fil, libellés,
avertissement d'absence de libellés, état dernière version et observation sont
actualisés depuis le catalogue. Une version antérieure redevenue la plus récente
n'est pas réanalysée. Les changements de classification restent traités par
`explorer_reclassify`. L'indexation incrémentale n'est pas une vérification des
EML déjà indexés : elle suppose les objets immuables et un index antérieur sain.

Un catalogue incompatible, incomplet, un changement de compte, une version
retirée, un EML ancien signalé non indexé ou une classification obsolète font
échouer l'opération sans publication. Pour les cas nécessitant une reconstruction,
utiliser `--rebuild` après avoir diagnostiqué l'archive ; aucune reconstruction
coûteuse ni suppression de ligne n'est déclenchée implicitement. Une erreur de
lecture/hash d'un nouvel EML annule la publication.

Le contrat logique Gmail est marqué dans `info.mail_index_contract` (valeur `1`)
lors d'une reconstruction ou d'une publication incrémentale. L'index non versionné
issu du lot A peut être adopté si son schéma SQLite correspond exactement au
schéma courant et sa classification est à jour ; aucune preuve rétroactive de
son contenu n'est créée. Un changement incompatible futur du parseur ou de la
projection doit changer ce contrat. Les contrats inconnus sont refusés.

En absence de changements : aucune copie de l'index et aucun EML lu ; le fichier
existant reste identique octet pour octet. `--dry-run` ne lit pas d'EML et ne
publie rien. En cas de changements : copie SQLite privée, transaction, contrôle
`quick_check` et comptages, fsync puis remplacement atomique. Les données
organisationnelles (tags/favoris), les préférences et le cache de libellés ne sont
pas modifiés. Le champ `indexed_at` indique la publication de la génération,
pas une actualisation des Photos ou une preuve de couverture distante.

Le rapport JSON détaille `new_versions`, `reused_versions`, `metadata_changed`,
`eml_reads`, les durées des phases et le statut `dry_run`, `unchanged` ou
`published`. Le nombre de lectures correspond aux nouvelles versions traitées
avec succès ; il n'inclut pas les lectures SQLite. Le scan de catalogue reste
proportionnel à son volume (y compris les observations historiques), et la
publication à la taille de l'index. Le coût MIME dépend de la taille des nouveaux
EML. Les timings sur corpus synthétique ne prédisent pas tous les corpus réels.
Cette optimisation ne change ni l'acquisition Gmail, ni la couverture distante,
ni les exigences de vérification/restauration avant suppression.

## GPB-INDEX-P02 : actualisation intégrée

Dans l'accueil Explorer, **Actualiser Gmail (incrémental)** utilise P01 sous le verrou
exclusif déjà détenu par le serveur. Le traitement local reste en arrière-plan ;
le lien Relire l'état affiche les compteurs (nouvelles versions, métadonnées,
versions réutilisées, EML lus et durée). L'ancienne génération reste consultable.
Aucun autre traitement d'index ou export protégé ne peut prendre simultanément le
verrou de rafraîchissement. À l'arrêt, le serveur attend le traitement déjà engagé
avant de libérer son verrou de processus. Une reconstruction complète demande une
confirmation explicite dans Maintenance.

**Changement de sémantique à partir de P02** (remplace les instructions P01 et
les anciennes mentions de `--refresh` pour une reconstruction Gmail) :

- Démarrage normal : réutilise l'index publié ; construction si absent ou nouvelle racine.
- `gpb explorer --refresh` : incrémental Gmail, sans appel Google ni relecture des EML
  inchangés. Dans un état mixte, les Photos ne sont pas actualisées. En Photos seul,
  Actualiser et `--refresh` effectuent toujours une reconstruction, annoncée comme telle.
- `gpb explorer --rebuild` : reconstruction complète des sources configurées.
- Les options sont mutuellement exclusives. En cas d'échec de compatibilité ou
  de racines modifiées avec `--refresh`, aucune bascule implicite vers le rebuild.
  Diagnostiquer hors serveur avec `explorer_incremental --dry-run` ; utiliser
  `--rebuild` si une reconstruction est justifiée.

Le statut détaillé est en mémoire pour l'instance courante. P01 hors serveur et
la reclassification conservent leurs commandes et leurs verrous. L'actualisation
incrémentale ne constitue toujours pas une vérification d'intégrité des EML déjà
indexés. L'indexation incrémentale Photos et l'acquisition distante sont hors scope.

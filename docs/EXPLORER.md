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
peut être reconstruit avec le bouton Actualiser ou `--refresh`. Ne pas exécuter de mutation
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

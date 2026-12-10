# GMAIL-P0.2 — OAuth local en lecture seule

[Français](GMAIL_P02_OAUTH.md) | [English](GMAIL_P02_OAUTH.en.md)

## Périmètre et état

P0.2 ajoute uniquement `gpb gmail login/status/check/logout`, sans bibliothèque Photos
initialisée. Aucun message, thread ou label n'est lu, importé, téléchargé ou modifié.
Les expériences MBOX P0.1, Photos, les modèles métier, dépendances, lock et CI restent
inchangés. Aucun OAuth réel ni accès Gmail n'a été exécuté par l'agent.
La configuration Cloud réalisée par l'opérateur ne vaut pas autorisation Gmail.
Le smoke test réel reste **NOT RUN**, à effectuer par l'opérateur après revue.

## Installation locale par l'opérateur

Fonctionnement pris en charge : Linux, notamment WSL, processus CLI dans son thread
principal. Les primitives utilisées sont `dir_fd`, `O_NOFOLLOW`, `flock` et `SIGALRM`.
Gmail refuse les autres plateformes ; les commandes Photos restent indépendantes.

Le chemin par défaut est `~/.config/gpb/gmail/`. Si `XDG_CONFIG_HOME` est défini, il
doit être absolu et non vide ; le chemin devient `$XDG_CONFIG_HOME/gpb/gmail/`.
Il est indépendant de `GPB_LIBRARY` et des fichiers OAuth Photos.

L'opérateur prépare son client Google Cloud personnel de type **Desktop**, active
l'API Gmail, puis installe `client_secret.json` dans ce répertoire. GPB lit ce fichier
sans le modifier. Il refuse un client Web, OOB et les endpoints non canoniques.
Les URI de redirection déclarées acceptées sont `http://localhost` ou
`http://127.0.0.1`, avec ou sans slash final ; l'exécution utilise exclusivement
`http://127.0.0.1:<port libre>/`.

`gpb/` et `gmail/` doivent être privés (0700), les fichiers sensibles
`client_secret.json`, `token.json` et `.lock` doivent être 0600 et appartenir à l'UID
courant. Les répertoires ancêtres peuvent avoir leurs permissions ordinaires.
Aucun composant du chemin ne peut être un lien symbolique. Les fichiers non
réguliers sont refusés. Les fichiers JSON lus sont limités à 65 536 caractères. Les permissions existantes ne sont jamais corrigées
silencieusement : l'opérateur doit les vérifier et les régler lui-même.

`login` peut créer les répertoires manquants en 0700 ; il ne crée jamais de client
Desktop. Le token et le verrou sont créés directement en 0600. Les écritures utilisent
un temporaire privé du même répertoire, validation, flush/fsync du fichier puis
remplacement atomique. Un échec avant remplacement conserve l'ancien token et nettoie
le temporaire. `.lock` reste sur place ; ne pas le supprimer pendant une commande.
Les écritures concurrentes entre commandes GPB sont refusées (`busy`), sans attente.
`status` ne crée aucun fichier et peut lire l'ancienne ou la nouvelle version atomique.

## Commandes

```sh
gpb gmail login
gpb gmail login --no-browser
gpb gmail status --json
gpb gmail check --json
gpb gmail logout --json
```

`login` constitue la demande interactive explicite de consentement. Il utilise
`InstalledAppFlow`, PKCE S256 et la vérification de `state` d'OAuthlib. Il demande
`access_type=offline`, désactive les grants incrémentaux (`include_granted_scopes=false`)
et n'ajoute pas `prompt=consent`. Aucun nouvel essai silencieux ne force le consentement.
Un token d'accès localement valide, une échéance et un refresh token non vide sont
obligatoires avant sauvegarde. La présence du refresh token n'est pas une garantie
contre son invalidation distante ; sa capacité de renouvellement se constate lors
d'un `check` nécessitant ce renouvellement. Si Google n'en renvoie pas, le login échoue
sans écraser l'ancien token. L'opérateur peut examiner/révoquer le grant chez Google
puis relancer explicitement `login` ; GPB ne le fait jamais automatiquement.

Sous WSL, `--no-browser` affiche l'URL confidentielle uniquement dans le terminal
opérateur. Ne pas copier cette URL, les callbacks, réponses OAuth ou tokens dans un
rapport, ticket ou commit. Cette option ne fournit aucun flux OOB ni code à recopier.
Le navigateur doit pouvoir atteindre le loopback WSL ; sinon la commande expire.
`--json` désactive les animations et l'affichage d'URL ; son association avec
`--no-browser` est refusée. `login` et `check` proposent `--progress/--no-progress`.

Le login entier est borné à 180 s par un timer Linux, y compris connexion loopback
acceptée, ouverture du navigateur et échange de code. Chaque échange HTTP a un délai
de 15 s. `check` est borné globalement à 45 s. Un timer SIGALRM déjà actif est refusé
plutôt que remplacé. Les timers et handlers sont restaurés à la sortie.

`status` ne contacte aucun serveur et ne renouvelle jamais le token. Sa sortie indique
`remote_verified=false` et l'un des états suivants :

| État | Sens local | Code de sortie |
| --- | --- | --- |
| `absent` | Aucun token ou répertoire | 0 |
| `locally_valid` | Token utilisable selon ses champs et son échéance | 0 |
| `expired_refreshable` | Renouvellement nécessaire, refresh token présent | 0 |
| `invalid` | JSON/champs invalides, refresh token absent | 1 |
| `scope_mismatch` | Scopes manquants ou supplémentaires | 1 |
| `permissions` / `unsafe_file` | Permissions/propriétaire/type refusés | 1 |

Un échec d'ouverture de chemin peut aussi être classé `invalid`. Aucun de ces états
locaux ne certifie l'authentification du compte distant.

`check` est l'autorisation explicite de contacter le réseau. Si nécessaire, il effectue
un seul renouvellement via `google-auth`, avec transport HTTPX borné, puis uniquement
`GET https://gmail.googleapis.com/gmail/v1/users/me/profile`. Les endpoints OAuth sont
fixés à Google ; aucune redirection HTTP n'est suivie et aucun retry n'est effectué.
La réponse du profil est fermée sans être interprétée ni sauvegardée. La sortie ne
contient que statut, éventuel code HTTP, catégorie d'erreur et provenance des scopes.
Aucune adresse, donnée du profil ou exception HTTP/OAuth brute n'est affichée.
Un échec produit un code de sortie non nul. Un refresh réussi peut être sauvegardé
même si le GET suivant échoue ; un refresh échoué préserve l'ancien fichier.

`logout` supprime uniquement `token.json`, de manière idempotente. Il conserve le client
Desktop, le verrou et Photos. Il **ne révoque pas** l'autorisation Google ; l'opérateur
peut la révoquer dans les paramètres de sécurité de son compte Google.

## Scopes et limites de vérification

Le seul scope demandé et accepté est exactement :

```text
https://www.googleapis.com/auth/gmail.readonly
```

Versions inspectées dans `uv.lock` : `google-auth` 2.56.2 et
`google-auth-oauthlib` 1.4.0. `Credentials.from_authorized_user_info(..., scopes=...)`
et `session.scope` ne prouvent pas les scopes accordés. GPB vérifie donc le champ
`scope` de la réponse brute par un compliance hook, avant normalisation OAuthlib.
Le refresh utilise l'API publique `Credentials.refresh` et contrôle la réponse brute
dans son transport avant mise à jour. Tout scope manquant ou supplémentaire dans
un champ présent est refusé, y compris un champ vide.

OAuth 2.0 RFC 6749 §5.1 autorise l'omission de `scope` si le grant est identique à la
requête ; §6 permet de conserver le périmètre antérieur lors du refresh. GPB accepte
ces cas, avec `scope_evidence=oauth_omitted`, explicitement une **inférence du contrat
OAuth**, pas une observation indépendante des permissions distantes. Un champ explicite
exact produit `scope_evidence=server_response`. Chaque réponse de token remplace cette
provenance, y compris lors d'un refresh omettant `scope`. Le token local conserve
séparément `requested_scopes`, `granted_scopes` et cette provenance. Un ancien fichier
qui ne possède que des scopes injectés est refusé. Aucun endpoint d'introspection ou
d'élargissement de scopes n'est ajouté. Un GET réussi ne prouve pas l'absence de droits
supplémentaires non déclarés par le serveur.

Les journaux Python sont temporairement désactivés pendant les échanges sensibles,
y compris les logs DEBUG des dépendances et les callbacks loopback. Le stderr brut des
dépendances est aussi supprimé pour empêcher les tracebacks WSGI ; la progression CLI
utilise un flux explicitement lié. Ce composant CLI
n'est pas conçu pour un hôte multithread exécutant simultanément d'autres tâches.
Il ne protège pas contre un autre processus du même UID. La résistance à une coupure
électrique et les systèmes de fichiers non Linux ne sont pas qualifiés. Un arrêt brutal
peut laisser un temporaire privé ; le nettoyage est garanti sur les exceptions gérées.

## Validation hors réseau et smoke test ultérieur

Les tests P0.2 utilisent HOME/XDG temporaires, réseau interdit, transports HTTP simulés,
faux navigateur et serveur loopback simulé. Ils exercent aussi le véritable
`InstalledAppFlow`/OAuthlib pour PKCE, state, refus et redirections. Les sentinelles
privées sont exclues de stdout/stderr et des logs. La campagne A12 reste manuelle ;
son skip est attendu dans la campagne expérimentale ordinaire.

Commandes de validation (résultats effectifs dans le rapport de livraison) :

```sh
uv sync --locked --dev
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
MYPYPATH=src uv run --no-sync mypy --explicit-package-bases src experiments/gmail_p01a
uv run --no-sync python -m pytest tests -rs
uv run --no-sync python -m pytest experiments/gmail_p01a -rs
uv build
uv run --no-sync gpb gmail --help
git diff --check
git status --short
```

Après revue uniquement, l'opérateur exécute `gpb gmail login` (ou `--no-browser`),
contrôle les permissions Gmail en lecture seule à l'écran Google, puis
`gpb gmail status --json` et `gpb gmail check --json`. Vérifier une sortie locale
sans affirmation distante, puis `ok` avec HTTP 200 pour le check. Ne conserver dans
le compte rendu que les statuts, codes HTTP et catégories, jamais d'URL ou de secret.
Un check immédiat ne force pas l'expiration ; il peut donc ne pas tester le refresh.
Pour le vérifier réellement, attendre l'expiration puis relancer explicitement check.
Tester ensuite `logout` deux fois et `status` (`absent`), si la suppression locale est
souhaitée. Cette procédure ne qualifie ni Takeout réel ni P0.3.

Références : [Desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app),
[scopes Gmail](https://developers.google.com/workspace/gmail/api/auth/scopes),
[users.getProfile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile),
[RFC 6749 §5.1](https://www.rfc-editor.org/rfc/rfc6749#section-5.1) et
[§6](https://www.rfc-editor.org/rfc/rfc6749#section-6).

# Mafoa AI

Application web **interne** de Mafoa Management (top management uniquement) pour accélérer le
traitement des concours publics et des recrutements privés : éligibilité, lecture des pièces,
scoring, listes et journal d'audit. L'IA classe, justifie et signale ; **toute décision reste
humaine** et chaque action est tracée.

Le brief complet du projet est dans [`CLAUDE.md`](CLAUDE.md).

## État actuel (bootstrap)

| Élément | État |
|---|---|
| Projet Django 5.2, settings `dev` / `test` / `prod`, ruff, pytest | ✅ |
| Docker compose : app, PostgreSQL 16 (+ pgvector), Redis, worker et beat Celery | ✅ |
| Déploiement préparé (image `prod`, Caddy HTTPS, sauvegardes chiffrées, workflow GHCR + SSH inactif par défaut) — [`docs/deploiement.md`](docs/deploiement.md) (KAN-23) | ✅ (rien de déployé) |
| Comptes : pas d'inscription publique, invitation par un admin, TOTP obligatoire, rôles `admin` et `direction` | ✅ |
| Modèles du §4 (concours, postes, offres, candidats, candidatures, pièces, extractions, grilles, scores, anomalies, décisions, audit) + admin | ✅ |
| `SiteSource` + `FixtureSource` (2 concours, 10 postes, 2 offres, 52 candidats, 200 pièces PDF fictives) | ✅ |
| Moteur d'éligibilité déterministe (niveau d'études, spécialité, expérience) + tests | ✅ |
| Journal d'audit en ajout seul (modèle + admin + trigger PostgreSQL) | ✅ |
| Wrapper IA (sortie Pydantic, pseudonymisation, traçabilité), simulé dans les tests | ✅ |
| Lecture des pièces par l'IA (CV, diplômes, attestations, dossiers combinés) et éligibilité sur pièces (KAN-41) | ✅ |
| Exports Excel des candidatures (KAN-37), listes officielles PDF/Excel et courriers aux candidats (KAN-49) | ✅ |
| Écrans métier (concours, fiche candidature, grilles, exports) | ⏳ prochaines étapes |
| Réception des webhooks signés du site, rattrapage toutes les 15 min et complète quotidienne (KAN-28) | ✅ (côté application ; webhooks à ajouter au site) |
| `DatabaseSource` (lecture seule, vues `mafoa_ro`) + lecture des pièces Spaces, testées sur une base du site **simulée** (KAN-26, KAN-27) | ✅ (à brancher à l'ouverture de l'accès) |
| `ApiSource` | ⏳ en attente des accès au site |

## Installation

### Avec Docker (recommandé)

Prérequis : Docker et Docker Compose.

```bash
cp .env.example .env
```

Renseignez au minimum `DJANGO_SECRET_KEY` dans `.env` :

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

Puis lancez la stack. Les migrations sont appliquées automatiquement au démarrage de `web` :

```bash
docker compose up --build
```

L'application est disponible sur <http://localhost:8000>.

Créez le premier administrateur :

```bash
docker compose exec web python manage.py createsuperuser
```

Chargez les données fictives et calculez l'éligibilité :

```bash
docker compose exec web python manage.py sync_site --evaluate
```

Lancez les tests :

```bash
docker compose exec web pytest
```

### Sans Docker

Prérequis : Python 3.12+, [uv](https://docs.astral.sh/uv/), PostgreSQL 16 et Redis, ainsi que
les bibliothèques système de WeasyPrint pour les PDF (Debian / Ubuntu :
`apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0` ; macOS : `brew install pango`).

```bash
cp .env.example .env
```

```bash
uv sync
```

```bash
uv run python manage.py migrate
```

```bash
uv run python manage.py runserver
```

Dans un second terminal, le worker Celery :

```bash
uv run celery -A config worker --loglevel=info
```

Et, pour les tâches planifiées, Celery beat (une seule instance) :

```bash
uv run celery -A config beat --loglevel=info
```

## Première connexion

1. Connectez-vous avec le compte créé par `createsuperuser`.
2. Activez la double authentification. En production, elle est toujours exigée avant toute autre
   page. En local, elle est facultative par défaut (`MFA_REQUIRED=false` dans `.env`) : mettez
   `MFA_REQUIRED=true` pour retrouver le comportement de production.
   Scannez le QR code avec une application TOTP (Google Authenticator, Microsoft Authenticator,
   1Password…). Conservez les codes de récupération.
3. Pour inviter un associé ou un directeur : **Administration → Invitations → Ajouter**. Le lien
   d'invitation (valable 72 h, usage unique) s'affiche après l'enregistrement : transmettez-le à la
   personne invitée. Elle choisit son mot de passe, puis configure son TOTP à la première connexion.

Il n'existe aucune inscription publique. Un compte ne se supprime pas, il se désactive.

## Rôles

| Rôle | Accès |
|---|---|
| `admin` | Direction générale : tout, y compris l'administration Django, les comptes et le journal d'audit. |
| `direction` | Associés et directeurs : concours, offres, candidatures, décisions, exports. |
| `consultant`, `client` | Déclarés pour la vague 2, non attribuables. |

Les permissions sont vérifiées côté serveur (`apps/accounts/permissions.py`).

### Double authentification (KAN-18)

- **Tolérance d'horloge** : `MFA_TOTP_TOLERANCE` (variable d'environnement, 0 à 2, défaut 1)
  accepte les codes de la période de 30 s précédente et suivante. Un code déjà utilisé est
  refusé (anti-rejeu dans le cache Redis), y compris le code saisi à l'activation.
- **Activation** : QR code ou clé à copier ; le secret reste le même si la page est rechargée.
  En cas de code refusé, vérifier que la date et l'heure du téléphone sont automatiques.
- **Codes de récupération** : 10 codes à usage unique, présentés juste après l'activation
  (téléchargement, impression), puis consultables ou régénérés depuis « Sécurité » après
  nouvelle authentification. Leur utilisation est journalisée (jamais le code).
- **Téléphone perdu** : un admin ouvre la fiche de l'utilisateur dans **Administration →
  Utilisateurs** puis « Réinitialiser la double authentification » (motif obligatoire,
  journalisé ; l'utilisateur est déconnecté partout et réactive son TOTP à la connexion
  suivante). L'admin doit s'être ré-authentifié dans les 5 minutes. Un admin ne peut pas se
  réinitialiser lui-même ; s'il est le seul admin (`--acteur` : compte admin actif) :

```bash
uv run python manage.py reinitialiser_totp --email admin@example.com --acteur admin@example.com --motif "Téléphone perdu"
```

- **Chiffrement** : secrets TOTP et graines des codes de récupération chiffrés en base (Fernet).
  `MFA_ENCRYPTION_KEY` est **obligatoire en production** (générer avec
  `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) ;
  en local, vide = clé dérivée de `DJANGO_SECRET_KEY`.
  - **Sauvegarder la clé hors de la base** (gestionnaire de secrets de l'hébergeur ou coffre
    de mots de passe de la direction), jamais dans le dépôt ni à côté des sauvegardes de la
    base : une sauvegarde de base et sa clé réunies livrent les secrets.
  - **Perte de la clé** : tous les secrets deviennent indéchiffrables ; plus personne ne peut
    se connecter avec son TOTP. Il faut alors définir une nouvelle clé et réinitialiser le TOTP
    de chaque compte (`reinitialiser_totp`), qui réactive le sien à la connexion suivante.
  - **Rotation** : nouvelle clé dans `MFA_ENCRYPTION_KEY`, ancienne dans
    `MFA_ENCRYPTION_KEYS_ANCIENNES`, puis
    `uv run python manage.py rechiffrer_mfa --acteur admin@example.com` ; retirer ensuite
    l'ancienne clé.
  - **Après chaque déploiement** (après `migrate`) : contrôle sans écriture, code de sortie 1
    s'il reste des secrets en clair :

```bash
uv run python manage.py rechiffrer_mfa --verifier
```

Les commandes `reinitialiser_totp`, `rechiffrer_mfa` et `debloquer_connexions` exigent
`--acteur` = un compte administrateur actif ; le journal enregistre ce compte, l'utilisateur
système et la machine. Avec `reinitialiser_totp`, un admin ne peut viser son propre compte
que s'il est le seul administrateur actif (cas tracé).

### Limitation des tentatives de connexion (KAN-19)

django-allauth limite les connexions (`ACCOUNT_RATE_LIMITS` dans `config/settings/base.py` :
5 échecs par IP sur 5 min, 5 par compte sur 15 min). Les codes de double authentification
erronés sont comptés de la même façon. Les compteurs sont stockés dans le **cache Django, sur
Redis** (`REDIS_CACHE_URL`, à défaut `REDIS_URL`) : partagés par tous les processus et
conservés après un redémarrage de l'application. Redis est donc requis en développement et en
production (il l'est déjà pour Celery) ; les tests utilisent un cache mémoire local. Si Redis
est indisponible, la connexion échoue en erreur plutôt que de contourner la limite (« fail
closed ») ; les utilisateurs déjà connectés ne sont pas touchés (sessions en base). En
production, utiliser une URL `rediss://` authentifiée. Pour débloquer les connexions avant
l'expiration de la fenêtre (action journalisée) :

```bash
uv run python manage.py debloquer_connexions --acteur admin@example.com --motif "Déblocage demandé par l'utilisateur"
```

Ne jamais utiliser `cache.clear()` : par défaut le cache partage la base Redis de Celery et
cette commande effacerait aussi les tâches en attente.

## Architecture

```
config/                 settings (base, dev, test, prod), urls, celery
apps/
  accounts/             utilisateur, rôles, invitations, middlewares (connexion + TOTP obligatoires)
  recruitment/          organisations, concours, postes, offres, candidats, candidatures, pièces
  evaluation/           moteur d'éligibilité, grilles, scores, anomalies, décisions
  documents/            extractions (texte et données structurées)
  exports/              export Excel des candidatures (KAN-37), listes officielles et courriers (KAN-49)
  audit/                journal d'audit en ajout seul
integrations/site_source/
  base.py               interface SiteSource
  fixture_source.py     données fictives déterministes + PDF générés
  sync.py               import idempotent vers les modèles (clé : source_id)
  webhooks.py           réception des webhooks signés du site (KAN-28)
  rattrapage.py         synchronisations automatiques, journal technique (KAN-28)
  database_source.py    lecture seule de la base du site (à venir)
  api_source.py         API REST du site (à venir)
ai/
  client.py             wrapper API Claude (sortie Pydantic, pseudonymisation, journal AppelIA)
  schemas.py            schémas des sorties IA
  prompts/              prompts versionnés (<nom>.v<N>.md)
templates/  static/  tests/
```

### Moteur d'éligibilité

`apps/evaluation/eligibility/` contient du code pur, sans IA ni base de données :

- **Niveau d'études** : libellés normalisés (« Master », « Ingénieur d'État », « Bac+5 »…) puis
  comparés à un ordre Bac < Bac+2 < Bac+3 < Bac+4 < Bac+5 < Doctorat.
- **Spécialité** : correspondance exacte, table d'équivalences ou inclusion des mots.
  Sans correspondance, le résultat est « à vérifier », jamais « non éligible ».
- **Expérience** : périodes fusionnées (aucun double comptage), poste en cours arrêté à la date
  limite, jours inclus / 365,25.
- **Verdict** : « non éligible » seulement si un critère est certainement non rempli avec des
  données complètes et cohérentes. Toute donnée manquante, illisible ou incohérente donne
  « à vérifier ».

Le moteur classe les candidatures (éligible / non éligible / à vérifier). Il ne remplace jamais une
décision humaine : `Decision` exige un auteur et un motif, et n'est jamais modifiée.

### Lecture de la base du site (`DatabaseSource`, KAN-26 et KAN-27)

L'application lit la base du site **en lecture seule**, par des requêtes SQL paramétrées sur les
seules vues du schéma `mafoa_ro` (contrat : [`docs/site/database-source.md`](docs/site/database-source.md)) ;
elle n'y écrit jamais (session `default_transaction_read_only`, garde sur chaque requête, router
sans migration, rôle limité à `SELECT`). Les pièces sont lues dans DigitalOcean Spaces à la
demande (`GetObject` seulement, liste blanche de préfixes, taille et délai bornés, empreinte
contrôlée), sans copie sur disque.

- **Sans accès réel** : une base du site **simulée** (schéma Django du site, données 100 %
  fictives, vues `mafoa_ro` identiques au contrat) se crée en local :
  `python manage.py simuler_base_site` (affiche une `SITE_DATABASE_URL` à copier dans `.env`),
  puis `SITE_SOURCE=database python manage.py sync_site`. `--supprimer` l'efface. Les tests la
  créent eux-mêmes dans des bases jetables (le rôle PostgreSQL des tests doit avoir `CREATEDB`
  et `CREATEROLE`).
- **À l'ouverture de l'accès** : renseigner `SITE_DATABASE_URL` et `SPACES_*`, lancer
  `python manage.py verifier_acces_site` (doit être « conforme »), puis seulement
  `SITE_SOURCE=database`. Étapes détaillées : §5 du contrat.
- Synchronisations planifiées (rattrapage incrémental et synchronisation complète) : apportées
  par KAN-28 (webhooks et rattrapage), communes à toutes les sources.

### Données fictives

`FixtureSource` génère toujours les mêmes données pour une graine donnée (`SITE_SOURCE_FIXTURE_SEED`).
Les données sont entièrement inventées : organisations « Région Fictive », emails `example.com`,
téléphones `0600…`, CIN `ZZ…`. Elles contiennent volontairement des cas piégés :

- niveau ou expérience insuffisants ;
- spécialités hors liste ;
- dates manquantes ou incohérentes ;
- pièces manquantes ;
- doublons de candidats et CV identique partagé ;
- 6 candidatures spontanées (`SP-…`, KAN-39) : souhaits variés ou absents, fonction hors
  référentiel, consentement oui / non / inconnu, CV seul, lettre seule, un candidat ayant aussi
  une candidature de concours et un candidat avec deux dépôts. Elles sont ajoutées après les
  données existantes, sans tirage aléatoire : les autres données et empreintes sont inchangées.

### Webhooks du site et synchronisation de rattrapage (KAN-28)

- **Rattrapage** (Celery Beat) : synchronisation incrémentale toutes les 15 min (`since` =
  début de la dernière synchronisation automatique réussie, moins 5 min) et complète chaque
  jour à 03 h 41 (retraits). Verrou commun avec la purge (KAN-22), pris sans attendre : jamais
  deux synchronisations en même temps. `SITE_SYNC_RATTRAPAGE` : actif par défaut, **inactif
  avec `SITE_SOURCE=fixture`** (développement).
- **Webhooks** : `POST /integrations/webhooks/site/`, signé HMAC-SHA256 (`SITE_WEBHOOK_SECRET`,
  rotation avec `SITE_WEBHOOK_SECRET_PRECEDENT`), horodatage ± 5 min, anti-rejeu en base,
  16 Kio au plus, `application/json`, limitation de débit (réseau /64 en IPv6) et plafond
  global des requêtes non signées (aucune ligne en base par requête non signée). Corps limité aux identifiants (aucune
  donnée personnelle). Désactivé (404) tant qu'aucun secret n'est configuré. Un webhook accepté
  programme une synchronisation incrémentale regroupée (aucun traitement dans la requête).
  Contrat pour le développeur du site : `docs/site/webhooks-a-ajouter.md`.
- **Audit** : une synchronisation automatique incrémentale sans aucun changement n'écrit pas
  d'entrée `sync` (elle reste dans le journal technique). Chaque synchronisation automatique
  lance la lecture IA des pièces nouvelles (KAN-41) : `AI_LECTURE_APRES_SYNC=false` pour
  l'éviter.
- **État** : `python manage.py etat_synchronisation` (dernières synchronisations, dernier webhook,
  refus et erreurs récents) ; journal technique en lecture seule dans l'administration.

Spec : `docs/specs/KAN-28-webhooks-rattrapage.md`.

### Visionneuse des pièces (KAN-12)

La fiche candidature affiche les pièces à la demande (`/candidatures/<id>/pieces/<id>/` pour le
fragment HTMX, `.../contenu/` pour les octets). Le contenu est lu via `SiteSource.read_piece`,
gardé en mémoire le temps de la requête et jamais copié (ni disque, ni cache, ni base) ; aucune
URL Spaces n'est transmise au navigateur. Type réel détecté sur les octets (PDF, PNG, JPEG
affichables ; le reste en téléchargement seulement), empreinte SHA-256 contrôlée (anomalie
`empreinte_differente` si elle diffère), chaque lecture journalisée sans nom ni clé de stockage.
Après vérification, `admin` ou `direction` peut « Accepter la nouvelle version » depuis l'anomalie
(KAN-48) : motif et confirmation obligatoires, pièce relue à la source (borne
`PIECE_SYNC_MAX_BYTES`), refus 409 si le contenu a encore changé ; sinon empreinte et taille mises
à jour, anomalie résolue, journal avant / après limité à `sha256` et `taille`, relecture IA en file.
Seule la vue de contenu déroge au cadrage global (`X-Frame-Options: SAMEORIGIN`,
`frame-ancestors 'self'`) pour s'afficher dans l'`<iframe>` de la fiche.

Réglages : `PIECE_VIEWER_MAX_BYTES` (défaut 20 Mo) et `PIECE_SOURCE_TIMEOUT` (défaut 10 s).

### Actions en lot (KAN-15)

Sur la liste des candidatures d'un poste, la direction peut sélectionner des candidatures
(cases de la page, ou « tous les résultats du filtre ») et leur appliquer **une** action :
relancer le calcul d'éligibilité, ou enregistrer une même décision d'avancement (éligible,
présélectionnée, convoquée) avec un motif commun. « Non éligible », « rejetée », « retenue » et
les révisions restent individuelles (fiche). Un récapitulatif signé (30 minutes) fige la
sélection avant exécution ; chaque candidature reçoit sa propre `Decision` (champ `lot_id`), dans
sa propre transaction, et le journal porte deux entrées `lot` (lancement, fin) sans donnée
personnelle. Paramètres : `LOT_TAILLE_MAX` (500) et `LOT_ELIGIBILITE_SYNC_MAX` (50 ; au-delà,
la relance passe par la tâche Celery `evaluation.relancer_eligibilite_lot`). Code :
`apps/evaluation/lots.py`, `apps/recruitment/lot_views.py`.

### Candidatures spontanées — vivier (KAN-39)

Une candidature porte un **type explicite** (`concours`, `offre`, `spontanee`). Une candidature
spontanée n'a ni poste ni offre ; elle porte les souhaits du candidat (`DetailsSpontanee` :
fonction, secteur, lieu de travail souhaité, disponibilité, message, consentement au vivier).

- Écran `/candidatures-spontanees/` (entrée « Candidatures spontanées » du menu, admin et
  direction) : filtres par statut, fonction, secteur et lieu souhaités, période, présence de CV,
  anomalies ; recherche par nom ; aucune colonne ni filtre sur le sexe, l'âge, la région ou la
  ville de résidence. Logique serveur unique : `apps/recruitment/spontanees.py`.
- Fiche candidature : bloc « Souhaits du candidat », « Autres candidatures de ce candidat », date
  de fin de conservation ; pas de bloc éligibilité (`run_eligibility` refuse une candidature
  spontanée, `sync_site --evaluate` les ignore).
- Décisions humaines : reçue / en analyse → conservée au vivier ou rejetée ; conservée au vivier
  → rejetée ; rejetée → conservée au vivier (révision confirmée). Statut `vivier` réservé aux
  candidatures spontanées (contrainte de base).
- Conservation : `RETENTION_CANDIDATURE_SPONTANEE_MOIS` (défaut 24 mois) reste l'indicateur
  d'affichage ; la purge effective est celle de KAN-22 / KAN-31 (voir ci-dessous).
- Contrat `SiteSource` : `CandidatureDTO.type`, `souhaits` (`SouhaitsDTO`),
  `date_mise_a_jour`. La correspondance avec le site est isolée dans
  `integrations/site_source/spontanees.py` et **reste à confirmer avec le code source du site**
  (questions QS1 à QS7 de la spec). Un DTO incohérent est refusé et compté ; un changement de
  type à la source est compté comme conflit sans modifier le dossier ; l'entrée d'audit `sync`
  porte les compteurs par type.

**Note de version (migration `recruitment.0003`)** : la contrainte `candidature_poste_xor_offre`
est remplacée par `candidature_type_cible` et `candidature_statut_selon_type` ; le type des
candidatures existantes est renseigné par la migration (aucune perte). La migration inverse est
refusée tant qu'une candidature spontanée existe. Le code qui crée une `Candidature` sans poste
ni offre doit désormais fournir `type="spontanee"` explicitement.

### Listes officielles et courriers (KAN-49)

Spécification : `docs/specs/KAN-49-listes-courriers.md`. Depuis la liste des candidatures d'un
poste, bouton « Listes et courriers » (rôles `admin` et `direction`) :

- **listes officielles** en PDF (WeasyPrint, A4) et en Excel : éligibles, convoqués à l'oral,
  résultats (retenus). Seules les **décisions humaines en vigueur** comptent : un statut posé
  par le moteur d'éligibilité seul n'y figure jamais. Colonnes : N° d'ordre, N° de dossier,
  nom et prénom (ni CIN, ni date de naissance, ni coordonnées), tri alphabétique ;
- **courriers** PDF, un par candidat ou en lot (ZIP) : convocation à l'oral (date, heure et
  lieu saisis à la génération) et lettre de non-retenue (motif générique).

Chaque document est journalisé (`export`, sans donnée personnelle dans les métadonnées), servi
avec `Cache-Control: no-store` et un nom de fichier sans nom de candidat. Le rendu PDF n'accède
jamais au réseau : seuls les fichiers statiques locaux (feuille d'impression, polices) sont
chargés. Mise en page sobre « Mafoa AI », remplaçable par le modèle d'un client : ajouter un
thème `templates/exports/pdf/<thème>/` + `static/exports/<thème>/impression.css` et régler
`EXPORTS_PDF_THEME` (`^[a-z0-9_-]+$`). Plafonds : liste PDF `EXPORT_LISTES_PDF_MAX` (3 000),
lot de courriers `EXPORT_COURRIERS_MAX` (200, rendu par tranches de 25) ; une seule génération
PDF à la fois par utilisateur et par poste (verrou). Temps et mémoire : `docs/deploiement.md`.

### Conservation, purge et droits des personnes (KAN-22 / KAN-31)

Spécification : `docs/specs/KAN-22-31-conservation-purge.md` ; dossier de transfert hors du
Maroc : `docs/conformite/transfert-hors-maroc.md`.

- Durées (jours) : `CONSERVATION_CANDIDATS_JOURS` (730, après la dernière activité du dossier),
  `CONSERVATION_AUDIT_PII_JOURS` (730, anonymisation du journal), `DELAI_RECOURS_JOURS` (60).
- Purge : tâche Celery Beat quotidienne `conformite.purge_quotidienne` (service `beat`
  **obligatoire en production** : `celery -A config beat`) ou commande :

  ```bash
  uv run python manage.py purger_donnees_personnelles --simulation
  uv run python manage.py purger_donnees_personnelles --acteur admin@exemple.test
  ```

  Ordre : notations (`purger_notations`), décisions, traces IA, analyses, anomalies,
  vérifications, extractions, pièces (références seulement : les fichiers restent dans Spaces),
  souhaits, candidatures, candidats. Lots de 200 candidatures (une transaction et une entrée de
  journal par lot, puis un récapitulatif), chaque candidature revalidée sous verrou ; traces IA
  orphelines purgées après la même durée. Puis anonymisation du journal.
- Synchronisation : les objets purgés ou supprimés sont dans une liste d'exclusion (HMAC-SHA256
  de l'identifiant du site) et ne sont jamais réimportés ; une nouvelle candidature postérieure
  lève l'exclusion du candidat une fois créée. Synchronisation et suppression partagent un verrou
  PostgreSQL (`apps/conformite/verrous.py`). Clé `CONSERVATION_EXCLUSION_CLE` **obligatoire en
  production** (32 octets minimum) : la synchronisation refuse de tourner si elle ne correspond
  plus à la liste (en développement seulement, clé dérivée de `DJANGO_SECRET_KEY`, dont la
  rotation aurait le même effet). Rotation par ré-enrobage : anciennes clés dans
  `CONSERVATION_EXCLUSION_CLES_ENROBEES`, puis `manage.py reenrober_cle_exclusion --acteur
  <admin>`.
- Écran « Droits des personnes » (admin, `/conformite/droits/`) : recherche, export JSON (droit
  d'accès) et suppression immédiate (droit de suppression, refusée pendant le délai de recours ou
  une décision en cours sauf forçage motivé) ; ré-authentification exigée ; tout est journalisé.
- Journal d'audit : toujours en ajout seul (ni `DELETE` ni `TRUNCATE`) ; seule la procédure
  `apps.audit.anonymisation` (variable de session `mafoa.audit_anonymisation`) peut remplacer
  les données personnelles par « [anonymisé] » et tronquer les IP, et le trigger n'admet qu'un
  effacement monotone (aucune réécriture, aucune clé ajoutée ou retirée), sans toucher à
  l'action, l'objet, l'horodatage ni l'acteur. Prérequis de production (fonction
  `SECURITY DEFINER`, `REVOKE UPDATE`) : voir la spécification.

### IA

Avec `AI_PSEUDONYMIZE=true` (valeur par défaut), nom, CIN, téléphone, email et date de naissance
sont remplacés par des jetons avant l'envoi. Chaque appel est enregistré dans `AppelIA` : modèle,
version du prompt, entrée pseudonymisée, sortie, durée et jetons. Les tests n'appellent **jamais**
l'API : transport simulé, et un garde-fou (`tests/conftest.py`) fait échouer tout appel réel.

#### Configurer la clé de l'API Claude (poste local du PO)

1. Créer une clé sur la console Claude (https://platform.claude.com, menu *API keys*).
2. Dans le fichier `.env` à la racine (copié depuis `.env.example`, **jamais commité** : il est
   dans `.gitignore`), renseigner :

   ```
   ANTHROPIC_API_KEY=sk-ant-...      # la clé, sans guillemets
   AI_MODEL=claude-opus-5-5          # modèle (configurable)
   AI_PSEUDONYMIZE=true
   ```

3. Redémarrer l'app **et** le worker Celery (`docker compose up -d --force-recreate web worker`,
   ou relancer `runserver` et `celery worker`). La fiche candidature n'affiche plus « IA non
   configurée » et le bouton « Lire les pièces » devient actif.

Sans clé, rien ne part : la lecture est désactivée et la fiche l'indique. N'utiliser que des
**données fictives** tant que le transfert de données hors du Maroc n'a pas été validé (CNDP,
`CLAUDE.md` §6).

#### Lecture des pièces (KAN-41)

`apps/documents/` : une tâche Celery par pièce (`documents.lire_piece`) lit la pièce via
`SiteSource`, choisit PDF texte (`pypdf`, un repère par page) ou vision (scans, images, PDF
mêlant pages texte et numérisées), appelle Claude avec le prompt versionné du type de pièce
(`ai/prompts/lecture_*.v1.md`) et un schéma Pydantic strict, puis relance le moteur
d'éligibilité. Le champ « Documents » unique d'une candidature du site est un **dossier combiné**
(`Piece.Type.DOSSIER`) : l'IA classe ses pages (CV, diplôme, attestation, autre) et chaque
donnée cite sa page. Idempotence par empreinte SHA-256 + version de prompt ; « Relire » force.
La vision n'est pas pseudonymisable : elle envoie les scans en clair. Elle est autorisée par
défaut (`AI_VISION_NON_PSEUDONYMISEE=true`, décision du PO) ; **avant toute donnée réelle, la
validation CNDP du transfert est requise**, sinon mettre `false`. L'expérience établie sur le seul
CV est retenue avec la mention « déclaratif (CV seul) » (`ELIGIBILITE_EXPERIENCE_CV_SEUL=eligible`).
Réglages : voir `.env.example`.

API pour les autres stories (`apps/documents/services.py`) : `extractions_de`, `documents_lus`,
`profil_extrait`, `ecarts_declare_pieces`.

## Interface et CSS

La charte graphique (palette, typographie, composants, accessibilité, RTL) est dans
[`docs/design/charte.md`](docs/design/charte.md). Les fragments réutilisables sont dans
`templates/components/`.

Le CSS est compilé localement avec Tailwind 3.4 et **commité** (`static/css/app.css`) : Docker,
la CI et `collectstatic` n'ont pas besoin de Node. Après avoir modifié un gabarit (nouvelles
classes), `frontend/app.css` ou `tailwind.config.js`, recompilez puis commitez le résultat :

```bash
npm install
npm run build:css   # ou npm run watch:css pendant le développement
```

Les polices Poppins (OFL 1.1), Roboto (Apache 2.0) et, pour l'arabe, Noto Sans Arabic
(OFL 1.1, sous-ensembles arabe et latin) sont auto-hébergées dans `static/fonts/` (woff2,
licences incluses) ; `npm run fonts` les recopie depuis `@fontsource`. Aucune ressource externe n'est chargée (CSP `'self'`).

## Qualité

```bash
uv run ruff check .
```

```bash
uv run ruff format --check .
```

```bash
uv run pytest
```

La CI GitHub Actions (`.github/workflows/ci.yml`) exécute ruff, la vérification des migrations
manquantes, `check --deploy` avec les réglages de production, pytest sur PostgreSQL 16, et
construit l'image de production (sans la publier).

## Déploiement (KAN-23)

Production : image Docker cible `prod`, `docker-compose.prod.yml` (Caddy, web, worker, beat,
Redis, PostgreSQL facultatif), sauvegardes chiffrées et déploiement automatisé depuis `main`
(inactif tant que `DEPLOY_ENABLED` n'est pas défini). Tout est décrit dans
[`docs/deploiement.md`](docs/deploiement.md), y compris la checklist « avant données
réelles ». Endpoint de santé non authentifié : `/sante/` (`ok` ou 503 `indisponible`).

## Règles

- Aucun secret dans le dépôt : tout passe par les variables d'environnement (`.env.example`).
- Aucune donnée personnelle réelle dans le dépôt, les tests ou les fixtures.
- Commits au format Conventional Commits ; une branche par fonctionnalité ; CI verte obligatoire.

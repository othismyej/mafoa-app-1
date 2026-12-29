# Déploiement de Mafoa AI (KAN-23)

> Statut : **préparé, rien n'est déployé.** Aucun serveur, nom de domaine ni accès n'a été
> fourni. Ce document décrit la cible retenue par défaut et les étapes à suivre une fois les
> décisions prises (voir « Questions à trancher par le PO » à la fin).
>
> Rien dans ce document ne décrit l'infrastructure existante de Mafoa ou du site
> mafoamanagement.com au-delà de ce qu'en dit `CLAUDE.md` §3 (analyse externe, à confirmer).

## 1. Vue d'ensemble

```
Internet ──443/80──▶ caddy (HTTPS Let's Encrypt, reverse proxy)
                        │ réseau Docker interne
                        ▼
                     web (Django + gunicorn) ──┬──▶ PostgreSQL 16 (managé, ou service « db »)
                     worker (Celery)  ─────────┤
                     beat (Celery beat, ×1) ───┴──▶ redis (broker + cache, mot de passe)
```

| Élément | Fichier |
|---|---|
| Image de production (multi-étapes, non root, healthcheck) | `Dockerfile` (cible `prod`) |
| Services de production | `docker-compose.prod.yml` |
| Reverse proxy | `deploy/Caddyfile` |
| Réglages Django de production | `config/settings/prod.py` |
| gunicorn | `config/gunicorn.conf.py` |
| Endpoint de santé | `config/sante.py` (`/sante/`) |
| Journaux JSON | `config/journalisation.py` |
| Déploiement sur le serveur | `deploy/deployer.sh`, `deploy/compose.sh` |
| Commande forcée de la clé SSH de déploiement | `deploy/ssh-commande.sh` |
| Modèles des fichiers de secrets séparés | `deploy/env.db.example`, `deploy/env.sauvegarde.example` |
| Sauvegarde / restauration | `deploy/sauvegarde.sh`, `deploy/restauration.sh` |
| Déploiement automatisé | `.github/workflows/deploy.yml` |
| Modèle de `.env` | `.env.example` (section « PRODUCTION ») |

Principes :

- **Un seul port public** : Caddy (80 pour la redirection et le défi ACME, 443 en TCP et UDP).
  PostgreSQL et Redis ne sont jamais publiés.
- **Aucun secret dans l'image ni dans le dépôt** : tout est dans le fichier `.env` du serveur.
- **Image immuable** : chaque version est l'image `ghcr.io/<propriétaire>/<dépôt>:<SHA du commit>`.
- **Conteneurs durcis** : utilisateur non root (uid 1000), système de fichiers en lecture
  seule (`/tmp` en mémoire), `no-new-privileges`, aucune capacité Linux.
- **Fichiers statiques** servis par WhiteNoise (déjà utilisé, CSP `'self'` inchangée) ; le CSS
  Tailwind est recompilé pendant la construction de l'image (Node n'existe que dans l'étape
  de construction) et les traductions sont compilées (`compilemessages`).
- **PDF (listes et courriers, KAN-49)** : l'image contient les bibliothèques système de
  WeasyPrint (Pango, HarfBuzz-Subset) et la police de repli DejaVu ; le cache de fontconfig
  est placé dans `/tmp` (`XDG_CACHE_HOME`), seul emplacement accessible en écriture. Le rendu
  n'accède jamais au réseau (polices et feuille d'impression lues dans les fichiers statiques).

### Rendus PDF : temps et mémoire (KAN-49)

Les listes PDF et les courriers sont rendus **dans la requête** (gunicorn : 3 workers × 4
threads, timeout 120 s, `ATOMIC_REQUESTS`). Mesures indicatives (un cœur, données fictives,
processus Python seul) :

| Rendu | Temps | Pic de mémoire du processus |
|---|---|---|
| Liste PDF de 3 000 lignes (plafond `EXPORT_LISTES_PDF_MAX`) | ≈ 6 s | ≈ 330 Mio (+ 240 Mio) |
| Lot de 200 convocations (plafond `EXPORT_COURRIERS_MAX`), tranches de 25 | ≈ 10 s | ≈ 155 Mio (+ 60 Mio) |
| Même lot rendu d'un seul bloc (sans tranches) | ≈ 10 s | ≈ 250 Mio (+ 155 Mio) |
| Relecture conformité, avant plafonds : 500 convocations d'un bloc | 24,5 s | 433 Mio |
| Relecture conformité, avant plafonds : liste PDF de 20 000 lignes | 55 s | — |

- La mémoire d'un lot est bornée par la tranche (`EXPORT_COURRIERS_TRANCHE`, 25) ; celle d'une
  liste croît avec le nombre de lignes, d'où le plafond PDF (l'Excel reste à 20 000 lignes).
- Un seul rendu à la fois par utilisateur et par poste (verrou Redis, `EXPORT_VERROU_SECONDES`) ;
  plusieurs utilisateurs ou postes peuvent cumuler : prévoir ≈ 350 Mio par rendu simultané au
  pire, soit ≈ 1 Gio pour trois rendus de liste au plafond en parallèle.
- Ne pas relever les plafonds sans relever le timeout gunicorn et la mémoire du conteneur ;
  au-delà, la génération devra passer en tâche Celery (hors MVP).

## 2. Choix d'hébergement

### Cible retenue par défaut : DigitalOcean, région Francfort (FRA1)

Raisons : même fournisseur et même région que le stockage des pièces du site (bucket Spaces
`fra1`, `CLAUDE.md` §3), donc lecture des pièces sans transfert supplémentaire hors de cette
région ; offre simple (Droplet + base managée).

| Composant | Choix proposé | Alternative |
|---|---|---|
| Serveur | Droplet Ubuntu LTS avec Docker, 2 vCPU / 4 Go (point de départ à valider en charge) | Tout serveur Linux avec Docker Engine + Compose v2 |
| PostgreSQL 16 | Base managée DigitalOcean (sauvegardes de l'hébergeur en plus des nôtres, mises à jour) | Service `db` de `docker-compose.prod.yml` (profil `db`) |
| Redis | Service `redis` de compose (mot de passe, AOF) | Redis managé (URL `rediss://`) |
| Sauvegardes hors serveur | Bucket S3-compatible **distinct** du bucket du site | Tout stockage S3-compatible (MinIO, autre fournisseur) |

### Alternative : hébergement au Maroc

Selon la décision sur le **transfert de données hors du Maroc** (loi 09-08, CNDP ; voir
`CLAUDE.md` §6 — il n'existe pas encore de `docs/conformite`), l'application peut être
hébergée chez un fournisseur marocain sans modification du code :

- il faut seulement un serveur Linux avec Docker Engine et le plugin Compose v2, une adresse
  IP publique et un nom de domaine (Caddy obtient le certificat lui-même) ;
- PostgreSQL : profil `db` (dans compose) ou base managée du fournisseur (`DATABASE_URL`) ;
- sauvegardes hors serveur : tout stockage S3-compatible, ou le désactiver et copier les
  fichiers chiffrés par un autre moyen ;
- l'accès aux pièces du site (Spaces Francfort) et à l'API Claude restent des transferts à
  instruire dans tous les cas.

## 3. Préparer le serveur

Exemple pour Ubuntu LTS (adapter à l'hébergeur).

1. **Créer le serveur** dans la région retenue, avec une clé SSH (pas de mot de passe).
2. **Utilisateur de déploiement** (appartenir au groupe `docker` équivaut à être root : ce
   compte ne sert qu'au déploiement) :

   ```bash
   sudo adduser --disabled-password --gecos "" deploy
   sudo usermod -aG docker deploy
   sudo install -d -o deploy -g deploy -m 750 /opt/mafoa
   sudo install -d -o deploy -g deploy -m 700 /var/backups/mafoa
   ```

3. **Paquets** : Docker Engine et le plugin Compose v2 (dépôt officiel Docker), `age` (chiffrement
   des sauvegardes), mises à jour de sécurité automatiques :

   ```bash
   sudo apt install age unattended-upgrades
   ```

4. **SSH** : `PasswordAuthentication no`, `PermitRootLogin no`. Les administrateurs se
   connectent avec **leur propre compte** (puis `sudo -u deploy …`) ; la clé de déploiement
   de GitHub est restreinte par une commande forcée (§5) et ne donne aucun shell.
5. **Pare-feu** (pare-feu de l'hébergeur, ex. Cloud Firewall DigitalOcean, et/ou `ufw`) :
   entrant 22/tcp (limité aux IP d'administration si possible), 80/tcp, 443/tcp, 443/udp ;
   tout le reste fermé. Docker contourne `ufw` pour les ports publiés : seuls ceux de Caddy le
   sont, ne jamais ajouter de `ports:` à `db`, `redis` ou `web`.
6. **Base managée** (si retenue) : PostgreSQL 16, même région, « Trusted sources » limitées au
   serveur, connexion TLS (`sslmode=require`). Créer la base `mafoa` et un utilisateur
   applicatif (voir la checklist : rôle séparé du propriétaire du schéma).
7. **DNS** : un enregistrement `A` (et `AAAA` si IPv6) du domaine choisi vers l'IP du serveur,
   **avant** le premier démarrage (Let's Encrypt vérifie le domaine par HTTP sur le port 80).

## 4. Fichiers de secrets de production

Trois fichiers sur le serveur, tous `chmod 600`, propriétaire `deploy`, jamais commités ni
placés à côté des sauvegardes de la base. `deploy/deployer.sh` refuse de déployer si l'un
d'eux est lisible par d'autres comptes.

| Fichier | Lu par | Contenu | Modèle |
|---|---|---|---|
| `/opt/mafoa/.env` | web, worker, beat (`env_file`) et l'interpolation de compose | application, domaine, image, `REDIS_PASSWORD` | `.env.example` (section « PRODUCTION ») |
| `/opt/mafoa/.env.db` | le seul service `db` (profil `db`) | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | `deploy/env.db.example` |
| `/opt/mafoa/.env.sauvegarde` | `deploy/*.sh` uniquement, **jamais un conteneur** | variables `SAUVEGARDE_*` (clé S3 d'écriture…) | `deploy/env.sauvegarde.example` |

`deployer.sh` refuse un `.env` qui contient une variable `SAUVEGARDE_*` ou
`POSTGRES_PASSWORD` : les conteneurs applicatifs n'ont ni la clé du bucket de sauvegarde, ni le
mot de passe du superutilisateur PostgreSQL (seulement `DATABASE_URL`).

### Génération des secrets

```bash
# DJANGO_SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(64))"
# MFA_ENCRYPTION_KEY (clé Fernet : 32 octets en base64 urlsafe)
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
# REDIS_PASSWORD, POSTGRES_PASSWORD (hexadécimal : rien à échapper dans les URL)
openssl rand -hex 32
```

`MFA_ENCRYPTION_KEY` et `CONSERVATION_EXCLUSION_CLE` (KAN-22, avec les anciennes clés de
`CONSERVATION_EXCLUSION_CLES_ENROBEES` après une rotation) doivent être
**conservées hors du serveur** (coffre de mots de passe de la direction) : sans elles, une
restauration de la base est inutilisable (TOTP indéchiffrables). Jamais dans le même lieu que
les sauvegardes de la base.

### Toutes les variables

Obligatoire = l'application ou compose refuse de démarrer sans elle en production.

**Déploiement (compose)**

| Variable | Oblig. | Valeur de production / défaut | Rôle |
|---|---|---|---|
| `MAFOA_IMAGE` | oui | `ghcr.io/<propriétaire>/<dépôt>` en minuscules | Image publiée par le workflow |
| `DOMAIN` | oui | — | Domaine servi par Caddy |
| `ACME_EMAIL` | oui | — | Contact Let's Encrypt (expirations) |
| `COMPOSE_PROFILES` | non | vide ; `db` = PostgreSQL dans compose | Active le service `db` |
| `REDIS_PASSWORD` | oui | `openssl rand -hex 32` | Mot de passe Redis ; `REDIS_URL` en est déduite par compose |
| `MAFOA_SOUS_RESEAU` | non | `172.30.23.0/24` | Sous-réseau du réseau Docker interne ; seul autorisé à envoyer `X-Forwarded-*` à gunicorn. À changer s'il chevauche un réseau de l'hébergeur |

Dans **`.env.db`** (profil `db` seulement) : `POSTGRES_DB` (`mafoa`), `POSTGRES_USER`
(`mafoa`), `POSTGRES_PASSWORD` (`openssl rand -hex 32`, le même que dans `DATABASE_URL`).

`MAFOA_TAG` n'est pas dans `.env` : `deploy/deployer.sh` le fixe (fichier `.tag-deploye`).
`DJANGO_SETTINGS_MODULE` est fixé à `config.settings.prod` par compose et par l'image.

**Django et sécurité**

| Variable | Oblig. | Valeur de production / défaut | Rôle |
|---|---|---|---|
| `DJANGO_SECRET_KEY` | oui | secret généré | Signature des sessions et jetons |
| `DJANGO_DEBUG` | — | `false` (forcé par `prod.py`) | |
| `DJANGO_ALLOWED_HOSTS` | oui | le domaine exact (jamais `*`) | Contrôle de l'en-tête Host |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | non | `https://<domaine>` (https obligatoire) | Origines CSRF |
| `DJANGO_SECURE_SSL_REDIRECT` | non | `true` | Redirection HTTPS |
| `DJANGO_SECURE_HSTS_SECONDS` | non | `31536000` | HSTS (posé par Django seul) |
| `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS` | non | `true` | À passer à `false` si des sous-domaines du domaine parent ne sont pas en HTTPS |
| `DJANGO_SECURE_HSTS_PRELOAD` | non | `true` | Idem ; l'inscription à la liste de préchargement est une démarche séparée |
| `SESSION_COOKIE_AGE` | non | `28800` (8 h) | Durée de session |
| `TRUSTED_PROXY_COUNT` | oui en pratique | `1` (Caddy) | IP réelle dans l'audit et la limitation des tentatives |
| `MFA_ENCRYPTION_KEY` | oui | clé Fernet | Chiffrement des secrets TOTP |
| `MFA_ENCRYPTION_KEYS_ANCIENNES` | non | vide | Rotation (`rechiffrer_mfa`) |
| `MFA_TOTP_TOLERANCE` | non | `1` | Tolérance d'horloge TOTP |
| `MFA_REQUIRED` | — | forcé à `true` par `prod.py` | |

**Données**

| Variable | Oblig. | Valeur de production / défaut | Rôle |
|---|---|---|---|
| `DATABASE_URL` | oui | `postgres://…/mafoa?sslmode=require&connect_timeout=5` (base managée) ou `postgres://mafoa:<POSTGRES_PASSWORD>@db:5432/mafoa?connect_timeout=5` | Base de l'application. N'utiliser que des paramètres libpq dans la chaîne (elle sert aussi à `pg_dump`) |
| `DATABASE_CONN_MAX_AGE` | non | `60` | Connexions persistantes |
| `REDIS_URL` | — | **ne pas définir** (construite par compose) | Broker Celery et cache |
| `REDIS_CACHE_URL` | non | vide = `REDIS_URL` ; sinon avec mot de passe | Cache Django séparé |

**E-mails** (réinitialisation du mot de passe ; fournisseur à choisir)

| Variable | Défaut | Rôle |
|---|---|---|
| `DJANGO_EMAIL_BACKEND` | SMTP | |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | `localhost`, `587`, vide, vide | Serveur SMTP |
| `EMAIL_USE_TLS`, `EMAIL_USE_SSL`, `EMAIL_TIMEOUT` | `true`, `false`, `10` | |
| `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL` | `no-reply@example.com`, = `DEFAULT_FROM_EMAIL` | Expéditeur (à remplacer) |

**Processus et journaux**

| Variable | Défaut | Rôle |
|---|---|---|
| `WEB_CONCURRENCY`, `GUNICORN_THREADS` | `3`, `4` | Processus et fils gunicorn |
| `GUNICORN_TIMEOUT`, `GUNICORN_MAX_REQUESTS`, `GUNICORN_LOGLEVEL` | `120`, `1000`, `info` | |
| `GUNICORN_BIND` | `0.0.0.0:8000` | Ne pas modifier avec compose |
| `GUNICORN_FORWARDED_ALLOW_IPS` | `127.0.0.1` ; fixé par compose à `MAFOA_SOUS_RESEAU` | Ne pas définir dans `.env` |
| `CELERY_CONCURRENCY` | `2` | Tâches simultanées du worker |
| `CELERY_RESULT_EXPIRES` | `3600` | Conservation des résultats de tâche dans Redis (s) ; jamais relus par l'app |
| `LOG_LEVEL`, `LOG_FORMAT` | `INFO`, `json` | `texte` pour un diagnostic ponctuel |

**Conservation et droits des personnes (KAN-22 / KAN-31)**

| Variable | Oblig. | Défaut | Rôle |
|---|---|---|---|
| `CONSERVATION_EXCLUSION_CLE` | oui | — | Clé HMAC de la liste d'exclusion ; 32 octets minimum (espaces exclus) ; secret permanent |
| `CONSERVATION_EXCLUSION_CLES_ENROBEES` | non | vide | Anciennes clés après une rotation (`manage.py reenrober_cle_exclusion`) |
| `CONSERVATION_CANDIDATS_JOURS` | non | `730` | Conservation des dossiers après la dernière activité (**à confirmer**) |
| `CONSERVATION_AUDIT_PII_JOURS` | non | `730` | Anonymisation des données personnelles du journal (**à confirmer**) |
| `DELAI_RECOURS_JOURS` | non | `60` | Suppression à la demande refusée pendant ce délai (**à confirmer**) |

**Intégration du site : webhooks et rattrapage (KAN-28)**

| Variable | Oblig. | Défaut | Rôle |
|---|---|---|---|
| `SITE_SYNC_RATTRAPAGE` | non | `true` (`false` si `SITE_SOURCE=fixture`) | Rattrapage incrémental toutes les 15 min et synchronisation complète quotidienne (Celery Beat) |
| `SITE_SYNC_MARGE_SECONDES` | non | `300` | Recouvrement du rattrapage (`since` = début de la dernière réussite **de la source courante** moins cette marge ; changement de `SITE_SOURCE` = synchronisation complète) |
| `SITE_SYNC_TIME_LIMIT` | non | `900` (15 min) | Durée maximale d'une synchronisation incrémentale (webhook, rattrapage) ; arrêt doux 60 s avant |
| `SITE_SYNC_COMPLETE_TIME_LIMIT` | non | `7200` (2 h) | Durée maximale de la synchronisation complète quotidienne ; arrêt doux 60 s avant |
| `SITE_WEBHOOK_SECRET` | non (exige `TRUSTED_PROXY_COUNT=1` derrière Caddy, avertissement `site_source.W003`) | vide = webhooks désactivés (404) | Secret HMAC-SHA256 partagé avec le site, 32 octets minimum (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `SITE_WEBHOOK_SECRET_PRECEDENT` | non | vide | Ancien secret, accepté pendant une rotation |
| `SITE_WEBHOOK_TOLERANCE_SECONDES` | non | `300` | Fenêtre d'horodatage (±) |
| `SITE_WEBHOOK_MAX_OCTETS` | non | `16384` | Taille maximale du corps |
| `SITE_WEBHOOK_LIMITE_PAR_MINUTE` | non | `120` | Requêtes admises par minute et par adresse IP (réseau /64 en IPv6) |
| `SITE_WEBHOOK_PLAFOND_NON_SIGNEES_PAR_MINUTE` | non | `300` | Requêtes refusées avant signature valide, toutes adresses, par minute ; au-delà : 429 sans écriture |
| `SITE_WEBHOOK_DELAI_SECONDES` | non | `5` | Regroupement des webhooks avant synchronisation |
| `SITE_SYNC_JOURNAL_JOURS` | non | `30` | Conservation du journal technique (webhooks reçus, synchronisations) |

**Métier, intégration et IA** : mêmes variables qu'en développement, documentées dans
`.env.example` (`SITE_SOURCE`, `SITE_SOURCE_FIXTURE_SEED`, `SYNC_DISPARITIONS_MAX_POURCENT`,
`SITE_DATABASE_URL`, `SPACES_ENDPOINT_URL`, `SPACES_BUCKET`,
`SPACES_REGION`, `SPACES_ACCESS_KEY_ID`, `SPACES_SECRET_ACCESS_KEY`, `SPACES_LECTURE_MAX_BYTES`,
`SPACES_TIMEOUT`,
`PIECE_VIEWER_MAX_BYTES`, `PIECE_SOURCE_TIMEOUT`, `PIECE_SYNC_MAX_BYTES`, `ANTHROPIC_API_KEY`,
`AI_MODEL`, `AI_PSEUDONYMIZE`, `AI_EFFORT`, `AI_FALLBACKS`, `AI_TIMEOUT`,
`AI_VISION_NON_PSEUDONYMISEE`, `AI_PIECE_MAX_BYTES`, `AI_PDF_MAX_PAGES`,
`AI_TEXTE_MIN_CARACTERES`, `AI_TEXTE_MAX_CARACTERES`, `AI_CONFIANCE_MIN`,
`AI_LECTURE_APRES_SYNC`, `AI_LECTURE_ATTENTE_MAX_MINUTES`, `ELIGIBILITE_EXPERIENCE_CV_SEUL`,
`AUDIT_EXPORT_MAX_ROWS`, `EXPORT_CANDIDATURES_MAX_ROWS`, `EXPORT_LISTES_PDF_MAX`,
`EXPORT_COURRIERS_MAX`, `EXPORT_COURRIERS_TRANCHE`, `EXPORT_VERROU_SECONDES`, `EXPORTS_PDF_THEME`, `LOT_TAILLE_MAX`,
`LOT_ELIGIBILITE_SYNC_MAX`, `GRILLE_CRITERES_MAX`, `GRILLE_LOT_MAX`, `GRILLE_TEXTE_MAX`,
`RETENTION_CANDIDATURE_SPONTANEE_MOIS`, `DOUBLONS_SEUIL_GROUPE`, `CHEVAUCHEMENT_SEUIL_JOURS`,
`EXTRACTION_CONFIANCE_MIN`, `DETECTION_LOT_TAILLE`, `ADEQUATION_TEXTE_MAX`,
`ADEQUATION_LOT_MAX`, `ADEQUATION_DELAI_MINUTES`). En production : `SITE_SOURCE=fixture`
tant que l'accès au site n'est pas obtenu, `ANTHROPIC_API_KEY` vide et
`AI_VISION_NON_PSEUDONYMISEE=false` tant que la checklist n'est pas validée.

**Base du site et Spaces (KAN-26, KAN-27)** : aucune n'est obligatoire tant que
`SITE_SOURCE=fixture` (le contrôle `check --deploy` n'exige rien de plus). Avec
`SITE_SOURCE=database`, le contrôle système `site_source.E005` bloque le démarrage si
`SITE_DATABASE_URL` ou une variable `SPACES_*` manque. `SITE_DATABASE_URL` (avec
`sslmode=require`) et les deux clés Spaces sont des **secrets** : dans `.env` (`chmod 600`),
jamais dans le dépôt ni dans les journaux. L'alias `site` impose
`-c default_transaction_read_only=on -c statement_timeout=60s`, sans transaction ni connexion
persistante (contrôle `site_source.E006`). Ordre d'activation : variables, puis
`docker compose -f docker-compose.prod.yml run --rm web python manage.py verifier_acces_site`
(doit afficher « conforme » ; tout écart = ne pas activer), essai `sync_site` sur une copie,
puis `SITE_SOURCE=database` et redémarrage de `web`, `worker` et `beat`. Le résultat de
`verifier_acces_site` (codes des contrôles seulement) est journalisé dans l'audit. Détail :
`docs/site/database-source.md` §5.

**Sauvegardes** : dans **`.env.sauvegarde`** (lu par `deploy/*.sh` seulement)

| Variable | Défaut | Rôle |
|---|---|---|
| `SAUVEGARDE_AGE_DESTINATAIRES` | vide = désactivées | Fichier des clés **publiques** age |
| `SAUVEGARDE_DOSSIER` | `/var/backups/mafoa` | Dossier local |
| `SAUVEGARDE_RETENTION_JOURS` | `14` | Rotation locale |
| `SAUVEGARDE_RESEAU_DOCKER` | `mafoa_default` | Réseau pour joindre `db` |
| `SAUVEGARDE_IMAGE_POSTGRES` | `postgres:16.6-alpine` | Client `pg_dump` (version ≥ serveur) |
| `SAUVEGARDE_S3_BUCKET`, `SAUVEGARDE_S3_ENDPOINT`, `SAUVEGARDE_S3_REGION`, `SAUVEGARDE_S3_PREFIXE` | vide, vide, `us-east-1`, `mafoa-ai` | Envoi hors serveur (facultatif) |
| `SAUVEGARDE_S3_ACCESS_KEY_ID`, `SAUVEGARDE_S3_SECRET_ACCESS_KEY` | — | Clé limitée à l'écriture dans ce bucket |
| `SAUVEGARDE_S3_BUCKETS_INTERDITS` | `mafoamanagement` | Garde-fou : jamais le bucket du site |
| `SAUVEGARDE_IMAGE_AWS` | `amazon/aws-cli:2.22.0` | Client S3 |

## 5. GitHub : déploiement automatisé

Le workflow `.github/workflows/deploy.yml` :

1. se déclenche après une CI **verte** sur un push vers `main`, ou à la main
   (« Run workflow », branche `main` uniquement) ;
2. construit l'image (cible `prod`) et la pousse sur GHCR (`:<SHA>` et `:main`) ;
3. vérifie que la référence est `refs/heads/main` (condition du job de déploiement, en plus
   des règles de l'environnement) ;
4. copie `docker-compose.prod.yml` et `deploy/` sur le serveur (`ssh serveur recevoir` ; jamais
   les fichiers de secrets) ;
5. se connecte à GHCR **sur le serveur** avec le jeton éphémère du workflow, lance
   `deployer <image> <SHA>`, puis se déconnecte (aucun identifiant GHCR durable sur le serveur).

`deploy/deployer.sh` : contrôle des droits des fichiers de secrets, téléchargement des images,
démarrage de Redis (et `db`), **`check --deploy` avec la nouvelle image** (`run --rm
--no-deps`, avant toute écriture), **sauvegarde avant migration** (si configurée ; un échec
interrompt le déploiement), `migrate`, `up -d --wait` (attend que chaque service soit sain),
écriture de `.tag-deploye` juste après, puis `rechiffrer_mfa --verifier` (échec si un secret
TOTP est en clair).

**Il est inactif tant que la variable `DEPLOY_ENABLED` ne vaut pas `true`.** Avant de
l'activer, les points suivants sont **obligatoires** :

1. *Settings → Environments* : créer l'environnement `production` avec :
   - **Deployment branches and tags** : « Selected branches », **`main` uniquement** ;
   - **Required reviewers** : au moins une personne de la direction, qui valide chaque mise
     en production (« Prevent self-review » si deux personnes sont disponibles).
2. Sur le serveur, la **commande forcée** de la clé de déploiement (la clé ne peut alors que
   recevoir les fichiers de déploiement, se connecter au registre et lancer `deployer.sh`
   pour un SHA de commit et l'image de `.env`, sans shell ni redirection de port) :

   ```bash
   sudo install -o root -g root -m 755 deploy/ssh-commande.sh /usr/local/bin/mafoa-deploiement-ssh
   ```

   puis dans `~deploy/.ssh/authorized_keys`, une seule ligne :

   ```text
   restrict,command="/usr/local/bin/mafoa-deploiement-ssh /opt/mafoa" ssh-ed25519 AAAA… deploiement-github
   ```

   Ajouter `from="<adresses>"` **quand c'est possible**, c'est-à-dire si les connexions
   viennent d'adresses fixes (runner auto-hébergé, bastion) : les runners hébergés par GitHub
   n'ont pas d'adresses fixes. Le script est installé hors de `/opt/mafoa` et appartient à
   root : un déploiement ne peut pas le remplacer. Le réinstaller à la main s'il change.
3. Secrets de l'environnement `production` :
   - `DEPLOY_HOST` : IP ou nom du serveur ;
   - `DEPLOY_USER` : `deploy` ;
   - `DEPLOY_SSH_KEY` : clé privée **dédiée** au déploiement (`ssh-keygen -t ed25519 -N ""`),
     dont la clé publique est dans `~deploy/.ssh/authorized_keys` ;
   - `DEPLOY_KNOWN_HOSTS` : empreinte du serveur, obtenue **sur le serveur** ou par la console
     de l'hébergeur (`ssh-keyscan -t ed25519 <hôte>` comparé à
     `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`) ;
   - `DEPLOY_PORT` (facultatif, défaut 22).
4. Variable du dépôt `DEPLOY_ENABLED=true`, en dernier. (Le dossier de déploiement est fixé
   côté serveur, dans `authorized_keys`.)
5. Après la première publication, vérifier que le paquet GHCR est **privé** et lié au dépôt
   (*Packages → Package settings*), pour que le jeton du workflow puisse le lire.

Les actions sont épinglées sur une version exacte (`@v4.2.2`…) et les images Docker sur un
tag précis : les SHA et digests n'ont pas pu être vérifiés lors de la rédaction et n'ont pas
été inventés. Les remplacer par le SHA de commit (actions) et le digest `@sha256:…` (images)
figure dans la checklist.

## 6. Premier déploiement

1. Serveur prêt (§3), DNS propagé, `/opt/mafoa/.env` (et `.env.db`, `.env.sauvegarde`)
   remplis en `chmod 600` (§4).
2. Lancer le workflow « Déploiement » à la main (*Actions → Déploiement → Run workflow*), ou,
   sans GitHub, depuis une copie du dépôt sur le serveur, avec son propre compte
   d'administration :

   ```bash
   sudo -u deploy docker build --target prod -t mafoa-ai:local .   # MAFOA_IMAGE=mafoa-ai dans .env
   sudo -u deploy /opt/mafoa/deploy/deployer.sh local
   ```

3. Vérifier :

   ```bash
   ./deploy/compose.sh ps                   # tous « healthy », beat compris
   curl -fsS https://<domaine>/sante/       # « ok »
   ```

### Premier administrateur

Il n'existe aucune inscription publique et une invitation doit être créée par un admin : le
**seul** compte créé hors invitation est le premier administrateur.

```bash
./deploy/compose.sh exec web python manage.py createsuperuser
```

Utiliser l'adresse de la personne de la direction générale qui administrera l'application (le
compte reçoit le rôle `admin`). À la première connexion, elle active son TOTP (obligatoire en
production) et conserve ses codes de récupération. **Tous les autres comptes** sont ensuite
créés par invitation (*Administration → Invitations → Ajouter*, lien valable 72 h, voir
`README.md`). Pour qu'un deuxième administrateur puisse réinitialiser le TOTP du premier en
cas de perte du téléphone, inviter un second compte `admin` dès le départ.

### Contrôle du chiffrement MFA

Exécuté automatiquement par `deployer.sh` ; à la main :

```bash
./deploy/compose.sh exec web python manage.py rechiffrer_mfa --verifier
```

### Celery beat

Le service `beat` est **obligatoire** : il déclenche les tâches planifiées, dont la purge de
conservation quotidienne et l'anonymisation du journal d'audit (KAN-22 / KAN-31, tâche
`conformite.purge_quotidienne`, 02 h 47), le rattrapage incrémental du site toutes les 15 min
(`site_source.rattrapage`) et la synchronisation complète quotidienne (`site_source.sync_complete_quotidienne`,
03 h 41) — KAN-28, sans effet si `SITE_SYNC_RATTRAPAGE=false`. Il tourne en **une seule instance** (`container_name` fixe : un
`--scale beat=2` est refusé ; deux beat enverraient chaque tâche deux fois). Fuseau des
planifications : `Africa/Casablanca` (`CELERY_TIMEZONE`). Contrôle :

```bash
./deploy/compose.sh logs --tail=50 beat
```

## 7. Sauvegardes

### Clés de chiffrement (une fois)

**Travailler hors du dépôt Git** pour les clés et les sauvegardes (ex. `~/mafoa-secrets/`,
dossier chiffré du poste) : jamais dans une copie du dépôt, même temporairement. Par
précaution, `.gitignore` exclut `*.cle`, `*.age`, `*.dump`, `*.sha256` et
`sauvegarde-destinataires.txt`, et `.dockerignore` exclut `*.cle`, `*.age` et `*.dump`.

Sur un poste d'administration (pas sur le serveur), hors du dépôt :

```bash
age-keygen -o mafoa-sauvegardes.cle      # clé PRIVÉE : coffre de la direction, copie hors ligne
age-keygen -y mafoa-sauvegardes.cle      # clé publique « age1… »
```

Sur le serveur, `/opt/mafoa/sauvegarde-destinataires.txt` contient la ou les clés **publiques**
(une par ligne ; en mettre deux, détenues par deux personnes, évite de tout perdre avec une
seule clé) et **`.env.sauvegarde`** (chmod 600, modèle `deploy/env.sauvegarde.example`) :
`SAUVEGARDE_AGE_DESTINATAIRES=sauvegarde-destinataires.txt`. Le script refuse un fichier qui
contient une clé privée, et un `.env.sauvegarde` lisible par d'autres comptes. Le dossier des
sauvegardes est remis en `chmod 700` à chaque exécution.

### Sauvegarde quotidienne

`deploy/sauvegarde.sh` : `pg_dump` (format custom) chiffré à la volée avec age (aucun dump en
clair sur disque), empreinte SHA-256, suppression des fichiers de plus de 14 jours, envoi
facultatif vers S3. Planification (`/etc/cron.d/mafoa-sauvegarde`) :

```cron
15 2 * * * deploy cd /opt/mafoa && ./deploy/sauvegarde.sh >> /var/log/mafoa-sauvegarde.log 2>&1
```

(Créer `/var/log/mafoa-sauvegarde.log` avec `deploy` pour propriétaire.) Chaque déploiement
fait en plus une sauvegarde `avant-deploiement`.

**Hors serveur** : bucket S3-compatible **distinct** du bucket du site (le script refuse
`mafoamanagement`), dans une autre région ou chez un autre fournisseur de préférence. Clé
d'accès limitée à ce bucket et à l'écriture (`PutObject`) : sur AWS S3 ou MinIO, politique
IAM d'écriture seule ; sur DigitalOcean Spaces, vérifier dans la console le niveau d'accès
le plus restreint proposé pour une clé limitée à un bucket. La rotation distante se fait par
une **règle de cycle de vie** du bucket (ex. suppression après 30 jours), pas par le script,
et le versionnement ou le verrouillage d'objets protège contre l'écrasement.

Une base managée a en général ses propres sauvegardes chez l'hébergeur : elles complètent les
nôtres sans les remplacer (même fournisseur, même compte).

Ne sont **pas** dans la sauvegarde : `.env`, les clés (`MFA_ENCRYPTION_KEY`,
`DJANGO_SECRET_KEY`…), le volume `caddy_data` (certificats, régénérables). Les conserver dans
le coffre de la direction.

### Test de restauration (mensuel, et après tout changement de version de PostgreSQL)

Sur un poste qui détient la clé privée et Docker, avec une sauvegarde récente copiée depuis
le serveur ou le bucket :

```bash
./deploy/restauration.sh --test --identite mafoa-sauvegardes.cle mafoa-<date>-quotidienne.dump.age
```

Le script vérifie l'empreinte, restaure dans une base PostgreSQL 16 **jetable** sur un réseau
Docker isolé, affiche des compteurs (migrations, comptes, candidatures, pièces, décisions,
entrées du journal d'audit, présence du trigger d'ajout seul) puis supprime la base. Noter la
date, le fichier et le résultat dans le registre d'exploitation. Le dump restauré contient des
données personnelles : utiliser un poste maîtrisé et ne rien conserver.

### Restauration réelle

Toujours dans une base **vide** (jamais par-dessus la base en service) :

1. `./deploy/compose.sh stop web worker beat` ;
2. créer une base vide (`mafoa_restauree`) ;
3. `CIBLE_DATABASE_URL='postgres://…/mafoa_restauree?sslmode=require' ./deploy/restauration.sh --vers-base-vide --identite <clé> <fichier>`
   (avec le profil `db`, ajouter `RESTAURATION_RESEAU_DOCKER=mafoa_default` et l'hôte `db`) ;
4. pointer `DATABASE_URL` vers la base restaurée, `./deploy/deployer.sh "$(cat .tag-deploye)"` ;
5. vérifier `/sante/`, une connexion, `rechiffrer_mfa --verifier` (la même
   `MFA_ENCRYPTION_KEY` est indispensable).

## 8. Supervision

- **Disponibilité** : sonde externe sur `https://<domaine>/sante/` toutes les 1 à 5 minutes
  (service de surveillance de l'hébergeur ou autre). `/sante/` répond `ok` (200) ou
  `indisponible` (503, base ou Redis en panne), sans aucun autre détail, sans authentification,
  hors journal d'audit et hors journal des consultations.
- **Exposition de `/sante/` (choix retenu)** : l'endpoint n'est **pas** restreint dans Caddy,
  car les adresses de la sonde externe ne sont pas connues à l'avance (et changent selon le
  service choisi). À la place, le résultat est **mis en cache 5 secondes par processus**
  côté Django (mémoire locale, pas Redis) : une rafale de requêtes ne déclenche qu'un contrôle
  base + Redis par processus gunicorn toutes les 5 s. Si la sonde a des adresses fixes, on
  pourra ajouter dans le Caddyfile un `@sante path /sante/` + `remote_ip` et refuser le reste.
- **Synchronisation du site (KAN-28)** : `./deploy/compose.sh exec web python manage.py
  etat_synchronisation` (dernières synchronisations réussies, dernier webhook accepté, refus
  par motif, erreurs des dernières 24 h, avertissement si plusieurs synchronisations ont été
  **interrompues** : worker arrêté ou durée dépassée, voir `SITE_SYNC_TIME_LIMIT` et
  `SITE_SYNC_COMPLETE_TIME_LIMIT`) ; même information en lecture seule dans l'administration
  (« Synchronisations automatiques », « Webhooks reçus », « Refus de webhooks »). Une
  synchronisation automatique incrémentale **sans aucun changement** n'écrit pas d'entrée
  `sync` au journal d'audit (elle reste dans « Synchronisations automatiques ») ; les
  synchronisations manuelles et complètes, et toute synchronisation qui change quelque chose,
  y sont toujours.
- **Lecture IA automatique après synchronisation** : chaque synchronisation, **y compris les
  synchronisations automatiques** (rattrapage toutes les 15 min, complète quotidienne,
  webhooks), met en file la lecture IA des pièces nouvelles ou modifiées (KAN-41). Une fois
  `ANTHROPIC_API_KEY` renseignée, des pièces partent donc vers l'API Claude sans action
  humaine. Pour l'empêcher : `AI_LECTURE_APRES_SYNC=false` (la lecture se lance alors à la
  main depuis la fiche ou en lot) ; ou `SITE_SYNC_RATTRAPAGE=false` et aucun
  `SITE_WEBHOOK_SECRET` pour arrêter les synchronisations automatiques elles-mêmes.
- **Webhooks du site (KAN-28)** : `/integrations/webhooks/site/` doit rester **joignable depuis
  le serveur du site**, sans authentification par session (seul ce chemin exact est public).
  Dans `deploy/Caddyfile`, les chemins `/integrations/webhooks/*` ont un corps limité à
  16 Kio (`request_body` `max_size 16KiB`, comme `SITE_WEBHOOK_MAX_OCTETS`) et une lecture du
  corps bornée à 10 s (`read_timeout 10s`) ; aucune restriction d'adresse par défaut. Côté
  Django : signature HMAC, horodatage, anti-rejeu, limitation par adresse (réseau /64 en IPv6)
  et plafond global des requêtes non signées (au-delà : 429, rien n'est écrit en base ; les
  429 sont comptés dans le cache et affichés par `etat_synchronisation`). Il
  répond 404 tant que `SITE_WEBHOOK_SECRET` est vide, et 500 si Redis est indisponible (le
  site renvoie plus tard ; le rattrapage couvre l'événement). Le site doit appeler l'URL en
  `https://` (la redirection HTTPS transformerait le POST en GET).
  **Option, liste blanche IP du site** : si le serveur du site a une adresse fixe et connue,
  décommenter dans `deploy/Caddyfile` le bloc `@webhook_hors_site` (`path
  /integrations/webhooks/*` + `not remote_ip <adresse du site>` → `respond 404`). À éviter
  si l'adresse du site peut changer (les webhooks seraient perdus en silence ; le rattrapage
  continuerait). Contrat à transmettre au développeur du site :
  `docs/site/webhooks-a-ajouter.md`.
- **Conteneurs** : `./deploy/compose.sh ps` (sondes intégrées : web via `/sante/`, worker via
  `celery inspect ping`, Redis, PostgreSQL, Caddy). `restart: unless-stopped` relance un
  service arrêté.
- **Journaux** : `./deploy/compose.sh logs -f --tail=100 web worker beat`.
- **À surveiller** : espace disque (images, volumes, sauvegardes), âge de la dernière
  sauvegarde (`ls -lt /var/backups/mafoa | head`), erreurs du worker, expiration des
  certificats (renouvellement automatique par Caddy ; `ACME_EMAIL` reçoit les alertes).

### Journaux et données personnelles

- Application, worker et beat : JSON, une ligne par événement ; pour une exception, seuls le
  type et la pile d'appels sont écrits (jamais le message, qui peut citer une valeur). Les
  messages « tâche réussie » de Celery (qui contiennent le résultat) ne sont pas écrits.
- Filtre `FiltreDonneesPersonnelles` (`config/journalisation.py`) sur le handler de
  production : pour `celery.*`, le texte de l'exception inséré dans le message
  (« Task … raised unexpected: ValueError('…') ») est réduit au type (`ValueError`), et les
  arguments, résultats et traces de tâche sont masqués ; pour `django.db.*`, la requête SQL et
  ses paramètres sont retirés du message (et `django.db.backends` reste au niveau INFO, même
  avec `LOG_LEVEL=DEBUG`). Testé par `tests/test_deploiement.py`.
- Rendu PDF (KAN-49) : `weasyprint` et `fontTools` sont limités au niveau WARNING (au niveau
  INFO, fontTools écrit les glyphes utilisés, donc les lettres des noms imprimés).
- Résultats de tâche Celery (Redis) : jamais relus par l'application, conservés 1 h
  (`CELERY_RESULT_EXPIRES`).
- gunicorn : journal d'accès JSON avec méthode, **chemin sans chaîne de requête**, statut,
  taille, durée ; ni IP, ni User-Agent, ni Referer.
- Caddy : **aucun journal d'accès** (pas de directive `log`).
- Rétention : rotation Docker 5 × 10 Mo par service, donc bornée en taille et non en durée.
  Les chemins contiennent des identifiants de dossiers (`/candidatures/<id>/`) : voir la
  checklist.
- Limite connue : `LOG_FORMAT=texte` (diagnostic ponctuel) écrit les traces Python complètes,
  messages d'exception compris ; ne l'utiliser que le temps d'un diagnostic. Les messages
  écrits par le code du projet ne doivent contenir que des identifiants et des types
  d'erreur (règle à conserver).

## 9. Mise à jour

- **Application** : automatique à chaque merge sur `main` (CI verte), ou workflow manuel.
- **Système** : `unattended-upgrades` ; redémarrer le serveur si le noyau l'exige
  (`restart: unless-stopped` relance la pile).
- **Images de base** (Python, Node, Caddy, Redis, PostgreSQL) : versions épinglées dans
  `Dockerfile` et `docker-compose.prod.yml` ; les monter volontairement (PR dédiée), en
  vérifiant pour PostgreSQL que `SAUVEGARDE_IMAGE_POSTGRES` reste d'une version ≥ au serveur.
- **Rotation de `MFA_ENCRYPTION_KEY`** : voir `README.md` (§ Double authentification).

## 10. Retour arrière

`deployer.sh` conserve la version précédente dans `/opt/mafoa/.tag-precedent` ; les images des
30 derniers jours restent sur le serveur.

- **Sans migration entre les deux versions** :

  ```bash
  cd /opt/mafoa && sudo -u deploy ./deploy/deployer.sh "$(cat .tag-precedent)"
  ```

  (Si l'image n'est plus sur le serveur, se connecter d'abord à GHCR avec un jeton
  `read:packages`, ou relancer le workflow sur l'ancien commit.)
- **Avec migration** : les migrations ne sont jamais annulées automatiquement. Soit corriger
  en avant (nouveau commit), soit restaurer la sauvegarde `avant-deploiement` dans une base
  vide (§7) puis redéployer l'ancienne version sur cette base.
- Les fichiers `docker-compose.prod.yml` et `deploy/` du serveur restent ceux de la dernière
  version copiée ; en cas d'incompatibilité, relancer le workflow sur l'ancien commit, qui
  recopie aussi ces fichiers.

## 11. Checklist « avant données réelles »

À valider, et à tracer dans **KAN-45** (conformité CNDP), avant d'importer le moindre dossier
réel. Tant qu'elle n'est pas complète : `SITE_SOURCE=fixture`, aucune clé `ANTHROPIC_API_KEY`.
Validation par un DPO non requise pour l'instant (décision du PO, 2026-12-29) : les points
ci-dessous sont validés par le PO.

**Conformité**

- [ ] Décision CNDP sur le transfert hors du Maroc (serveur, base, pièces à Francfort ; API
      Claude), déclaration / autorisation et registre des traitements (KAN-45, `CLAUDE.md` §6).
- [ ] `AI_PSEUDONYMIZE=true` ; `AI_VISION_NON_PSEUDONYMISEE=false` sauf validation explicite.
- [ ] Durées de conservation validées ; purge quotidienne (KAN-22) livrée, **beat en service**
      et première exécution vérifiée dans les journaux.

**Base de données**

- [ ] **Rôle PostgreSQL applicatif séparé du propriétaire du schéma** : un rôle propriétaire
      (migrations) et un rôle applicatif (lecture / écriture des données, sans `CREATE` ni
      droit sur la structure). Adapter le déploiement : `migrate` avec le rôle propriétaire.
- [ ] **Le rôle applicatif n'est propriétaire d'aucune table** (ni du schéma) : un
      propriétaire peut supprimer ou désactiver le trigger du journal d'audit, ou remplacer
      ses fonctions (`CREATE OR REPLACE FUNCTION`) ; le trigger ne protège le journal que
      contre le code applicatif (KAN-31). Vérifier : `SELECT tablename, tableowner FROM
      pg_tables WHERE schemaname = 'public';` ne montre jamais le rôle applicatif.
- [ ] À terme : **anonymisation du journal d'audit via une fonction `SECURITY DEFINER`**
      appartenant à un rôle dédié, et **`REVOKE UPDATE, DELETE, TRUNCATE` sur
      `audit_journalaudit`** pour le rôle applicatif (le trigger d'ajout seul reste la
      protection de base).
- [ ] La variable `mafoa.audit_anonymisation` n'est posée ni dans `postgresql.conf`, ni dans
      `PGOPTIONS`, ni par `ALTER ROLE / DATABASE ... SET` (`manage.py check --database
      default` sans erreur `conformite.E010`).
- [ ] Le nom de la base de production **ne commence pas par `test_`** (la dérogation au refus
      de `TRUNCATE` du journal ne vaut que pour les bases de test ; contrôle
      `conformite.E011` : `manage.py check --deploy` et `migrate` échouent).
- [ ] Connexion TLS à la base managée (`sslmode=require`), accès limité au serveur.

**Secrets**

- [ ] `MFA_ENCRYPTION_KEY` générée, sauvegardée hors serveur (coffre), distincte de la clé de
      développement ; `rechiffrer_mfa --verifier` OK.
- [ ] `CONSERVATION_EXCLUSION_CLE` (KAN-22) : **32 octets minimum** (espaces exclus,
      vérifié au démarrage), générée aléatoirement, sauvegardée **comme
      `MFA_ENCRYPTION_KEY`** (coffre, hors serveur, jamais avec les sauvegardes de la base).
      Ne jamais la changer sans ré-enrobage : en cas de fuite, ancienne clé dans
      `CONSERVATION_EXCLUSION_CLES_ENROBEES`, nouvelle clé, puis
      `manage.py reenrober_cle_exclusion --acteur <admin>` ; les anciennes clés restent à
      sauvegarder.
- [ ] `DJANGO_SECRET_KEY`, `REDIS_PASSWORD`, `POSTGRES_PASSWORD` uniques à la production.
- [ ] `.env`, `.env.db`, `.env.sauvegarde` en `chmod 600` ; `.env` sans aucune variable
      `SAUVEGARDE_*` ni `POSTGRES_PASSWORD` (vérifié par `deployer.sh`) ; aucun secret dans
      GitHub en dehors des secrets de l'environnement `production`.
- [ ] Clés age et sauvegardes manipulées **hors du dépôt Git** (aucun `*.cle`, `*.age`,
      `*.dump` dans une copie du dépôt).

**Exploitation**

- [ ] Sauvegardes chiffrées actives (cron), envoi hors serveur vers un bucket distinct du site,
      **test de restauration réussi** et consigné.
- [ ] Bucket de sauvegarde avec **versionnement ou verrouillage d'objets (object lock)** activé,
      règle de cycle de vie pour la durée de conservation distante, clé limitée à l'écriture.
- [ ] **Journaux d'accès du reverse proxy et de gunicorn** (ils contiennent des URL avec des
      identifiants de dossiers) : filtrage ou durée de conservation limitée et documentée. Par
      défaut, Caddy n'écrit aucun journal d'accès et gunicorn n'écrit pas la chaîne de
      requête ; la rotation Docker borne la taille (5 × 10 Mo par service) mais pas la durée.
      Si une durée maximale est exigée : pilote `journald` avec `MaxRetentionSec`, ou
      collecteur avec rétention fixée.
- [ ] Supervision de `/sante/` et alerte en place ; pare-feu vérifié (seuls 22, 80, 443).
- [ ] Deux comptes `admin` avec TOTP actif ; codes de récupération conservés.
- [ ] HSTS : `includeSubDomains` / `preload` compatibles avec le domaine choisi.
- [ ] Environnement GitHub `production` : **Deployment branches = `main` uniquement** et
      **Required reviewers** (obligatoires avant `DEPLOY_ENABLED=true`, §5).
- [ ] Clé SSH de déploiement restreinte dans `authorized_keys` : `restrict,command=` vers
      `/usr/local/bin/mafoa-deploiement-ssh` (obligatoire), `from=` si les adresses sont fixes.
- [ ] **Épingler par SHA ou digest** : actions GitHub par SHA de commit (au lieu de
      `@v4.2.2`…), images Docker (`Dockerfile`, `docker-compose.prod.yml`, images des
      scripts de sauvegarde) par digest `@sha256:…`. Non fait dans KAN-23 : SHA et digests non
      vérifiables lors de la rédaction, aucun n'a été inventé.

## 12. Questions à trancher par le PO

1. **Nom de domaine** : sous-domaine de `mafoamanagement.com` ou domaine dédié ? Qui gère la
   zone DNS ? (Impact HSTS `includeSubDomains`/`preload` sur le domaine parent.)
2. **E-mails** (réinitialisation du mot de passe) : SMTP existant de Mafoa, ou service
   d'envoi (ex. Brevo) ? Adresse d'expédition ?
3. **Budget** mensuel d'hébergement (serveur, base managée ou non, stockage des sauvegardes).
4. **Région / hébergeur** : DigitalOcean Francfort (défaut) ou hébergeur au Maroc, selon la
   décision CNDP.
5. **Base** : managée (recommandé) ou dans compose (profil `db`) ?
6. **Sauvegardes hors serveur** : quel fournisseur / bucket, quelle durée de conservation
   distante, qui détient les clés privées age (deux personnes) ?
7. **Validation des mises en production** : qui approuve l'environnement GitHub `production` ?
8. **Durée de conservation des journaux techniques** (accès et application).

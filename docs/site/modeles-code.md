# Modèles du site relevés dans le code source (KAN-25)

Source : archive du code source du site mafoamanagement.com transmise par le PO (dépôt
`recrut_master`, branche principale). Lecture seule : aucun fichier de l'archive n'a été exécuté,
aucune dépendance installée. Ce document **décrit** le code ; il n'en recopie ni extrait
exploitable, ni secret, ni donnée personnelle. Les noms de tables et de colonnes sont déduits des
modèles et des migrations (convention Django `app_modele`, aucun `db_table` personnalisé dans le
projet) : à confirmer une fois l'accès en lecture obtenu (`inspectdb`).

Il complète et **corrige** :
- `docs/site/cartographie-site-public.md` (pages publiques) ;
- `docs/site/modeles-admin.md` (formulaires vides de l'admin).

Les corrections importantes sont signalées par **⚠ corrige**.

---

## 1. Vue d'ensemble

| Sujet | Constat dans le code |
|---|---|
| Framework | Django **5.1.15** (`requirements_lunix.txt`) ; le runbook indique que la production tournait encore en 5.1.4 avant la « release médias privés » (voir §6). Python ≥ 3.10. |
| Apps métier | `users` (compte), `condidat` (profil candidat, référentiels), `concours`, `job_offer`, `backend` (back-office, exports, API internes), `core` (site public, fichiers privés, envois directs), `deliveries` (liens de livraison), `mailing` (campagnes e-mail), `ats` (prototype de scoring OpenAI, **non branché**). Autres : Wagtail 6.3 (CMS sous `/cms/`), django-filer, allauth 65.14, django-axes, captcha, rosetta, maintenance_mode, ckeditor-5. |
| Base de données | PostgreSQL via `psycopg2` quand `DB_ENGINE=postgres` (SQLite sinon, développement). Hôte, nom et utilisateur en variables d'environnement : l'hébergement réel n'est pas dans le code. Les `JSONField` sont donc des `jsonb`. `DEFAULT_AUTO_FIELD = BigAutoField`. |
| Fuseau | `TIME_ZONE = "Etc/GMT-1"` (UTC+1 **fixe**, sans le passage à UTC+0 du Maroc pendant le Ramadan), `USE_TZ = True` : les `DateTimeField` sont stockés en UTC (`timestamptz`) ; les dates/heures limites sont des `DateField` + `TimeField` **sans fuseau**, interprétés en UTC+1. |
| Langues | `fr` seulement ; `modeltranslation` installé mais aucun champ traduit (pas de colonnes `_fr`). |
| Stockage des fichiers | django-storages S3 sur DigitalOcean Spaces quand `USE_AWS_STORAGE=True`. **Deux stockages médias** : `default` (public, ACL `public-read`, URL non signée) et `private` (ACL `private`, URL signée). Les deux écrivent sous le préfixe d'objet **`media/`** du même bucket ; statiques sous `static/`. Un nom de `FileField` en base est **relatif** à `media/` : clé d'objet = `media/` + nom. |
| Fichiers privés | CV (`condidat.CandidateProfile.resume`), photo de profil (`profile_picture`), document de candidature à un concours (`concours.ConcourApplication.documents`). Tout le reste (logos, avis de concours, résultats, actualités, images CKEditor) est public. |
| URL signées | Générées à la demande (calcul local, sans appel au bucket) : **5 min** pour un téléchargement (`FILE_DOWNLOAD_URL_TTL=300`), **1 h** pour les images affichées (`PRIVATE_IMAGE_URL_TTL`, réutilisée 30 min via le cache), **10 min** pour un envoi direct navigateur → bucket (`DIRECT_UPLOAD_URL_TTL`, PUT présigné). Plafond technique 7 jours. Aucune URL signée n'est plus stockée en base (la colonne `signed_url` est obsolète, voir §2.4). |
| Envois directs | Mode optionnel (`USE_SIGNED_URLS=True`) : le navigateur dépose dans `media/tmp/uploads/<type>/<dossier opaque>/…`, le serveur relit, valide et recopie sous le chemin définitif ; nettoyage nocturne des fichiers temporaires. |
| Liens de livraison | App `deliveries` : liens durables `/d/<jeton>/` placés dans les exports Excel remis aux clients, qui redirigent vers une URL signée de 5 min. Validité **365 jours par défaut, 1 095 jours au maximum**, révocables, chaque ouverture journalisée (IP, navigateur). Seule l'empreinte SHA-256 du jeton est en base. |
| Migration de bucket | Commandes `migrate_media_bucket`, `verify_private_media`, `cleanup_private_files` et `docs/private-media-runbook.md` : les fichiers sont **copiés vers un NOUVEAU bucket** (listing restreint, pas de politique de bucket, clé limitée à ce bucket) ; l'ancien bucket est seulement lu. Les clés d'objet ne changent pas. **Le nom du bucket cible n'est pas dans le code** : celui relevé sur le site public peut changer. |
| Celery | Celery 5.4, broker Redis, résultats en base (`django_celery_results`, `CELERY_RESULT_EXTENDED=True` : arguments des tâches conservés), planification `django_celery_beat`. Tâches : e-mails (confirmation, rapport quotidien, comptes allauth, rapports d'erreur), campagnes de mailing (démarrage chaque minute, lots), nettoyages nocturnes (liens de livraison, envois temporaires). Aucune tâche de traitement des candidatures. |
| OpenAI | `ats/scoring_engine.py` : lit un CV (PyMuPDF, repli OCR Tesseract), envoie à `gpt-4o` la description du poste, des pondérations fixes, **le snapshot complet du profil** et le texte du CV, reçoit un score 0-100 + forces/faiblesses en JSON. **Aucune vue, tâche ni URL ne l'appelle** : seul un script manuel à la racine (`test_ats.py`) l'exécute sur **toutes** les candidatures de concours. Le résultat n'est stocké nulle part. Prototype abandonné ou en attente. |
| API | DRF 3.15 utilisé seulement pour des appels AJAX internes, **authentification par session** : CRUD des langues/certificats/expériences/diplômes du candidat connecté, liste et suppression de ses candidatures à des offres, CRUD superutilisateur des fonctions, secteurs et établissements, enregistrement des accès clients aux concours, URL présignées d'envoi. **Aucune API de lecture utilisable par notre application** (pas de jeton). |
| Webhooks / signaux | Aucun webhook sortant. Un seul signal : création d'un `CandidateProfile` vide à la création d'un compte. Le snapshot de profil est construit dans `save()` des candidatures (pas un signal). |
| Rôles | `users.MyCustomUser.user_type` : `1` candidat, `2` recruteur, `3` staff (informatif). Les droits réels viennent de `is_superuser` (administrateurs Mafoa) et `is_staff` non superutilisateur = **comptes clients**, qui voient les candidatures des seuls postes de concours auxquels un superutilisateur leur a donné accès (`Concour.staff_access_users`). |
| Admin | `/mad1009/` (Django admin), back-office maison `/backend/`, CMS `/cms/`. |

---

## 2. Modèles métier détaillés

Notation : `null` = colonne nullable ; « requis » = obligatoire dans le formulaire du candidat.
Tous les `created_at` / `updated_at` sont `auto_now_add` / `auto_now` (mis à jour à chaque
`save()` Django, **pas** par une mise à jour SQL en masse).

### 2.1 Référentiels (`condidat`)

| Modèle → table | Champs | Remarques |
|---|---|---|
| `Sector` → `condidat_sector` | `id` bigint, `name` varchar(100) **unique** | Secteurs d'activité. Servent **aussi** de « spécialité / domaine d'étude » d'une candidature à un concours (voir 2.4). Données initiales : `data/sectors.json` (50 libellés), **différentes de la production** (40 libellés, ids 1-54 avec trous, libellés fusionnés) : lire la table, pas le fichier. Pas d'horodatage. |
| `JobFunction` → `condidat_jobfunction` | `id` bigint, `name` varchar(100) **unique** | Fonctions. Le fichier initial `data/fonctions.json` contient **39 familles de métiers** (Achats / Supply Chain, Audit / Conseil, RH / Personnel / Formation…, plus une valeur vide) ; la production a en plus les **fonctions hiérarchiques 40 à 52** (Directeur … Ingénieur / Cadre) vues sur le site public. Les deux familles cohabitent dans la même table. Gérées par les superutilisateurs. |
| `DomaineEducation` → `condidat_domaineeducation` | `id`, `name` unique | Liste proposée pour le « domaine d'études » du profil (le champ du profil reste du texte libre). |
| `concours.DiplomeType` → `concours_diplometype` | `id`, `diplome` varchar(255) | « Types de diplôme » acceptés par un poste (M2M `concours_concour_diplome_types`, colonnes `concour_id`, `diplometype_id`). Éditable dans le formulaire de poste du back-office. Contenu inconnu (à lire). |

Choix (énumérations codées dans le modèle, pas de table) :

- **Niveau d'études** (`CandidateProfile.EducationLevelChoices`, réutilisé par les postes et les
  offres) : `SANS`, `QUALIFICATION_AVANT_BAC`, `NIVEAU_BAC`, `Bac`, `Bac+2`, `NIVEAU_BAC+2`,
  `Bac+3`, `Bac+5`, `Plus Bac+5`. Pas de `Bac+4` ni de doctorat.
- **Niveau d'expérience du profil** : `<1`, `1-2`, `3-5`, `5-10`, `>10` (pas de « 0 »).
- **Niveau d'expérience d'une offre** : `0`, `<1`, `1-2`, `3-5`, `5-10`, `>10` + texte libre
  `libre_experience_level` (plusieurs niveaux séparés par `/`).
- **Salaire actuel** (tranches) : `<4000`, `4000-6000`, `6000-10000`, `10000-20000`, `>20000`.
- **Civilité** : `M` (Monsieur), `MME` (Madame), `MLLE` (Mademoiselle).
- **Mention** (candidature concours) : `PASSABLE`, `Assez_Bien`, `BIEN`, `TRES_BIEN`
  (casse irrégulière : comparer tels quels).
- **Langues** : 13 codes (`ARABIC`, `FRENCH`, `ENGLISH`, `SPANISH`, `AMAZIGH`…, `OTHER`) ;
  maîtrise `BEGINNER`, `INTERMEDIATE`, `ADVANCED`, `FLUENT`.
- **Offre** : type de contrat `CDI`, `CDD`, `INTERNSHIP`, `INTERIME` ; mode de travail
  `NO` (présentiel), `YES` (télétravail), `HYBRID` (aussi utilisé par les postes de concours).

### 2.2 Compte (`users.MyCustomUser` → `users_mycustomuser`)

`AbstractUser` sans `username` : `id` bigint, `email` **unique** (identifiant de connexion),
`first_name`, `last_name` (non saisis par les candidats), `user_type` varchar(55) null
(`1`/`2`/`3`), `is_active`, `is_staff`, `is_superuser`, `date_joined`, `last_login`, `password`.
Vérification d'e-mail allauth **facultative** (`ACCOUNT_EMAIL_VERIFICATION="optional"`, table
`account_emailaddress.verified`). Accès clients : M2M `concours_concour_staff_access_users`
(`concour_id`, `mycustomuser_id`).

### 2.3 Profil candidat = CVthèque (`condidat.CandidateProfile` → `condidat_candidateprofile`)

Un profil par compte, créé vide par signal à l'inscription, **mis à jour sur place**.

| Colonne | Type | Formulaire candidat | Correspondance / remarque |
|---|---|---|---|
| `id` | bigint | — | identifiant du profil (≠ id du compte) |
| `user_id` | FK 1-1 → `users_mycustomuser`, CASCADE | — | **c'est le compte, pas le profil, que référencent les candidatures** |
| `gender` | varchar(10) null, `M`/`MME`/`MLLE` | **requis** | civilité = sexe déduit : donnée sensible |
| `full_name` | varchar(255) null | requis | **nom complet en un seul champ** ; « profil complété » de fait = `full_name` non nul |
| `email` | varchar null | requis | e-mail de contact, **peut différer** de `users_mycustomuser.email` |
| `phone_number` | varchar(15) null | requis | |
| `cin` | varchar(10) null **unique** | requis | unicité en base entre profils |
| `birth_date` | date null | requis | |
| `linkedin_url` | url null | facultatif | |
| `address` | text null | requis | |
| `city`, `country` | varchar(100) null | requis | |
| `region` | varchar(100) null | facultatif | |
| `current_job_title` | varchar(100) null | facultatif | poste actuel |
| `current_function_id` | FK `condidat_jobfunction` null | facultatif | |
| `current_sector_id` | FK `condidat_sector` null | facultatif | |
| `experience_level` | varchar(5) null | facultatif | tranche (`<1` … `>10`) |
| `current_salary` | varchar(20) null | facultatif | tranche de salaire |
| `job_search_country` | varchar(100) null | facultatif | seul « souhait » existant |
| `education_level` | varchar(100) null | requis | code de niveau (2.1) |
| `education_field` | varchar(100) null | facultatif | domaine d'études, texte libre |
| `resume` | FileField privé, varchar(255) null | requis seulement pour postuler à une **offre** ; masqué pour un concours si `allow_cv_and_picture` est faux | CV : `.pdf`, `.doc`, `.docx`, **≤ 1 Mo** |
| `profile_picture` | ImageField privé null | facultatif | `.jpg`/`.jpeg`/`.png` ≤ 1 Mo |
| `bio` | text null | facultatif (masqué si formulaire simplifié) | « À propos de moi » |
| `profile_completed` | bool | — | **jamais renseigné par le code** (toujours faux) : inutilisable |
| `created_at`, `updated_at` | timestamptz | — | `updated_at` ne bouge **pas** quand seules les sous-listes changent |

Sous-tables (FK `candidate_profile_id`, CASCADE, **aucun horodatage**) :
`condidat_workexperience` (`job_title`, `company`, `function_id`, `sector_id`, `start_date`
requis, `end_date` null = en cours, `city`, `country`), `condidat_educationdiplome`
(`institution`, `degree`, `field_of_study`, `start_date` requis, `end_date` null),
`condidat_language` (`language`, `proficiency`), `condidat_certificate` (`certificate_name`,
`institution`, `issue_date`). Saisies une par une (API AJAX), doublons refusés par `save()`.
**Masquées dans le parcours de candidature quand le concours a `simplified_form=True`
(valeur par défaut)** : pour la plupart des concours, le candidat ne remplit ni expériences
datées ni diplômes détaillés.

Chemins des fichiers (stockage privé) :
- CV : `cv/u-<24 hex>/<uuid4><ext>` ; anciens fichiers : `resumes/…` puis `cv/user_<CIN>/…` ;
- photo : `profile_picture/u-<24 hex>/<uuid4><ext>` ; anciens : `profile_pictures/…`, `profile_picture/user_<CIN>/…`.
`u-<24 hex>` est un HMAC de l'id du compte (clé dérivée du `SECRET_KEY` du site) : on ne peut
pas le recalculer, il faut lire le nom en base. Le candidat peut **remplacer ou supprimer** son CV
à tout moment.

### 2.4 Concours

**Établissement** (`concours.Etablissement` → `concours_etablissement`) : `id` **uuid**,
`etablissement_name`, `description`, `image` (public `etablissements/`), `show_in_home`,
`order`, `created_at`, `updated_at`. Pas de ville ni de type public/privé.

**Concours = « bundle »** (`concours.ConcourBundle` → `concours_concourbundle`) :

| Colonne | Type | Remarque |
|---|---|---|
| `id` | **uuid** | |
| `title` | varchar(255) **unique** | |
| `slug` | varchar(255) unique null | généré une fois à la création, jamais régénéré |
| `etablissement_id` | FK uuid null (SET_NULL) | organisme |
| `description` | HTML (CKEditor) null | contient souvent la règle « un seul poste » en clair |
| `image` | public `concour_bundles/` | logo |
| `number_of_positions` | int | **saisi** à la main (≠ somme des postes) |
| `allow_cv_and_picture` | bool, défaut faux | demande CV et photo dans le parcours |
| `simplified_form` | bool, défaut **vrai** | masque expériences, diplômes, langues, certificats, bio |
| `active` | bool « Publiée » | |
| `archived` | bool | masqué des listes |
| `allow_multipe_applications_in_multiple_posts` | bool, défaut faux | **autorise plusieurs postes par concours** |
| `created_at`, `updated_at` | timestamptz | |

**Poste de concours** (`concours.Concour` → `concours_concour`) :

| Colonne | Type | Remarque |
|---|---|---|
| `id` | **uuid** | identifiant stable |
| `bundle_id` | FK uuid (CASCADE) | |
| `title` | varchar(255) | l'affectation est souvent entre parenthèses dans le titre |
| `adress` | varchar(255) null | « Adresse » : lieu d'affectation probable |
| `description`, `missions`, `conditions`, `required_documents` | HTML null | les critères (spécialité, expérience) sont **en texte libre** ici ou dans l'avis PDF |
| `slug` | varchar(255) unique null | `<établissement>-<titre>-<4 chiffres aléatoires>` |
| `remote_work` | `NO`/`YES`/`HYBRID` | |
| `number_of_positions` | int | |
| `sector_id`, `function_id` | FK null | |
| `required_education_level` | code de niveau, null | |
| `diplome_types` | M2M `concours_diplometype` | types de diplôme acceptés (structuré, rarement exploité) |
| `tags` | varchar(50) null | |
| `publication_date` | date **non null** | |
| `application_deadline` | date null | |
| `application_deadline_time` | time null | heure locale UTC+1 ; sans heure = fin de journée |
| `allow_documents` | bool défaut vrai | faux = candidature **sans document** |
| `number_of_documents` | int | indicatif (affiché dans le formulaire), non contrôlé |
| `is_active` | bool | |
| `posted_by_id` | FK compte | |
| `avis` | FileField **public**, `concour_avis/<slug>/<uuid><ext>` | avis de recrutement PDF |
| `step_1` … `step_7`, `step_1_date` … `step_7_date` | varchar(255) / date null | **étapes** : libellé libre (liste suggérée) + date ; l'étape 1 vaut « Candidature » à la date de publication par défaut ; l'étape courante est **calculée** (dernière étape dont la date est passée) |
| `staff_access_users` | M2M comptes clients | |
| `created_at`, `updated_at` | timestamptz | |

Statut « Postulation terminée » : **calculé** à partir de `application_deadline(+_time)` ; aucun
statut stocké. Pas de spécialités ni d'expérience min./max. structurées.

**Actualités et résultats** (`concours_recrutmentnews`, `concours_recrutmentresult`) : `id`
uuid, `concour_id` (rattachés au **poste**), `title`, `content` HTML, `media_file` **public**
(`concour_news/`, `concour_results/`), `published`, `publish_date`, horodatages. Ce sont des
**publications** (listes de convoqués, résultats) en HTML ou fichier joint, consultables par
**tout utilisateur connecté**. Aucun lien vers les candidatures.

### 2.5 Candidature à un poste de concours (`concours.ConcourApplication` → `concours_concourapplication`)

| Colonne | Type | Libellé candidat (formulaire) | Libellé admin | Remarque |
|---|---|---|---|---|
| `id` | **uuid** | — | — | identifiant stable |
| `candidate_id` | FK bigint → `users_mycustomuser` (CASCADE) | — | Candidat | **⚠ corrige** : le compte, pas le profil |
| `concour_id` | FK uuid → `concours_concour` (CASCADE) | — | Concour | le **poste** |
| `current_diplome` | varchar(255) **requis** | « Diplôme demandé » | Diplôme actuel | texte libre (« DUT, Licence, Master… ») |
| `diplome_name` | varchar(255) null | « **Spécialité de diplôme** » | « Autre diplôme préciser » | texte libre ; c'est la colonne « Spécialité » des exports Excel du site |
| `diplome_date` | date null | « Date d'obtention » | | |
| `sector_id` | FK **`condidat_sector`** null | « Domaine d'étude » | « Spécialité » | **⚠ corrige** : pas un référentiel de spécialités, c'est la liste des **secteurs** |
| `other_diplomes` | varchar(255) null | « Autres diplômes » | « Autre spécialité préciser » | texte libre |
| `mention` | varchar(20) **requis** | « Mention » | | codes 2.1 |
| `etablissement` | varchar(255) requis | « Établissement » | | école / université du diplôme |
| `city`, `country` | varchar(255) requis | « Ville », « Pays » | | placés dans le bloc diplôme : probablement le lieu de l'établissement (à confirmer) |
| `profile_snapshot` | jsonb null | — | Snapshot du profil | voir ci-dessous |
| `documents` | FileField **privé**, varchar(1000) null | « Documents » | | voir ci-dessous |
| `signed_url` | varchar(1000) null | — | URL signée | **⚠ corrige** : obsolète, ni lue ni écrite ; contenait la **clé d'objet** d'un ancien envoi direct, recopiée dans `documents` par la migration 0029 |
| `created_at` | timestamptz | — | | **date de candidature** |
| `updated_at` | timestamptz | — | | change si un superutilisateur modifie la candidature ou le snapshot |

Contrainte : `unique_together (candidate_id, concour_id)` = **un dépôt par poste**. Aucun statut,
aucune note, aucune décision : présélection, convocation et résultats **n'existent pas par
candidat** côté site.

**Règle « un poste par concours »** : contrôlée **uniquement dans la vue** de candidature (pas en
base), et **désactivable** par concours (`allow_multipe_applications_in_multiple_posts`). Pas de
verrou : deux envois simultanés peuvent passer ; un superutilisateur peut créer ou modifier des
candidatures dans l'admin sans ce contrôle. Notre base doit donc accepter des exceptions (§5).

**Modification / retrait** : le candidat ne peut **ni modifier ni retirer** une candidature à un
concours (vue de modification désactivée, avertissement « vous ne pourrez plus modifier »). Les
**superutilisateurs** peuvent modifier les champs, le document et le snapshot depuis le
back-office, **sans historique**.

**Champ « Documents »** (**⚠ corrige** la question 1 de `modeles-admin.md`) :
- **un seul fichier PDF**, « contenant uniquement les pièces demandées, regroupées dans un seul
  fichier PDF conformément au classement de l'avis de recrutement » ;
- obligatoire quand le poste a `allow_documents=True` ; aucun document sinon ;
- contrôles serveur : extension `.pdf`, en-tête `%PDF-` réel, **au moins 2 pages**, PDF non
  chiffré, **≤ 4 Mo** (`MAX_DOCUMENT_SIZE`), lecture bornée (anti-bombe). Pas d'archive ;
- type MIME enregistré imposé par le serveur (`application/pdf`) ;
- chemin (stockage privé) : `concour_applications/<slug du concours ou uuid>/<slug du poste ou
  uuid>/u-<24 hex>/<uuid4>.pdf` → clé d'objet `media/concour_applications/…`. Anciens
  dépôts : `…/user_<CIN>/…` (le **CIN est dans le chemin**) ; très anciens : `concour_user_data/…`.
  Les règles de contrôle n'existaient pas toujours : un ancien dépôt peut ne pas respecter ces
  limites.

**Snapshot du profil** (`profile_snapshot`, construit une seule fois à la création) — structure
exacte :

```text
full_name           texte
gender              code M | MME | MLLE              (sensible)
email, phone_number, cin
birth_date          "JJ/MM/AAAA" à la création ; "AAAA-MM-JJ" après une modification
                    par un superutilisateur (formats mélangés)
linkedin_url, address, city, country, region
current_job_title
current_function    LIBELLÉ de la fonction (pas l'id)
current_sector      LIBELLÉ du secteur
experience_level    LIBELLÉ affiché (« De 3 à 5 ans d'expérience »), pas le code
current_salary      CODE de tranche (« 6000-10000 »)
education_level     LIBELLÉ affiché (« Bac +5 », « Niveau Bac +2 »), pas le code
education_field     texte
languages[]         { language: CODE, proficiency: LIBELLÉ }
certificates[]      { certificate_name, institution, issue_date "AAAA-MM-JJ" | null }
work_experiences[]  { job_title, company, function (libellé), sector (libellé),
                      start_date "AAAA-MM-JJ", end_date "AAAA-MM-JJ" | null, city, country }
educations[]        { institution, degree, field_of_study, start_date, end_date | null }
```

Toutes les valeurs peuvent être `null`. Les libellés dépendent de la langue active au moment
de l'enregistrement. Les listes sont souvent **vides** pour les concours en formulaire simplifié.

### 2.6 Offres d'emploi (`job_offer`)

**Offre** (`JobOffer` → `job_offer_joboffer`) : `id` **bigint** (celui de `?apply=`), `title`,
`description` HTML, `short_description`, `company_name` (texte, **pas d'entité Entreprise**),
`company_description`, `anonymous_company` bool (« Confidential Company »), `company_image`
(public), `location` (« Région »), `address`, `city` (plusieurs villes séparées par `/`),
`country`, `remote_work`, `slug` unique (`<titre>-<nombre aléatoire>`), `job_type`, `sector_id`,
`function_id`, `salary_range` (texte), `number_of_positions`, `tags`, `publication_date`,
`application_deadline` (date null, sans heure), `experience_level` (code), `libre_experience_level`,
`required_education_level` (code), `is_active`, `posted_by_id`, `created_at`, `updated_at`.

**Candidature à une offre** (`JobApplication` → `job_offer_jobapplication`) : `id` **bigint**,
`user_id` (compte, CASCADE), `job_offer_id` (CASCADE), `applied_at`, `profile_snapshot` jsonb
(même structure, `birth_date` au format `AAAA-MM-JJ`). `unique_together (user_id, job_offer_id)`.
**Pas d'`updated_at`, pas de document propre** : la pièce est le **CV courant du profil**, non
figé (le candidat peut le remplacer après coup). Le candidat peut **supprimer** sa candidature
(suppression physique). Pas de statut.

### 2.7 Livraisons (`deliveries`) et mailing (`mailing`)

- `deliveries_exportdelivery` (uuid ; type `concour` / `job_offer` / `candidates`, destinataire,
  objet, filtres, nombre de lignes et de liens, auteur, validité, révocation, purge),
  `deliveries_deliverylink` (empreinte du jeton, type `doc` / `cv`, **nom de fichier figé** à
  l'export, FK vers la candidature concours, la candidature offre ou le profil, compteur
  d'ouvertures), `deliveries_deliveryaccesslog` (date, IP, navigateur, résultat ; conservé 365 j).
  Utile pour savoir **quels dossiers ont été remis à quel client** ; non nécessaire au MVP.
- `mailing_*` : fournisseurs d'envoi (secret chiffré en base), listes figées construites depuis
  les profils, les candidatures concours ou offres, campagnes, destinataires avec **suivi
  d'ouverture et de clic** (IP, navigateur), liste de désinscription globale. Hors périmètre.

### 2.8 Autres tables

`core_siteinfo`, `core_bannersection`, `core_contactmodelform` (formulaire de contact : nom,
e-mail, téléphone, message), `core_emailnoifiers`, `backend_featuredcompany`,
`backend_testimonial`, tables Wagtail, filer, allauth, axes, celery. Sans intérêt pour nous, sauf
`account_emailaddress` (e-mail vérifié ou non).

---

## 3. Correspondance avec notre modèle

### 3.1 Objets

| Site (table) | Chez nous (`apps/recruitment`, DTO) | `source_id` recommandé | Écarts |
|---|---|---|---|
| `concours_etablissement` | `Organisation` (`type=public`) / `OrganisationDTO` | `ET-<uuid>` | pas de ville |
| `job_offer_joboffer.company_name` + `anonymous_company` | `Organisation` (`type=prive`) | à dériver (nom normalisé) : **aucun identifiant stable** côté site | entreprise = texte libre ; une coquille crée une autre « organisation » |
| `concours_concourbundle` | `Concours` / `ConcoursDTO` | `CB-<uuid>` | `statut` à dériver (`active`, `archived`, dates des postes) ; dates absentes au niveau concours (min/max des postes) ; à ajouter : `autorise_plusieurs_postes`, `formulaire_simplifie`, nombre de postes saisi |
| `concours_concour` | `PosteConcours` / `PosteConcoursDTO` | `PC-<uuid>` | `niveau_etudes_min` ← code de niveau (table 3.2) ; `secteur` ← `condidat_sector.name` (+ id) ; `fonction` ← id 40-52 (3.2) ; `date_limite` = date **+ heure** UTC+1 ; `conditions` → `autres_criteres` ; `required_documents` (HTML) → aide à `pieces_obligatoires` ; `adress` → `ville` (à valider) ; `specialites_acceptees` et expérience min./max. **absentes** (extraction IA de la description / de l'avis + validation humaine) ; à ajouter : étapes 1-7, `diplome_types`, référence de l'avis |
| `concours_recrutmentresult` / `…news` | — (nouveau) | `RR-<uuid>` / `RN-<uuid>` | publications par poste, utiles au tableau de bord et aux exports « listes » |
| `job_offer_joboffer` | `OffreEmploi` / `OffreEmploiDTO` | `JO-<id>` | `type_contrat` ← `job_type` ; `mode_travail` ← `remote_work` ; `experience_*` ← tranche ; `competences` absentes (texte de la description) ; `statut` ← `is_active` + date limite ; `entreprise_confidentielle` ← `anonymous_company` |
| `users_mycustomuser` + `condidat_candidateprofile` | `Candidat` / `CandidatDTO` | `U-<id du compte>` (les candidatures pointent vers le compte) | **nom complet unique** alors que nous avons `nom` + `prenom` obligatoires ; `sexe` ← civilité (`M`→H, `MME`/`MLLE`→F) **pour le contrôle des biais uniquement** ; pour une candidature, prendre l'identité du **snapshot** (état au dépôt) |
| `concours_concourapplication` | `Candidature` `type=concours` / `CandidatureDTO` | `CA-<uuid>` | `date_candidature` ← `created_at` ; `date_mise_a_jour` ← `updated_at` ; `donnees_declarees` (3.3) |
| `job_offer_jobapplication` | `Candidature` `type=offre` | `JA-<id>` | pas de date de mise à jour ; pièce = CV du profil |
| `condidat_candidateprofile` (CVthèque) | `Candidature` `type=spontanee` + `DetailsSpontanee` (si le PO confirme, §4) | `CP-<id du profil>` | aucun souhait structuré ni consentement |
| `concours_concourapplication.documents` | `Piece` `type=dossier` / `PieceDTO` | `CA-<uuid>-doc` | `storage_key` = `media/` + nom ; `content_type` `application/pdf` ; `recue_le` ← `created_at` |
| `condidat_candidateprofile.resume` | `Piece` `type=cv` | `U-<id>-cv-<sha256 court>` (le CV change : une nouvelle version = une nouvelle pièce) | PDF, DOC ou DOCX ≤ 1 Mo ; rattachée aux candidatures à des offres et à la candidature spontanée |
| `profile_picture` | — | — | **jamais importée** |
| — | `GrilleEvaluation`, `Score`, `VerificationEligibilite`, `Anomalie`, `Decision`, statuts | — | rien côté site : **notre application est la seule source** de ces informations |

### 3.2 Référentiels (à intégrer à KAN-44)

| Référentiel | Site | Chez nous aujourd'hui | Correspondance proposée |
|---|---|---|---|
| Niveau d'études | 9 codes (2.1) | `NiveauEtudes` 0/2/3/4/5/8, `parse_niveau` sur texte libre | table explicite : `SANS` → « pas de minimum » pour un poste / inconnu pour un candidat ; `QUALIFICATION_AVANT_BAC`, `NIVEAU_BAC` → **infra-Bac** (nouveau niveau, ex. -1) ; `Bac` → `BAC` ; `NIVEAU_BAC+2` → **Bac non complété à +2** : à traiter comme `BAC` (diplôme validé le plus haut) avec mention « à vérifier » si le poste exige Bac+2 ; `Bac+2`, `Bac+3`, `Bac+5` directs ; `Plus Bac+5` → `BAC_5` (au moins). Le snapshot porte le **libellé** (« Bac +5 ») : prévoir la correspondance libellé → code. |
| Expérience (tranche) | profil `<1`,`1-2`,`3-5`,`5-10`,`>10` ; offre idem + `0` | années min./max. décimales | `0`→0/0, `<1`→0/1, `1-2`→1/2, `3-5`→3/5, `5-10`→5/10, `>10`→10/—. Pour un candidat : **déclaratif**, jamais suffisant pour « non éligible » ; le snapshot porte le **libellé**. |
| Fonction | table, ids 1-39 (métiers) + 40-52 (hiérarchiques) | `Fonction` (11 choix) | garder l'**id du site** ; ajouter `cadre` (47) et `employe` (48) ; les 39 familles de métiers ne correspondent à aucune `Fonction` : stocker le libellé brut (déjà prévu par `fonction_souhaitee_brute`) ou transformer `Fonction` en table de référentiel synchronisée |
| Secteur | table, 40 valeurs en production | texte libre (150) | stocker libellé **et** id du site |
| « Spécialité » du diplôme | texte libre `diplome_name` + secteur `sector_id` (« domaine d'étude ») | `specialites_acceptees` (liste de libellés) | comparer `specialites_acceptees` au texte libre par normalisation + IA, le secteur ne servant que d'indice ; jamais de non-éligibilité automatique sur une spécialité |
| Mention | 4 codes | absent | à importer en donnée déclarée ; **pas un critère** sauf exigence de l'avis |
| Types de diplôme acceptés | M2M `diplome_types` | absent | à importer sur le poste comme critère indicatif |
| Contrat / mode de travail | codes | `ModeTravail` 1-1 ; `type_contrat` texte | `NO`→`presentiel`, `YES`→`teletravail`, `HYBRID`→`hybride` ; contrat : choix `CDI`, `CDD`, `stage`, `interim` |

### 3.3 `donnees_declarees` construites depuis une candidature à un concours

Proposition (champs existants de nos fixtures + ajouts) :

```text
formation[0] (diplôme de la candidature, source « candidature »)
  intitule        ← current_diplome
  specialite      ← diplome_name (texte libre)
  domaine         ← nom du secteur (sector_id)            [nouveau]
  annee_obtention ← année de diplome_date (date complète conservée)
  mention         ← code mention                          [nouveau]
  etablissement   ← etablissement ; ville/pays ← city / country
  autres          ← other_diplomes                        [nouveau]
niveau_declare    ← snapshot.education_level (libellé → code)   [nouveau]
experience_declaree ← snapshot.experience_level (libellé → tranche) [nouveau]
formation[1..]    ← snapshot.educations[] (degree, field_of_study, institution, dates)
experiences[]     ← snapshot.work_experiences[] (company→employeur, job_title→poste,
                    start_date→debut, end_date→fin)
langues[], certificats[] ← snapshot (vague 2, analyse d'adéquation)
```

Ne **jamais** copier dans `donnees_declarees` : `gender`, `address`, `linkedin_url`,
`current_salary`, `birth_date`, `cin`, `region` (identité → `Candidat`, sensible → rien ou
contrôle des biais). Pour une candidature à une offre : mêmes clés depuis le snapshot seul.

---

## 4. Réponses aux questions ouvertes

### KAN-39 (candidatures spontanées)

- **QS1 — Stockage** : il n'existe **aucun objet « candidature spontanée »**. La page
  `/candidature-spontanee/` renvoie vers l'inscription ; « déposer sa candidature » = créer son
  compte et remplir son **profil CVthèque** (`condidat_candidateprofile`). Identification
  proposée : profil avec `full_name` non nul (le flag `profile_completed` est inutilisable), avec
  ou sans CV ; à affiner par le PO : tous les profils, ou seulement ceux **sans aucune
  candidature** à un poste ou une offre. Espace d'identifiants distinct (bigint du profil) :
  préfixe `CP-` obligatoire pour éviter toute collision avec `CA-<uuid>` et `JA-<id>`.
- **QS2 — Champs** : pas de fonction, secteur, lieu ou disponibilité **souhaités**, ni de
  message. Disponibles : `job_search_country` (pays de recherche), `current_job_title`,
  `current_function`, `current_sector` (situation **actuelle**), `experience_level`,
  `education_level`, `education_field`, `bio` (texte libre, peut contenir des données
  sensibles), sous-listes expériences / diplômes / langues / certificats, CV. `current_salary`
  existe mais ne doit pas être importé. Civilité et photo : jamais.
- **QS3 — Dossier unique ou plusieurs dépôts** : **un dossier unique par compte, mis à jour sur
  place**. Date de mise à jour : `condidat_candidateprofile.updated_at`, **mais** elle ne bouge
  pas quand seules les sous-listes (expériences, diplômes, langues, certificats, sans horodatage)
  changent ; un remplacement de CV, lui, passe par le formulaire du profil et la met à jour. Pour
  détecter tout changement : empreinte du profil + sous-listes à chaque synchronisation.
- **QS4 — Consentement** : **aucun** consentement recueilli (inscription = e-mail, mot de passe,
  captcha ; aucune case, aucun texte de politique de confidentialité trouvé dans les gabarits).
  → `consentement_vivier = None` (« non renseigné ») pour tous ; durée de conservation à décider
  par KAN-31 avec un juriste.
- **QS5 — Rattachement** : aucune transformation. Un titulaire de profil qui postule ensuite à un
  poste ou une offre crée une candidature distincte (`CA-` / `JA-`) ; le profil reste dans la
  CVthèque.
- **QS6 — Pièces** : le seul fichier est le CV du profil (`media/cv/u-…/<uuid>.<pdf|doc|docx>`,
  anciens `media/resumes/…` ou `media/cv/user_<CIN>/…`), ≤ 1 Mo, privé ; pas de lettre de
  motivation. La photo existe mais ne doit jamais être lue.
- **QS7 — Retrait** : pas de retrait d'une candidature spontanée en tant que telle. Le candidat
  peut **vider ou remplacer son CV** et **supprimer ses candidatures à des offres** (suppression
  physique). Pas d'auto-suppression de compte trouvée ; un superutilisateur peut **désactiver**
  un compte (`is_active=false`) ou le supprimer (cascade physique sur profil, candidatures et liens
  de livraison). Aucune suppression logique : la synchronisation doit comparer la liste complète
  des identifiants pour voir les disparitions.

### Autres questions

- **Format du champ « Documents »** : un PDF unique ≥ 2 pages, ≤ 4 Mo, regroupant les pièces dans
  l'ordre de l'avis (§2.5). Confirme le type `Piece.DOSSIER` et le découpage par l'IA de KAN-41 ;
  pas d'archive dans les dépôts récents.
- **Snapshot** : structure exacte en §2.5 ; figé à la création, **modifiable par un
  superutilisateur** ensuite (formats de date mélangés, libellés et non codes).
- **Date de mise à jour** : `updated_at` existe pour établissements, concours, postes,
  candidatures concours, offres et profils ; **absente** pour candidatures à des offres,
  référentiels et sous-listes du profil.
- **Consentement** : aucun (QS4).
- **Retrait de candidature** : concours impossible pour le candidat ; offre = suppression
  physique (QS7).
- **Chemins Spaces** : `media/concour_applications/…`, `media/cv/…`,
  `media/profile_picture/…` (privés) ; `media/concour_avis/…`, `media/concour_results/…`,
  `media/concour_news/…`, logos (publics) ; temporaires `media/tmp/uploads/…`. Toujours lire le
  nom en base, ne jamais le reconstruire.
- **Identifiants stables pour `SourceRef`** : uuid pour établissements, concours, postes,
  candidatures concours, résultats et actualités ; bigint pour comptes, profils, offres,
  candidatures offres, secteurs, fonctions. Les **slugs ne sont pas des clés** (nullables,
  modifiables) : notre `source_id` actuel fondé sur le slug (cartographie §7) doit migrer vers la
  pk préfixée.
- **« Un poste par concours »** : contrainte en base **par poste** seulement ; la règle par
  concours est un contrôle de vue désactivable et non verrouillé (§2.5).

---

## 5. Plan d'intégration recommandé

### 5.1 `DatabaseSource` (lecture seule)

Configuration : `DATABASES["site"]` avec un utilisateur PostgreSQL **SELECT seulement**, router
interdisant écriture et migration (déjà prévu). Recommandation au développeur du site : plutôt
que des droits sur les tables, créer un **schéma de vues dédié** (ex. `mafoa_ro`) qui n'expose
que les colonnes ci-dessous et **retire du snapshot** les clés sensibles (opérateur jsonb `-` sur
`gender`, `address`, `linkedin_url`, `current_salary`), et ne donner `SELECT` que sur ce schéma.
Si la civilité est retenue pour le contrôle des biais (vague 2), l'exposer dans une vue séparée.

Tables et colonnes à lire :

| Lecture | Tables / colonnes | Jointures | Filtre incrémental |
|---|---|---|---|
| Référentiels | `condidat_sector(id,name)`, `condidat_jobfunction(id,name)`, `concours_diplometype(id,diplome)`, `condidat_domaineeducation(id,name)` | — | relecture complète (petites tables) |
| Organisations | `concours_etablissement(id, etablissement_name, updated_at)` | — | `updated_at > since` |
| Concours | `concours_concourbundle(id, title, slug, etablissement_id, description, number_of_positions, active, archived, simplified_form, allow_cv_and_picture, allow_multipe_applications_in_multiple_posts, created_at, updated_at)` | → établissement | `updated_at > since` |
| Postes | `concours_concour(id, bundle_id, title, adress, description, missions, conditions, required_documents, slug, remote_work, number_of_positions, sector_id, function_id, required_education_level, publication_date, application_deadline, application_deadline_time, allow_documents, is_active, avis, step_1..7, step_1_date..step_7_date, updated_at)` + `concours_concour_diplome_types` | → bundle, secteur, fonction | `updated_at > since` (le M2M ne change pas `updated_at` : relire pour les postes ouverts) |
| Publications | `concours_recrutmentresult` / `…news(id, concour_id, title, published, publish_date, media_file, updated_at)` | → poste | `updated_at > since` |
| Offres | `job_offer_joboffer(id, title, description, short_description, company_name, anonymous_company, location, city, country, remote_work, slug, job_type, sector_id, function_id, salary_range, number_of_positions, publication_date, application_deadline, experience_level, libre_experience_level, required_education_level, is_active, updated_at)` | → secteur, fonction | `updated_at > since` |
| Candidatures concours | `concours_concourapplication(id, candidate_id, concour_id, current_diplome, diplome_name, diplome_date, sector_id, other_diplomes, mention, etablissement, city, country, profile_snapshot, documents, created_at, updated_at)` | → poste → bundle ; → compte | `updated_at > since` |
| Candidatures offres | `job_offer_jobapplication(id, user_id, job_offer_id, applied_at, profile_snapshot)` | → offre ; → compte | `applied_at > since` + diff des ids (suppressions) |
| Candidats | `users_mycustomuser(id, email, is_active)` + `condidat_candidateprofile(id, user_id, full_name, email, phone_number, cin, birth_date, city, region, country, education_level, education_field, experience_level, current_job_title, current_function_id, current_sector_id, job_search_country, resume, bio, updated_at)` | profil.user_id = compte.id | `updated_at > since` (profil) ; `is_active` relu à chaque passage |
| Sous-listes (CVthèque) | `condidat_workexperience`, `condidat_educationdiplome`, `condidat_language`, `condidat_certificate` | → profil | **pas d'horodatage** : relecture des profils concernés + empreinte |
| Disparitions | ids de `concours_concourapplication`, `job_offer_jobapplication`, `condidat_candidateprofile`, `users_mycustomuser` | — | diff complet quotidien (QS7) |

Règles :
- `since` = dernière synchronisation **moins une marge** (ex. 10 min) pour absorber les
  transactions longues ; dédoublonnage par `source_id`.
- Dates : `timestamptz` → UTC ; date limite = `application_deadline` + `application_deadline_time`
  (ou 23:59:59) en **UTC+1 fixe**, comme le site.
- Snapshot : analyse tolérante (dates `JJ/MM/AAAA` ou ISO, libellés ou codes) ; toute valeur non
  reconnue reste brute et passe le critère concerné en « à vérifier ».
- Empreinte du snapshot et des champs de la candidature conservée à l'import : une modification
  ultérieure par un superutilisateur du site est **signalée** (anomalie « dossier modifié à la
  source »), jamais appliquée en silence sur un dossier déjà évalué.

### 5.2 Lecture des pièces sur Spaces

- Clé d'accès **en lecture seule limitée au nouveau bucket** (DigitalOcean permet des clés
  limitées par bucket ; une restriction par préfixe n'est pas disponible à notre connaissance : à
  vérifier). Endpoint et nom de bucket en variables d'environnement ; ne pas supposer le bucket
  public relevé en novembre (migration en cours, §6).
- Lecture `GetObject` sur la clé `media/<nom en base>` **uniquement** pour les préfixes
  `media/concour_applications/`, `media/cv/`, `media/resumes/` ; refuser tout autre préfixe
  (notamment `profile_picture`, `profile_pictures`, `tmp/`) ; aucun `ListBucket`.
- Limites : 4 Mo (dossier) et 1 Mo (CV) attendus ; garder nos limites KAN-41 (10 Mo) comme
  plafond de sécurité pour les anciens dépôts.
- Empreinte SHA-256 calculée à la lecture (l'ETag S3 n'en est pas une) ; pas de copie
  permanente (règle CLAUDE.md) ; texte extrait seul conservé.
- Ne jamais journaliser une clé d'objet en clair : les anciennes contiennent le CIN (journaliser
  l'id de la pièce).
- Ne pas utiliser les URL signées ni les liens `/d/` du site.

### 5.3 Plus tard : API et webhooks

- Le site dispose déjà de DRF et de Celery + Redis : une **API de lecture** (DRF,
  authentification par jeton, permission dédiée, mêmes champs que les vues ci-dessus) et des
  **webhooks** sont faisables côté site : signal `post_save` sur `ConcourApplication`,
  `JobApplication`, `CandidateProfile` (et `post_delete` pour les retraits) → tâche Celery qui
  envoie un POST signé HMAC-SHA256 avec horodatage vers `/integrations/webhooks/site/`. Le corps
  ne contiendrait que type, identifiant et date (pas de données personnelles) ; notre application
  relit ensuite par `DatabaseSource` / `ApiSource`.
- Garder la synchronisation de rattrapage toutes les 15 min et le diff quotidien des ids.

### 5.4 Adaptations de notre application (priorisées)

| Priorité | Story (proposée) | Ce qu'elle change | Hypothèse invalidée |
|---|---|---|---|
| 1 | **Identifiants et `SourceRef`** (suite KAN-25) | `source_id` = pk préfixée (`ET-`, `CB-`, `PC-`, `JO-`, `U-`, `CA-`, `JA-`, `CP-`) ; migration des ids fondés sur le slug ; fixtures alignées | `source_id` = slug (cartographie §7) ; `A-0001`, `P-…` des fixtures |
| 2 | **Contrainte « un poste par concours »** | la rendre conditionnelle à un nouveau champ `Concours.plusieurs_postes_autorises` (import du flag du bundle) et **ne jamais bloquer l'import** : un doublon de concours devient une `Anomalie` (KAN-42) à trancher par un humain | `uniq_candidature_un_poste_par_concours` inconditionnelle : ferait échouer la synchronisation sur des données réelles |
| 3 | **Référentiels (KAN-44)** | table de correspondance des 9 codes de niveau (dont infra-Bac et « Niveau … ») et des libellés du snapshot ; tranches d'expérience → années ; fonctions et secteurs avec id du site (ajout Cadre 47, Employé 48, familles de métiers en libellé brut) ; mention ; types de diplôme ; contrat | `parse_niveau` sur texte libre (trop favorable) ; `Fonction` fermée à 11 valeurs ; Bac+4 / Doctorat présents chez nous, absents du site |
| 4 | **`DatabaseSource` v1** | implémentation §5.1 (vues `mafoa_ro`, router, lecture incrémentale, diff des ids, empreintes) ; tests sur un schéma reproduit (sans code du site) | `DatabaseSource` non implémentée |
| 5 | **Candidat : identité** | champ `nom_complet` (source de vérité) ; `nom` / `prenom` facultatifs ou dérivés ; clé de doublon fondée sur CIN, e-mail, téléphone, `nom_complet` normalisé + date de naissance ; identité prise du snapshot pour une candidature | `nom` + `prenom` séparés obligatoires ; doublons KAN-42 sur `nom` normalisé |
| 6 | **Données déclarées** | construction §3.3 (mention, domaine, autres diplômes, niveau et tranche déclarés) ; filtrage des clés sensibles ; parseur tolérant ; détection des modifications à la source | `formation`/`experiences` toujours présentes et datées : vides pour la plupart des concours (formulaire simplifié) → l'expérience viendra surtout des **pièces** (KAN-41) |
| 7 | **Pièces (KAN-41/KAN-42)** | concours : **une** pièce `dossier` par candidature (aucune si `allow_documents=false`) ; offre et spontanée : le CV du profil, versionné par empreinte ; « pièces manquantes » calculées sur les **segments** du dossier ; DOC (Word 97) fréquent pour les CV → décision sur sa lecture (Q10 KAN-41) | pièces séparées CV / diplôme / attestation / lettre (fixtures, `PIECES_OBLIGATOIRES_DEFAUT`) ; lettre de motivation inexistante |
| 8 | **Candidatures spontanées (KAN-39 révisée)** | spontanée = profil CVthèque (`CP-<id>`), définition à arrêter par le PO ; `DetailsSpontanee` réduit à `job_search_country` (lieu), situation actuelle, `bio` (message) ; consentement « non renseigné » ; date de mise à jour = empreinte + `updated_at` | souhaits structurés, consentement, plusieurs dépôts par compte |
| 9 | **Retraits et suppressions (KAN-31)** | diff quotidien : candidature à une offre supprimée, compte désactivé ou supprimé, CV retiré → état « retirée / supprimée à la source », données purgées selon KAN-31, décisions et journal conservés | QS7 « hors périmètre » |
| 10 | **Postes : dates, étapes, publications** | `date_limite` en date + heure (UTC+1) ; étapes 1-7 datées ; publications de résultats / convocations (titre, date) affichées au tableau de bord ; `autres_criteres` ← `conditions` ; extraction assistée des spécialités et de l'expérience depuis la description et l'avis PDF (public) | critères structurés fournis par le site ; `date_limite` en date seule |
| 11 | **Exports (KAN-37)** | proposer le gabarit de colonnes que les clients reçoivent déjà du site (N°, date de réception, nom et prénom, date de naissance, CIN, e-mail, tél., adresse, ville, diplôme, date d'obtention, niveau, spécialité, mention, établissement, autres diplômes, documents, poste actuel, expérience, CV) ; décision PO sur adresse et date de naissance (minimisation) | colonnes définies sans référence client |
| 12 | **Offres : organisation** | organisation privée dérivée de `company_name` normalisé (+ revue manuelle des variantes) ; `entreprise_confidentielle` ← `anonymous_company` | organisation privée identifiée par le site |
| 13 | **Lecteur Spaces** | client S3 en lecture seule, préfixes autorisés, pas de listing, empreinte à la lecture (§5.2) | bucket public relevé sur le site |

Fixtures (`FixtureSource`) à réaligner dans les stories 1, 3, 5, 7 et 8 : identifiants à
préfixe, codes de niveau et tranches du site, nom complet, **un seul PDF « dossier »** de 2 pages
ou plus par candidature à un concours, CV seul pour les offres, snapshot au format réel (libellés,
dates `JJ/MM/AAAA`), concours en formulaire simplifié (sans expériences datées), un concours
autorisant plusieurs postes, une candidature supprimée.

---

## 6. Points de sécurité et de conformité relevés dans le site (à signaler au PO)

Formulés sans détail exploitable ; à transmettre au développeur du site.

1. **Fichiers de candidats publics avant la « release médias privés »** : le code actuel rend
   CV, photos et documents privés dans un nouveau bucket, mais le runbook indique que le serveur
   avait plusieurs versions de retard. Avant cette release, ces fichiers étaient en lecture
   publique avec des chemins **contenant le CIN**, et les exports Excel déjà remis contiennent des
   liens directs vers l'ancien bucket. À confirmer : release faite ? ancien bucket rendu privé ou
   supprimé, et à quelle date ? listing désactivé ? Tant que ce n'est pas fait, c'est une fuite
   potentielle de données de candidats (déclaration à envisager).
2. **Liens de livraison longs** : liens porteurs remis aux clients, valables 1 an par défaut et
   jusqu'à 3 ans, donnant accès aux CV et dossiers. Révocables et journalisés (bon point), mais la
   durée est à réduire et à encadrer contractuellement (sous-traitance des données).
3. **Données sensibles collectées** : civilité **obligatoire** (sexe), photo, date de naissance,
   adresse, CIN, région, tranche de salaire, LinkedIn, texte libre « À propos ». Le snapshot
   recopie la plupart dans **chaque** candidature, et le tableau de bord du site calcule déjà des
   statistiques par sexe. Minimisation à discuter (photo et civilité inutiles pour un concours).
4. **Absence de consentement et d'information** : aucune case ni politique de confidentialité à
   l'inscription, pas de suppression de compte par le candidat, pas de durée de conservation ni de
   purge des profils et candidatures (seuls les journaux de liens sont purgés). À traiter au regard
   de la loi 09-08 (déclaration CNDP, information, droit d'accès et de suppression).
5. **OpenAI** : un script manuel envoie à OpenAI, sans pseudonymisation, le snapshot **complet**
   (CIN, sexe, date de naissance, adresse…) et le texte du CV de **toutes** les candidatures.
   Transfert hors du Maroc non encadré et utilisation du sexe dans le profil noté. Une clé OpenAI
   a été écrite en dur dans le code par le passé et un fragment figure encore dans les notes du
   dépôt : faire **révoquer la clé** si ce n'est pas déjà fait et nettoyer l'historique Git ;
   confirmer que le script n'est plus exécuté.
6. **Sentry** : envoi des données personnelles activé par défaut, 100 % des traces et profils,
   adresse de collecte par défaut écrite dans les réglages. Un filtre retire les jetons de liens,
   pas les données des formulaires. À désactiver ou restreindre.
7. **Résultats Celery en base** avec les arguments des tâches (dont des adresses e-mail des
   destinataires) : prévoir une purge.
8. **Mailing** : suivi d'ouverture et de clic (IP, navigateur) et envois à des listes construites
   depuis les profils et candidatures sans consentement marketing (désinscription présente).
9. **Publications de résultats** : pages réservées aux utilisateurs connectés, mais **tout**
   compte candidat y accède, et les fichiers joints sont sur le stockage **public** (URL stable).
   Si ces listes sont nominatives (convoqués, résultats), elles sont accessibles à qui a l'adresse.
10. **Modifications sans trace** : un superutilisateur peut modifier une candidature, son
    document et son snapshot après le dépôt, sans historique : fragilise la traçabilité en cas de
    recours. Notre application doit garder ses propres empreintes à l'import (§5.1).
11. **Règle « un poste par concours »** non garantie en base (contrôle de vue, désactivable, sans
    verrou).
12. **Fuseau fixe UTC+1** : pendant le Ramadan (Maroc en UTC+0), les heures limites sont
    décalées d'une heure.
13. **E-mails non vérifiés** (vérification facultative) : l'e-mail est une clé de doublon faible
    et un tiers peut s'inscrire avec l'adresse d'autrui.
14. **Comptes clients** (`is_staff` non superutilisateur) : accès aux dossiers par poste, accordé
    à la main ; à recenser (qui, quels concours, depuis quand) pour le registre des accès.
15. Déjà signalé (cartographie) : sitemap sur `example.com`, établissement « TEST COMPANY » en
    production.

Points positifs à noter : fichiers privés et URL signées courtes dans le code actuel, chemins
opaques pour les nouveaux fichiers, contrôles d'envoi stricts (type réel, taille, pages), journaux
sans noms de fichiers, liens de livraison révocables et journalisés, limitation des tentatives de
connexion (axes + allauth), en-têtes HTTPS en production.

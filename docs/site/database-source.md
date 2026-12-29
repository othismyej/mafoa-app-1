# `DatabaseSource` — contrat de lecture de la base du site (KAN-46, lot 3)

> Statut : **préparée, non branchée**. `get_source("database")` lève `NotImplementedError`
> (« accès à la base du site non encore obtenu ») ; aucun réglage `DATABASES["site"]` n'est
> requis pour démarrer, tester ou déployer. Ce document est le contrat de la story suivante
> (ouverture de l'accès) et la demande à transmettre au développeur du site.
>
> Sources : schéma relevé dans le code du site (`docs/site/modeles-code.md`), spécification
> `docs/specs/KAN-46-alignement-site.md` (règles citées entre parenthèses).

## 1. Principes

- **Lecture seule, toujours.** Utilisateur PostgreSQL limité à `SELECT` sur le seul schéma de vues
  `mafoa_ro`, transactions en lecture seule par défaut, ni `CREATE` ni `TEMPORARY` (§4).
  Côté application, l'alias `site` est protégé par
  `integrations.site_source.router.SiteRouter` (installé dès maintenant) : aucune écriture
  (`db_for_write` lève une erreur pour les modèles `site_db`) et aucune migration
  (`allow_migrate` faux sur `site` et pour le label `site_db`) ; et, sur chaque connexion de
  l'alias `site`, un `execute_wrapper` (`router.refuser_hors_lecture`, installé par le signal
  `connection_created`) refuse avant la base toute requête autre qu'un `SELECT` ou un
  `WITH … SELECT` sans clause modifiante. Modèles générés par `inspectdb` **sur les vues**,
  `managed = False`, label `site_db`.
- **Jamais depuis le navigateur.** La base du site n'est lue que par la synchronisation (tâche
  Celery, commande `sync_site`) ; aucune vue de l'application ne la consulte.
- **Identifiants** (règle 1) : clé primaire du site préfixée (`ET-`, `CB-`, `PC-`, `JO-`, `U-`,
  `CA-`, `JA-`, `CP-`, `RR-`, `RN-`), uuid en minuscules ; jamais un slug, une clé d'objet ni une
  donnée personnelle. Validés par `identifiants.valider_source_id` (refus `identifiant_invalide`).
- **Synchronisation incrémentale** : `since` = date de la dernière synchronisation réussie
  **moins 10 min** (transactions longues) ; filtre `updated_at > since` (ou `applied_at` pour les
  candidatures aux offres) ; **dédoublonnage par `source_id`** (la dernière lecture gagne). Une
  synchronisation incrémentale ne pose ni ne lève aucune marque d'absence (règle 66).
- **Synchronisation complète** quotidienne (tâche à créer à l'ouverture de l'accès) : relecture
  de tout, puis `list_identifiants()` pour les retraits (règles 65 à 71).
- **Conversions partagées avec `FixtureSource`** (déjà testées) : `correspondance.py`
  (données déclarées, profil CVthèque, liste d'autorisation, parseur tolérant),
  `apps/evaluation/eligibility/referentiels.py` (niveaux, tranches, fonctions), `spontanees.py`
  (détails d'une spontanée, empreinte du profil).
- **Pièces** : jamais copiées ; lues à la demande sur Spaces, uniquement si
  `stockage.cle_objet_autorisee(cle)` est vrai (préfixes `media/concour_applications/`,
  `media/cv/`, `media/resumes/` ; tout autre préfixe et toute clé contenant `..` refusés). Pas de
  `ListBucket` ; empreinte SHA-256 calculée à la lecture. Le contrôle est déjà branché dans le
  chemin commun `base.lire_piece` (synchronisation, visionneuse, lecture IA) : une clé refusée
  n'est jamais transmise à la source (pièce ignorée à la synchronisation, réponse 403 tracée dans
  la visionneuse, échec `cle_non_autorisee` de la lecture IA).

## 2. Contrat par méthode de `SiteSource`

Toutes les tables ci-dessous sont lues **à travers les vues `mafoa_ro`** (§4), jamais directement.

### `list_referentiels()` → `ReferentielDTO`

| | |
|---|---|
| Vues | `mafoa_ro.secteurs` (`condidat_sector.id, name`), `mafoa_ro.fonctions` (`condidat_jobfunction.id, name`), `mafoa_ro.domaines_education` (`condidat_domaineeducation.id, name`), `mafoa_ro.types_diplome` (`concours_diplometype.id, diplome`) |
| Incrémental | aucun : **relecture complète** à chaque passage (petites tables, pas d'horodatage) |
| Conversions | une valeur absente d'une relecture est désactivée, jamais supprimée (règle 18) ; fonctions 40-52 rapprochées par libellé des 13 valeurs de `Fonction`, id conservé (règle 16) ; familles de métiers gardées en libellé brut |

### `list_organisations()` → `OrganisationDTO`

| | |
|---|---|
| Vues | `mafoa_ro.etablissements` (`concours_etablissement.id, etablissement_name, updated_at`) ; organisations privées dérivées de `job_offer_joboffer.company_name` |
| Incrémental | `updated_at > since` |
| Conversions | `ET-<uuid>` (public) ; privée : `OP-<16 hex du SHA-256 du nom normalisé>` (règle 6) ; `anonymous_company` → nom jamais affiché |

### `list_concours()` → `ConcoursDTO`

| | |
|---|---|
| Vue | `mafoa_ro.concours` (`concours_concourbundle.id, title, slug, etablissement_id, description, number_of_positions, active, archived, simplified_form, allow_multipe_applications_in_multiple_posts, created_at, updated_at`) |
| Jointures | → `etablissements` |
| Incrémental | `updated_at > since` |
| Conversions | `CB-<uuid>` ; `plusieurs_postes_autorises` ← `allow_multipe_applications_in_multiple_posts` (règle 31) ; `nombre_postes_annonce` saisi (≠ somme des postes) ; statut dérivé des postes (règle 25) |

### `list_postes()` → `PosteConcoursDTO`

| | |
|---|---|
| Vues | `mafoa_ro.postes` (`concours_concour.id, bundle_id, title, adress, description, missions, conditions, required_documents, slug, remote_work, number_of_positions, sector_id, function_id, required_education_level, publication_date, application_deadline, application_deadline_time, allow_documents, is_active, step_1..7, step_1_date..7, updated_at`), `mafoa_ro.postes_types_diplome` (M2M `concours_concour_diplome_types`) |
| Jointures | → `concours`, `secteurs`, `fonctions` |
| Incrémental | `updated_at > since` ; le M2M ne modifie pas `updated_at` : **relecture complète des M2M** des postes ouverts à chaque passage |
| Conversions | `PC-<uuid>` ; niveau requis par la table unique de la règle 7 (`NIVEAU_BAC+2` = Bac partiel) ; date limite = `application_deadline` + `application_deadline_time` (sinon 23:59:59), **UTC+1 fixe** (règle 22) ; étapes 1-7 (règle 26) ; `avis` jamais lu (fichier public) |

### `list_publications()` → `PublicationDTO`

| | |
|---|---|
| Vues | `mafoa_ro.publications` (union de `concours_recrutmentresult` et `concours_recrutmentnews` : `id, concour_id, title, published, publish_date, updated_at`) |
| Incrémental | `updated_at > since` ; dépublication détectée à la synchronisation complète |
| Conversions | `RR-<uuid>` / `RN-<uuid>` ; titre et date seulement, **aucun fichier ni contenu** (listes possiblement nominatives, règle 28) |

### `list_offres()` → `OffreEmploiDTO`

| | |
|---|---|
| Vue | `mafoa_ro.offres` (`job_offer_joboffer.id, title, description, short_description, company_name, anonymous_company, city, remote_work, slug, job_type, sector_id, function_id, number_of_positions, publication_date, application_deadline, experience_level, libre_experience_level, required_education_level, is_active, updated_at`) |
| Incrémental | `updated_at > since` |
| Conversions | `JO-<id>` ; tranche → exigence (borne basse, aucun maximum, règle 13) ; niveau (règle 7) ; salaire non lu |

### `list_candidats(since)` → `CandidatDTO`

| | |
|---|---|
| Vues | `mafoa_ro.comptes` (`users_mycustomuser.id, is_active`) + `mafoa_ro.profils` (`condidat_candidateprofile.id, user_id, full_name, email, phone_number, cin, birth_date, city, updated_at`, **filtrée sur le périmètre** : compte ayant postulé ou profil avec CV) |
| Jointures | `profils.user_id = comptes.id` |
| Incrémental | `profils.updated_at > since` ; `is_active` relu à chaque synchronisation complète |
| Conversions | `U-<id du compte>` (le compte, pas le profil : les candidatures le référencent) ; `nom_complet` tel que saisi, jamais découpé (règle 38) ; e-mail de contact du profil, à défaut celui du compte ; **ni civilité, ni région, ni adresse, ni photo** (règle 44) ; seuls les comptes ayant une candidature importable sont listés |

### `list_candidatures(since)` → `CandidatureDTO`

| | |
|---|---|
| Vues | `mafoa_ro.candidatures_concours` (`concours_concourapplication.id, candidate_id, concour_id, current_diplome, diplome_name, diplome_date, sector_id, other_diplomes, mention, etablissement, city, country, profile_snapshot` **réduit à une liste blanche**, `documents` (nom seulement), `created_at, updated_at`) ; `mafoa_ro.candidatures_offres` (`job_offer_jobapplication.id, user_id, job_offer_id, applied_at, profile_snapshot` réduit) ; `mafoa_ro.profils` (CVthèque : `resume`, indicateur `a_postule`, situation actuelle) et les sous-listes `mafoa_ro.experiences`, `mafoa_ro.formations`, `mafoa_ro.langues`, `mafoa_ro.certificats` (profils du périmètre seulement) |
| Jointures | concours → poste → concours ; offre → offre ; profil → compte ; sous-listes → profil |
| Incrémental | concours : `updated_at > since` ; offres : `applied_at > since` ; profils : `updated_at > since` — **les sous-listes n'ont pas d'horodatage** : relecture complète des profils du périmètre et comparaison d'empreinte (règle 63) |
| Conversions | `CA-<uuid>`, `JA-<id>`, `CP-<id du profil>` ; données déclarées par `construire_donnees_declarees` (liste d'autorisation, règles 42-44 ; dates `JJ/MM/AAAA` et ISO, libellés traduits → brut + « à vérifier », règle 45) ; mentions comparées telles quelles (règle 19) ; tranche d'expérience → années (règle 12) ; empreinte SHA-256 des champs sources (règle 46) ; **spontanée** = profil au nom complet non vide, **avec CV**, dont le compte n'a **jamais** déposé de candidature (règle 54) : `ProfilCVthequeDTO` (poste, fonction, secteur actuels, `job_search_country`, tranche et niveau déclarés, `bio` tronquée à 5 000 caractères, règle 60), aucun souhait ni consentement (règle 59) |

### `list_pieces(since)` → `PieceDTO`

| | |
|---|---|
| Vues | `mafoa_ro.candidatures_concours.documents`, `mafoa_ro.profils.resume` |
| Incrémental | celui de la candidature ou du profil |
| Conversions | concours : un seul dossier PDF `CA-<uuid>-doc` (règle 47) ; offre et spontanée : CV **courant** du profil `<JA-id\|CP-id>-cv-<12 hex du SHA-256 du nom>` (version, règle 48) ; un CV remplacé marque l'ancienne version (`remplacee_le`) ; le nom du fichier du site n'est jamais conservé ni affiché (il peut contenir la CIN) |

### `list_identifiants()` → `IdentifiantsSource`

| | |
|---|---|
| Vues | une vue par ensemble, identifiants seulement : `mafoa_ro.identifiants_candidatures` (`CA-`, `JA-`), `mafoa_ro.identifiants_profils` (`CP-` au nom non vide, indicateurs `a_un_cv` et `a_postule`), `mafoa_ro.identifiants_comptes` (`U-`, `is_active`), `mafoa_ro.identifiants_pieces` (pièces courantes, identifiants calculés comme dans `list_pieces`) |
| Incrémental | **jamais** : lecture complète, seulement lors d'une synchronisation complète |
| Conversions | `candidatures` = `CA-` + `JA-` + `CP-` du périmètre de la règle 54 (profils avec CV, jamais postulé) ; `profils` = tous les `CP-` au nom non vide ; `comptes` = tous les `U-` ; `comptes_desactives` = `is_active = false` ; `pieces` = pièces courantes. Comparaison : absence marquée (jamais supprimée), réapparition levée, garde-fou `SYNC_DISPARITIONS_MAX_POURCENT` (20 %) par type, contrôle propre aux sorties « CV retiré » sur l'effectif des spontanées (même seuil ; ensemble des `CP-` vide toujours suspendu), forçage humain `sync_site --forcer-disparitions --acteur <e-mail> [--motif …]` réservé à un utilisateur actif admin ou direction, auteur et motif tracés (règles 65 à 71) |

### `read_piece(storage_key)`

| | |
|---|---|
| Source | Spaces (S3), clé `media/<nom en base>` ; client `boto3` avec une clé **en lecture seule** limitée au bucket |
| Contrôles | `cle_objet_autorisee(cle)` avant tout appel ; taille bornée (`max_bytes`, voir ci-dessous), délai (`timeout`, `TimeoutError`) ; `FileNotFoundError` si l'objet n'existe pas ; jamais de clé d'objet dans un journal ni dans un message d'exception (identifiant interne de la pièce seulement) |
| Taille (KAN-36) | avec `max_bytes` : `head_object` d'abord, `PieceTooLarge(ContentLength)` si `ContentLength > max_bytes`, **sans** télécharger ; sinon `get_object` lu par `Body.read(max_bytes + 1)` (jamais `read()` sans borne) et `PieceTooLarge(None)` si plus de `max_bytes` octets arrivent (objet modifié entre les deux appels). Jamais un contenu de plus de `max_bytes` octets renvoyé. Traitement par les appelants : visionneuse 422 « Pièce trop volumineuse », lecture IA ignorée `trop_volumineuse`, synchronisation : pièce importée sans empreinte (`PIECE_SYNC_MAX_BYTES`, 50 Mo), comptée `pieces_trop_volumineuses` |

## 3. Correspondance des retraits (règle 67)

| Constat dans `list_identifiants()` | Marque posée dans l'application |
|---|---|
| candidature absente, compte présent et actif | `Candidature.absente_du_site_le`, motif `supprimee` |
| compte absent | candidatures `compte_supprime`, `Candidat.compte_absent_le` |
| compte présent, `is_active = false` | candidatures `compte_desactive`, `Candidat.compte_desactive_le` |
| profil présent hors périmètre (CV retiré) | spontanée `hors_perimetre_le`, motif `cv_retire` (réintégrée si un CV revient) |
| compte ayant déposé une candidature | spontanée `hors_perimetre_le`, motif `a_postule` (définitif) |
| pièce courante absente | `Piece.absente_du_site_le` |

## 4. Vues SQL recommandées au développeur du site (schéma `mafoa_ro`)

Objectif : n'exposer que les colonnes utiles et les seuls profils du périmètre, réduire les
snapshots à une **liste blanche** des clés lues, ne rien exposer de la photo, et ne donner à
l'application qu'un droit `SELECT` sur ce seul schéma. Les noms de vues sont indicatifs ; les
colonnes suivent §2. Toute vue citée au §2 est créée ci-dessous (contrôlé par un test).

```sql
CREATE SCHEMA IF NOT EXISTS mafoa_ro;

-- Utilisateur dédié, lecture seule, limité au schéma mafoa_ro.
CREATE ROLE mafoa_lecture LOGIN PASSWORD '<à définir hors du dépôt>'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 5;
ALTER ROLE mafoa_lecture SET default_transaction_read_only = on;
ALTER ROLE mafoa_lecture SET statement_timeout = '60s';
-- Droits hérités de PUBLIC : aucune création dans public (défaut à partir de PostgreSQL 15,
-- à exécuter explicitement avant), aucune table temporaire. Si le rôle applicatif du site a
-- besoin de ces droits, les lui accorder nommément AVANT ces REVOKE.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE TEMPORARY ON DATABASE <base_du_site> FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM mafoa_lecture;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM mafoa_lecture;
GRANT USAGE ON SCHEMA mafoa_ro TO mafoa_lecture;
ALTER DEFAULT PRIVILEGES IN SCHEMA mafoa_ro GRANT SELECT ON TABLES TO mafoa_lecture;

-- Snapshot réduit aux seules clés lues par correspondance.construire_donnees_declarees
-- (liste blanche, y compris à l'intérieur des sous-listes) : niveau et tranche d'expérience
-- déclarés, situation actuelle, formations, expériences, langues, certificats.
CREATE FUNCTION mafoa_ro.liste(j jsonb) RETURNS SETOF jsonb LANGUAGE sql IMMUTABLE AS $$
  SELECT e FROM jsonb_array_elements(
    CASE WHEN jsonb_typeof(j) = 'array' THEN j ELSE '[]'::jsonb END) AS e
$$;
CREATE FUNCTION mafoa_ro.snapshot_minimal(s jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN jsonb_typeof(s) <> 'object' THEN NULL ELSE jsonb_strip_nulls(
    jsonb_build_object(
      'education_level',   s->'education_level',
      'experience_level',  s->'experience_level',
      'current_job_title', s->'current_job_title',
      'current_function',  s->'current_function',
      'current_sector',    s->'current_sector',
      'educations', (SELECT jsonb_agg(jsonb_build_object(
          'institution', e->'institution', 'degree', e->'degree',
          'field_of_study', e->'field_of_study',
          'start_date', e->'start_date', 'end_date', e->'end_date'))
        FROM mafoa_ro.liste(s->'educations') AS e),
      'work_experiences', (SELECT jsonb_agg(jsonb_build_object(
          'job_title', e->'job_title', 'company', e->'company',
          'function', e->'function', 'sector', e->'sector',
          'start_date', e->'start_date', 'end_date', e->'end_date'))
        FROM mafoa_ro.liste(s->'work_experiences') AS e),
      'languages', (SELECT jsonb_agg(jsonb_build_object(
          'language', e->'language', 'proficiency', e->'proficiency'))
        FROM mafoa_ro.liste(s->'languages') AS e),
      'certificates', (SELECT jsonb_agg(jsonb_build_object(
          'certificate_name', e->'certificate_name', 'institution', e->'institution',
          'issue_date', e->'issue_date'))
        FROM mafoa_ro.liste(s->'certificates') AS e)
    )) END
$$;

-- Référentiels (relecture complète).
CREATE VIEW mafoa_ro.secteurs AS SELECT id, name FROM condidat_sector;
CREATE VIEW mafoa_ro.fonctions AS SELECT id, name FROM condidat_jobfunction;
CREATE VIEW mafoa_ro.domaines_education AS SELECT id, name FROM condidat_domaineeducation;
CREATE VIEW mafoa_ro.types_diplome AS SELECT id, diplome FROM concours_diplometype;

-- Organisations publiques.
CREATE VIEW mafoa_ro.etablissements AS
SELECT id, etablissement_name, updated_at FROM concours_etablissement;

-- Concours et postes.
CREATE VIEW mafoa_ro.concours AS
SELECT id, title, slug, etablissement_id, description, number_of_positions, active, archived,
       simplified_form, allow_multipe_applications_in_multiple_posts, created_at, updated_at
FROM concours_concourbundle;

CREATE VIEW mafoa_ro.postes AS
SELECT id, bundle_id, title, adress, description, missions, conditions, required_documents, slug,
       remote_work, number_of_positions, sector_id, function_id, required_education_level,
       publication_date, application_deadline, application_deadline_time, allow_documents,
       is_active, step_1, step_1_date, step_2, step_2_date, step_3, step_3_date, step_4,
       step_4_date, step_5, step_5_date, step_6, step_6_date, step_7, step_7_date, updated_at
FROM concours_concour;

CREATE VIEW mafoa_ro.postes_types_diplome AS
SELECT concour_id, diplometype_id FROM concours_concour_diplome_types;

CREATE VIEW mafoa_ro.publications AS
SELECT 'RR' AS nature, id, concour_id, title, published, publish_date, updated_at
FROM concours_recrutmentresult
UNION ALL
SELECT 'RN', id, concour_id, title, published, publish_date, updated_at
FROM concours_recrutmentnews;

-- Offres (salaire non exposé).
CREATE VIEW mafoa_ro.offres AS
SELECT id, title, description, short_description, company_name, anonymous_company, city,
       remote_work, slug, job_type, sector_id, function_id, number_of_positions,
       publication_date, application_deadline, experience_level, libre_experience_level,
       required_education_level, is_active, updated_at
FROM job_offer_joboffer;

-- Candidatures : snapshot réduit à la liste blanche (jamais d'identité, de civilité,
-- d'adresse, de LinkedIn, de salaire ni de région).
CREATE VIEW mafoa_ro.candidatures_concours AS
SELECT id, candidate_id, concour_id, current_diplome, diplome_name, diplome_date, sector_id,
       other_diplomes, mention, etablissement, city, country,
       mafoa_ro.snapshot_minimal(profile_snapshot) AS profile_snapshot,
       documents, created_at, updated_at
FROM concours_concourapplication;

CREATE VIEW mafoa_ro.candidatures_offres AS
SELECT id, user_id, job_offer_id, applied_at,
       mafoa_ro.snapshot_minimal(profile_snapshot) AS profile_snapshot
FROM job_offer_jobapplication;

-- Comptes : identifiant et état seulement.
CREATE VIEW mafoa_ro.comptes AS SELECT id, is_active FROM users_mycustomuser;

-- Profils : seulement ceux du périmètre (compte ayant postulé, ou profil avec CV) et au nom
-- non vide ; ni civilité, ni adresse, ni LinkedIn, ni salaire, ni région, ni photo
-- (profile_picture n'est exposée dans AUCUNE vue). CIN et date de naissance : voir ci-dessous.
CREATE VIEW mafoa_ro.profils AS
SELECT q.* FROM (
  SELECT p.id, p.user_id, p.full_name, p.email, p.phone_number, p.cin, p.birth_date, p.city,
         p.education_level, p.education_field, p.experience_level, p.current_job_title,
         p.current_function_id, p.current_sector_id, p.job_search_country, p.resume, p.bio,
         p.created_at, p.updated_at,
         EXISTS (SELECT 1 FROM concours_concourapplication a WHERE a.candidate_id = p.user_id)
           OR EXISTS (SELECT 1 FROM job_offer_jobapplication j WHERE j.user_id = p.user_id)
           AS a_postule
  FROM condidat_candidateprofile p
  WHERE COALESCE(p.full_name, '') <> ''
) q
WHERE q.a_postule OR COALESCE(q.resume, '') <> '';

-- Sous-listes de la CVthèque (sans horodatage au site), profils du périmètre seulement,
-- colonnes lues seulement (ni ville ni pays des expériences).
CREATE VIEW mafoa_ro.experiences AS
SELECT candidate_profile_id, job_title, company, function_id, sector_id, start_date, end_date
FROM condidat_workexperience WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);
CREATE VIEW mafoa_ro.formations AS
SELECT candidate_profile_id, institution, degree, field_of_study, start_date, end_date
FROM condidat_educationdiplome WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);
CREATE VIEW mafoa_ro.langues AS
SELECT candidate_profile_id, language, proficiency
FROM condidat_language WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);
CREATE VIEW mafoa_ro.certificats AS
SELECT candidate_profile_id, certificate_name, institution, issue_date
FROM condidat_certificate WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);

-- Identifiants présents (synchronisation complète, règle 65) : identifiants seulement.
CREATE VIEW mafoa_ro.identifiants_candidatures AS
SELECT 'CA-' || id::text AS source_id FROM concours_concourapplication
UNION ALL SELECT 'JA-' || id::text FROM job_offer_jobapplication;
CREATE VIEW mafoa_ro.identifiants_profils AS
SELECT 'CP-' || p.id::text AS source_id,
       COALESCE(p.resume, '') <> '' AS a_un_cv,
       EXISTS (SELECT 1 FROM concours_concourapplication a WHERE a.candidate_id = p.user_id)
         OR EXISTS (SELECT 1 FROM job_offer_jobapplication j WHERE j.user_id = p.user_id)
         AS a_postule
FROM condidat_candidateprofile p WHERE COALESCE(p.full_name, '') <> '';
CREATE VIEW mafoa_ro.identifiants_comptes AS
SELECT 'U-' || id::text AS source_id, is_active FROM users_mycustomuser;
-- Pièces courantes : même calcul que list_pieces (version du CV = 12 premiers hex du
-- SHA-256 du nom en base, correspondance.version_fichier ; sha256() : PostgreSQL ≥ 11).
CREATE VIEW mafoa_ro.identifiants_pieces AS
SELECT 'CA-' || id::text || '-doc' AS source_id
FROM concours_concourapplication WHERE COALESCE(documents, '') <> ''
UNION ALL
SELECT 'JA-' || j.id::text || '-cv-'
       || substr(encode(sha256(convert_to(p.resume, 'UTF8')), 'hex'), 1, 12)
FROM job_offer_jobapplication j
JOIN condidat_candidateprofile p ON p.user_id = j.user_id
WHERE COALESCE(p.resume, '') <> ''
UNION ALL
SELECT 'CP-' || p.id::text || '-cv-'
       || substr(encode(sha256(convert_to(p.resume, 'UTF8')), 'hex'), 1, 12)
FROM mafoa_ro.profils p WHERE NOT p.a_postule AND COALESCE(p.resume, '') <> '';

GRANT SELECT ON ALL TABLES IN SCHEMA mafoa_ro TO mafoa_lecture;
```

### Vérification des privilèges à l'ouverture de l'accès

À exécuter **connecté en `mafoa_lecture`** avant la première synchronisation (puis après toute
évolution du schéma du site) ; le résultat attendu est indiqué en commentaire. Tout écart
bloque l'ouverture.

```sql
SELECT current_setting('default_transaction_read_only');                -- on
SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
FROM pg_roles WHERE rolname = current_user;                              -- tous f
SELECT has_database_privilege(current_database(), 'CREATE')    AS creer_schema,
       has_database_privilege(current_database(), 'TEMPORARY') AS temporaire,
       has_schema_privilege('public', 'CREATE')                AS creer_public,
       has_schema_privilege('mafoa_ro', 'CREATE')              AS creer_mafoa_ro;  -- tous f
-- Appartenance à d'autres rôles (droits hérités) : 0 ligne.
SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid
WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = current_user);
-- Tables et vues lisibles hors de mafoa_ro, ou tout droit autre que SELECT : 0 ligne.
SELECT n.nspname, c.relname, p.privilege
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'),
                   ('REFERENCES'), ('TRIGGER')) AS p(privilege)
WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND has_table_privilege(current_user, c.oid, p.privilege)
  AND NOT (n.nspname = 'mafoa_ro' AND p.privilege = 'SELECT');
-- Une écriture doit échouer (« cannot execute … in a read-only transaction ») :
-- CREATE TEMP TABLE t (x int);
```

### CIN et date de naissance dans `mafoa_ro.profils`

Exposées parce que `CandidatDTO` les requiert : la CIN normalisée et le couple nom + date de
naissance sont des **clés de rapprochement des doublons** (`Candidat.cin_normalise`,
`Candidat.cle_identite`), et les deux valeurs servent à la **pseudonymisation** (elles sont
remplacées par des jetons dans les textes extraits avant tout appel à l'IA :
`apps/documents/lecture.py`, `apps/adequation/confidentialite.py`). Constat vérifié dans le
code à ce jour :

- elles ne sont **jamais placées dans une requête à l'IA** : le code ne les lit que pour les
  masquer (`_noms_connus` de la lecture des pièces, `retirer_donnees_sensibles` de l'analyse
  d'adéquation), et les schémas de sortie (`ai/schemas.py`, `extra="forbid"`) rejettent une
  réponse qui contiendrait une date de naissance ; elles ne parviennent à l'IA que si un
  document lu les contient : le texte extrait est alors pseudonymisé (si l'option est active),
  pas une image envoyée en vision (non pseudonymisée par défaut, décision du PO) ;
- elles **sont affichées** aux rôles admin et direction dans le bloc « Identité » de la fiche
  candidature et figurent dans l'export Excel des candidatures (colonnes « CIN » et « Date de
  naissance ») ; jamais dans le journal d'audit ni dans les messages d'erreur ;
- elles ne sont **jamais un critère** d'éligibilité ni de score.

**Point à confirmer par le PO et le DPO** : nécessité de l'affichage et de l'export de la CIN et
de la date de naissance (finalité : vérification d'identité lors des épreuves, recours), ou
limitation à leur seul usage technique (doublons, pseudonymisation).

Si la civilité ou la région sont un jour retenues pour le tableau de bord des biais (vague 2),
les exposer dans une **vue séparée** (`mafoa_ro.biais`), soumise à une décision de conformité
distincte (Q8).

### À valider par le PO et le DPO avant toute donnée réelle

1. **Base légale de l'import de la CVthèque** : le site ne recueille aucun consentement à
   l'usage des profils CVthèque par Mafoa pour des recrutements (règle 59, consentement « Non
   renseigné ») ; l'import des profils sans candidature (spontanées) doit être fondé (intérêt
   légitime, conditions générales du site, information des candidats) et déclaré. Renvoi :
   **KAN-45** (conformité CNDP) et **registre des traitements CNDP** (loi 09-08).
2. Transfert hors du Maroc (base et Spaces à Francfort, API Claude) et option de
   pseudonymisation (CLAUDE.md §6), y compris la vision non pseudonymisée par défaut.
3. Affichage et export de la CIN et de la date de naissance (ci-dessus).
4. Durées de conservation des spontanées et des candidatures absentes du site (marques jamais
   suivies de suppression automatique dans ce lot).

## 5. À faire à l'ouverture de l'accès (story suivante, hors périmètre)

1. Obtenir l'hôte, le port et l'utilisateur `mafoa_lecture` (variables d'environnement, jamais
   dans le dépôt) ; exécuter la vérification des privilèges du §4 ; déclarer
   `DATABASES["site"]` (`OPTIONS: {"options": "-c default_transaction_read_only=on"}` en plus
   des droits, `ATOMIC_REQUESTS: False` : la garde `refuser_hors_lecture` refuse aussi
   `SAVEPOINT`, donc jamais de `transaction.atomic(using="site")`).
2. `inspectdb --database site` sur le schéma `mafoa_ro` ; modèles `managed = False`, label
   `site_db` (le router les route en lecture vers `site`).
3. Implémenter chaque méthode du §2 en réutilisant les conversions existantes ; exécuter la suite
   de contrat `tests/test_site_source_contrat.py` sur `DatabaseSource` (schéma reproduit en test).
4. Client Spaces en lecture seule (`GetObject` uniquement, sans `ListBucket`) derrière
   `cle_objet_autorisee`.
5. Tâche quotidienne de synchronisation complète (retraits) ; rattrapage incrémental toutes les
   15 min. **Fait par KAN-28** (`site_source.sync_complete_quotidienne`, `site_source.rattrapage`,
   verrou commun avec la purge) : il suffira de passer `SITE_SOURCE=database` (le rattrapage est
   alors actif par défaut). Webhooks du site : `docs/site/webhooks-a-ajouter.md`.

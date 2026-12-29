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

-- Chaque vue n'expose que les colonnes lues (database_source.COLONNES_LUES, égalité contrôlée
-- par les tests et par verifier_acces_site). Vues filtrées (WHERE sur des données personnelles) :
-- WITH (security_barrier), pour que le filtre soit appliqué avant toute fonction de la requête
-- appelante (aucune fuite de lignes hors périmètre par une condition ajoutée).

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
SELECT id, bundle_id, title, adress, description, missions, conditions, slug,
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
CREATE VIEW mafoa_ro.profils WITH (security_barrier) AS
SELECT q.* FROM (
  SELECT p.id, p.user_id, p.full_name, p.email, p.phone_number, p.cin, p.birth_date, p.city,
         p.education_level, p.experience_level, p.current_job_title,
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
CREATE VIEW mafoa_ro.experiences WITH (security_barrier) AS
SELECT candidate_profile_id, job_title, company, function_id, sector_id, start_date, end_date
FROM condidat_workexperience WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);
CREATE VIEW mafoa_ro.formations WITH (security_barrier) AS
SELECT candidate_profile_id, institution, degree, field_of_study, start_date, end_date
FROM condidat_educationdiplome WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);
CREATE VIEW mafoa_ro.langues WITH (security_barrier) AS
SELECT candidate_profile_id, language, proficiency
FROM condidat_language WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);
CREATE VIEW mafoa_ro.certificats WITH (security_barrier) AS
SELECT candidate_profile_id, certificate_name, institution, issue_date
FROM condidat_certificate WHERE candidate_profile_id IN (SELECT id FROM mafoa_ro.profils);

-- Identifiants présents (synchronisation complète, règle 65) : identifiants seulement.
CREATE VIEW mafoa_ro.identifiants_candidatures AS
SELECT 'CA-' || id::text AS source_id FROM concours_concourapplication
UNION ALL SELECT 'JA-' || id::text FROM job_offer_jobapplication;
CREATE VIEW mafoa_ro.identifiants_profils WITH (security_barrier) AS
SELECT 'CP-' || p.id::text AS source_id,
       COALESCE(p.resume, '') <> '' AS a_un_cv,
       EXISTS (SELECT 1 FROM concours_concourapplication a WHERE a.candidate_id = p.user_id)
         OR EXISTS (SELECT 1 FROM job_offer_jobapplication j WHERE j.user_id = p.user_id)
         AS a_postule
FROM condidat_candidateprofile p WHERE COALESCE(p.full_name, '') <> '';
CREATE VIEW mafoa_ro.identifiants_comptes AS
SELECT 'U-' || id::text AS source_id, is_active FROM users_mycustomuser;
-- Pièces courantes : même calcul que list_pieces (version du CV = 12 premiers hex du
-- SHA-256 du nom en base, correspondance.version_fichier ; sha256() : PostgreSQL ≥ 11). Le CV
-- d'une candidature à une offre est lu dans mafoa_ro.profils, comme par list_pieces (un profil
-- au nom vide n'expose pas son CV).
CREATE VIEW mafoa_ro.identifiants_pieces WITH (security_barrier) AS
SELECT 'CA-' || id::text || '-doc' AS source_id
FROM concours_concourapplication WHERE COALESCE(documents, '') <> ''
UNION ALL
SELECT 'JA-' || j.id::text || '-cv-'
       || substr(encode(sha256(convert_to(p.resume, 'UTF8')), 'hex'), 1, 12)
FROM job_offer_jobapplication j
JOIN mafoa_ro.profils p ON p.user_id = j.user_id
WHERE COALESCE(p.resume, '') <> ''
UNION ALL
SELECT 'CP-' || p.id::text || '-cv-'
       || substr(encode(sha256(convert_to(p.resume, 'UTF8')), 'hex'), 1, 12)
FROM mafoa_ro.profils p WHERE NOT p.a_postule AND COALESCE(p.resume, '') <> '';

GRANT SELECT ON ALL TABLES IN SCHEMA mafoa_ro TO mafoa_lecture;

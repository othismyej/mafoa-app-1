-- Base du site SIMULÉE (KAN-26) : tables du site utiles à l'application, reconstituées d'après
-- docs/site/modeles-code.md (noms de tables et de colonnes Django du site, types PostgreSQL).
--
-- Usage : tests de DatabaseSource et développement local uniquement. Ce n'est PAS le schéma
-- réel : à l'ouverture de l'accès, le comparer au schéma de production (commande
-- `verifier_acces_site`, qui contrôle les colonnes des vues mafoa_ro). Colonnes sensibles
-- (civilité, adresse, région, LinkedIn, salaire, photo) présentes exprès : les vues mafoa_ro
-- doivent prouver qu'elles ne les exposent pas.

-- Référentiels (condidat, concours) -------------------------------------------------------
CREATE TABLE condidat_sector (
    id bigint PRIMARY KEY,
    name varchar(100) NOT NULL UNIQUE
);
CREATE TABLE condidat_jobfunction (
    id bigint PRIMARY KEY,
    name varchar(100) NOT NULL UNIQUE
);
CREATE TABLE condidat_domaineeducation (
    id bigint PRIMARY KEY,
    name varchar(100) NOT NULL UNIQUE
);
CREATE TABLE concours_diplometype (
    id bigint PRIMARY KEY,
    diplome varchar(255) NOT NULL
);

-- Comptes et profils (users, condidat) ----------------------------------------------------
CREATE TABLE users_mycustomuser (
    id bigint PRIMARY KEY,
    password varchar(128) NOT NULL DEFAULT '!',
    last_login timestamptz NULL,
    is_superuser boolean NOT NULL DEFAULT false,
    email varchar(254) NOT NULL UNIQUE,
    first_name varchar(150) NOT NULL DEFAULT '',
    last_name varchar(150) NOT NULL DEFAULT '',
    user_type varchar(55) NULL,
    is_staff boolean NOT NULL DEFAULT false,
    is_active boolean NOT NULL DEFAULT true,
    date_joined timestamptz NOT NULL
);

CREATE TABLE condidat_candidateprofile (
    id bigint PRIMARY KEY,
    user_id bigint NOT NULL UNIQUE REFERENCES users_mycustomuser (id) ON DELETE CASCADE,
    gender varchar(10) NULL,
    full_name varchar(255) NULL,
    email varchar(254) NULL,
    phone_number varchar(15) NULL,
    cin varchar(10) NULL UNIQUE,
    birth_date date NULL,
    linkedin_url varchar(200) NULL,
    address text NULL,
    city varchar(100) NULL,
    country varchar(100) NULL,
    region varchar(100) NULL,
    current_job_title varchar(100) NULL,
    current_function_id bigint NULL REFERENCES condidat_jobfunction (id) ON DELETE SET NULL,
    current_sector_id bigint NULL REFERENCES condidat_sector (id) ON DELETE SET NULL,
    experience_level varchar(5) NULL,
    current_salary varchar(20) NULL,
    job_search_country varchar(100) NULL,
    education_level varchar(100) NULL,
    education_field varchar(100) NULL,
    resume varchar(255) NULL,
    profile_picture varchar(100) NULL,
    bio text NULL,
    profile_completed boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);

CREATE TABLE condidat_workexperience (
    id bigint PRIMARY KEY,
    candidate_profile_id bigint NOT NULL
        REFERENCES condidat_candidateprofile (id) ON DELETE CASCADE,
    job_title varchar(255) NOT NULL,
    company varchar(255) NOT NULL,
    function_id bigint NULL REFERENCES condidat_jobfunction (id) ON DELETE SET NULL,
    sector_id bigint NULL REFERENCES condidat_sector (id) ON DELETE SET NULL,
    start_date date NOT NULL,
    end_date date NULL,
    city varchar(100) NULL,
    country varchar(100) NULL
);
CREATE TABLE condidat_educationdiplome (
    id bigint PRIMARY KEY,
    candidate_profile_id bigint NOT NULL
        REFERENCES condidat_candidateprofile (id) ON DELETE CASCADE,
    institution varchar(255) NOT NULL,
    degree varchar(255) NOT NULL,
    field_of_study varchar(255) NULL,
    start_date date NOT NULL,
    end_date date NULL
);
CREATE TABLE condidat_language (
    id bigint PRIMARY KEY,
    candidate_profile_id bigint NOT NULL
        REFERENCES condidat_candidateprofile (id) ON DELETE CASCADE,
    language varchar(30) NOT NULL,
    proficiency varchar(50) NOT NULL
);
CREATE TABLE condidat_certificate (
    id bigint PRIMARY KEY,
    candidate_profile_id bigint NOT NULL
        REFERENCES condidat_candidateprofile (id) ON DELETE CASCADE,
    certificate_name varchar(255) NOT NULL,
    institution varchar(255) NULL,
    issue_date date NULL
);

-- Concours ------------------------------------------------------------------------------
CREATE TABLE concours_etablissement (
    id uuid PRIMARY KEY,
    etablissement_name varchar(255) NOT NULL,
    description text NULL,
    image varchar(100) NULL,
    show_in_home boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);

CREATE TABLE concours_concourbundle (
    id uuid PRIMARY KEY,
    title varchar(255) NOT NULL UNIQUE,
    slug varchar(255) NULL UNIQUE,
    etablissement_id uuid NULL REFERENCES concours_etablissement (id) ON DELETE SET NULL,
    description text NULL,
    image varchar(100) NULL,
    number_of_positions integer NOT NULL DEFAULT 0,
    allow_cv_and_picture boolean NOT NULL DEFAULT false,
    simplified_form boolean NOT NULL DEFAULT true,
    active boolean NOT NULL DEFAULT false,
    archived boolean NOT NULL DEFAULT false,
    allow_multipe_applications_in_multiple_posts boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);

CREATE TABLE concours_concour (
    id uuid PRIMARY KEY,
    bundle_id uuid NOT NULL REFERENCES concours_concourbundle (id) ON DELETE CASCADE,
    title varchar(255) NOT NULL,
    adress varchar(255) NULL,
    description text NULL,
    missions text NULL,
    conditions text NULL,
    required_documents text NULL,
    slug varchar(255) NULL UNIQUE,
    remote_work varchar(10) NOT NULL DEFAULT 'NO',
    number_of_positions integer NOT NULL DEFAULT 1,
    sector_id bigint NULL REFERENCES condidat_sector (id) ON DELETE SET NULL,
    function_id bigint NULL REFERENCES condidat_jobfunction (id) ON DELETE SET NULL,
    required_education_level varchar(100) NULL,
    tags varchar(50) NULL,
    publication_date date NOT NULL,
    application_deadline date NULL,
    application_deadline_time time NULL,
    allow_documents boolean NOT NULL DEFAULT true,
    number_of_documents integer NOT NULL DEFAULT 1,
    is_active boolean NOT NULL DEFAULT true,
    posted_by_id bigint NULL REFERENCES users_mycustomuser (id) ON DELETE SET NULL,
    avis varchar(100) NULL,
    step_1 varchar(255) NULL, step_1_date date NULL,
    step_2 varchar(255) NULL, step_2_date date NULL,
    step_3 varchar(255) NULL, step_3_date date NULL,
    step_4 varchar(255) NULL, step_4_date date NULL,
    step_5 varchar(255) NULL, step_5_date date NULL,
    step_6 varchar(255) NULL, step_6_date date NULL,
    step_7 varchar(255) NULL, step_7_date date NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);

CREATE TABLE concours_concour_diplome_types (
    id bigint PRIMARY KEY,
    concour_id uuid NOT NULL REFERENCES concours_concour (id) ON DELETE CASCADE,
    diplometype_id bigint NOT NULL REFERENCES concours_diplometype (id) ON DELETE CASCADE,
    UNIQUE (concour_id, diplometype_id)
);

CREATE TABLE concours_recrutmentresult (
    id uuid PRIMARY KEY,
    concour_id uuid NOT NULL REFERENCES concours_concour (id) ON DELETE CASCADE,
    title varchar(255) NOT NULL,
    content text NULL,
    media_file varchar(100) NULL,
    published boolean NOT NULL DEFAULT false,
    publish_date timestamptz NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);
CREATE TABLE concours_recrutmentnews (
    id uuid PRIMARY KEY,
    concour_id uuid NOT NULL REFERENCES concours_concour (id) ON DELETE CASCADE,
    title varchar(255) NOT NULL,
    content text NULL,
    media_file varchar(100) NULL,
    published boolean NOT NULL DEFAULT false,
    publish_date timestamptz NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);

CREATE TABLE concours_concourapplication (
    id uuid PRIMARY KEY,
    candidate_id bigint NOT NULL REFERENCES users_mycustomuser (id) ON DELETE CASCADE,
    concour_id uuid NOT NULL REFERENCES concours_concour (id) ON DELETE CASCADE,
    current_diplome varchar(255) NOT NULL,
    diplome_name varchar(255) NULL,
    diplome_date date NULL,
    sector_id bigint NULL REFERENCES condidat_sector (id) ON DELETE SET NULL,
    other_diplomes varchar(255) NULL,
    mention varchar(20) NOT NULL,
    etablissement varchar(255) NOT NULL,
    city varchar(255) NOT NULL,
    country varchar(255) NOT NULL,
    profile_snapshot jsonb NULL,
    documents varchar(1000) NULL,
    signed_url varchar(1000) NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    UNIQUE (candidate_id, concour_id)
);

-- Offres d'emploi (job_offer) -----------------------------------------------------------
CREATE TABLE job_offer_joboffer (
    id bigint PRIMARY KEY,
    title varchar(255) NOT NULL,
    description text NULL,
    short_description text NULL,
    company_name varchar(255) NULL,
    company_description text NULL,
    anonymous_company boolean NOT NULL DEFAULT false,
    company_image varchar(100) NULL,
    location varchar(255) NULL,
    address varchar(255) NULL,
    city varchar(255) NULL,
    country varchar(100) NULL,
    remote_work varchar(10) NOT NULL DEFAULT 'NO',
    slug varchar(255) NULL UNIQUE,
    job_type varchar(20) NULL,
    sector_id bigint NULL REFERENCES condidat_sector (id) ON DELETE SET NULL,
    function_id bigint NULL REFERENCES condidat_jobfunction (id) ON DELETE SET NULL,
    salary_range varchar(100) NULL,
    number_of_positions integer NOT NULL DEFAULT 1,
    tags varchar(50) NULL,
    publication_date date NULL,
    application_deadline date NULL,
    experience_level varchar(5) NULL,
    libre_experience_level varchar(255) NULL,
    required_education_level varchar(100) NULL,
    is_active boolean NOT NULL DEFAULT true,
    posted_by_id bigint NULL REFERENCES users_mycustomuser (id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);

CREATE TABLE job_offer_jobapplication (
    id bigint PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users_mycustomuser (id) ON DELETE CASCADE,
    job_offer_id bigint NOT NULL REFERENCES job_offer_joboffer (id) ON DELETE CASCADE,
    applied_at timestamptz NOT NULL,
    profile_snapshot jsonb NULL,
    UNIQUE (user_id, job_offer_id)
);

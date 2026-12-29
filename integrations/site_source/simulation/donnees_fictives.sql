-- Données 100 % FICTIVES de la base du site simulée (KAN-26). Aucune donnée réelle :
-- noms « Fictif », e-mails en @exemple.test, téléphones 0600…, CIN préfixées « ZZ »,
-- organismes « Fictive ». Les colonnes sensibles (civilité, adresse, région, LinkedIn,
-- salaire, photo) sont renseignées exprès : les vues mafoa_ro ne doivent jamais les exposer.
--
-- Cas couverts (voir docs/specs/KAN-26-27-database-source-spaces.md) :
-- - concours « Nord » en formulaire simplifié (snapshots aux listes vides), un poste sans
--   document demandé, un poste au niveau NIVEAU_BAC+2, étapes et publications (dont une non
--   publiée) ;
-- - concours « Sud » (plusieurs postes autorisés) : une candidate à deux postes, snapshot
--   complet (expériences, diplômes, langues, certificat, clé inconnue) ;
-- - offres : une entreprise confidentielle, une tranche libre « 1-2/3-5 » ; une candidate à
--   deux offres avec le même CV (ancien chemin resumes/, format DOCX) ;
-- - CVthèque : deux spontanées (dont un ancien chemin cv/user_<CIN>/), un profil sans CV, un
--   profil au nom vide avec CV (hors périmètre), un compte désactivé ayant postulé.

-- Référentiels ------------------------------------------------------------------------------
INSERT INTO condidat_sector (id, name) VALUES
    (7, 'Eau et assainissement'),
    (9, 'Électricité'),
    (12, 'Service public / Administration'),
    (18, 'Informatique / Télécoms'),
    (31, 'Tourisme / Hôtellerie');
INSERT INTO condidat_jobfunction (id, name) VALUES
    (3, 'Achats / Supply Chain'),
    (33, 'RH / Personnel / Formation'),
    (43, 'Chef de service'),
    (45, 'Ingénieur'),
    (47, 'Cadre'),
    (49, 'Technicien');
INSERT INTO condidat_domaineeducation (id, name) VALUES
    (1, 'Sciences de l''ingénieur'),
    (2, 'Économie et gestion');
INSERT INTO concours_diplometype (id, diplome) VALUES
    (1, 'Master'),
    (2, 'Ingénieur d''État'),
    (3, 'Licence');

-- Comptes -------------------------------------------------------------------------------------
INSERT INTO users_mycustomuser (id, email, user_type, is_active, date_joined) VALUES
    (1, 'amina.fictif@exemple.test', '1', true, '2026-09-01 08:00+00'),
    (2, 'youssef.fictif@exemple.test', '1', true, '2026-09-01 09:00+00'),
    (3, 'salma.fictif@exemple.test', '1', true, '2026-09-02 08:00+00'),
    (4, 'karim.fictif@exemple.test', '1', true, '2026-10-01 08:00+00'),
    (5, 'nadia.fictif@exemple.test', '1', true, '2026-10-02 08:00+00'),
    (6, 'omar.fictif@exemple.test', '1', true, '2026-10-03 08:00+00'),
    (7, 'leila.fictif@exemple.test', '1', true, '2026-10-04 08:00+00'),
    (8, 'profil.vide@exemple.test', '1', true, '2026-10-05 08:00+00'),
    (9, 'hamza.fictif@exemple.test', '1', false, '2026-09-03 08:00+00'),
    (10, 'rachid.fictif@exemple.test', '1', true, '2026-10-06 08:00+00'),
    (11, 'recruteur.fictif@exemple.test', '3', true, '2026-01-01 08:00+00');

-- Profils (CVthèque) -------------------------------------------------------------------------
INSERT INTO condidat_candidateprofile (
    id, user_id, gender, full_name, email, phone_number, cin, birth_date, linkedin_url, address,
    city, country, region, current_job_title, current_function_id, current_sector_id,
    experience_level, current_salary, job_search_country, education_level, education_field,
    resume, profile_picture, bio, created_at, updated_at
) VALUES
    (501, 1, 'MME', 'Amina Fictif', 'amina.contact@exemple.test', '0600000001', 'ZZ100001',
     '1990-03-15', 'https://linkedin.example/in/amina-fictif', '1 rue Fictive', 'Tanger Fictive',
     'Maroc', 'Région Fictive Nord', 'Ingénieure', 45, 7, '3-5', '6000-10000', 'Maroc', 'Bac+5',
     'Hydraulique', 'cv/u-0a0a0a0a0a0a0a0a0a0a0a01/5d0e7a4e-0000-4000-8000-000000000001.pdf',
     'profile_picture/u-0a0a0a0a0a0a0a0a0a0a0a01/photo.jpg', 'Profil fictif.',
     '2026-09-01 08:05+00', '2026-09-10 09:00+00'),
    (502, 2, 'M', 'FICTIF Youssef', 'youssef.fictif@exemple.test', '0600000002', 'ZZ100002',
     '1995-07-01', NULL, '2 rue Fictive', 'Tétouan Fictive', 'Maroc', 'Région Fictive Nord',
     NULL, NULL, NULL, '1-2', NULL, NULL, 'NIVEAU_BAC+2', NULL, NULL, NULL, NULL,
     '2026-09-01 09:05+00', '2026-09-11 09:00+00'),
    (503, 3, 'MME', 'Salma Fictif-Exemple', 'salma.fictif@exemple.test', '0600000003',
     'ZZ100003', '1988-11-20', NULL, '3 rue Fictive', 'Agadir Fictive', 'Maroc',
     'Région Fictive Sud', 'Cheffe de bureau', 43, 12, '5-10', '10000-20000', 'Maroc', 'Bac+5',
     'Gestion publique', 'cv/u-0a0a0a0a0a0a0a0a0a0a0a03/5d0e7a4e-0000-4000-8000-000000000003.pdf',
     NULL, 'Profil fictif.', '2026-09-02 08:05+00', '2026-11-05 09:00+00'),
    (504, 4, 'M', 'Karim Fictif', 'karim.fictif@exemple.test', '0600000004', 'ZZ100004',
     '1985-01-10', NULL, '4 rue Fictive', 'Marrakech Fictive', 'Maroc', 'Région Fictive Centre',
     'Acheteur', 3, 31, '5-10', '6000-10000', 'Maroc', 'Bac+3', 'Commerce',
     'cv/u-0a0a0a0a0a0a0a0a0a0a0a04/5d0e7a4e-0000-4000-8000-000000000004.pdf',
     NULL, NULL, '2026-10-01 08:05+00', '2026-11-20 09:00+00'),
    (505, 5, 'MLLE', 'Nadia Fictif', 'nadia.fictif@exemple.test', '0600000005', 'ZZ100005',
     '1992-05-05', NULL, '5 rue Fictive', 'Casablanca Fictive', 'Maroc', 'Région Fictive Centre',
     'Chargée RH', 33, NULL, '3-5', NULL, 'Maroc', 'Bac+5', 'Ressources humaines',
     'resumes/cv_nadia_fictif.docx', NULL, NULL, '2026-10-02 08:05+00', '2026-11-21 09:00+00'),
    (506, 6, 'M', 'Omar Fictif', 'omar.fictif@exemple.test', '0600000006', 'ZZ100006',
     '1991-09-09', 'https://linkedin.example/in/omar-fictif', '6 rue Fictive', 'Rabat Fictive',
     'Maroc', 'Région Fictive Centre', 'Ingénieur études', 45, 7, '3-5', '6000-10000',
     'Maroc', 'Bac+5', 'Génie civil',
     'cv/u-0a0a0a0a0a0a0a0a0a0a0a06/5d0e7a4e-0000-4000-8000-000000000006.pdf',
     'profile_picture/u-0a0a0a0a0a0a0a0a0a0a0a06/photo.png',
     'Ingénieur fictif en recherche d''un poste dans l''eau et l''assainissement.',
     '2026-10-03 08:05+00', '2026-12-01 09:00+00'),
    (507, 7, 'MME', 'Leila Fictif', 'leila.fictif@exemple.test', '0600000007', 'ZZ100007',
     '1993-02-02', NULL, '7 rue Fictive', 'Fès Fictive', 'Maroc', NULL, NULL, NULL, NULL,
     '1-2', NULL, 'Maroc', 'Bac+3', NULL, NULL, NULL, NULL,
     '2026-10-04 08:05+00', '2026-12-01 10:00+00'),
    (508, 8, NULL, '', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
     NULL, NULL, NULL, NULL, NULL,
     'cv/u-0a0a0a0a0a0a0a0a0a0a0a08/5d0e7a4e-0000-4000-8000-000000000008.pdf', NULL, NULL,
     '2026-10-05 08:05+00', '2026-12-01 11:00+00'),
    (509, 9, 'M', 'Hamza Fictif', 'hamza.fictif@exemple.test', '0600000009', 'ZZ100009',
     '1989-12-12', NULL, '9 rue Fictive', 'Al Hoceima Fictive', 'Maroc', 'Région Fictive Nord',
     NULL, NULL, NULL, '>10', NULL, NULL, 'Bac+5', 'Hydraulique', NULL, NULL, NULL,
     '2026-09-03 08:05+00', '2026-09-12 09:00+00'),
    (510, 10, 'M', 'Rachid Fictif', 'rachid.fictif@exemple.test', '0600000010', 'ZZ100010',
     '1987-04-04', NULL, '10 rue Fictive', 'Oujda Fictive', 'Maroc', 'Région Fictive Est',
     'Technicien', 49, 9, '>10', NULL, 'France', 'Bac+2', 'Électrotechnique',
     'cv/user_ZZ100010/cv_rachid.pdf', NULL, 'Technicien fictif.',
     '2026-10-06 08:05+00', '2026-12-02 09:00+00');

-- Sous-listes de la CVthèque (sans horodatage, comme au site) ---------------------------------
INSERT INTO condidat_workexperience (
    id, candidate_profile_id, job_title, company, function_id, sector_id, start_date, end_date,
    city, country
) VALUES
    (1, 506, 'Ingénieur études', 'Bureau d''Études Fictif', 45, 7, '2019-02-01', NULL,
     'Rabat Fictive', 'Maroc'),
    (2, 506, 'Ingénieur stagiaire', 'Régie Fictive des Eaux', NULL, 7, '2018-02-01',
     '2018-07-31', 'Rabat Fictive', 'Maroc'),
    (3, 510, 'Technicien', 'Société Fictive d''Électricité', 49, 9, '2012-01-01', NULL,
     'Oujda Fictive', 'Maroc'),
    (4, 503, 'Cheffe de bureau', 'Commune Fictive', 43, 12, '2016-01-01', NULL,
     'Agadir Fictive', 'Maroc');
INSERT INTO condidat_educationdiplome (
    id, candidate_profile_id, institution, degree, field_of_study, start_date, end_date
) VALUES
    (1, 506, 'École Fictive d''Ingénieurs', 'Diplôme d''ingénieur d''État', 'Génie civil',
     '2013-09-01', '2018-07-01'),
    (2, 510, 'Institut Fictif de Technologie', 'DUT', 'Électrotechnique', '2009-09-01',
     '2011-07-01');
INSERT INTO condidat_language (id, candidate_profile_id, language, proficiency) VALUES
    (1, 506, 'ARABIC', 'FLUENT'),
    (2, 506, 'FRENCH', 'ADVANCED'),
    (3, 510, 'FRENCH', 'INTERMEDIATE');
INSERT INTO condidat_certificate (
    id, candidate_profile_id, certificate_name, institution, issue_date
) VALUES
    (1, 506, 'Certification fictive en gestion de projet', 'Organisme Fictif', '2022-05-10');

-- Établissements, concours, postes --------------------------------------------------------------
INSERT INTO concours_etablissement (id, etablissement_name, description, created_at, updated_at)
VALUES
    ('a1000000-0000-4000-8000-000000000001', 'Société Régionale Multiservices Fictive Nord',
     'Établissement fictif.', '2026-08-01 08:00+00', '2026-09-01 08:00+00'),
    ('a1000000-0000-4000-8000-000000000002', 'Société Régionale Multiservices Fictive Sud',
     'Établissement fictif.', '2026-08-01 08:00+00', '2026-09-01 08:00+00');

INSERT INTO concours_concourbundle (
    id, title, slug, etablissement_id, description, number_of_positions, allow_cv_and_picture,
    simplified_form, active, archived, allow_multipe_applications_in_multiple_posts,
    created_at, updated_at
) VALUES
    ('b1000000-0000-4000-8000-000000000001', 'Concours fictif SRM Nord 2026',
     'concours-fictif-srm-nord-2026', 'a1000000-0000-4000-8000-000000000001',
     '<p>Concours <strong>fictif</strong>. Un candidat ne peut postuler qu''à un seul poste.</p>',
     5, false, true, true, false, false, '2026-08-15 08:00+00', '2026-09-01 08:00+00'),
    ('b1000000-0000-4000-8000-000000000002', 'Concours fictif SRM Sud 2026',
     'concours-fictif-srm-sud-2026', 'a1000000-0000-4000-8000-000000000002',
     '<p>Concours fictif, plusieurs postes autorisés.</p>', 3, true, false, true, false, true,
     '2026-10-15 08:00+00', '2026-10-20 08:00+00');

INSERT INTO concours_concour (
    id, bundle_id, title, adress, description, missions, conditions, required_documents, slug,
    remote_work, number_of_positions, sector_id, function_id, required_education_level,
    publication_date, application_deadline, application_deadline_time, allow_documents,
    is_active, avis, step_1, step_1_date, step_2, step_2_date, step_3, step_3_date,
    created_at, updated_at
) VALUES
    ('c1000000-0000-4000-8000-000000000001', 'b1000000-0000-4000-8000-000000000001',
     'Ingénieur réseaux d''eau (Tanger Fictive)', 'Tanger Fictive',
     '<p>Poste <em>fictif</em> d''ingénieur.</p>',
     '<ul><li>Piloter les études</li><li>Suivre les travaux</li></ul>',
     '<p>Diplôme d''ingénieur en hydraulique ou génie civil ; 3 ans d''expérience.</p>',
     '<p>CV, diplôme, attestations de travail, en un seul PDF.</p>',
     'srm-fictive-nord-ingenieur-reseaux-1234', 'NO', 2, 7, 45, 'Bac+5', '2026-09-01',
     '2026-10-15', '16:00', true, true, 'concour_avis/srm-fictive-nord/avis.pdf',
     'Candidature', '2026-09-01', 'Liste des candidats présélectionnés', '2026-10-30',
     'Liste des candidats convoqués pour l''oral', '2027-01-15',
     '2026-08-15 08:00+00', '2026-09-01 08:00+00'),
    ('c1000000-0000-4000-8000-000000000002', 'b1000000-0000-4000-8000-000000000001',
     'Technicien électricité (fictif)', 'Tétouan Fictive', '<p>Poste fictif.</p>', NULL, NULL,
     NULL, 'srm-fictive-nord-technicien-5678', 'NO', 3, 9, 49, 'NIVEAU_BAC+2', '2026-09-01',
     '2026-10-15', NULL, false, true, NULL, 'Candidature', '2026-09-01', NULL, NULL, NULL,
     NULL, '2026-08-15 08:00+00', '2026-09-01 08:00+00'),
    ('c1000000-0000-4000-8000-000000000003', 'b1000000-0000-4000-8000-000000000002',
     'Chef de service administratif (fictif)', 'Agadir Fictive', '<p>Poste fictif.</p>',
     '<p>Encadrer le service.</p>', NULL, NULL, 'srm-fictive-sud-chef-service-1111', 'HYBRID',
     1, 12, 43, 'Bac+3', '2026-10-20', '2027-03-31', '23:59', true, true, NULL, NULL, NULL,
     NULL, NULL, NULL, NULL, '2026-10-15 08:00+00', '2026-10-20 08:00+00'),
    ('c1000000-0000-4000-8000-000000000004', 'b1000000-0000-4000-8000-000000000002',
     'Cadre informatique (fictif)', 'Agadir Fictive', '<p>Poste fictif.</p>', NULL, NULL, NULL,
     'srm-fictive-sud-cadre-informatique-2222', 'NO', 2, 18, 47, 'Plus Bac+5', '2026-10-20',
     '2027-03-31', NULL, true, true, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
     '2026-10-15 08:00+00', '2026-10-20 08:00+00');

INSERT INTO concours_concour_diplome_types (id, concour_id, diplometype_id) VALUES
    (1, 'c1000000-0000-4000-8000-000000000001', 1),
    (2, 'c1000000-0000-4000-8000-000000000001', 2),
    (3, 'c1000000-0000-4000-8000-000000000004', 1);

INSERT INTO concours_recrutmentresult (
    id, concour_id, title, content, media_file, published, publish_date, created_at, updated_at
) VALUES
    ('d1000000-0000-4000-8000-000000000001', 'c1000000-0000-4000-8000-000000000001',
     'Liste des candidats présélectionnés', '<p>Liste fictive.</p>',
     'concour_results/liste-fictive.pdf', true, '2026-10-30 09:00+00',
     '2026-10-30 08:00+00', '2026-10-30 09:00+00');
INSERT INTO concours_recrutmentnews (
    id, concour_id, title, content, media_file, published, publish_date, created_at, updated_at
) VALUES
    ('e1000000-0000-4000-8000-000000000001', 'c1000000-0000-4000-8000-000000000001',
     'Report de l''épreuve orale', '<p>Actualité fictive.</p>', NULL, false,
     '2026-12-01 09:00+00', '2026-11-30 08:00+00', '2026-11-30 08:00+00');

-- Candidatures aux concours ---------------------------------------------------------------------
INSERT INTO concours_concourapplication (
    id, candidate_id, concour_id, current_diplome, diplome_name, diplome_date, sector_id,
    other_diplomes, mention, etablissement, city, country, profile_snapshot, documents,
    signed_url, created_at, updated_at
) VALUES
    -- Formulaire simplifié : listes vides, clés sensibles présentes (retirées par la vue).
    ('f1000000-0000-4000-8000-000000000001', 1, 'c1000000-0000-4000-8000-000000000001',
     'Diplôme d''ingénieur d''État', 'Hydraulique', '2014-07-01', 7, NULL, 'BIEN',
     'École Fictive d''Ingénieurs', 'Rabat Fictive', 'Maroc',
     '{"full_name": "Amina Fictif", "gender": "MME", "email": "amina.contact@exemple.test",
       "phone_number": "0600000001", "cin": "ZZ100001", "birth_date": "15/03/1990",
       "linkedin_url": "https://linkedin.example/in/amina-fictif", "address": "1 rue Fictive",
       "city": "Tanger Fictive", "country": "Maroc", "region": "Région Fictive Nord",
       "current_salary": "6000-10000", "current_job_title": "Ingénieure",
       "current_function": "Ingénieur", "current_sector": "Eau et assainissement",
       "experience_level": "De 3 à 5 ans d''expérience", "education_level": "Bac +5",
       "education_field": "Hydraulique", "languages": [], "certificates": [],
       "work_experiences": [], "educations": [], "nouvelle_cle": "valeur future"}',
     'concour_applications/concours-fictif-srm-nord-2026/ingenieur-reseaux/u-0a0a0a0a0a0a0a0a0a0a0a01/7c1d0b2e-0000-4000-8000-000000000001.pdf',
     'ancienne-cle-obsolete', '2026-09-10 10:00+00', '2026-09-10 10:00+00'),
    -- Poste sans document demandé (allow_documents = false).
    ('f1000000-0000-4000-8000-000000000002', 2, 'c1000000-0000-4000-8000-000000000002',
     'DUT', 'Électricité', NULL, 9, NULL, 'Assez_Bien',
     'Institut Fictif de Technologie', 'Tétouan Fictive', 'Maroc',
     '{"full_name": "FICTIF Youssef", "gender": "M", "birth_date": "01/07/1995",
       "education_level": "Niveau Bac +2", "experience_level": null, "languages": [],
       "certificates": [], "work_experiences": [], "educations": []}',
     NULL, NULL, '2026-09-11 10:00+00', '2026-09-11 10:00+00'),
    -- Concours Sud (formulaire complet) : snapshot détaillé ; deux postes du même concours.
    ('f1000000-0000-4000-8000-000000000003', 3, 'c1000000-0000-4000-8000-000000000003',
     'Master', 'Gestion publique', '2012-07-01', 12, 'Licence en droit (fictive)', 'TRES_BIEN',
     'Université Fictive', 'Agadir Fictive', 'Maroc',
     '{"full_name": "Salma Fictif-Exemple", "gender": "MME", "birth_date": "1988-11-20",
       "address": "3 rue Fictive", "region": "Région Fictive Sud",
       "current_salary": "10000-20000", "current_job_title": "Cheffe de bureau",
       "current_function": "Chef de service",
       "current_sector": "Service public / Administration",
       "experience_level": "De 5 à 10 ans d''expérience", "education_level": "Bac +5",
       "languages": [{"language": "ARABIC", "proficiency": "Courant"},
                     {"language": "FRENCH", "proficiency": "Courant"}],
       "certificates": [{"certificate_name": "Certification fictive", "institution":
                         "Organisme Fictif", "issue_date": "2020-06-01"}],
       "work_experiences": [{"job_title": "Cheffe de bureau", "company": "Commune Fictive",
                             "function": "Chef de service",
                             "sector": "Service public / Administration",
                             "start_date": "2016-01-01", "end_date": null,
                             "city": "Agadir Fictive", "country": "Maroc"}],
       "educations": [{"institution": "Université Fictive", "degree": "Master",
                       "field_of_study": "Gestion publique", "start_date": "01/09/2010",
                       "end_date": "2012-07-01"}]}',
     'concour_applications/concours-fictif-srm-sud-2026/chef-service/u-0a0a0a0a0a0a0a0a0a0a0a03/7c1d0b2e-0000-4000-8000-000000000003.pdf',
     NULL, '2026-11-05 10:00+00', '2026-11-05 10:00+00'),
    ('f1000000-0000-4000-8000-000000000004', 3, 'c1000000-0000-4000-8000-000000000004',
     'Master', 'Gestion publique', '2012-07-01', 12, NULL, 'TRES_BIEN', 'Université Fictive',
     'Agadir Fictive', 'Maroc',
     '{"full_name": "Salma Fictif-Exemple", "birth_date": "1988-11-20",
       "education_level": "Bac +5", "experience_level": "De 5 à 10 ans d''expérience",
       "languages": [], "certificates": [], "work_experiences": [], "educations": []}',
     'concour_applications/concours-fictif-srm-sud-2026/cadre-informatique/u-0a0a0a0a0a0a0a0a0a0a0a03/7c1d0b2e-0000-4000-8000-000000000004.pdf',
     NULL, '2026-11-06 10:00+00', '2026-11-06 10:00+00'),
    -- Compte désactivé depuis.
    ('f1000000-0000-4000-8000-000000000005', 9, 'c1000000-0000-4000-8000-000000000001',
     'Master', 'Hydraulique', '2013-07-01', 7, NULL, 'PASSABLE', 'Université Fictive',
     'Tanger Fictive', 'Maroc',
     '{"full_name": "Hamza Fictif", "birth_date": "12/12/1989", "education_level": "Bac +5",
       "experience_level": "Plus de 10 ans d''expérience", "languages": [],
       "certificates": [], "work_experiences": [], "educations": []}',
     'concour_applications/concours-fictif-srm-nord-2026/ingenieur-reseaux/u-0a0a0a0a0a0a0a0a0a0a0a09/7c1d0b2e-0000-4000-8000-000000000005.pdf',
     NULL, '2026-09-12 10:00+00', '2026-09-12 10:00+00');

-- Offres et candidatures aux offres -------------------------------------------------------------
INSERT INTO job_offer_joboffer (
    id, title, description, short_description, company_name, company_description,
    anonymous_company, location, address, city, country, remote_work, slug, job_type, sector_id,
    function_id, salary_range, number_of_positions, publication_date, application_deadline,
    experience_level, libre_experience_level, required_education_level, is_active,
    created_at, updated_at
) VALUES
    (1001, 'Responsable achats (fictif)', '<p>Offre <strong>fictive</strong>.</p>',
     'Offre fictive.', 'Groupe Hôtelier Fictif', 'Groupe fictif.', true, 'Région Fictive',
     '1 avenue Fictive', 'Marrakech Fictive', 'Maroc', 'NO', 'responsable-achats-fictif-1001',
     'CDI', 31, 3, '15 000 à 20 000 MAD (fictif)', 1, '2026-11-01', '2027-01-31', '3-5', NULL,
     'Bac+3', true, '2026-11-01 08:00+00', '2026-11-01 08:00+00'),
    (1002, 'Chargé RH (fictif)', '<p>Offre fictive.</p>', NULL, 'Éditeur Logiciel Fictif',
     NULL, false, NULL, NULL, 'Casablanca Fictive', 'Maroc', 'HYBRID', 'charge-rh-fictif-1002',
     'CDD', 18, 33, NULL, 1, '2026-11-02', '2027-01-31', NULL, '1-2/3-5', 'Bac+5', true,
     '2026-11-02 08:00+00', '2026-11-02 08:00+00');

INSERT INTO job_offer_jobapplication (id, user_id, job_offer_id, applied_at, profile_snapshot)
VALUES
    (2001, 4, 1001, '2026-11-20 10:00+00',
     '{"full_name": "Karim Fictif", "gender": "M", "birth_date": "1985-01-10",
       "current_salary": "6000-10000", "current_job_title": "Acheteur",
       "current_function": "Achats / Supply Chain", "current_sector": "Tourisme / Hôtellerie",
       "experience_level": "De 5 à 10 ans d''expérience", "education_level": "Bac +3",
       "languages": [{"language": "FRENCH", "proficiency": "Courant"}], "certificates": [],
       "work_experiences": [{"job_title": "Acheteur", "company": "Hôtel Fictif",
                             "function": "Achats / Supply Chain",
                             "sector": "Tourisme / Hôtellerie", "start_date": "2017-03-01",
                             "end_date": null, "city": "Marrakech Fictive"}],
       "educations": []}'),
    (2002, 5, 1001, '2026-11-21 10:00+00',
     '{"full_name": "Nadia Fictif", "birth_date": "1992-05-05",
       "experience_level": "De 3 à 5 ans d''expérience", "education_level": "Bac +5",
       "languages": [], "certificates": [], "work_experiences": [], "educations": []}'),
    (2003, 5, 1002, '2026-11-22 10:00+00',
     '{"full_name": "Nadia Fictif", "birth_date": "1992-05-05",
       "experience_level": "De 3 à 5 ans d''expérience", "education_level": "Bac +5",
       "languages": [], "certificates": [], "work_experiences": [], "educations": []}');

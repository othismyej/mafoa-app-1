# KAN-46 — Aligner le modèle et la synchronisation sur le schéma réel du site (absorbe KAN-44 — référentiels)

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-46 (absorbe https://othmane-smyej.atlassian.net/browse/KAN-44)
- **Epic** : E7 — Intégration du site (à confirmer dans Jira)
- **Statut** : validée le 2026-12-15 (PO : faire le nécessaire pour adapter l'application). Définition
  des candidatures spontanées tranchée par le PO le 2026-12-15 (règle 54, Q1). Vision non
  pseudonymisée (Q2) et expérience sur CV seul (Q3) tranchées par le PO le 2026-12-15 (réglages
  appliqués par la PR #25, spécification KAN-41).

## Contexte

L'analyse du code source réel du site (`docs/site/modeles-code.md`, KAN-25) **corrige** plusieurs
hypothèses sur lesquelles l'application a été construite avec `FixtureSource`
(`docs/site/cartographie-site-public.md`, `docs/site/modeles-admin.md`). Sans ces corrections, la
première synchronisation réelle (`DatabaseSource`) échouerait (contrainte « un poste par
concours ») ou produirait des verdicts trop favorables (niveaux « Niveau Bac+2 » lus comme
« Bac+2 ») et des doublons non détectés (nom complet en un seul champ).

Cette story fait **tout ce qui est possible sans accès à la base du site** : modèle, contrat
`SiteSource`, correspondances, moteur, fixtures, tests. `DatabaseSource` est **préparée mais pas
branchée** (règles 75 à 80).

Hypothèses invalidées par le code du site (résumé de `modeles-code.md` §5.4) :

| Hypothèse actuelle de l'application | Réalité du site |
|---|---|
| `source_id` = slug ou identifiant fictif (`C-NORD-2026`, `P-N-01`, `A-0001`, `SP-0001`) | les slugs ne sont pas des clés ; clés stables = uuid ou bigint |
| un candidat ne peut **jamais** postuler à deux postes d'un concours (contrainte en base `uniq_candidature_un_poste_par_concours`) | règle contrôlée seulement dans la vue du site, désactivable par concours, contournable par un superutilisateur |
| `Candidat.nom` + `Candidat.prenom` obligatoires | un seul champ « nom complet » (`full_name`) |
| `donnees_declarees.formation` / `experiences` toujours présentes et datées | formulaire simplifié par défaut : pas d'expérience datée ; diplôme, spécialité libre, « domaine d'étude » (= secteur), mention, établissement |
| pièces séparées CV / diplôme / attestation / lettre | concours : **un seul PDF « Documents »** ; offre : **le CV courant du profil** (remplaçable) ; aucune lettre |
| niveaux 0/2/3/4/5/8 lus sur du texte libre | 9 codes, dont infra-Bac et « Niveau … » (études non diplômées) |
| `Fonction` fermée à 11 valeurs ; secteur en texte | tables `JobFunction` (familles de métiers 1-39 + fonctions hiérarchiques 40-52, dont Cadre et Employé) et `Sector` (id + libellé) |
| date limite = date seule | date + heure, en UTC+1 **fixe** |
| candidature spontanée = objet du site avec souhaits et consentement | profil CVthèque, sans souhait ni consentement |
| retraits hors périmètre | candidatures à des offres supprimées physiquement, comptes supprimés ou désactivés : seules les disparitions d'identifiants les révèlent |

Existant à réutiliser (pas à re-spécifier) :

- `apps/recruitment/models.py` : `SourceRefMixin` (`source_id`, `source_synced_at`, unicité non vide),
  `Organisation`, `Concours` (`statut`), `PosteConcours` et `OffreEmploi`
  (`CriteresEligibiliteMixin`, `PiecesObligatoiresMixin`, `fonction` = `Fonction`, `secteur` texte),
  `Candidat` (clés `email_normalise`, `telephone_normalise`, `nom_normalise`, `cle_identite`,
  `cin_normalise` ; `sexe` et `region` réservés au contrôle des biais), `Candidature` (`type`,
  `concours` dénormalisé, contraintes `candidature_type_cible`, `candidature_statut_selon_type`,
  `uniq_candidature_un_poste_par_concours`, `uniq_candidature_par_offre`), `DetailsSpontanee`,
  `Piece` (types dont `dossier`, `sha256`, `taille`) ;
- `apps/recruitment/normalization.py` : `normalize_name` (mots triés, ordre indifférent),
  `identity_key`, `normalize_cin`… ;
- `integrations/site_source/` : `dto.py`, `base.py` (`SiteSource`, `UnavailableSource`,
  `get_source`), `sync.py` (`sync_from_source`, `SyncReport`, audit `sync`, lecture IA et
  détection d'anomalies mises en file), `fixture_source.py`, `spontanees.py`
  (`resoudre_type`, `fonction_depuis_site`, `valeurs_souhaits`), `database_source.py`
  (`UnavailableSource`) ;
- `apps/evaluation/eligibility/` : `levels.py` (`NiveauEtudes`, `parse_niveau`, `normalize_text`),
  `engine.py` (`evaluate`, principe de prudence), `combinaison.py` (KAN-41), `experience.py`,
  `specialites.py` ; `apps/evaluation/services.py` (`profil_from_declared`,
  `criteres_from_cible`, `run_eligibility`, `record_decision`) ; `decisions.py`
  (`concours_termine`, `etat_consentement`) ;
- `apps/evaluation/anomalies/` (KAN-42) : `doublons.py` (`plusieurs_postes_concours` /
  `autre_compte`), `regles.py` (`pieces_obligatoires`, `controle_pieces_obligatoires`,
  `diplomes_declares`) ; paramètre `PIECES_OBLIGATOIRES_DEFAUT` ;
- `apps/documents/` (KAN-41) : lecture des pièces, dossier combiné découpé en segments,
  `documents_de`, pseudonymisation par les mots du nom (`lecture.py`) ;
- `apps/exports/candidatures.py` (KAN-37) : colonnes « Nom », « Prénom » ;
- spécifications KAN-37, KAN-39, KAN-41, KAN-42 ; paramètres `TIME_ZONE = "Africa/Casablanca"`,
  `RETENTION_CANDIDATURE_SPONTANEE_MOIS`, `AI_VISION_NON_PSEUDONYMISEE`,
  `ELIGIBILITE_EXPERIENCE_CV_SEUL`.

Pas de spécification KAN-43 ni KAN-31 dans le dépôt à cette date : les impacts sont décrits
comme des exigences d'interface (règles 52 et 72).

## User story

En tant que membre de la direction de Mafoa, je veux que l'application lise les concours, postes,
offres, candidats, candidatures et pièces **tels que le site les stocke réellement** (identifiants
stables, nom complet, dossier PDF unique, codes de niveau et tranches d'expérience, exceptions à la
règle « un poste par concours », retraits), afin que la première synchronisation réelle
fonctionne sans perte, que les verdicts restent prudents et que chaque écart avec le site soit
signalé à un humain plutôt que masqué.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | Voit les nouvelles informations dans les écrans existants (identifiant site, étapes, publications, marques « absente du site » / « hors périmètre », situation actuelle des spontanées) ; administre les référentiels importés en lecture seule (admin Django). |
| direction | Idem admin, sans l'admin Django. |
| consultant, client (vague 2, non attribuables) | Refusé (403 + `access_denied`) sur toutes les vues concernées, comme aujourd'hui. |
| non connecté / sans TOTP | Redirection (connexion ou activation TOTP), comme aujourd'hui. |
| processus automatique (synchronisation, migration, tâches) | Crée, met à jour, **marque** ; ne supprime jamais une candidature, une pièce, une décision ni une anomalie ; ne change jamais un statut décidé par un humain ; ne prend jamais de décision. |

Aucune nouvelle vue n'est créée : les vues modifiées gardent leurs contrôles de rôle côté serveur
et leurs tests de permissions (à rejouer).

## Règles métier

Les règles sont regroupées par point du périmètre. Le lot de livraison de chaque groupe est
indiqué entre crochets (voir « Découpage en lots »).

### A. Identifiants stables (`SourceRef`) [lot 1]

1. **Format.** `source_id` = clé primaire du site **préfixée** ; les slugs ne sont plus jamais des
   clés (ils restent un champ informatif `slug`) :

   | Objet de l'application | Table du site | `source_id` |
   |---|---|---|
   | `Organisation` publique | `concours_etablissement` (uuid) | `ET-<uuid>` |
   | `Organisation` privée | aucune (texte `company_name`) | `OP-<16 premiers hex du SHA-256 du nom normalisé>` (règle 6) |
   | `Concours` | `concours_concourbundle` (uuid) | `CB-<uuid>` |
   | `PosteConcours` | `concours_concour` (uuid) | `PC-<uuid>` |
   | `OffreEmploi` | `job_offer_joboffer` (bigint) | `JO-<id>` |
   | `Candidat` | `users_mycustomuser` (bigint, le **compte**) | `U-<id du compte>` |
   | `Candidature` concours | `concours_concourapplication` (uuid) | `CA-<uuid>` |
   | `Candidature` offre | `job_offer_jobapplication` (bigint) | `JA-<id>` |
   | `Candidature` spontanée | `condidat_candidateprofile` (bigint, le **profil**) | `CP-<id du profil>` |
   | `Piece` dossier | `concours_concourapplication.documents` | `CA-<uuid>-doc` |
   | `Piece` CV (offre ou spontanée) | `condidat_candidateprofile.resume` | `<id de la candidature>-cv-<version>` (règle 48) |
   | `PublicationPoste` | `concours_recrutmentresult` / `…news` (uuid) | `RR-<uuid>` / `RN-<uuid>` |

   Uuid en minuscules avec tirets ; entiers sans zéro de tête. Un `source_id` ne contient jamais
   de donnée personnelle ni de clé d'objet Spaces (les anciennes clés contiennent la CIN).
2. **Validation.** Une fonction unique `valider_source_id(type_objet, valeur)` (expressions
   régulières par préfixe) est appelée par la synchronisation ; un DTO dont l'identifiant ne
   respecte pas le format de son type est **refusé** (non importé, compté dans le rapport avec le
   motif `identifiant_invalide`), sans faire échouer la synchronisation.
3. **Identifiants fictifs déterministes.** `FixtureSource` produit des identifiants au format de
   la règle 1 par une fonction pure `identifiant_fixture(ancien)` (module
   `integrations/site_source/identifiants.py`) : uuid5 d'un espace de noms constant déclaré dans
   le code (fictif) appliqué à l'ancien identifiant pour les objets à uuid ; entier dérivé pour
   les objets à bigint (`U-0007` → `U-7`, `J-1001` → `JO-1001`, `A-0012` d'offre → `JA-12`,
   `SP-0003` → `CP-900003`). Même graine = mêmes identifiants.
4. **Migration des données existantes.** Une migration de données réécrit les `source_id` déjà en
   base selon `identifiant_fixture` (fonction recopiée, figée, dans la migration) : organisations,
   concours, postes, offres, candidats, candidatures (le préfixe `CA-` ou `JA-` est choisi d'après
   `Candidature.type`), pièces. Les anciennes pièces séparées (CV, diplôme, attestation, lettre)
   d'une candidature reçoivent `<nouvel id de la candidature>-ancien-<type>` : elles n'existent
   plus dans la nouvelle source et seront marquées « absentes du site » à la synchronisation
   suivante (règle 67), jamais supprimées. Migration réversible (fonction inverse) ; aucune entrée
   d'audit (opération technique, comme KAN-39), mentionnée dans la note de version.
   La correspondance ancien → nouvel identifiant est conservée dans la table `IdentifiantHerite`
   (modèle, objet, ancien, nouveau) : elle sert à annuler la migration et à **rapprocher les
   entrées du journal d'audit antérieures** (qui citent les anciens identifiants). Elle ne doit
   **jamais être purgée** (ni par la purge de conservation, ni à la main) ; consultable en
   lecture seule dans l'administration, par le rôle `admin` uniquement.
5. **Garde-fou.** Avant tout import, la synchronisation vérifie qu'aucun objet en base n'a un
   `source_id` non vide hors des formats de la règle 1 (identifiants hérités non migrés). Sinon
   elle échoue (`SyncError` « N identifiants hérités non migrés »), sans rien écrire, pour ne
   jamais créer de doublons à côté des anciens objets.
6. **Organisation privée.** Le site n'a pas d'entité « entreprise » : `OP-` est dérivé du nom
   normalisé (`normalize_text`, espaces réduits). Deux variantes d'écriture produisent deux
   organisations (limite connue, revue manuelle hors périmètre). Une offre `anonymous_company`
   garde `entreprise_confidentielle = vrai` ; le nom n'est jamais affiché (règle existante).

### B. Référentiels (KAN-44) et moteur d'éligibilité [lot 1]

7. **Niveaux d'études — correspondance unique.** Un module `referentiels.py` (code pur, testé)
   porte la table des 9 codes du site ; `NiveauEtudes` reçoit une valeur **`INFRA_BAC = -1`**
   (libellé « Infra-Bac ») ; `niveau_etudes_min` devient un entier **signé** (migration de type,
   aucune donnée modifiée). Chaque code donne un rang (`NiveauEtudes`) et une marque **« niveau
   partiel »** (études suivies sans le diplôme correspondant) :

   | Code du site | Libellé affiché | Candidat : niveau retenu | Poste / offre : minimum |
   |---|---|---|---|
   | `SANS` | Sans | **inconnu** (`None`) | aucun minimum |
   | `QUALIFICATION_AVANT_BAC` | Qualification avant Bac | `INFRA_BAC` | `INFRA_BAC` |
   | `NIVEAU_BAC` | Niveau Bac | `INFRA_BAC`, partiel | `INFRA_BAC`, partiel |
   | `Bac` | Bac | `BAC` | `BAC` |
   | `NIVEAU_BAC+2` | Niveau Bac+2 | `BAC`, partiel | `BAC`, partiel (« Niveau Bac+2 ») |
   | `Bac+2` | Bac+2 | `BAC_2` | `BAC_2` |
   | `Bac+3` | Bac+3 | `BAC_3` | `BAC_3` |
   | `Bac+5` | Bac+5 | `BAC_5` | `BAC_5` |
   | `Plus Bac+5` | Plus Bac+5 | `BAC_5` (« au moins Bac+5 ») | `BAC_5` |

   Un code « Niveau … » n'est **jamais surclassé** au diplôme supérieur ; `Plus Bac+5` n'est jamais
   lu comme doctorat. Le code du site est conservé tel quel (`niveau_etudes_code_site` sur le poste
   et l'offre, `niveau_declare` dans les données déclarées) pour l'affichage et l'audit.
8. **Libellés du snapshot → codes.** Le snapshot porte des **libellés** (« Bac +5 », « Niveau Bac
   +2 », « Plus Bac +5 »…) : correspondance par libellé normalisé (casse, accents, espaces autour
   du « + » ignorés) vers les codes de la règle 7. Libellé non reconnu : niveau inconnu, libellé
   conservé brut (`niveau_declare_brut`).
9. **`parse_niveau` (texte libre) rendu prudent.** Un libellé contenant « niveau » devant un
   niveau (« niveau bac+2 », « niveau bac ») donne le niveau **diplômé inférieur** marqué partiel
   (`BAC` partiel, `INFRA_BAC` partiel), jamais le niveau cité ; « qualification » → `INFRA_BAC` ;
   « sans » → inconnu ; « Bac+5 et plus », « plus bac+5 » → `BAC_5`. Les autres motifs existants
   sont inchangés (Bac+4 et doctorat restent reconnus sur les pièces lues). La version du moteur
   (`ENGINE_VERSION`) est incrémentée (2.0.0).
10. **Comparaison des niveaux (moteur).** Pour le critère « Niveau d'études » :
    - poste sans minimum → « Aucun niveau exigé » (inchangé) ;
    - niveau du candidat inconnu → « à vérifier » ;
    - rang du candidat ≥ minimum → « éligible » ; si le minimum est partiel (« Niveau Bac+2 »), un
      candidat de même code est éligible ;
    - rang inférieur au minimum : « non éligible » **seulement** si ni le niveau du candidat ni le
      minimum ne sont partiels ; sinon « à vérifier » avec la raison « Niveau partiel : appréciation
      humaine requise » ;
    - le constaté affiche le libellé du site (« Niveau Bac+2 (Bac validé) », « Plus Bac+5 (au moins
      Bac+5) »).
    Le « non éligible » reste un **classement** sur données déclarées (règle existante du moteur) ;
    la décision est toujours humaine (KAN-13).
11. **Niveau déclaré vs diplôme de la candidature.** Le moteur retient le niveau du diplôme de la
    candidature (`formation[0]`, `current_diplome` lu par `parse_niveau`) ; à défaut, le
    `niveau_declare` du profil. Si les deux sont connus et de rangs différents, le critère est
    « à vérifier » (« Écart entre le diplôme déclaré et le niveau du profil ») — jamais le plus
    favorable des deux.
12. **Tranches d'expérience → années.** Table unique :

    | Code | Années min. | Années max. | Bornes |
    |---|---|---|---|
    | `0` | 0 | 0 | — |
    | `<1` | 0 | 1 | max **exclu** |
    | `1-2` | 1 | 2 | inclus |
    | `3-5` | 3 | 5 | inclus |
    | `5-10` | 5 | 10 | inclus |
    | `>10` | 10 | — | min **exclu** |

    Les bornes se recouvrent (5 appartient à `3-5` et à `5-10`) et laissent un trou (entre 2 et 3) :
    une tranche n'est **jamais** convertie en nombre exact. Le snapshot porte un libellé (« De 3 à 5
    ans d'expérience ») : correspondance libellé → code ; non reconnu → brut conservé.
13. **Tranche d'une offre (exigence).** `experience_level` d'une offre → `experience_min_annees` =
    borne basse, `experience_max_annees` = **vide** (la borne haute affichée par le site n'exclut
    personne ; elle est conservée pour l'affichage). `libre_experience_level` (« 1-2/3-5 ») →
    plus petite borne basse des tranches reconnues ; aucune reconnue → aucun minimum et
    `autres_criteres` complété par le texte brut (vérification humaine). Les postes de concours
    n'ont pas de tranche structurée (inchangé : extraction et validation humaine hors périmètre).
14. **Tranche d'un candidat (déclaratif).** La tranche du profil (`experience_declaree`) n'est
    **jamais** une période datée et ne produit **jamais** « non éligible » ni, seule, « éligible ».
    Quand aucune expérience datée n'est disponible (ni déclarée ni lue), le critère reste « à
    vérifier » et la raison cite la tranche : « tranche déclarée compatible » (borne basse ≥
    minimum), « tranche déclarée inférieure au minimum » (borne haute < minimum, borne exclue pour
    `<1`) ou « tranche déclarée chevauchant le minimum » (autres cas).
15. **Liste vide ≠ aucune expérience.** Une liste `work_experiences` vide ou absente du snapshot
    (formulaire simplifié ou champ facultatif non rempli) donne une clé `experiences` **absente**
    (« non renseignée »), jamais `[]` : le moteur ne conclut jamais « 0 an donc non éligible » sur
    une liste vide du site.
16. **Fonctions.** `Fonction` reçoit `cadre` (« Cadre ») et `employe` (« Employé ») : 13 valeurs.
    Correspondance par **libellé normalisé** de la table du site (l'id 40-52 exact n'est connu que
    pour Cadre = 47 et Employé = 48, à confirmer) ; l'id du site est toujours conservé
    (`fonction_id_site`) avec le libellé (`fonction_libelle_site`). Une famille de métiers (ids
    1-39, ex. « Achats / Supply Chain ») ne correspond à aucune `Fonction` : `fonction` vide,
    libellé et id conservés et affichés. Les filtres existants (KAN-10, KAN-38, KAN-39) proposent
    les 13 valeurs.
17. **Secteurs.** `secteur` garde le libellé ; ajout de `secteur_id_site`. Un libellé modifié au
    site est mis à jour à la synchronisation suivante (rapprochement par id).
18. **Table des référentiels importés.** Nouveau modèle `ReferentielSite` (`type` ∈ `secteur`,
    `fonction`, `type_diplome`, `domaine_education` ; `id_site` ; `libelle` ; `actif` ;
    `source_synced_at` ; unicité `(type, id_site)`), alimenté par une nouvelle méthode
    `SiteSource.list_referentiels()` (relecture complète). Une valeur disparue du site est marquée
    `actif = faux`, jamais supprimée. Lecture seule dans l'admin Django (rôle `admin`).
19. **Mentions.** Codes `PASSABLE`, `Assez_Bien`, `BIEN`, `TRES_BIEN` comparés **tels quels**
    (casse irrégulière du site) → libellés « Passable », « Assez bien », « Bien », « Très bien » ;
    code inconnu conservé brut. La mention est une donnée déclarée affichée, **jamais un critère**
    du moteur.
20. **Types de diplôme acceptés** (`diplome_types` du poste) : importés en liste de libellés
    (`types_diplome_acceptes`) et affichés sur le poste comme **critère indicatif** ; non
    interprétés par le moteur (Q12).
21. **Contrat et mode de travail.** `NO` → présentiel, `YES` → télétravail, `HYBRID` → hybride ;
    `CDI`, `CDD`, `INTERNSHIP` → « Stage », `INTERIME` → « Intérim » ; code inconnu conservé brut.

### C. Dates limites, étapes et publications [lot 1]

22. **Date limite avec heure.** `PosteConcours` reçoit `heure_limite` (heure du site, sans fuseau,
    nullable) et une propriété `cloture_le` (instant conscient) = `date_limite` + `heure_limite`
    (ou **23:59:59** sans heure), interprété en **UTC+1 fixe** (`Etc/GMT-1`, réglage du site),
    jamais en `Africa/Casablanca`. `date_limite` (date) reste la date de référence du calcul
    d'expérience (inchangé).
23. **Affichage.** `cloture_le` est affiché dans le fuseau de l'application (`Africa/Casablanca`) :
    « 20/12/2026 à 17:00 ». Quand le Maroc est à UTC+0 (période du Ramadan), l'heure affichée
    diffère de l'heure saisie sur le site : l'écran ajoute « (23:59 selon le site, UTC+1) ».
24. **Ouverture / clôture d'un poste** : calculée à partir de `cloture_le` (« Postulation
    terminée » si `maintenant ≥ cloture_le`) ; les offres (date sans heure) gardent leur règle.
25. **Statut du concours.** Dérivé à la synchronisation : `active = faux` → « Brouillon » ; sinon
    « Postulation terminée » si tous les postes sont clos, « Postulation ouverte » sinon ;
    `archived` est conservé en champ informatif (`archive_site`) et ne termine **jamais** un
    concours. La synchronisation ne remplace le statut que s'il vaut « Brouillon », « Postulation
    ouverte » ou « Postulation terminée » : « En évaluation » et « Terminé » (posés par Mafoa)
    ne sont jamais écrasés. Dates du concours = plus petite date de publication et plus grande
    date limite de ses postes.
26. **Réglages du concours importés** : `plusieurs_postes_autorises`
    (`allow_multipe_applications_in_multiple_posts`), `formulaire_simplifie`,
    `nombre_postes_annonce` (saisi au site, distinct de la somme des postes, les deux affichés).
27. **Étapes du poste.** `PosteConcours.etapes` (liste JSON ordonnée de 1 à 7 éléments `{rang,
    libelle, date}`, étapes sans libellé ignorées). Étape courante = dernière étape dont la date
    est passée (date locale `Africa/Casablanca`) ; aucune → « Aucune étape franchie ». Lecture
    seule.
28. **Publications.** Nouveau modèle `PublicationPoste` (`source_id` `RR-`/`RN-`, poste, nature
    « Résultats » / « Actualité », titre, date de publication, `retiree_du_site_le`). Seules les
    publications **publiées** sont importées ; seuls le **titre** et la **date** sont conservés :
    ni le contenu HTML ni le fichier joint (listes nominatives possibles) ne sont lus ni copiés.
    Une publication dépubliée ou supprimée au site est marquée retirée et n'est plus affichée.
29. **Écrans** (lecture seule, charte, `{% translate %}`, propriétés logiques RTL) : l'en-tête de
    la liste des candidatures d'un poste (KAN-10) et le bloc du poste dans la vue concours (KAN-9)
    affichent la clôture (règle 23), l'étape courante, la liste des étapes datées et les
    publications (titre, date). Aucune nouvelle requête par ligne : nombre de requêtes constant.

### D. « Un poste par concours » [lot 2]

30. **Contrainte supprimée.** La contrainte de base `uniq_candidature_un_poste_par_concours` est
    supprimée (migration) ; elle est remplacée par `uniq_candidature_par_poste` (`candidat`,
    `poste_concours`), garantie aussi par le site (`unique_together`). Une violation de cette
    dernière (impossible en théorie) refuse le seul DTO concerné (motif `doublon_poste`, rapport),
    sans faire échouer la synchronisation.
31. **Import jamais bloqué.** Deux candidatures d'un même compte à deux postes d'un même concours
    sont toujours importées.
32. **Anomalie (KAN-42).** Si le concours n'autorise pas plusieurs postes
    (`plusieurs_postes_autorises = faux`), le détecteur crée sur **chacune** des candidatures du
    même `Candidat` dans ce concours une anomalie `plusieurs_postes_concours`, nouveau code
    **`meme_compte`**, gravité **haute**, liée à l'autre candidature (clé
    `plusieurs_postes_concours:meme_compte:cand=<id>`), description : « Ce compte a aussi postulé à
    un autre poste de ce concours (candidature #Y). Le concours n'autorise qu'un poste par
    candidat. » Concours qui l'autorise : aucune anomalie pour le même compte.
33. **Autre compte rapproché** (règle 7 de KAN-42) : inchangé si le concours n'autorise qu'un
    poste ; s'il autorise plusieurs postes, `plusieurs_postes_concours` / `autre_compte` n'est
    produite que pour le **même poste** ; un autre poste relève des codes `doublon_candidat`
    habituels (force du rapprochement).
34. Aucune de ces anomalies ne change un statut ni n'élimine une candidature : elles sont
    signalées et résolues par un humain (KAN-42).

### E. Identité du candidat [lot 2]

35. **`nom_complet` source de vérité.** `Candidat.nom_complet` (255) reçoit le `full_name` du site
    **tel que saisi** (espaces de bord retirés). `nom` et `prenom` deviennent facultatifs et ne sont
    renseignés **que** si la source les fournit séparément de façon fiable (jamais pour le site :
    `first_name` / `last_name` ne sont pas saisis par les candidats) ; aucun découpage automatique
    du nom complet.
36. **Affichage.** Propriété `nom_affiche` : « NOM Prénom » si `nom` et `prenom` sont fiables,
    sinon `nom_complet` tel que saisi, sinon « Candidat #<id> ». `__str__`, fiche (KAN-11), listes
    (KAN-10, KAN-39), lien « candidature liée » (KAN-42), visionneuse : `nom_affiche`. Initiales
    de l'avatar : deux premières lettres des deux premiers mots.
37. **Normalisation et doublons.** `nom_normalise` = `normalize_name(nom_complet)` (à défaut
    `nom` + `prenom`) : mots sans accents, tirets et ponctuation réduits, **triés** ; `cle_identite`
    = nom normalisé + date de naissance. L'algorithme de KAN-42 est inchangé ; seule l'entrée
    change. Le recalcul des clés de tous les candidats est fait par la migration (règle 39).
38. **Identité importée.** Pour un compte : `nom_complet`, e-mail de contact (`profile.email`, à
    défaut l'e-mail du compte), téléphone, CIN, date de naissance, ville du **profil courant** ; si
    le profil est vide, celles du snapshot le plus récent. **Jamais importés** : civilité / sexe,
    photo, adresse, région, LinkedIn, salaire (règle 44). `Candidat.sexe` et `Candidat.region`
    restent dans le modèle (vague 2) mais ne sont plus alimentés : la synchronisation les vide.
39. **Migration.** Ajout de `nom_complet` (rempli par `prenom + " " + nom` pour les candidats
    existants, `nom` et `prenom` conservés car fiables pour ces données fictives), `nom` / `prenom`
    facultatifs, recalcul des clés normalisées.
40. **IA et masquage.** La pseudonymisation (KAN-41) et le masquage des noms dans les extraits
    (KAN-42) utilisent les mots du `nom_complet` (en plus de `nom` / `prenom` s'ils existent).
41. **Exports (KAN-37).** Les colonnes « Nom » et « Prénom » sont remplacées par une colonne
    « Nom et prénom » (`nom_affiche`), comme dans les exports que les clients reçoivent du site.
    Tri des lignes inchangé (`nom_normalise`).

### F. Données déclarées [lot 2]

42. **Construction unique.** Une fonction pure `construire_donnees_declarees(champs, snapshot,
    referentiels)` (module `integrations/site_source/correspondance.py`) est utilisée par toutes
    les sources. `FixtureSource` fournit des enregistrements bruts **au format du site** (champs de
    la candidature + snapshot) et passe par cette fonction.
43. **Structure** (clés existantes conservées, ajouts marqués *nouveau*) :

    ```text
    formation[0]          diplôme de la candidature, "source": "candidature"
      intitule            ← current_diplome
      niveau              ← parse_niveau(current_diplome) (règle 9), absent si non reconnu
      specialite          ← diplome_name (texte libre, « Spécialité de diplôme »)
      domaine             ← libellé du secteur sector_id (« Domaine d'étude »)        nouveau
      domaine_id_site     ← sector_id                                                nouveau
      date_obtention      ← diplome_date (AAAA-MM-JJ)                                nouveau
      annee_obtention     ← année de diplome_date
      mention             ← code mention (règle 19)                                  nouveau
      etablissement, ville, pays ← etablissement, city, country
      autres_diplomes     ← other_diplomes                                           nouveau
    formation[1..]        ← snapshot.educations[] (degree→intitule, field_of_study→specialite,
                            institution→etablissement, start_date, end_date), "source": "profil"
    niveau_declare        ← code (règle 8) ; niveau_declare_brut si non reconnu       nouveau
    experience_declaree   ← code de tranche (règle 12) ; brut si non reconnu          nouveau
    experiences[]         ← snapshot.work_experiences[] (company→employeur, job_title→poste,
                            start_date→debut, end_date→fin, function, sector en libellés) ;
                            clé ABSENTE si la liste est vide ou absente (règle 15)
    langues[]             ← snapshot.languages[] {langue: code, maitrise}             nouveau
    certificats[]         ← snapshot.certificates[] {intitule, organisme, date}       nouveau
    situation_actuelle    ← current_job_title, current_function, current_sector (libellés)  nouveau
    ```

    Pour une candidature à une offre ou une spontanée : mêmes clés depuis le snapshot (offre) ou le
    profil courant (spontanée), sans `formation[0]` de candidature.
44. **Liste d'autorisation, jamais de liste d'exclusion.** Seules les clés ci-dessus sont copiées ;
    toute autre clé du snapshot (présente ou future) est ignorée. Ne figurent **jamais** dans
    `donnees_declarees`, à aucun niveau d'imbrication : `gender` (civilité / sexe),
    `profile_picture`, `address`, `current_salary`, `linkedin_url`, `region`, `birth_date`, `cin`,
    `email`, `phone_number`, `full_name`, `city` / `country` **du profil** (résidence) et des
    expériences, `bio`, `job_search_country`. Les données d'identité vont dans `Candidat`
    (règle 38) ; `bio` et `job_search_country` seulement dans les détails d'une spontanée
    (règle 60).
45. **Parseur tolérant.** Dates acceptées : `JJ/MM/AAAA`, `AAAA-MM-JJ` (et datetime ISO, partie
    date) ; toute autre forme est conservée brute (`<champ>_brut`) et la date est absente : le
    critère qui en dépend passe « à vérifier » et KAN-42 produit `date_illisible` comme
    aujourd'hui. Valeurs `null`, chaînes vides, listes absentes ou d'un type inattendu : ignorées
    sans erreur. Libellés → codes par les règles 8, 12 et 19. Aucune exception ne remonte de la
    construction : une erreur inattendue sur une candidature la refuse (motif
    `donnees_illisibles`) sans faire échouer la synchronisation.
46. **Modification à la source.** Une empreinte SHA-256 des champs sources de la candidature
    (champs du diplôme + snapshot filtré + nom du fichier « Documents ») est conservée
    (`Candidature.empreinte_source`). Si elle change après le premier import (modification par un
    superutilisateur du site, sans historique côté site) : `donnees_declarees` est mise à jour
    (le site reste la source), une entrée d'audit `update` (acteur « synchronisation ») porte
    l'avant / après des **données déclarées** (jamais l'identité), et le détecteur KAN-42 crée une
    anomalie de nouveau type **`dossier_modifie_source`** (« Dossier modifié sur le site après son
    dépôt »), gravité **moyenne**, **haute** si la candidature a déjà une décision humaine. Le
    statut n'est jamais modifié **par la synchronisation elle-même** ; le moteur d'éligibilité
    n'est relancé automatiquement que si la candidature n'a aucune décision (il peut alors la
    reclasser, comportement existant de KAN-15).

### G. Pièces [lot 2]

47. **Concours : un seul dossier.** Une candidature de concours a **au plus une** pièce importée de
    type « Dossier combiné » (`CA-<uuid>-doc`), nom de fichier affiché générique « Dossier de
    candidature.pdf » (le nom en base n'est jamais affiché ni journalisé : il peut contenir la
    CIN), `content_type` `application/pdf`, `recue_le` = date de candidature. Aucune pièce si le
    poste ne demande pas de documents (`documents_demandes = faux`, importé de `allow_documents`).
    Les règles du site (PDF ≥ 2 pages, ≤ 4 Mo) sont **informatives** : un ancien dépôt hors règles
    est importé normalement ; le plafond de lecture KAN-41 (10 Mo) reste la limite de sécurité.
48. **Offre et spontanée : CV du profil, versionné.** La pièce est le CV **courant** du profil
    (PDF, DOC, DOCX ≤ 1 Mo au site). Version = 12 premiers hex du SHA-256 du **nom de fichier en
    base** (opaque ; jamais le nom lui-même) : `source_id = <JA-…|CP-…>-cv-<version>`. Quand le
    candidat remplace son CV, une **nouvelle** pièce est créée et la précédente est marquée
    `remplacee_le` (jamais supprimée : ses extractions et analyses restent consultables avec la
    mention « Version remplacée sur le site le … »). Nom affiché générique « CV.<ext> ».
49. **Pièce courante.** Une pièce marquée `remplacee_le` ou absente du site (règle 67) n'est plus
    « courante » : elle est exclue du contrôle des pièces obligatoires, de la lecture IA
    automatique et de l'éligibilité sur pièces ; elle reste visible dans la fiche (section
    « Versions antérieures »).
50. **Pièces obligatoires calculées sur les segments (KAN-42).** Pour une candidature de concours :
    - poste sans documents demandés → aucune pièce obligatoire (aucune anomalie) ;
    - documents demandés et aucun dossier → **une seule** anomalie `piece_manquante`, code
      **`dossier`**, haute : « Dossier de candidature absent. » ;
    - dossier présent, lecture KAN-41 terminée : chaque type obligatoire (`cv`, `diplome`,
      `attestation_travail`) doit correspondre à au moins un **segment** de la dernière extraction ;
      sinon `piece_manquante` / `<type>` de gravité **moyenne** (découpage automatique, à
      confirmer), description « Pièce obligatoire non trouvée dans le dossier : Diplôme
      (découpage automatique, à vérifier). », détails `source = "segments"` et `extraction_id` ;
    - dossier non lu, en cours, ignoré ou en échec : contrôle **non exécuté** (compté au rapport),
      aucune anomalie `piece_manquante` (la pièce non lue relève de `piece_non_lue`).
    Le type `lettre` n'est plus exigé par défaut (inexistant au site) ; `PIECES_OBLIGATOIRES_DEFAUT`
    reste `concours = CV + diplôme`, `offre = CV`, `spontanée = CV`.
51. **Doublons de pièces.** Les versions successives d'un CV et le même CV rattaché à plusieurs
    candidatures du **même compte** ne produisent aucune anomalie (règle KAN-42 « même compte »
    inchangée) ; seules les pièces courantes sont comparées.
52. **Analyse d'adéquation (KAN-43).** Toute analyse d'un CV est rattachée à la version de pièce
    lue ; une nouvelle version déclenche une nouvelle lecture (KAN-41, pièce nouvelle) et rend
    l'analyse précédente « sur une version remplacée ».
53. **Photo.** Jamais importée, jamais lue, jamais référencée (aucune `Piece`, aucune clé).

### H. Candidatures spontanées (révision de KAN-39) [lot 3]

54. **Définition — décision PO du 2026-12-15.** Une candidature spontanée est un **profil
    CVthèque** (`CP-<id du profil>`) qui remplit **toutes** les conditions suivantes : nom complet
    non vide, **CV présent**, et **aucune candidature** (poste de concours ou offre) **n'a jamais
    été déposée** par le compte — ni au site au moment de la lecture, ni connue de l'application
    (une candidature à une offre supprimée depuis compte comme « a postulé »). Aucun réglage ne
    permet d'élargir cette règle.
55. **Import.** Le périmètre est calculé par la source à chaque synchronisation complète ;
    `CandidatureDTO(type="spontanee")`, `date_candidature` = date de création du profil,
    `date_mise_a_jour` = règle 63.
56. **Profil qui postule plus tard — sortie du périmètre (proposition par défaut prudente, Q15).**
    Quand le compte d'une candidature spontanée déjà importée dépose ensuite une candidature
    (`CA-` ou `JA-`) :
    - la candidature spontanée n'est **ni supprimée ni transformée** ; elle est marquée
      `hors_perimetre_le` avec le motif `a_postule` (entrée d'audit `update`, acteur
      « synchronisation », avant / après du marquage) ;
    - elle **sort** de l'écran « Candidatures spontanées », de ses filtres et des compteurs du
      tableau de bord (KAN-39 règles 21, 41) ;
    - son statut, ses décisions (« Conservée au vivier » / « Rejetée ») et leur motif sont
      **conservés tels quels** (historique, aucune décision automatique) ; la fiche reste
      accessible par son URL et depuis « Autres candidatures de ce candidat » de la nouvelle
      candidature, avec le bandeau « Ce candidat a postulé depuis à un poste ou une offre : dossier
      spontané figé au JJ/MM/AAAA. » ;
    - aucune nouvelle décision n'y est proposée (bouton de décision masqué, refus serveur
      `hors_perimetre`) ;
    - ses données et pièces ne sont plus mises à jour (figées à la date de sortie) ; la nouvelle
      candidature porte ses propres données (snapshot) ;
    - la décision vivier antérieure **n'a aucun effet** sur l'évaluation de la nouvelle candidature
      (ni statut, ni verdict, ni anomalie) ;
    - conservation : la durée KAN-39 continue de courir depuis la dernière mise à jour connue ;
      la purge relève de KAN-31.
    La sortie est définitive (« jamais postulé ») : même si la candidature à une offre est
    supprimée ensuite, le profil ne redevient pas spontané.
57. **CV retiré.** Si le CV du profil est supprimé, la spontanée est marquée hors périmètre avec le
    motif `cv_retire` (mêmes effets que la règle 56). Si un CV est de nouveau déposé et que le
    compte n'a jamais postulé, elle **réintègre** le périmètre (marque levée, audit `update`,
    décisions antérieures conservées et de nouveau applicables).
58. **Profil vidé, compte désactivé ou supprimé** : règles 67 à 69 (absence du site).
59. **Souhaits et consentement absents du site.** Les champs « fonction / secteur souhaités »,
    « disponibilité » et « consentement au vivier » restent **vides** pour toute spontanée importée
    du site ; `consentement_vivier` = inconnu. Conséquence (signalée) : l'avertissement
    `consentement_inconnu` de KAN-39 (règle 30 bis) s'affiche pour **toute** décision « Conservée
    au vivier » et doit être confirmé.
60. **Nouveaux champs de `DetailsSpontanee`** : `poste_actuel`, `fonction_actuelle` (valeur de
    `Fonction` ou vide) + `fonction_actuelle_brute`, `secteur_actuel`, `pays_recherche`
    (`job_search_country`), `experience_declaree` (code de tranche), `niveau_declare` ;
    `message` ← `bio` (texte libre du profil, échappé, tronqué à 5 000 caractères, Q7).
61. **Écran (révision KAN-39 règles 22, 23, 26).** Colonnes : Candidat, Date, **Poste / fonction
    actuels**, **Secteur actuel**, **Pays de recherche**, Pièces, Statut, Anomalies. Filtres :
    statut, **fonction actuelle** (13 valeurs + « Non précisée »), **secteur actuel**, **pays de
    recherche**, période, pièces, anomalies. Fiche : bloc « Situation et souhaits » (situation
    actuelle, pays de recherche, niveau et tranche déclarés, « À propos » = message, consentement
    « Non renseigné (non recueilli par le site) »). Les colonnes et filtres « souhaités » vides sont
    retirés. Toujours aucun filtre ni affichage de sexe, âge, région, ville, photo.
62. **Pièces d'une spontanée** : CV courant uniquement (règle 48) ; les filtres « avec CV / sans
    CV » restent (un CV retiré sort la spontanée du périmètre, mais les spontanées figées gardent
    leurs pièces).
63. **Date de mise à jour (conservation).** `mise_a_jour_source_le` = plus récente des dates :
    `updated_at` du profil, ou date de synchronisation où l'**empreinte** du profil et de ses
    sous-listes (sans horodatage au site) a changé.
64. **Lecture IA** : inchangé (KAN-41 Q3) : les spontanées ne sont pas lues.

### I. Retraits et suppressions (lien KAN-31) [lot 3]

65. **Liste complète des identifiants.** Nouvelle méthode `SiteSource.list_identifiants()` →
    ensembles des identifiants **présents** au site : candidatures (`CA-`, `JA-`, et `CP-` du
    périmètre), comptes (`U-`) avec l'ensemble des comptes **désactivés**, pièces courantes.
66. **Quand.** La comparaison est faite à chaque synchronisation **complète** (toujours le cas
    avec `FixtureSource`) ; une synchronisation incrémentale (`since`) ne marque rien. Avec
    `DatabaseSource`, une tâche quotidienne lancera la synchronisation complète (préparé,
    règle 79).
67. **Absence d'une candidature.** Une candidature dont l'identifiant n'est plus présent est
    marquée `absente_du_site_le` + `motif_absence` (`supprimee` ; `compte_supprime` si le compte
    a aussi disparu ; `compte_desactive` si le compte est désactivé). Elle n'est **jamais**
    supprimée ; son statut, ses décisions, vérifications, scores, anomalies et pièces sont
    conservés ; une entrée d'audit `update` (acteur « synchronisation », avant / après du
    marquage) par candidature. Même principe pour une **pièce** disparue (`absente_du_site_le`,
    pièce non courante, règle 49) et pour un **candidat** (compte supprimé ou désactivé :
    `compte_absent_le` / `compte_desactive`).
68. **Affichage.** Badge « Retirée du site » / « Compte supprimé » / « Compte désactivé » (texte,
    pas seulement couleur) dans les listes (KAN-10, KAN-39) et la fiche, avec la date ; filtre
    « Présence sur le site » (toutes / présentes / absentes) dans KAN-10 ; colonne « Présence sur
    le site » dans l'export KAN-37.
69. **Décision sur une candidature absente.** Permise mais précédée d'un **avertissement non
    bloquant** (`candidature_absente_du_site`, mécanisme `ConfirmationRequise` de KAN-13) ; la
    confirmation est inscrite dans `metadata.avertissements_confirmes`.
70. **Réapparition.** Un identifiant de nouveau présent lève la marque (audit `update`).
71. **Garde-fou anti-erreur de source.** Si l'ensemble renvoyé est vide alors que l'application
    contient des objets importés, ou si la proportion d'objets qui disparaîtraient d'un même type
    dépasse `SYNC_DISPARITIONS_MAX_POURCENT` (paramètre, **20** par défaut, entier de 1 à 100,
    contrôle au démarrage), **aucune** marque n'est posée pour ce type ; le rapport et l'audit
    portent `disparitions = "suspendues"` avec les nombres (sans identifiant au-delà de 200, sans
    donnée personnelle). La commande `sync_site --forcer-disparitions` permet à un humain de
    passer outre (option tracée dans l'audit).
72. **KAN-31** utilisera ces marques (absence, hors périmètre, compte désactivé) comme points de
    départ des purges et des droits de suppression ; cette story ne purge rien.

### J. Contrat `SiteSource`, synchronisation et audit [lots 1 à 3]

73. **DTO.** Ajouts (valeurs par défaut pour rester compatibles) : `ConcoursDTO`
    (`plusieurs_postes_autorises`, `formulaire_simplifie`, `nombre_postes_annonce`, `actif`,
    `archive`), `PosteConcoursDTO` (`heure_limite`, `niveau_etudes_code_site`, `secteur_id_site`,
    `fonction_id_site`, `fonction_libelle_site`, `documents_demandes`, `etapes`,
    `types_diplome_acceptes`), `OffreEmploiDTO` (mêmes champs de référentiel, `experience_tranche`,
    `experience_libre`), `CandidatDTO` (`nom_complet` ; `nom`, `prenom` facultatifs ; **retrait**
    de `sexe` et `region`), `CandidatureDTO` (`empreinte_source`), `PieceDTO` (`version`),
    nouveaux `ReferentielDTO`, `PublicationDTO`, `IdentifiantsSource`.
74. **Rapport et audit `sync`** (compteurs et identifiants seulement, jamais de nom, e-mail,
    téléphone, CIN ni clé d'objet) : refus par motif (`identifiant_invalide`, `doublon_poste`,
    `donnees_illisibles`), référentiels créés / désactivés, CV remplacés, dossiers modifiés à la
    source, candidatures et pièces marquées absentes / réapparues, spontanées sorties /
    réintégrées, état du contrôle des disparitions.

### K. `DatabaseSource` préparée, non branchée [lot 3]

75. **Non branchée.** `get_source("database")` lève toujours `NotImplementedError` avec la raison
    « accès à la base du site non encore obtenu » ; aucun réglage `DATABASES["site"]` n'est requis
    pour démarrer, tester ou déployer.
76. **Contrat documenté.** `docs/site/database-source.md` (nouveau) décrit, pour chaque méthode de
    `SiteSource` : tables et colonnes lues, jointures, filtre incrémental (`updated_at > since −
    10 min`, dédoublonnage par `source_id`), relecture complète des référentiels et des M2M,
    lecture des identifiants pour les disparitions, conversions (règles 7, 12, 19, 22, 42-46).
77. **Vues SQL recommandées.** Le document propose au développeur du site un schéma dédié
    (ex. `mafoa_ro`) de vues en lecture seule n'exposant que les colonnes utiles, le snapshot
    **privé** de `gender`, `address`, `linkedin_url`, `current_salary`, `region` (opérateur jsonb
    `-`), sans `profile_picture`, avec un utilisateur `SELECT` sur ce seul schéma.
78. **Préparé dès maintenant, testé sans base** : router `SiteRouter` (lecture seule sur l'alias
    `site` : écriture et migration refusées), fonction `cle_objet_autorisee(cle)` (préfixes
    autorisés : `media/concour_applications/`, `media/cv/`, `media/resumes/` ; refus de tout autre
    préfixe, dont `media/profile_picture`, `media/profile_pictures`, `media/tmp/`, et de toute clé
    contenant `..`), conversions de la section B et construction de la section F (déjà partagées
    avec `FixtureSource`).
79. **Quand l'accès arrivera** (story suivante, hors périmètre) : `inspectdb` sur les vues,
    modèles non gérés, implémentation des requêtes, client Spaces en lecture seule (sans
    `ListBucket`, empreinte calculée à la lecture), tâche quotidienne de synchronisation complète,
    tests sur un schéma reproduit.
80. **Suite de tests de contrat** paramétrée par source (aujourd'hui `FixtureSource` seule) :
    formats d'identifiants, absence des clés interdites, types des DTO, idempotence.

### L. Fixtures (`FixtureSource`) [lots 1 à 3]

81. Données fictives réalignées, déterministes, sans aucune donnée réelle : identifiants de la
    règle 1 ; codes de niveau, libellés de snapshot et tranches du site (dont un `NIVEAU_BAC+2`,
    un `Plus Bac+5`, un `SANS`, un libellé inconnu) ; fonctions dont « Cadre », « Employé » et une
    famille de métiers ; candidats en **nom complet** (dont un « NOM Prénom » et un « Prénom
    Nom-Composé ») ; snapshot au format réel (dates `JJ/MM/AAAA` et ISO mélangées, valeurs `null`,
    clés sensibles **présentes** dans l'enregistrement brut pour prouver le filtrage) ; concours
    en formulaire simplifié (listes vides) et un concours avec listes remplies ; **un seul PDF
    dossier** de 2 pages ou plus par candidature de concours ; un poste sans documents demandés ;
    CV seul pour les offres, dont un CV remplacé (deux versions) et un DOC ; un concours autorisant
    plusieurs postes et un compte avec deux postes dans un concours qui ne l'autorise pas ; un
    poste avec heure limite et un poste sans heure ; des étapes et deux publications (dont une non
    publiée) ; des profils CVthèque couvrant la règle 54 (avec CV jamais postulé ; sans CV ; avec CV
    et ayant postulé) ; une candidature à une offre supprimée et un compte désactivé (activables
    par un paramètre de la fixture pour simuler une seconde synchronisation).

## Critères d'acceptation

Données entièrement fictives (`FixtureSource` ou objets créés dans les tests) ; appels IA
simulés ; `dir1` (direction, TOTP), `admin1`, `cons1` (consultant).

### Lot 1 — identifiants, référentiels, moteur, dates

- **CA1** — Étant donné `FixtureSource` (graine par défaut), quand on liste tous les objets, alors
  chaque `source_id` respecte le format de son type (règle 1) et aucun n'est un slug ni ne contient
  « @ », un chiffre de CIN fictive ou `media/`.
- **CA2** — Étant donné deux instances de `FixtureSource` de même graine, alors leurs identifiants
  sont identiques, et `identifiant_fixture("C-NORD-2026")` renvoie toujours le même `CB-<uuid>`.
- **CA3** — Étant donné une base synchronisée avec l'ancienne fixture (identifiants `C-…`, `P-…`,
  `A-…`, `U-…`, `SP-…`, `F-…`), quand la migration est appliquée puis la synchronisation relancée,
  alors aucun `Concours`, `PosteConcours`, `OffreEmploi`, `Candidat` ni `Candidature` n'est créé
  (uniquement des mises à jour) ; les candidatures d'offre ont un `JA-`, celles de concours un
  `CA-` ; les décisions, vérifications et anomalies restent rattachées aux mêmes candidatures.
- **CA4** — Étant donné la base migrée, quand la migration est annulée, alors les anciens
  identifiants sont restaurés à l'identique.
- **CA5** — Étant donné un `Concours` portant le `source_id` hérité `C-TEST`, quand la
  synchronisation est lancée, alors elle échoue avec « 1 identifiant hérité non migré » et aucun
  objet n'est créé ni modifié.
- **CA6** — Étant donné un DTO de poste d'identifiant `PC-abc`, alors il est refusé (motif
  `identifiant_invalide`, compté au rapport) et les autres objets sont importés.
- **CA7** — Étant donné les noms « Groupe Hôtelier Fictif » et « GROUPE  HOTELIER fictif », alors
  le même `OP-…` est produit ; « Groupe Hotelier Fictif SA » en produit un autre.
- **CA8** — Pour chacun des 9 codes du site, côté candidat puis côté poste, la correspondance
  renvoie exactement le rang et la marque « partiel » de la table de la règle 7 (test
  paramétré) ; un code inconnu (`BAC+4`) renvoie « inconnu ».
- **CA9** — Étant donné les libellés « Bac +5 », « bac+5 », « Niveau Bac +2 », « Plus Bac +5 »,
  « Sans », alors les codes `Bac+5`, `Bac+5`, `NIVEAU_BAC+2`, `Plus Bac+5`, `SANS` sont reconnus ;
  « Baccalauréat international » donne « inconnu » et le libellé brut est conservé.
- **CA10** — `parse_niveau("Niveau Bac+2")` renvoie `BAC` partiel (jamais `BAC_2`) ;
  `parse_niveau("niveau bac")` renvoie `INFRA_BAC` partiel ; `parse_niveau("Bac+5 et plus")`
  renvoie `BAC_5` ; `parse_niveau("Master 2")`, `"DUT"`, `"Doctorat"` sont inchangés.
- **CA11** — Étant donné un poste exigeant `Bac+2`, quand le candidat déclare `NIVEAU_BAC+2`, alors
  le critère niveau est « à vérifier » (raison « Niveau partiel… ») ; avec `Bac+2`, « éligible » ;
  avec `Bac` (diplômé, non partiel), « non éligible » ; avec `SANS`, « à vérifier ».
- **CA12** — Étant donné un poste exigeant « Niveau Bac+2 » (`NIVEAU_BAC+2`), alors un candidat
  `NIVEAU_BAC+2` est « éligible », un candidat `Bac` est « à vérifier » (minimum partiel), un
  candidat `Bac+3` est « éligible ».
- **CA13** — Étant donné un poste `Bac+5` et un candidat `Plus Bac+5`, alors le critère est
  « éligible » et le constaté contient « Plus Bac+5 ». Étant donné un poste `SANS`, alors le
  critère indique « Aucun niveau exigé ».
- **CA14** — Étant donné une candidature dont `current_diplome` = « Master » et `niveau_declare` =
  `Bac+2`, alors le critère niveau est « à vérifier » (« Écart entre le diplôme déclaré et le
  niveau du profil »).
- **CA15** — Les tranches d'offre `0`, `<1`, `1-2`, `3-5`, `5-10`, `>10` donnent les minima 0, 0, 1,
  3, 5, 10 et aucun maximum ; `libre_experience_level` « 1-2/3-5 » donne 1 ; « selon profil »
  donne aucun minimum et complète les autres critères.
- **CA16** — Étant donné une offre de minimum 5 ans et une candidature sans expérience datée (ni
  déclarée ni lue), quand la tranche déclarée vaut `5-10`, `3-5`, `<1` ou `>10`, alors le critère
  expérience est toujours « à vérifier », avec respectivement « compatible », « chevauchant »,
  « inférieure », « compatible » dans la raison ; jamais « non éligible ».
- **CA17** — Étant donné un snapshot dont `work_experiences` vaut `[]` et un poste de minimum
  3 ans, alors `donnees_declarees` n'a pas de clé `experiences` et le critère est « à vérifier »
  (« Expérience non renseignée »).
- **CA18** — Étant donné les libellés de fonction « Cadre » (id 47), « Employé » (id 48),
  « Chef de service » et « Achats / Supply Chain » (id 3), alors `fonction` vaut `cadre`,
  `employe`, `chef_service` et vide (libellé et id 3 conservés et affichés) ; `Fonction` compte 13
  valeurs.
- **CA19** — Étant donné un secteur d'id 12 renommé à la source, quand la synchronisation suivante
  passe, alors le libellé du poste est mis à jour ; un secteur disparu de la source est
  `actif = faux` dans `ReferentielSite`, jamais supprimé.
- **CA20** — Étant donné les mentions `TRES_BIEN`, `Assez_Bien`, `assez_bien`, alors les deux
  premières s'affichent « Très bien », « Assez bien » et la troisième est conservée brute ; le
  résultat du moteur ne contient aucun critère « mention ».
- **CA21** — Étant donné un poste avec les types de diplôme « Master », « Ingénieur d'État »,
  alors ils sont affichés « Types de diplôme acceptés (indicatif) » et le verdict est identique
  avec ou sans cette liste.
- **CA22** — Étant donné un poste au 20/12/2026 à 17:00 (heure du site), alors `cloture_le` vaut
  2026-12-20T16:00:00Z et l'écran affiche « 20/12/2026 à 17:00 » ; sans heure, `cloture_le` vaut
  2026-12-20T22:59:59Z.
- **CA23** — Étant donné une date limite au 01/03/2026 à 23:59 (site), et sous réserve que
  `Africa/Casablanca` y soit à UTC+0 dans la base tz (prérequis vérifié par le test), alors
  l'écran affiche « 01/03/2026 à 22:59 » suivi de « (23:59 selon le site, UTC+1) ».
- **CA24** — Étant donné `cloture_le` = T, alors le poste est « ouvert » à T − 1 min et
  « Postulation terminée » à T.
- **CA25** — Étant donné un concours au statut « En évaluation » dans l'application, quand la
  source le décrit actif avec tous ses postes clos, alors le statut reste « En évaluation » ; un
  concours « Postulation ouverte » passe « Postulation terminée » ; un concours `archived` actif
  n'est jamais « Terminé ».
- **CA26** — Étant donné un poste avec 4 étapes datées (2 passées, 2 futures) et 3 étapes sans
  libellé, alors 4 étapes sont affichées dans l'ordre et l'étape courante est la 2ᵉ ; sans étape
  passée, « Aucune étape franchie ».
- **CA27** — Étant donné deux publications du poste dont une non publiée, alors seule la publiée
  est importée (`RR-…`), affichée avec titre et date, sans contenu ni lien de fichier ; dépubliée
  à la synchronisation suivante, elle n'est plus affichée et reste en base marquée retirée.
- **CA28** — Étant donné la vue concours et la liste d'un poste avec 1 puis 30 postes / étapes /
  publications, alors le nombre de requêtes SQL est identique ; `cons1` reçoit 403 sur ces vues
  (`access_denied` journalisé) comme avant.

### Lot 2 — « un poste par concours », identité, données déclarées, pièces

- **CA29** — Étant donné un concours qui n'autorise qu'un poste et un même compte ayant postulé à
  deux de ses postes, quand la synchronisation passe, alors les deux candidatures sont importées,
  la synchronisation réussit, et la détection crée sur chacune une anomalie
  `plusieurs_postes_concours` / `meme_compte`, haute, liée à l'autre ; aucun statut ne change.
- **CA30** — Étant donné le même cas dans un concours qui autorise plusieurs postes, alors aucune
  anomalie `meme_compte` n'est créée.
- **CA31** — Étant donné deux comptes rapprochés par la CIN ayant postulé à deux postes différents
  d'un concours qui autorise plusieurs postes, alors l'anomalie est `doublon_candidat` / `meme_cin`
  (et non `plusieurs_postes_concours`) ; au même poste, `plusieurs_postes_concours` /
  `autre_compte`.
- **CA32** — Étant donné deux DTO du même compte pour le même poste, alors le second est refusé
  (motif `doublon_poste`) et la synchronisation réussit ; en base, l'insertion directe de deux
  candidatures même candidat / même poste est refusée et celle de deux postes du même concours est
  acceptée.
- **CA33** — Étant donné un compte de nom complet « EL AMRANI Sara », alors `nom_complet` est
  conservé tel quel, `nom` et `prenom` sont vides, la fiche, la liste et `str()` affichent
  « EL AMRANI Sara ».
- **CA34** — Étant donné deux comptes « EL AMRANI Sara » et « Sara El-Amrani » de même date de
  naissance, alors leurs `cle_identite` sont égales et la détection les rapproche (code
  `autre_compte`, critère « identité ») ; « Sara Amrani » ne l'est pas.
- **CA35** — Étant donné un candidat dont nom et prénom sont fournis séparément (fixture
  historique), alors l'affichage reste « NOM Prénom ».
- **CA36** — Étant donné un CV lu par l'IA avec pseudonymisation, alors aucun mot de
  `nom_complet` (de plus de 2 lettres) ne figure dans l'entrée envoyée (`AppelIA.entree`).
- **CA37** — Étant donné l'export Excel d'un poste (KAN-37), alors l'en-tête contient « Nom et
  prénom » et ne contient plus « Nom » ni « Prénom » séparés, et une colonne « Présence sur le
  site ».
- **CA38** — Étant donné un enregistrement brut (diplôme « Master », spécialité « Génie de l'eau »,
  secteur d'id 7 « Eau et assainissement », date 2019-07-01, mention `BIEN`, établissement, ville,
  pays, autres diplômes), alors `formation[0]` contient exactement les clés et valeurs de la
  règle 43 (`domaine` = « Eau et assainissement », `annee_obtention` = 2019, `mention` = `BIEN`).
- **CA39** — Étant donné un snapshot avec `birth_date` « 14/03/1994 » et des `educations` aux dates
  « 2015-09-01 » et « 01/07/2017 », alors les dates de formation sont lues
  (`AAAA-MM-JJ`) ; une date « juin 2017 » est conservée en `*_brut` sans erreur.
- **CA40** — Étant donné un snapshot contenant `gender`, `address`, `current_salary`,
  `linkedin_url`, `region`, `cin`, `birth_date`, `email`, `phone_number`, `full_name`, `bio`,
  `job_search_country`, une clé inconnue `nouvelle_cle` et une expérience avec `city`, alors aucune
  de ces clés n'apparaît à aucun niveau de `donnees_declarees` (parcours récursif), et
  `Candidat.sexe` et `Candidat.region` sont vides après synchronisation.
- **CA41** — Étant donné un snapshot avec 2 langues, 1 certificat et 2 expériences, alors
  `langues`, `certificats` et `experiences` (employeur, poste, début, fin) sont présents ;
  `situation_actuelle` contient les libellés de fonction et de secteur.
- **CA42** — Étant donné un enregistrement dont le snapshot n'est pas un objet JSON (chaîne), alors
  la candidature est importée avec les seuls champs du diplôme ; une erreur inattendue de
  construction (simulée) refuse cette seule candidature (`donnees_illisibles`).
- **CA43** — Étant donné une candidature importée, évaluée et sans décision, quand la source
  modifie sa spécialité, alors `donnees_declarees` est mise à jour, une entrée d'audit `update`
  porte l'avant / après de la spécialité, une anomalie `dossier_modifie_source` moyenne est créée
  et le moteur est relancé ; avec une décision humaine, l'anomalie est haute, le statut et la
  décision sont inchangés et le moteur n'est pas relancé.
- **CA44** — Étant donné une candidature de concours fictive, alors elle a exactement une pièce
  `dossier` (`CA-<uuid>-doc`), nommée « Dossier de candidature.pdf », PDF d'au moins 2 pages et
  d'au plus 4 Mo.
- **CA45** — Étant donné un poste sans documents demandés, alors ses candidatures n'ont aucune
  pièce et la détection ne crée aucune `piece_manquante`.
- **CA46** — Étant donné un poste qui demande des documents et une candidature sans dossier, alors
  une seule anomalie `piece_manquante` / `dossier`, haute, est créée (pas de `cv` ni `diplome`).
- **CA47** — Étant donné un dossier lu avec des segments CV et attestation mais sans diplôme
  (extraction simulée), alors la détection crée `piece_manquante` / `diplome`, gravité moyenne,
  détails `source = "segments"` ; avec un segment diplôme, aucune ; dossier en attente de lecture
  ou en échec : aucune `piece_manquante`, contrôle compté « non exécuté ».
- **CA48** — Étant donné une candidature à une offre dont le CV est remplacé entre deux
  synchronisations, alors une nouvelle pièce `JA-<id>-cv-<v2>` est créée, l'ancienne est marquée
  `remplacee_le` et conservée avec ses extractions, la lecture IA n'est mise en file que pour la
  nouvelle, et les pièces obligatoires ne comptent que la nouvelle.
- **CA49** — Étant donné un compte ayant postulé à deux offres avec le même CV, alors deux pièces
  sont créées et aucune anomalie `doublon_piece` n'est produite.
- **CA50** — Étant donné une pièce dont le nom en base (fictif) contient `user_ZZ123456`, alors ni
  `Piece.source_id`, ni `Piece.nom_fichier`, ni l'audit `sync` ne contiennent `ZZ123456`.
- **CA51** — Étant donné `FixtureSource`, alors aucune pièce n'a un type ou une clé de photo, et
  `FixtureSource.list_pieces()` ne renvoie que des dossiers (concours) et des CV (offres,
  spontanées).

### Lot 3 — spontanées, retraits, `DatabaseSource`

- **CA52** — Étant donné trois profils fictifs : P1 avec CV n'ayant jamais postulé, P2 sans CV, P3
  avec CV ayant une candidature `JA-`, alors seule P1 est importée en candidature spontanée
  `CP-<id>` ; un profil au nom complet vide n'est jamais importé.
- **CA53** — Étant donné la spontanée de P1 décidée « Conservée au vivier », quand P1 postule à une
  offre puis que la synchronisation passe, alors la spontanée est marquée hors périmètre (motif
  `a_postule`), absente de la liste des spontanées et des compteurs du tableau de bord, son statut
  et sa décision sont inchangés, sa fiche affiche le bandeau « dossier spontané figé », une
  nouvelle décision y est refusée côté serveur (`hors_perimetre`), une entrée d'audit `update` est
  écrite, et la nouvelle candidature `JA-` n'a ni statut ni anomalie issus de la décision vivier.
- **CA54** — Étant donné le cas CA53, quand la candidature `JA-` est ensuite supprimée au site,
  alors la spontanée reste hors périmètre.
- **CA55** — Étant donné une spontanée dont le CV est supprimé, alors elle est marquée hors
  périmètre (`cv_retire`) ; quand un CV est de nouveau déposé (compte n'ayant jamais postulé),
  elle réintègre la liste avec sa décision antérieure, et deux entrées d'audit `update` existent.
- **CA56** — Étant donné une spontanée importée, alors fonction / secteur souhaités, disponibilité
  sont vides, `consentement_vivier` est inconnu, et `poste_actuel`, `fonction_actuelle`,
  `secteur_actuel`, `pays_recherche`, `message` (« À propos ») sont renseignés depuis le profil
  fictif ; la liste affiche les colonnes de la règle 61 et ses filtres « fonction actuelle »,
  « secteur actuel », « pays de recherche » fonctionnent (combinés en ET).
- **CA57** — Étant donné une spontanée importée du site, quand `dir1` décide « Conservée au
  vivier » sans confirmation, alors l'avertissement `consentement_inconnu` est renvoyé et rien
  n'est enregistré ; avec confirmation, la décision est enregistrée et l'audit porte
  `consentement_vivier = "inconnu"`.
- **CA58** — Étant donné un profil dont seules les expériences changent (sans `updated_at`), alors
  `mise_a_jour_source_le` prend la date de la synchronisation qui a constaté le changement
  d'empreinte, et la date de fin de conservation affichée en tient compte.
- **CA59** — Étant donné une candidature `JA-` décidée « Présélectionnée », quand elle disparaît de
  la source, alors elle est marquée « Retirée du site » (`supprimee`), son statut, sa décision, ses
  pièces et anomalies sont conservés, une entrée d'audit `update` est écrite, et le badge « Retirée
  du site » s'affiche dans la liste et la fiche ; le filtre « absentes » de KAN-10 la liste.
- **CA60** — Étant donné un compte supprimé à la source (toutes ses candidatures disparaissent),
  alors chacune est marquée `compte_supprime` ; un compte désactivé marque ses candidatures
  `compte_desactive` sans les dire supprimées.
- **CA61** — Étant donné une candidature marquée absente, quand son identifiant réapparaît, alors
  la marque est levée et une entrée d'audit `update` est écrite.
- **CA62** — Étant donné 100 candidatures importées, quand la source n'en renvoie plus que 70
  (30 % > 20 %) ou un ensemble vide, alors aucune n'est marquée, le rapport et l'audit portent
  `disparitions = "suspendues"` avec les nombres ; avec `--forcer-disparitions`, les 30 sont
  marquées et l'option figure dans l'audit. Une valeur `SYNC_DISPARITIONS_MAX_POURCENT = 0` est
  refusée au démarrage.
- **CA63** — Étant donné une synchronisation incrémentale (`since` renseigné), alors aucune marque
  d'absence n'est posée ni levée.
- **CA64** — Étant donné une candidature marquée absente, quand `dir1` enregistre une décision sans
  confirmation, alors l'avertissement `candidature_absente_du_site` est renvoyé et rien n'est
  enregistré ; avec confirmation, la décision est enregistrée avec
  `metadata.avertissements_confirmes`.
- **CA65** — `get_source("database")` lève `NotImplementedError` contenant « accès à la base du
  site non encore obtenu » ; l'application démarre et les tests passent sans `DATABASES["site"]`.
- **CA66** — `cle_objet_autorisee` accepte `media/concour_applications/x/y/u-abc/f.pdf`,
  `media/cv/u-abc/f.docx`, `media/resumes/f.pdf` et refuse `media/profile_picture/u-abc/p.jpg`,
  `media/profile_pictures/p.png`, `media/tmp/uploads/x.pdf`, `media/cv/../profile_picture/p.jpg`,
  `concour_applications/f.pdf` (sans `media/`).
- **CA67** — Le router `SiteRouter` refuse toute écriture (`db_for_write`) et toute migration
  (`allow_migrate` faux) sur l'alias `site`, et ne change rien pour `default`.
- **CA68** — La suite de tests de contrat, exécutée sur `FixtureSource`, vérifie : formats
  d'identifiants, absence récursive des clés interdites, types des DTO, deux synchronisations
  successives sans changement = zéro création et zéro marque.
- **CA69** — `docs/site/database-source.md` existe et décrit, pour chaque méthode de `SiteSource`,
  les tables, colonnes, filtres incrémentaux et conversions, ainsi que les vues `mafoa_ro`
  recommandées (vérification explicite en revue).
- **CA70** — Étant donné une synchronisation complète de la fixture, alors l'entrée d'audit `sync`
  contient les compteurs de la règle 74 et ne contient aucun nom, e-mail, téléphone, CIN, date de
  naissance ni clé d'objet (recherche des valeurs fictives dans le JSON de l'entrée).

## Cas limites et erreurs

- **Base vide / première synchronisation** : aucune migration d'identifiants à faire ; le
  garde-fou des disparitions (règle 71) ne s'applique pas quand l'application ne contient encore
  aucun objet du type.
- **Volume** : 420 postes, des milliers de candidatures : la construction des données déclarées
  est en mémoire par candidature, sans requête ; la comparaison des identifiants est faite par
  ensembles (une requête par type) ; aucune requête par ligne dans les écrans modifiés.
- **Concurrence** : une décision humaine concurrente d'une synchronisation qui marque la
  candidature absente : la marque n'affecte pas le statut (pas de conflit) ; le verrou existant de
  `record_decision` s'applique. Deux synchronisations simultanées : la transaction unique existante
  s'applique (la seconde voit l'état de la première).
- **Snapshot nul** (anciennes candidatures) : seules les données du diplôme sont importées ;
  identité depuis le profil.
- **Profil sans nom complet** mais candidature existante : `nom_affiche` = « Candidat #<id> » ;
  les clés de doublon par nom sont vides (e-mail, téléphone, CIN restent utilisables).
- **Fuseau** : heure limite 00:00 ; date limite sans heure ; changement d'heure marocain le jour
  de la clôture : la règle 22 (UTC+1 fixe) s'applique toujours.
- **Libellés traduits** : le snapshot peut avoir été enregistré dans une autre langue ; libellé
  non reconnu → brut + « à vérifier ».
- **CV au format DOC** (fréquent) : non lu (KAN-41 Q10) → `piece_non_lue` ; pour une offre, le
  critère expérience reste « à vérifier ».
- **Ancien dossier ZIP ou image** dans le champ « Documents » : importé en `dossier`, non lu
  (KAN-41), `piece_non_lue`.
- **Spontanée figée puis compte supprimé** : marque d'absence en plus de la marque hors périmètre ;
  les deux sont affichées.
- **Droits insuffisants** : inchangés (403 + `access_denied` pour `cons1` ; redirection sans TOTP).

## Traçabilité et conformité

- **Journal d'audit** : `sync` enrichi (règle 74, sans donnée personnelle) ; `update` pour
  chaque marque posée ou levée (absence, hors périmètre, réintégration) et chaque modification
  à la source (avant / après des seules données déclarées) ; `decision` avec les nouveaux
  avertissements confirmés ; consultations inchangées (KAN-14). Migration d'identifiants : pas
  d'entrée (opération technique), note de version.
- **Données personnelles** : minimisation par **liste d'autorisation** (règle 44) ; civilité,
  photo, adresse, région, LinkedIn, salaire jamais importés ; clés d'objet (qui peuvent contenir la
  CIN) jamais affichées, journalisées ni utilisées comme identifiant ; publications : titre et
  date seulement ; `bio` limitée aux spontanées, échappée. Rien n'est supprimé par cette story :
  les marques d'absence et de sortie de périmètre préparent la purge KAN-31 (loi 09-08).
- **IA** : aucune nouvelle utilisation ; la pseudonymisation couvre le nom complet (règle 40) ;
  pièces remplacées ou absentes non relues.
- **Humain dans la boucle** : aucune élimination automatique ; niveaux partiels, tranches et
  données incertaines donnent « à vérifier » ; exceptions « un poste par concours », dossiers
  modifiés, pièces manquantes sur segments : anomalies à trancher par un humain ; aucune décision
  automatique sur une spontanée sortie du périmètre.
- **Biais** : sexe et région non importés ; aucun critère, filtre ni tri sur sexe, âge, région,
  ville, photo ou situation familiale ; la mention n'est pas un critère.

## Hors périmètre

- Branchement de `DatabaseSource` et `ApiSource`, client Spaces réel, webhooks (règle 79).
- Extraction assistée des spécialités et de l'expérience exigées depuis la description ou l'avis
  PDF des postes ; lecture des fichiers de publications.
- Gabarit d'export « format client » du site (KAN-37 suite, story 11 de `modeles-code.md`).
- Purge, droit d'accès et de suppression (KAN-31).
- Rapprochement manuel des variantes d'organisations privées.
- Livraisons (`deliveries`) et mailing du site.
- Tableau de bord des biais (vague 2) et import de la civilité.
- Lecture des CV DOC, des archives, des spontanées par l'IA ; recherche dans le vivier (vague 2).

## Découpage en lots (PR séparées)

| Lot | Contenu | Règles | CA | Dépend de |
|---|---|---|---|---|
| **1 — Identifiants et référentiels** | `source_id` préfixés + migration + garde-fou ; référentiels KAN-44 (niveaux, tranches, fonctions, secteurs, mentions, types de diplôme, contrats) ; moteur 2.0.0 ; date limite avec heure, statut du concours, étapes, publications ; fixtures réalignées (identifiants, codes, libellés) | 1-29, 73 (partiel), 81 (partiel) | CA1-CA28 | — |
| **2 — Candidat, données déclarées, pièces** | suppression de la contrainte « un poste par concours » + anomalie `meme_compte` ; `nom_complet` + clés + export KAN-37 ; construction des données déclarées (liste d'autorisation, parseur tolérant, modification à la source) ; dossier unique, CV versionné, pièces obligatoires sur segments ; fixtures (snapshot réel, dossier PDF) ; amendements KAN-42 et KAN-41 | 30-53, 73-74 (partiel), 81 (partiel) | CA29-CA51 | lot 1 |
| **3 — Cycle de vie et préparation de la base** | spontanées CVthèque (décision PO) + écran KAN-39 révisé ; disparitions et marques (KAN-31) ; avertissements de décision ; `DatabaseSource` préparée (contrat, router, préfixes, document) ; suite de tests de contrat ; amendement KAN-39 | 54-80, 81 (fin) | CA52-CA70 | lots 1 et 2 |

Chaque lot laisse `main` cohérent : CI verte, fixtures et tests alignés sur le lot.

### Notes d'implémentation du lot 3 (2026-12-16)

Choix faits à l'implémentation, dans l'esprit des propositions par défaut :

- **Marques** : `Candidature.absente_du_site_le` + `motif_absence` (`supprimee`,
  `compte_supprime`, `compte_desactive`) ; `Candidature.hors_perimetre_le` +
  `motif_hors_perimetre` (`a_postule`, `cv_retire`) ; `Candidat.compte_absent_le` et
  `Candidat.compte_desactive_le` (date plutôt qu'un booléen, pour la traçabilité KAN-31) ;
  migration `recruitment.0009` (réversible, ajouts seulement).
- **Sortie `a_postule`** détectée à **chaque** synchronisation (le dépôt d'une candidature est un
  fait positif, même en incrémental) ; une spontanée sortie pour CV retiré dont le compte postule
  ensuite passe au motif définitif `a_postule`. `cv_retire` et les absences ne sont constatés
  qu'en synchronisation complète (`list_identifiants`).
- **Garde-fou** (règle 71) : évalué **par type** (candidatures, candidats, pièces) sur les
  **nouvelles** marques seulement ; une marque déjà posée qui change de motif ne compte pas ;
  `--forcer-disparitions` passe outre aussi le cas « ensemble vide » ; seuil invalide refusé au
  démarrage (`site_source.E001`).
- **Pièces** : les pièces d'une spontanée figée (`a_postule`) et les anciennes pièces séparées
  (`-ancien-`, déjà marquées au lot 2) sont exclues de la comparaison.
- **Profil spontané modifié** : met à jour les détails et la date de conservation (règle 63) sans
  créer d'anomalie `dossier_modifie_source` (réservée aux candidatures, règle 46).
- **Décisions en lot (KAN-15)** : une candidature absente apparaît dans le récapitulatif comme
  avertissement « Absentes du site » à inclure ou exclure (même mécanisme que l'anomalie haute) ;
  un refus `hors_perimetre` est compté comme transition impossible.
- **Fixture** : paramètre `FixtureSource(cycle_de_vie=True)` pour la seconde synchronisation ;
  seuls les comptes ayant une candidature importable sont listés par `list_candidats()`.
- **Spontanée sur la fiche d'une candidature** de concours ou d'offre : encart « dossier de
  candidature spontanée » avec lien (règle 56), la section « Autres candidatures » restant propre
  à la fiche spontanée (KAN-39 CA42).

Corrections après relecture de conformité (PR #28) :

- **Forçage** : `sync_site --forcer-disparitions` exige `--acteur <e-mail>` (utilisateur actif
  admin ou direction, refus sinon) ; `--motif` facultatif ; l'auteur est l'`actor` de l'entrée
  `sync` et des marques, le motif est dans ses métadonnées (`motif_forcage`).
- **Sorties « CV retiré »** soumises au garde-fou : contrôle propre aux spontanées
  (`spontanees_cv_retire`), sur leur effectif dans le périmètre, même seuil ; aucun `CP-`
  présent alors que des spontanées sont importées : toujours suspendu. En dessous de 10
  spontanées, seule la règle de l'ensemble vide s'applique (une proportion n'a pas de sens sur
  quelques dossiers).
- **Lots** : seuls les avertissements montrés à la préparation sont confirmés ; un avertissement
  apparu depuis (ex. candidature devenue absente) fait échouer la décision (`nouvel_avertissement`).
- **Base du site** : `execute_wrapper` sur l'alias `site` (SELECT et WITH … SELECT seulement) ;
  liste blanche des clés Spaces branchée dans le chemin commun `base.lire_piece`.
- **Synchronisation incrémentale** : une candidature d'un compte déjà importé dont le profil n'a
  pas changé se rattache au `Candidat` existant (le compte n'est pas dans le lot incrémental).
- **Présence non vérifiée** : `Candidature.presence_verifiee_le` (migration
  `recruitment.0010`, réversible) ; sans `list_identifiants()`, l'export affiche « Non vérifiée »
  et le filtre « Présentes sur le site » ne les compte pas (option « Présence non vérifiée »).

## Impacts sur les stories livrées

| Story | Impact | Lot |
|---|---|---|
| KAN-9, KAN-10 | clôture avec heure, étapes, publications ; badge et filtre « Présence sur le site » ; nom affiché | 1, 2, 3 |
| KAN-11, KAN-12 | `nom_affiche` ; versions de pièces remplacées ; badges d'absence ; bandeau spontanée figée | 2, 3 |
| KAN-13 | avertissements `candidature_absente_du_site` ; refus `hors_perimetre` | 3 |
| KAN-37 | colonne « Nom et prénom » ; colonne « Présence sur le site » ; données déclarées enrichies dans « Formations déclarées » (domaine, mention) | 2, 3 |
| KAN-39 | **spec à amender** : définition (règle 54, décision PO), suppression de `SP-`, souhaits → situation actuelle (règles 59-61), consentement toujours inconnu (avertissement systématique), sortie et réintégration du périmètre (règles 56-57), compteurs du tableau de bord hors spontanées figées, fixtures S1-S6 remplacées par des profils `CP-` ; CA7, CA12, CA13, CA19, CA29-CA34, CA43, CA59 de KAN-39 à réécrire | 3 |
| KAN-41 | pseudonymisation par `nom_complet` ; seules les pièces courantes lues ; « Q11 » réalisée côté contrat ; fixtures : dossier unique au lieu de pièces séparées | 2 |
| KAN-42 | **spec à amender** : code `meme_compte` ; `piece_manquante` / `dossier` ; contrôle sur segments (gravité moyenne) ; type `dossier_modifie_source` ; pièces non courantes exclues ; `nom_normalise` depuis `nom_complet` ; migration des choix d'`Anomalie.type` | 2 |
| KAN-43 | analyses rattachées à une version de CV (règle 52) | 2 |
| KAN-15 | relance d'éligibilité : moteur 2.0.0 ; aucun autre changement | 1 |

**Migrations** (dans l'ordre des lots) : réécriture des `source_id` (réversible) ;
`niveau_etudes_min` signé + `INFRA_BAC` ; nouveaux champs de poste, offre, concours ;
`Fonction` à 13 valeurs ; `ReferentielSite`, `PublicationPoste` ; suppression de
`uniq_candidature_un_poste_par_concours`, ajout de `uniq_candidature_par_poste` ;
`Candidat.nom_complet` (rempli) + `nom` / `prenom` facultatifs + recalcul des clés ;
`Candidature.empreinte_source` ; `Piece.remplacee_le`, `Piece.absente_du_site_le` ; choix
d'`Anomalie.type` ; marques d'absence et de hors périmètre ; nouveaux champs de
`DetailsSpontanee`.

**Risques**

- Migration des identifiants mal appliquée → doublons à la synchronisation : couvert par le
  garde-fou (règle 5) et CA3 / CA5.
- Suppression de la contrainte « un poste par concours » : la garantie passe d'une contrainte de
  base à une anomalie ; couverte par CA29.
- Verdicts plus souvent « à vérifier » (niveaux partiels, tranches, DOC non lus) : charge humaine
  accrue, assumée par le principe de prudence ; à mesurer sur données réelles. Les scans et le CV
  seul pèsent moins depuis les décisions PO Q2 et Q3 (vision non pseudonymisée et CV seul
  « éligible » par défaut).
- Libellés réels du site différents des fixtures (fonctions 40-52, snapshot traduit) : les valeurs
  non reconnues restent brutes et « à vérifier » ; table à vérifier à l'ouverture de l'accès.
- Faux positifs de disparition (source partielle) : garde-fou de la règle 71.
- Taille de la story : découpage en trois PR.

## Questions ouvertes

- [x] **Q1 — Définition d'une candidature spontanée** — **décision PO du 2026-12-15** : profil
  CVthèque (`CP-`) avec CV, qui n'a jamais postulé à un poste de concours ni à une offre
  (règle 54). Tranchée.
- [x] **Q2 — Vision non pseudonymisée (KAN-41 Q1)** — **décision PO du 2026-12-15** : vision non
  pseudonymisée autorisée par défaut (`AI_VISION_NON_PSEUDONYMISEE=true`, PR #25). Les dossiers PDF
  scannés de concours sont donc lus par défaut et les pièces obligatoires sur segments
  (règle 50) sont contrôlées après lecture. La **validation CNDP reste requise avant toute
  donnée réelle**. Tranchée.
- [x] **Q3 — Expérience sur CV seul (KAN-41 Q14)** — **décision PO du 2026-12-15** :
  `ELIGIBILITE_EXPERIENCE_CV_SEUL=eligible` par défaut (PR #25) : pour une offre, dont la seule
  pièce est le CV, le verdict calculé sur l'expérience lue dans le CV est conservé, avec la
  mention « déclaratif (CV seul) » (il n'est plus forcé à « à vérifier »). Tranchée.
- [x] **Q4 — Identité d'un candidat** : *Proposition par défaut* : profil courant, snapshot le plus
  récent en repli (règle 38). Conséquence : une identité modifiée après le dépôt n'est pas
  historisée côté candidat (la modification de candidature l'est, règle 46).
- [x] **Q5 — Tranche d'expérience d'une offre** : *Proposition par défaut* : borne basse = minimum,
  aucun maximum (règle 13). Alternative : imposer le maximum (risque d'exclure des profils
  expérimentés).
- [x] **Q6 — Gravité de `piece_manquante` sur segments** : *Proposition par défaut* : moyenne
  (découpage automatique), haute seulement pour le dossier absent (règle 50).
- [x] **Q7 — Import de `bio` pour les spontanées** : *Proposition par défaut* : importée comme
  « À propos », échappée, tronquée, affichée sur la fiche seulement, jamais filtrable (règle 60).
  Alternative : ne pas l'importer (minimisation plus forte, vivier moins informatif).
- [x] **Q8 — Sexe et région** : *Proposition par défaut* : non importés ; décision à reprendre avec
  le tableau de bord des biais (vague 2) et la vue séparée proposée au développeur du site.
- [x] **Q9 — Seuil des disparitions** : *Proposition par défaut* : 20 % par type et par
  synchronisation, forçage humain tracé (règle 71).
- [x] **Q10 — Organisations privées** : *Proposition par défaut* : identifiant dérivé du nom
  normalisé ; variantes non fusionnées (règle 6).
- [x] **Q11 — Données existantes** : *Proposition par défaut* : seules des données fictives
  existent dans tous les environnements ; la migration ne traite que les formats de la fixture,
  le garde-fou bloque tout autre format (règle 5).
- [x] **Q12 — « Niveau Bac+2 » et types de diplôme exigés par un poste** : *Proposition par
  défaut* : minimum Bac partiel (règle 7) ; types de diplôme indicatifs, non interprétés.
- [x] **Q13 — Dossier modifié à la source** : *Proposition par défaut* : données mises à jour,
  anomalie `dossier_modifie_source` (haute si décision), moteur non relancé après une décision
  (règle 46).
- [x] **Q14 — Publications** : *Proposition par défaut* : titre et date seulement, aucun fichier
  lu (listes possiblement nominatives, règle 28).
- [x] **Q15 — Profil qui postule après une candidature spontanée** : *Proposition par défaut
  prudente* : spontanée figée et marquée hors périmètre, retirée de l'écran et des compteurs,
  statut et décisions conservés, plus de nouvelle décision, aucun effet sur la nouvelle
  candidature, sortie définitive (règle 56). Alternative : supprimer la spontanée (refusée :
  perte de traçabilité).
- [x] **Q16 — Fonctions 40-52** : *Proposition par défaut* : correspondance par libellé, id
  conservé ; ids exacts à confirmer à l'ouverture de l'accès (règle 16).
- [x] **Q17 — Export KAN-37** : *Proposition par défaut* : une colonne « Nom et prénom » (règle 41),
  conforme aux exports actuels des clients.

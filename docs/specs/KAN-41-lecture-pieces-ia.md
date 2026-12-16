# KAN-41 — Lecture des pièces par l'IA (CV, diplômes, attestations) et éligibilité sur pièces

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-41
- **Epic** : E3 — Lecture des pièces et IA
- **Statut** : validée le 2026-11-27 (PO : avancer ; propositions par défaut retenues pour toutes
  les questions ouvertes). Amendée le même jour après le relevé des modèles du site
  (`docs/site/modeles-admin.md`, KAN-25) et la précision du PO sur les formats acceptés
  (règles 1 bis, 4 bis, 9 bis, 22 bis ; CA26 à CA31 ; Q9 à Q13). Amendée le 2026-12-06 après la
  relecture de conformité et la revue de la PR #21 (règles 4 bis, 6, 9 bis, 9 ter, 12, 15, 22 ter,
  24 ; CA32 à CA41). Décisions du PO du 2026-12-15 sur Q1 (vision autorisée) et Q14 (`eligible`).
- **Amendée** le 2026-12-16 par KAN-46 (lot 2, `docs/specs/KAN-46-alignement-site.md`) : voir
  « Amendements KAN-46 » ci-dessous ; en cas de divergence, l'amendement prévaut.

## Amendements KAN-46 (lot 2)

- **A1 — Pseudonymisation par le nom complet** (KAN-46 règle 40) : les noms masqués avant envoi
  sont `nom` et `prenom` s'ils sont fiables, sinon `Candidat.nom_complet` tel que saisi, plus
  chacun des mots (plus de 2 lettres, tirets compris comme séparateurs) du nom complet, du nom et
  du prénom. Un mot de 2 lettres ou moins (« El ») n'est masqué qu'à l'intérieur du nom complet
  (ou du nom), jamais isolément. La recherche ignore la casse **et les accents** (« Saadi » saisi
  masque « SAÂDI » dans le document) ; le remplacement porte sur le texte d'origine et la
  numérotation des jetons est inchangée. Aucun mot du nom complet ne figure dans
  `AppelIA.entree` (KAN-46 CA36). Même règle pour l'analyse d'adéquation (KAN-43), qui ajoute
  `nom_affiche`.
- **A2 — Pièces courantes seulement** (KAN-46 règle 49) : une pièce marquée `remplacee_le` (CV
  remplacé sur le site) ou absente du site n'est plus lue automatiquement (après
  synchronisation ou lancement sur la candidature), ni comptée dans l'éligibilité sur pièces ;
  ses extractions restent conservées et consultables (section « Versions antérieures » de la
  fiche). Une nouvelle version de CV est une pièce nouvelle, lue comme telle (règle 18).
- **A3 — Q11 réalisée côté contrat** (KAN-46 règles 47 et 48) : une candidature de concours a au
  plus **un** dossier PDF (`CA-<uuid>-doc`, « Dossier de candidature.pdf ») lu en dossier
  combiné (segments) ; une offre ou une spontanée a le CV courant du profil, versionné
  (`<JA|CP>-…-cv-<version>`, « CV.<ext> »). Le nom du fichier sur le site (qui peut contenir la
  CIN) n'est ni conservé ni journalisé. `storage_key` est conservée pour la lecture, **jamais
  affichée ni journalisée** (exclue de l'admin ; une erreur de lecture ne cite que le
  `source_id`). Les anciennes pièces séparées (`-ancien-`, migration du lot 1) sont marquées
  absentes du site à la synchronisation (`absente_du_site_le`) : non courantes, non relues,
  visibles en « Versions antérieures ».
- **A4 — Fixtures** : `FixtureSource` fournit un dossier PDF multipage (bordereau, CV, diplôme,
  attestation selon le scénario) au lieu de pièces séparées ; les CA qui citent « un CV PDF texte
  (FixtureSource) » portent sur le CV d'une candidature à une offre.

## Contexte

Cas d'usage n° 1 et n° 2 du MVP (`CLAUDE.md` §2) : vérifier l'éligibilité **sur pièces** et non
plus seulement sur les données déclarées par le candidat, en lisant automatiquement les CV,
diplômes et attestations de travail (PDF texte et scans).

Aujourd'hui le moteur d'éligibilité (`apps/evaluation/eligibility/`) ne voit que
`Candidature.donnees_declarees` : une candidature peut être classée « éligible » alors que le
diplôme joint est d'un niveau inférieur, ou que l'attestation couvre moins d'années que déclaré.

Existant à réutiliser (pas à re-spécifier) :

- `ai/client.py` : `AIClient.structured()` (sortie validée par un schéma Pydantic,
  pseudonymisation, journal `AppelIA`, transport injectable — simulé dans les tests) ;
  `anthropic_transport` (SDK `anthropic`, `messages.parse`) ;
- `ai/pseudonymize.py` : jetons `[NOM_n]`, `[CIN_n]`, `[TEL_n]`, `[EMAIL_n]` et restauration ;
- `ai/models.py` : `AppelIA` (tâche, modèle, prompt et version, entrée, sortie, statut, erreur,
  durée, jetons) ; `ai/prompts/` : prompts versionnés `<nom>.v<N>.md`, `load_prompt` ;
- `ai/schemas.py` : `ExtractionCV` (générique, prototype) ;
- `apps/documents/models.py` : `Extraction` (pièce, méthode `pdf_texte` / `vision` / `manuelle`,
  statut, texte, données JSON, modèle, version de prompt, confiance, erreur, lien `appel_ia`) —
  aucun service ne la remplit encore ;
- `apps/recruitment/pieces.py` (KAN-12) : `detect_type`, `empreinte`, `controler_empreinte`,
  `signaler_empreinte_differente` ; `SiteSource.read_piece(storage_key, max_bytes, timeout)` ;
- `apps/evaluation/services.py` : `profil_from_declared`, `criteres_from_cible`,
  `run_eligibility` (écrit `VerificationEligibilite.sources = [{"type": "donnees_declarees"}]`) ;
  le moteur `evaluate()` est déterministe et ne rend « non éligible » que sur données certaines ;
- `apps/recruitment/presenters.SOURCE_LABELS` prévoit déjà la source « Pièces extraites » ;
- `integrations/site_source/sync.py` : `sync_from_source` (empreintes, rapport, audit `sync`) ;
- fiche candidature (KAN-11, KAN-12, KAN-13), journal (KAN-14), charte (`docs/design/charte.md`).

Ce que l'on sait du site réel (relevé de l'admin, formulaires vides, KAN-25) :

- une candidature (`ConcourApplication`) n'a qu'**un seul champ fichier « Documents »**, qui
  accepte **n'importe quel type de fichier** : très probablement un PDF combiné (CV + diplôme +
  attestations), parfois une image, un document Word ou une archive. Le profil candidat
  (`CandidateProfile`) porte en plus un fichier « CV » distinct ;
- le site ne stocke **aucune expérience datée** (ni employeur ni dates) : seulement une tranche
  « niveau d'expérience » dans le profil. Sur la candidature : diplôme actuel (texte libre), date
  de diplôme, spécialité (référentiel), mention, établissement. **Les années d'expérience datées
  ne peuvent donc venir que des pièces lues par l'IA** : c'est le cœur de cette story ;
- le profil contient civilité, photo, date de naissance, adresse, région : jamais extraits ni
  envoyés à l'IA (règle 10).

Coordination :

- **KAN-42** (en parallèle) : détection des anomalies (doublons, pièces manquantes,
  incohérences de dates et de noms). KAN-41 **ne crée aucune anomalie** (hormis l'anomalie
  d'empreinte existante de KAN-12) et expose une API de lecture des extractions (règle 30).
- **KAN-43** (spec en parallèle) : analyse d'adéquation CV / fiche de poste pour les offres.
  Elle pourra réutiliser l'extraction de CV de KAN-41 (règle 30) ; KAN-41 ne calcule aucun score.

## User story

En tant que membre de la direction de Mafoa, je veux que l'application lise les CV, diplômes et
attestations de travail joints aux candidatures, en extraie les formations et expériences, et
confronte ces données à la déclaration du candidat et aux critères du poste, afin de vérifier
l'éligibilité sur pièces plus vite, en gardant la main sur tout cas douteux.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | Voit la section « Lecture des pièces » de la fiche ; lance « Lire les pièces » et « Relire ». |
| direction | Idem admin. |
| consultant, client (vague 2, non attribuables) | Refusé : 403 sur le lancement et sur le fragment d'état ; chaque refus est tracé en `access_denied` (KAN-14 règle 8). Aucune tâche n'est créée. |
| non connecté | Redirection vers la connexion ; rien n'est journalisé. |
| processus automatique (synchronisation, tâches Celery) | Met en file et exécute les lectures, relance le moteur d'éligibilité ; **jamais** de décision, jamais de changement de statut d'une candidature déjà décidée. |

Contrôle de rôle côté serveur sur chaque vue et chaque fragment HTMX.

## Règles métier

### A. Pièces lues et pipeline

1. **Types lus.** Seules les pièces de type **CV**, **Diplôme**, **Attestation de travail** et **Dossier combiné** (règle 1 bis) sont
   lues. Les lettres de motivation et pièces « Autre » ne le sont pas (aucune donnée utile à
   l'éligibilité ; minimisation). Les candidatures **spontanées** ne sont pas lues dans cette
   story (Q3).
1 bis. **Dossier combiné.** Une pièce de type **« Dossier combiné »** (`Piece.Type.DOSSIER`,
   destiné au champ « Documents » du site) est lue comme un ensemble : l'IA **classe les pages**
   en segments (CV, diplôme, attestation de travail, autre — pages consécutives), extrait les
   données de chaque segment avec le schéma de son type et **cite la page source** dans chaque
   extrait (« p. 3 : … »). Un segment « autre » (relevé de notes, copie de CIN…) n'est décrit que
   par sa nature, sans aucune donnée. Le cas « une pièce = un document » (CV, diplôme, attestation)
   reste inchangé. Les pièces « Lettre » et « Autre » ne sont pas lues (Q11).
2. **Lecture à la demande.** Le contenu est lu via `SiteSource.read_piece` avec une taille
   maximale (`AI_PIECE_MAX_BYTES`, 10 Mo par défaut) et le délai `PIECE_SOURCE_TIMEOUT`. Il n'est
   jamais écrit sur disque ni en cache ; seul le **texte extrait** et les données structurées sont
   conservés (`CLAUDE.md` §4).
3. **Contrôle d'empreinte.** L'empreinte SHA-256 du contenu lu est calculée. Si `Piece.sha256`
   est connue et diffère, la lecture échoue (`empreinte_differente`) et l'anomalie d'empreinte de
   KAN-12 est enregistrée (`signaler_empreinte_differente`, au plus une par empreinte constatée).
   Aucun appel IA n'est fait sur un contenu non conforme.
4. **Choix de la méthode** selon le type **détecté sur les octets** (`detect_type`), jamais sur le
   type déclaré :
   - **PDF avec texte** (au moins `AI_TEXTE_MIN_CARACTERES` = 80 caractères non blancs extraits
     par `pypdf`) → méthode `pdf_texte` : le texte extrait est envoyé à Claude (pseudonymisé si
     `AI_PSEUDONYMIZE`) ;
   - **PDF sans texte** (scan) → méthode `vision` : le PDF est envoyé comme bloc `document` ;
   - **image PNG ou JPEG** → méthode `vision` : bloc `image` ;
   - tout autre contenu → voir la règle 4 bis (DOCX, TIFF lus ; archives et autres formats non lus).
4 bis. **Formats** (le champ « Documents » accepte tout fichier ; type réel détecté sur les
   octets, jamais sur l'extension ni le type déclaré) :
   - **PDF** : texte (`pypdf`, un repère « === Page N === » par page) ou vision (règle 4) ; un PDF
     qui **mêle** pages texte et pages numérisées part en vision si elle est permise ; sinon seules
     les pages texte sont lues et les pages numérisées sont signalées « non lues » sur la fiche ;
   - **PNG, JPEG** : vision ; **TIFF** (souvent multipage) : chaque page est convertie localement
     en PNG (Pillow) puis envoyée en vision. Contre les **bombes d'image**, le nombre de pages et
     les dimensions de **chaque** page sont lus dans les en-têtes **avant tout décodage ni
     conversion** : au-delà de 8000 × 8000 pixels, lecture « ignorée » (« Image aux dimensions
     excessives… : vérification humaine »), aucune conversion ; un avertissement
     `DecompressionBombWarning` de Pillow est traité comme une erreur ;
   - **DOCX** : texte extrait **localement** (`python-docx` : paragraphes et tableaux), sans appel
     réseau, puis envoyé comme du texte (pseudonymisé) ; contrôle préalable des tailles
     décompressées annoncées (20 Mo au plus, taux de compression ≤ 100) contre les bombes de
     décompression ;
   - **ZIP, RAR, 7z, GZIP, DOC (Word 97-2003), HEIC et tout format inconnu** : **jamais
     décompressés ni convertis** dans cette story ; lecture « ignorée » avec le motif « Format non
     lu automatiquement : à traiter par un humain (archive ZIP…) », visible sur la fiche. KAN-42
     pourra en faire une anomalie à partir de ce statut (Q9, Q10).
5. **Vision et pseudonymisation.** Une image ou un scan ne peut pas être pseudonymisé (le nom, la
   CIN, la photo y figurent). Quand `AI_PSEUDONYMIZE` est actif, la vision n'est permise que si
   `AI_VISION_NON_PSEUDONYMISEE=true` (activé par défaut depuis la décision du PO du 2026-12-15,
   Q1 ; à mettre à `false` tant que la validation CNDP n'est pas acquise) ; sinon la lecture est ignorée
   (`vision_non_autorisee`) et la fiche indique « Scan : lecture IA désactivée (pseudonymisation
   impossible) — vérification humaine ». L'appel vision est journalisé avec
   `pseudonymise = false` (règle 15).
6. **Limites, sans troncature silencieuse.** Sont ignorées sans appel IA, avec un message clair :
   pièce plus grande que `AI_PIECE_MAX_BYTES` (taille connue ou constatée), image de plus de 5 Mo
   (limite de l'API), PDF de plus de `AI_PDF_MAX_PAGES` pages (20) — **contrôlé sur le nombre de
   pages avant toute extraction de texte, quelle que soit la méthode** (texte ou vision) —, texte
   extrait de plus de `AI_TEXTE_MAX_CARACTERES` caractères (60 000). Le texte n'est jamais
   tronqué avant envoi.
7. **Prompts versionnés par type** (`ai/prompts/`) : `lecture_cv.v1.md`,
   `lecture_diplome.v1.md`, `lecture_attestation.v1.md`. Toute modification d'un prompt crée un
   nouveau fichier `v2` (jamais de modification en place d'une version publiée).
8. **Schémas de sortie Pydantic par type** (`ai/schemas.py`), avec `extra = "forbid"` :
   - **CV** (`LectureCV`) : `nom_titulaire` ; `formations[]` (intitulé, niveau tel qu'écrit,
     spécialité, établissement, année d'obtention, extrait) ; `experiences[]` (employeur,
     intitulé du poste, début, fin, en cours, extrait) ; `competences[]` ; `confiance` ;
     `remarques[]` ;
   - **Diplôme** (`LectureDiplome`) : `nom_titulaire`, `intitule`, `niveau`, `specialite`,
     `etablissement`, `date_obtention`, `annee_obtention`, `extrait`, `confiance`, `remarques[]` ;
   - **Attestation de travail** (`LectureAttestation`) : `nom_titulaire`, `employeur`,
     `periodes[]` (poste, début, fin, en cours, extrait), `date_attestation`, `confiance`,
     `remarques[]` ;
   - **Dossier combiné** (`LectureDossier`) : `segments[]` (`type_document`, `page_debut`,
     `page_fin`, un seul bloc `cv` / `diplome` / `attestation` selon le type, `description` pour
     « autre »), `confiance`, `remarques[]`. Prompt `lecture_dossier.v1.md`.
   Les dates sont des chaînes ISO (`AAAA-MM-JJ`) ou nulles ; leur interprétation est faite par le
   code (règle 20). `confiance` est un nombre entre 0 et 1.
9. **Validation et rejet.** Toute sortie qui ne valide pas le schéma (type inattendu, champ
   obligatoire absent, confiance hors de [0, 1], **champ supplémentaire**) est rejetée : la lecture
   passe en échec « Réponse de l'IA invalide », l'appel est journalisé en erreur, aucune donnée
   n'est enregistrée. Un refus du modèle (`stop_reason = refusal`) donne un échec « Lecture
   refusée par l'IA ».
9 bis. **Contrôle du découpage** (déterministe, après validation du schéma) : pages comprises
    entre 1 et le nombre de pages du document, segments sans chevauchement, bloc renseigné
    conforme au type du segment, **au moins un segment et toutes les pages couvertes** (par un
    segment, ou signalées « non lues » en mode texte). Sinon : échec « Réponse de l'IA invalide »
    (« Découpage du dossier incohérent : … pages non classées : 2, 3 »), aucune donnée
    enregistrée ; jamais de lecture « terminée » sur un découpage vide ou partiel.
9 ter. **Injection de prompt et valeurs non sourcées.**
    - Dans le texte envoyé, toute balise de délimitation `<document>` / `</document>` et ses
      variantes (casse, espaces, attributs, forme échappée `&lt;document&gt;`) est remplacée par
      « [balise document retirée] » : un document ne peut pas fermer le bloc et ajouter des
      consignes.
    - **En mode texte** (PDF texte, Word), chaque élément utilisé par l'éligibilité doit être
      **sourcé** : son `extrait`, après normalisation des blancs et de la casse (repère de page
      « p. 3 : » ignoré, ellipses « … » acceptées entre fragments), doit figurer dans le texte
      envoyé ; pour une période d'expérience, l'année de chaque date (début, fin) doit en outre
      figurer dans l'extrait. Sinon l'élément est enregistré dans
      `Extraction.extraits_non_sources` (« experiences.0 », « segments.2.attestation.periodes.0 »…)
      et le critère qu'il alimente (niveau et spécialité pour une formation ou un diplôme,
      expérience pour une période) passe **« à vérifier »** avec la raison « Extrait cité
      introuvable dans le texte de la pièce n° … : valeur non sourcée » et la mention « extrait
      non sourcé » sur la fiche. Aucun verdict favorable ne repose sur une valeur non sourcée.
      En vision, ce contrôle n'est pas possible (pas de texte de référence).
10. **Aucune donnée sensible extraite.** Les schémas ne contiennent ni civilité, ni sexe, ni âge, ni date de
    naissance, ni photo, ni situation familiale, ni nationalité, ni région ou adresse ; les
    prompts l'interdisent explicitement ; un tel champ dans la réponse la fait rejeter (règle 9).
    `nom_titulaire` est conservé (rapprochement de nom pour KAN-42) ; en mode pseudonymisé il est
    reçu sous forme de jetons et ré-identifié côté serveur.
11. **Confiance.** La confiance est celle déclarée par le modèle pour la pièce (0 à 1). Elle est
    affichée en trois niveaux : « élevée » (≥ 0,85), « moyenne » (≥ `AI_CONFIANCE_MIN`, 0,7 par
    défaut), « faible » (< `AI_CONFIANCE_MIN`). Une confiance faible n'est jamais une raison de
    non-éligibilité (règle 23).

### B. Exécution, idempotence, déclenchement

12. **Une tâche Celery par pièce** (`documents.lire_piece`). À la mise en file, une `Extraction`
    « en attente » est créée pour la pièce ; la tâche la **réserve de façon atomique**
    (`UPDATE … SET statut = 'en_cours' WHERE statut = 'en_attente'`) avant tout appel : une tâche
    livrée deux fois ou exécutée en parallèle ne fait qu'**un seul appel IA**. Le résultat
    (terminée, échec ou ignorée) n'est écrit que si la lecture est toujours « en cours » : une
    lecture close entre-temps (déclarée interrompue) n'est jamais repassée « terminée ».
    Une pièce qui a déjà une lecture en attente ou en cours de moins de 30 minutes n'est pas
    remise en file (pas de doublon) ; au-delà, la lecture est considérée comme perdue
    (« interrompue ») et remplacée.
13. **Idempotence par empreinte et version de prompt.** Une lecture n'est pas refaite si une
    extraction **terminée** existe pour la même pièce, la même empreinte du contenu et le même
    prompt (nom et version) : ni appel IA, ni nouvelle extraction. « Relire » (règle 17) force une
    nouvelle lecture ; les extractions précédentes sont conservées (historique).
14. **Extraction courante.** L'extraction courante d'une pièce est sa dernière extraction terminée
    dont l'empreinte est égale à `Piece.sha256` (ou quelconque si l'empreinte de la pièce est
    inconnue). Une extraction dont l'empreinte ne correspond plus (pièce modifiée à la source) est
    **obsolète** : affichée comme telle et ignorée par l'éligibilité.
15. **Journal de chaque appel IA** (`AppelIA`, via `AIClient`) : tâche (`lecture_cv`,
    `lecture_diplome`, `lecture_attestation`), **modèle réellement utilisé** (`response.model`,
    qui diffère du modèle demandé après un repli serveur), modèle demandé (`AI_MODEL`) et
    indicateur de repli, prompt et version, entrée envoyée (texte pseudonymisé si
    `AI_PSEUDONYMIZE` ; pour la vision, description de la pièce jointe — type, empreinte, taille —
    **sans le contenu**), sortie validée, statut, erreur, durée, jetons d'entrée et de sortie.
    L'`Extraction` référence son `AppelIA` et en reprend le modèle réellement utilisé.
    - **Erreur sans contenu** : `AppelIA.erreur` ne contient jamais de valeur d'entrée ni de
      sortie : pour une sortie invalide, seulement l'emplacement et le type de chaque erreur de
      validation (`errors(include_input=False, include_url=False)`) ; pour une erreur HTTP, le
      statut seul ; pour toute autre exception, son type seul.
    - **Rattachement et purge** : l'`AppelIA` est rattaché à la pièce et à la candidature
      (`on_delete = CASCADE`) : la suppression d'une pièce ou d'une candidature (purge KAN-31)
      supprime ses traces d'appel (entrée pseudonymisée et sortie).
    - **Administration** en lecture seule ; chaque consultation (liste, détail) est journalisée
      (`ConsultationLoggingAdminMixin`, KAN-14).
16. **Clé absente.** Si `ANTHROPIC_API_KEY` n'est pas configurée : aucune mise en file, aucun
    appel ; la fiche affiche « IA non configurée » et le bouton est désactivé ; un envoi direct du
    formulaire renvoie le même message. Les tests n'appellent jamais l'API réelle (transport
    simulé, clé vide dans `config/settings/test.py`).
17. **Bouton sur la fiche** (admin, direction ; POST avec CSRF) :
    - « Lire les pièces » : met en file les pièces lisibles **non encore lues** pour leur
      empreinte et la version de prompt courante ;
    - « Relire » : met en file toutes les pièces lisibles, en forçant une nouvelle lecture.
    Le retour indique le nombre de pièces mises en file et ignorées (déjà lues, en cours).
18. **Après synchronisation.** Si l'IA est configurée et `AI_LECTURE_APRES_SYNC=true` (défaut),
    les pièces lisibles **créées** ou dont l'**empreinte a changé** lors d'une synchronisation sont
    mises en file (après validation de la transaction de synchronisation).
19. **File indisponible.** Si la tâche ne peut pas être mise en file (broker indisponible), la
    lecture en attente passe en échec « File de traitement indisponible » ; rien n'est perdu
    silencieusement.

### C. Éligibilité sur pièces

20. **Profil extrait** (déterministe). À partir des extractions courantes de la candidature :
    - diplômes = diplômes lus + formations des CV lus ;
    - périodes d'expérience = périodes des attestations + expériences des CV ; une date
      illisible devient « manquante » ; « en cours » s'arrête à la date de référence ; les
      chevauchements sont fusionnés par `compute_experience` (aucun double comptage).
    Le calcul des années et la comparaison des niveaux restent ceux du moteur existant.
21. **Critères alimentés.** Niveau d'études et spécialité sont alimentés par les diplômes et CV
    lus ; l'expérience par les attestations et CV lus. Un critère sans pièce lue correspondante
    reste évalué sur le seul déclaré.
22. **Combinaison prudente, critère par critère.** Le moteur est exécuté deux fois (déclaré,
    pièces). Pour chaque critère alimenté par des pièces :
    - déclaré et pièces **concordent** (même verdict) et toutes les pièces utilisées ont une
      confiance suffisante → le verdict est conservé ;
    - sinon (verdicts différents, ou confiance faible) → **« à vérifier »**, avec la raison
      (« Écart entre le déclaré (Éligible) et les pièces (Non éligible) : … » ou « Confiance
      faible de la lecture de la pièce n° … »).
    Le critère « Autres critères » est inchangé.
22 bis. **Déclaré muet sur un critère** (cas général pour l'expérience : le site ne stocke aucune
    expérience datée ; aussi pour le niveau si aucun diplôme n'est déclaré) : les pièces sont la
    **seule source**. Le critère est « éligible » si les pièces le montrent avec une confiance
    suffisante (raison « Établi sur les pièces n° … (aucune donnée déclarée) ») ; tout autre
    résultat (pièces insuffisantes, incomplètes ou confiance faible) donne **« à vérifier »**,
    jamais « non éligible » (Q12). Le détail porte `source = pieces`. La tranche « niveau
    d'expérience » du profil n'est pas utilisée ici (conversion en années : KAN-44).
22 ter. **Expérience déclarative (CV seul).** Une expérience établie sur le **seul CV** (aucune
    attestation de travail lue, pièce ou segment de dossier) est déclarative. Réglage
    `ELIGIBILITE_EXPERIENCE_CV_SEUL` (décision du PO du 2026-12-15, Q14) :
    - `a_verifier` : le critère expérience passe « à vérifier » avec la mention
      « déclaratif (CV seul) » ;
    - `eligible` (**défaut**) : le verdict de la règle 22 / 22 bis est conservé, avec la même
      mention.
    Le détail porte `declaratif_cv_seul = true` ; la fiche affiche la mention à côté du critère.
23. **Jamais de non-éligibilité sur la seule base de l'IA.** Un critère n'est « non éligible » que
    si le déclaré l'est **et** que les pièces le confirment avec une confiance suffisante, ou que
    le déclaré l'est et qu'aucune pièce n'alimente ce critère (comportement actuel). Une pièce lue
    ne fait jamais passer un critère déclaré éligible ou à vérifier en non éligible.
24. **Sources enregistrées.** `VerificationEligibilite.sources` liste `{"type":
    "donnees_declarees"}` puis, pour chaque pièce utilisée, `{"type": "extraction", "piece_id",
    "extraction_id", "piece_type", "prompt_version", "confiance"}`. Le détail de chaque critère
    porte en plus `source` (`declare`, `declare_et_pieces` ou `pieces`), `verdict_declare`,
    `verdict_pieces`, `pieces` (identifiants), `references` (« n° 12 », « n° 14 p. 3-4 ») et
    `confiance` (minimum). Pour un dossier combiné, une source par segment utilisé, avec
    `pages` et le type du segment. La version enregistrée est
    `1.2.0` (moteur inchangé + combinaison sur pièces + garde-fous des règles 9 ter et 22 ter) ;
    le détail porte aussi, le cas échéant, `non_sources` (références) et `declaratif_cv_seul`.
    Sans pièce lue, la vérification est identique à aujourd'hui (`sources` = déclaré seul,
    version `1.0.0`).
25. **Relance automatique.** Quand la dernière lecture en attente d'une candidature se termine,
    `run_eligibility` est relancé une fois pour cette candidature (candidature de concours ou
    d'offre). Il ne reclasse jamais une candidature qui a une décision humaine et ne crée jamais
    de `Decision` (règles existantes de `run_eligibility`).
26. **Écarts déclaré ↔ pièce** (affichage, informatif). Calculés de façon déterministe :
    niveau le plus élevé déclaré ≠ lu, aucune spécialité lue identique à une spécialité déclarée
    (comparaison normalisée), différence d'années d'expérience ≥ 0,5 an. Ils sont affichés sur la
    fiche même quand les verdicts concordent ; ils ne créent pas d'anomalie (KAN-42).

### D. Affichage sur la fiche

27. **Section « Lecture des pièces (IA) »** dans la colonne principale, après « Éligibilité »,
    pour les candidatures de concours et d'offre. Pour chaque pièce lisible :
    - type et nom de fichier, statut de lecture : « Non lue », « Lecture en cours », « Lue le … »
      (méthode, modèle, version du prompt), « Échec : … », « Ignorée : … », « Obsolète (pièce
      modifiée depuis la lecture) » ;
    - confiance (badge élevée / moyenne / faible) ;
    - données extraites : formations / diplôme (intitulé, niveau, spécialité, établissement,
      année) et expériences / périodes (poste, employeur, dates), avec l'extrait cité ;
    - remarques de l'IA.
    Puis un encadré « Écarts entre le déclaré et les pièces » (règle 26) ou « Aucun écart
    constaté ». Mention permanente : « Données extraites par IA, à vérifier sur la pièce. »
28. **Fragment d'état** (HTMX, `GET`) : tant qu'une lecture est en attente, la section se
    rafraîchit toutes les 5 secondes **sans afficher de données personnelles** (statuts
    seulement) ; une fois tout terminé, elle propose « Actualiser la fiche ». Ce fragment n'est pas
    journalisé comme consultation (il ne montre aucun contenu de dossier, comme le fragment de la
    visionneuse, KAN-12 Q6).
29. Les sources de la vérification d'éligibilité affichent « Données déclarées » puis
    « Pièce n° N (Diplôme) » pour chaque pièce utilisée.

### E. API exposée (KAN-42, KAN-43)

30. Module `apps/documents/services.py`, fonctions sans effet de bord ni appel IA :
    - `extractions_de(candidature) -> list[Extraction]` : extractions **courantes** (règle 14),
      une par pièce lue ;
    - `documents_lus(candidature)` / `documents_de(extraction) -> list[DocumentLu]` : documents
      lus, pièce simple ou segment de dossier (`piece_id`, `extraction_id`, `type`, `pages`,
      `donnees`, `confiance`, `reference`) ;
    - `profil_extrait(candidature) -> ProfilExtrait` : `profil` (`ProfilCandidat` du moteur),
      `diplomes_pieces` / `experience_pieces` (identifiants des pièces utilisées par critère),
      `confiance_*` par critère, `noms_titulaires` (`{piece_id: [noms]}`, plusieurs pour un
      dossier), `documents`, `extractions` ;
    - `ecarts_declare_pieces(candidature) -> list[Ecart]` (règle 26).
    Les données d'une extraction sont lisibles avec le schéma de son type
    (`schema_pour(piece_type).model_validate(extraction.donnees)`).

## Critères d'acceptation

- **CA1** — Étant donné un CV PDF texte (FixtureSource), quand il est lu, alors une `Extraction`
  « terminée », méthode `pdf_texte`, contient le texte extrait, les données validées par
  `LectureCV`, la confiance, le modèle, la version de prompt et le lien vers l'`AppelIA` ; le texte
  envoyé à l'IA ne contient ni le nom, ni la CIN, ni l'email, ni le téléphone du candidat.
- **CA2** — Diplôme, attestation et dossier combiné PDF texte sont lus avec leur prompt (`lecture_diplome`,
  `lecture_attestation`) et leur schéma ; une lettre de motivation n'est jamais lue.
- **CA3** — Une image PNG ou JPEG, ou un PDF sans texte, est lue par vision quand
  `AI_VISION_NON_PSEUDONYMISEE=true` : le transport reçoit un bloc `image` ou `document` ;
  l'`AppelIA` porte `pseudonymise = false` et son entrée ne contient pas le contenu de la pièce.
- **CA4** — Avec `AI_PSEUDONYMIZE=true` et la vision non autorisée, un scan est « ignoré »
  (`vision_non_autorisee`) sans aucun appel IA ; la fiche l'indique.
- **CA5** — Une sortie invalide (confiance hors bornes, champ manquant, champ supplémentaire
  « sexe ») est rejetée : lecture en échec « Réponse de l'IA invalide », `AppelIA` en erreur,
  aucune donnée enregistrée. Un refus du modèle donne un échec « Lecture refusée par l'IA ».
- **CA6** — Même pièce, même empreinte, même version de prompt : une deuxième lecture (bouton ou
  synchronisation) ne fait aucun appel ; « Relire » fait un nouvel appel et conserve l'ancienne
  extraction.
- **CA7** — Une extraction faite avec une autre version de prompt n'empêche pas la lecture avec la
  version courante.
- **CA8** — Clé API absente : le bouton est désactivé avec « IA non configurée » ; un POST renvoie
  ce message, ne crée ni extraction ni `AppelIA` ; la synchronisation ne met rien en file.
- **CA9** — Pièce trop volumineuse (taille enregistrée ou constatée), texte trop long, PDF trop
  long : lecture ignorée avec le motif, aucun appel, aucune troncature.
- **CA10** — Pièce introuvable, source indisponible : échec avec motif, aucun appel. Empreinte
  différente : échec, anomalie d'empreinte KAN-12 créée (une seule), aucun appel.
- **CA11** — « Lire les pièces » (admin et direction) met en file une tâche par pièce lisible ; une
  pièce déjà en cours n'est pas dupliquée ; le message indique les nombres.
- **CA12** — Consultant ou client : 403, entrée `access_denied`, aucune tâche. GET sur l'URL de
  lancement : 405. Candidature spontanée : refus 400 « non disponible ».
- **CA13** — Le lancement est journalisé (`ai_call`, `operation = lecture_pieces`, mode `lire` ou
  `relire`, identifiants des pièces, sans nom) ; chaque lecture terminée, en échec ou ignorée est
  journalisée (`ai_call` sur l'extraction, statut, méthode, `appel_ia_id`), au nom de
  l'utilisateur ou de « système (lecture après synchronisation) ».
- **CA14** — Après une synchronisation, les pièces lisibles créées ou à empreinte modifiée sont
  mises en file (IA configurée) ; une pièce inchangée ne l'est pas.
- **CA15** — Déclaré et pièces concordants avec confiance suffisante : verdict conservé ; `sources`
  = déclaré + pièces ; version `1.1.0`.
- **CA16** — Déclaré Bac+5, diplôme lu Bac+3, poste Bac+5 : critère et verdict « à vérifier »
  (jamais « non éligible »), raison mentionnant l'écart.
- **CA17** — Confiance faible d'une pièce utilisée : critères concernés « à vérifier ».
- **CA18** — Déclaré non éligible, pièces éligibles : « à vérifier ». Déclaré non éligible et pièces
  concordantes (confiance suffisante) : « non éligible ».
- **CA19** — Sans extraction courante (aucune, en échec, obsolète) : vérification identique à
  aujourd'hui (déclaré seul, version `1.0.0`).
- **CA20** — Quand la dernière lecture en attente d'une candidature se termine, une vérification
  est créée ; une candidature décidée n'est pas reclassée ; aucune `Decision` n'est créée.
- **CA21** — La fiche affiche, par pièce, le statut de lecture, la confiance, les données extraites
  et extraits, et les écarts déclaré ↔ pièce ; les sources de l'éligibilité nomment les pièces.
- **CA22** — Le fragment d'état ne contient aucune donnée personnelle, n'écrit aucune entrée de
  consultation, et se rafraîchit tant qu'une lecture est en attente.
- **CA23** — Les schémas n'ont aucun champ sexe, âge, date de naissance, photo, situation
  familiale, nationalité, région ou adresse ; les prompts interdisent ces informations.
- **CA24** — `extractions_de`, `profil_extrait` et `ecarts_declare_pieces` renvoient les données
  courantes sans appel IA ni écriture.
- **CA25** — La section est traduisible (catalogue `ar` à jour) et n'utilise que des propriétés
  logiques (RTL).

- **CA26** — Dossier combiné PDF (CV p. 1, diplôme p. 2, attestation p. 3, relevé p. 4) : le texte
  envoyé porte un repère par page ; `documents_de` renvoie quatre segments avec leurs pages ; les
  sources de la vérification citent les pages (le segment « autre » n'est pas utilisé) ; la fiche
  affiche chaque segment (« Diplôme · page 2 ») et « Pièce n° N p. 2 (Diplôme) ».
- **CA27** — Segment hors des pages du document ou bloc incohérent avec son type : échec
  « Réponse de l'IA invalide », aucune donnée.
- **CA28** — PDF mêlant pages texte et page numérisée : sans vision, lecture texte et pages
  numérisées signalées non lues ; avec vision permise, tout le PDF part en vision.
- **CA29** — Déclaré sans expérience (cas du site) : attestation lue montrant l'expérience
  exigée → critère « éligible » (`source = pieces`) ; expérience insuffisante ou confiance faible
  → « à vérifier » ; jamais « non éligible ».
- **CA30** — Déclaré sans diplôme, diplôme lu de niveau insuffisant → « à vérifier ».
- **CA31** — Formats : DOCX lu localement en texte (méthode « Word ») ; DOCX dont la taille
  décompressée est excessive refusé ; TIFF multipage converti en PNG pour la vision ; ZIP, RAR,
  7z, DOC, HEIC, inconnu → « Format non lu automatiquement » avec le format détecté, sans appel ni
  décompression, visible sur la fiche, y compris avec une extension trompeuse.
- **CA32** — Une sortie simulée contenant `"date_naissance": "1990-03-14"` et `"civilite": "Mme"`
  est rejetée ; `AppelIA.erreur` ne contient que l'emplacement et le type des erreurs (aucune de
  ces valeurs) ; une erreur HTTP ou inattendue n'y laisse que son statut ou son type.
- **CA33** — Un transport qui répond avec un autre modèle (repli) : `AppelIA.modele`,
  `Extraction.modele` et le journal portent ce modèle ; `modele_demande` et `repli` sont tracés ;
  le transport réel lit `response.model` et détecte le repli (`fallback`, `fallback_message`).
- **CA34** — Chaque `AppelIA` d'une lecture est rattaché à la pièce et à la candidature ; il est
  supprimé avec la pièce ou la candidature ; l'administration est en lecture seule (POST refusé)
  et chaque consultation y est journalisée.
- **CA35** — Deux exécutions de la même tâche (dont une pendant la lecture) : un seul appel IA ;
  une lecture close pendant l'appel n'est jamais repassée « terminée » ; une lecture « en cours »
  n'est pas remise en file.
- **CA36** — TIFF compressé de 9000 × 9000 pixels : « ignorée » (dimensions excessives), aucune
  conversion, aucun appel ; un `DecompressionBombWarning` est traité comme une erreur.
- **CA37** — Balises `<document>` / `</document>` (et variantes) du texte neutralisées ; un
  extrait cité absent du texte envoyé est enregistré « non sourcé » et le critère concerné passe
  « à vérifier » (raison et mention sur la fiche).
- **CA38** — Injection : le document demande une expérience inventée et l'IA renvoie une période
  absente du document → le critère expérience n'est jamais « éligible ».
- **CA39** — Expérience établie sur le seul CV : verdict conservé avec la mention « déclaratif
  (CV seul) » (défaut, `eligible`) ; « à vérifier » avec la mention si
  `ELIGIBILITE_EXPERIENCE_CV_SEUL=a_verifier` ;
  plus de mention dès qu'une attestation est lue ; valeur invalide du réglage refusée au
  démarrage.
- **CA40** — Dossier combiné : découpage vide ou ne couvrant pas toutes les pages (hors pages
  signalées non lues) → échec « Réponse de l'IA invalide » listant les pages non classées.
- **CA41** — PDF texte de plus de `AI_PDF_MAX_PAGES` pages : « ignorée » avant toute extraction
  de texte, aucun appel.

## Cas limites et erreurs

- Pièce sans `storage_key` valide pour la source → « introuvable ».
- Réponse de l'IA tronquée (`max_tokens`) ou sans contenu exploitable → échec « Réponse de l'IA
  invalide ».
- Erreur réseau, délai, quota (429), erreur serveur : le SDK réessaie (3 fois) ; au-delà, échec
  « IA momentanément indisponible » ; « Relire » permet de recommencer.
- Clé invalide (401) → échec « IA non configurée ou clé refusée ».
- Date au format inattendu (« 2019 », « mars 2019 ») : le prompt demande `AAAA-MM-JJ` ; toute
  valeur non ISO est traitée comme manquante par le code (→ « à vérifier » si elle compte).
- Pièce lue puis supprimée à la source : l'extraction reste tant que la pièce existe dans l'app ;
  suppression en cascade avec la pièce (purge KAN-31).
- Plusieurs CV ou diplômes : tous sont lus et cumulés.
- Deux tâches qui terminent en même temps la dernière lecture d'une candidature : la relance est
  faite sous verrou de la candidature ; au pire deux vérifications identiques.
- Même tâche livrée deux fois : la seconde ne réserve rien (lecture déjà « en cours » ou close)
  et se termine sans appel (règle 12).
- Utilisateur non connecté sur le bouton « Lire les pièces » : redirection vers la connexion
  (jamais de 403 ni de mise en file).

## Traçabilité et conformité

- **Journal d'audit** : lancement (`ai_call`, candidature, mode, identifiants des pièces) ; chaque
  lecture (`ai_call` sur l'extraction : statut, méthode, code d'erreur, `appel_ia_id`) ;
  reclassement par le moteur (existant). Jamais de nom, CIN, email, téléphone ni nom de fichier
  dans les métadonnées. La fiche reste journalisée par `log_consultation` (KAN-14).
- **Traçabilité IA** : `AppelIA` pour chaque appel (règle 15) ; `Extraction` garde modèle,
  prompt, version, empreinte lue et lien vers l'appel ; prompts versionnés dans le dépôt.
- **Pseudonymisation** (`AI_PSEUDONYMIZE`, activée par défaut) : texte envoyé sans nom, prénom,
  CIN, téléphone ni email ; restauration côté serveur. La CIN est reconnue quelle que soit la
  casse ; la CIN, l'email, le téléphone et la date de naissance **connus du candidat** sont en
  outre masqués tels quels (`known_values`, sans tenir compte de la casse). Vision non
  pseudonymisable : autorisée par défaut depuis la décision du PO (règle 5, Q1) ; validation
  CNDP requise avant toute donnée réelle, sinon `AI_VISION_NON_PSEUDONYMISEE=false`.
  Avec `AI_VISION_NON_PSEUDONYMISEE=true`, un dossier combiné contenant une seule page
  numérisée part **en entier, en clair**, en vision (documenté dans `.env.example`).
- **Transfert hors du Maroc** : l'appel à l'API Claude reste soumis à la validation CNDP avant
  mise en production avec des données réelles (`CLAUDE.md` §6) ; seules des données fictives sont
  utilisées en développement et en test.
- **Humain dans la boucle** : l'IA extrait ; le code calcule ; un écart ou un doute donne « à
  vérifier » ; aucune décision automatique ; « non éligible » jamais sur la seule base de l'IA.
- **Explicabilité** : chaque donnée extraite est accompagnée de l'extrait cité ; chaque critère
  indique ses sources et les pièces utilisées.
- **Biais** : aucune donnée de sexe, âge, photo, situation familiale ou région extraite (règle 10).
- **Clé API** : lue dans `ANTHROPIC_API_KEY` (variable d'environnement, `.env` jamais commité).

## Hors périmètre

- Détection d'anomalies (doublons, pièces manquantes, incohérences de dates et de noms) : KAN-42.
- Score d'adéquation CV / fiche de poste, points forts, questions d'entretien : KAN-43.
- Score sur grille (cas d'usage n° 3).
- Lecture des candidatures spontanées et recherche dans le vivier (vague 2).
- Saisie manuelle ou correction des données extraites (méthode `manuelle` prévue dans le modèle).
- Décompression des archives et lecture des formats DOC et HEIC (Q9, Q10).
- Import du champ « Documents » et du CV du profil depuis le site réel (`DatabaseSource`,
  `ApiSource`, Q11).
- Lecture en lot depuis la liste des candidatures (possible ensuite via KAN-15).
- OCR local (Tesseract) pour pseudonymiser les scans avant envoi (Q1, piste vague 2).

## Questions ouvertes

- [x] **Q1 — Vision et pseudonymisation** : un scan ne peut pas être pseudonymisé. *Proposition
  par défaut* : vision désactivée quand `AI_PSEUDONYMIZE=true`, sauf
  `AI_VISION_NON_PSEUDONYMISEE=true` (à décider avec la validation CNDP) ; les scans non lus sont
  signalés « vérification humaine ». **Décision du PO (2026-12-15)** : vision non pseudonymisée
  autorisée par défaut (`AI_VISION_NON_PSEUDONYMISEE=true`). La validation CNDP du transfert hors
  du Maroc reste un préalable à toute donnée réelle (`CLAUDE.md` §6) ; sans elle, mettre `false`.
- [x] **Q2 — Règle de combinaison** : tout écart de verdict entre déclaré et pièces, ou toute
  confiance faible, donne « à vérifier » (y compris quand les pièces seraient plus favorables que
  le déclaré). *Proposition par défaut* retenue.
- [x] **Q3 — Candidatures spontanées** : *Proposition par défaut* : non lues dans cette story
  (finalité vivier, vague 2).
- [x] **Q4 — Seuil de confiance** : *Proposition par défaut* : 0,7 (`AI_CONFIANCE_MIN`),
  configurable.
- [x] **Q5 — Lecture automatique après synchronisation** : *Proposition par défaut* : oui
  (`AI_LECTURE_APRES_SYNC=true`), seulement pour les pièces nouvelles ou modifiées.
- [x] **Q6 — Relance automatique de l'éligibilité après lecture** : *Proposition par défaut* :
  oui, une fois par candidature quand ses lectures sont terminées (classement, pas décision).
- [x] **Q7 — Limites** : *Proposition par défaut* : 10 Mo par pièce, 20 pages par PDF en vision,
  60 000 caractères de texte, 5 Mo par image (limite API) ; au-delà : vérification humaine.
- [x] **Q9 — Archives (ZIP, RAR, 7z…) dans le champ « Documents »** : *Proposition par défaut* :
  ne jamais décompresser dans cette story (bombes de décompression, fichiers imbriqués, formats
  piégés) ; statut « Format non lu automatiquement », traitement humain ; anomalie par KAN-42.
  Une décompression contrôlée (taille, profondeur, nombre de fichiers) pourra faire l'objet d'une
  story dédiée.
- [x] **Q10 — DOC (Word 97-2003) et HEIC** : *Proposition par défaut* : non lus (pas de
  bibliothèque standard sûre sans dépendance système) ; DOCX lu localement avec `python-docx` ;
  TIFF converti avec Pillow.
- [x] **Q11 — Correspondance avec le site** : *Proposition par défaut* : le fichier « Documents »
  d'une candidature est importé en `Piece` de type « Dossier combiné » ; le fichier « CV » du
  profil, s'il est importé, en type « CV » (à câbler dans `DatabaseSource` / `ApiSource` quand
  l'accès sera ouvert). Les pièces « Autre » ne sont pas lues.
- [x] **Q12 — Éligible sur pièces seules** : quand le déclaré est muet (expérience datée absente
  du site), *Proposition par défaut* : « éligible » permis si les pièces le montrent avec une
  confiance suffisante ; « non éligible » jamais sans vérification humaine.
- [x] **Q13 — Tranche « niveau d'expérience » du profil** : *Proposition par défaut* : non
  utilisée par KAN-41 ; sa conversion en années et sa confrontation aux pièces relèvent de KAN-44.
- [x] **Q14 — Expérience sur le seul CV** : une expérience qui n'apparaît que dans le CV, sans
  attestation de travail, est déclarative. Options : `a_verifier` — critère « à vérifier » avec la
  mention « déclaratif (CV seul) » ; `eligible` — verdict conservé avec la mention (règle 22 ter).
  **Décision du PO (2026-12-15)** : `eligible` par défaut. L'IA ne décide toujours jamais seule
  d'une non-éligibilité ; la mention reste affichée pour la décision humaine.
- [x] **Q8 — Modèle** : *Proposition par défaut* : `AI_MODEL` (défaut `claude-opus-5-5`), effort
  `AI_EFFORT` (défaut `medium`), repli serveur en cas de refus (`AI_FALLBACKS=true`) ; un
  changement de modèle ne relance pas les lectures (« Relire » si besoin).

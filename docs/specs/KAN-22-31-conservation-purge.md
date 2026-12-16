# KAN-22 / KAN-31 — Conservation, purge, droits des personnes et anonymisation du journal

- **Tickets** : https://othmane-smyej.atlassian.net/browse/KAN-22 (conformité CNDP, loi 09-08)
  et https://othmane-smyej.atlassian.net/browse/KAN-31 (journal d'audit : anonymisation contrôlée)
- **Epic** : E8 — Sécurité, conformité et exploitation (à confirmer)
- **Statut** : validée — choix par défaut retenus par le PO (consigne : « prends les réponses
  recommandées par défaut, on avise après » ; voir « Questions ouvertes »)

## Contexte

L'application détient des données personnelles de candidats (identité, contacts, CIN, données
déclarées, textes extraits des pièces, verdicts, notes, décisions, anomalies, traces d'appels IA)
et un journal d'audit en ajout seul (trigger PostgreSQL de la migration `audit/0002`). La loi
09-08 impose une finalité limitée, une durée de conservation, un droit d'accès et un droit de
suppression ; `CLAUDE.md` (§6) demande une durée configurable avec purge automatique et la
préparation de la validation du transfert hors du Maroc.

Existant réutilisé :

- `apps.evaluation.notation.purger_notations(candidature_id)` (KAN-47) : seul point de
  suppression des corrections de note (`CorrectionNote` est en ajout seul, `PROTECT`) ;
- `DetailsSpontanee.message` (KAN-40, règle 11) : message libre à supprimer avec la spontanée,
  jamais recopié dans une trace ;
- `AppelIA.piece` / `AppelIA.candidature` en `CASCADE` (KAN-41) ;
- journal des consultations (KAN-14) : libellés sans nom (`Candidature #42`), identifiants
  internes dans `metadata` ; terme de recherche nominatif conservé (KAN-10, Q4 ; KAN-14, Q12) ;
- `apps/accounts/management/operateur.py` (KAN-18) : `--acteur` administrateur actif ;
- ré-authentification récente d'allauth, comme la réinitialisation TOTP (KAN-18) ;
- pseudonymisation `ai/pseudonymize.py` (`AI_PSEUDONYMIZE`) ;
- synchronisation `integrations/site_source/sync.py` (toutes sources : fixture, base, API).

## User story

En tant qu'administrateur de Mafoa, je veux que les données des candidats soient supprimées
automatiquement à l'échéance de leur durée de conservation, pouvoir répondre à une demande
d'accès ou de suppression d'un candidat, et que les données personnelles du journal d'audit
soient anonymisées après un délai, afin de respecter la loi 09-08 sans perdre la traçabilité
des actions.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | écran « Droits des personnes » (recherche, fiche, export, suppression) ; commande `purger_donnees_personnelles` (`--acteur`) |
| direction | refusé : 403 journalisée (`access_denied`), aucun lien de navigation |
| non connecté | redirection vers la connexion |
| système | tâche Celery Beat quotidienne (acteur « purge automatique ») |

## Règles métier

### A. Durées de conservation (KAN-22)

1. Durées configurables, en jours, par variables d'environnement : `CONSERVATION_CANDIDATS_JOURS`
   (730), `CONSERVATION_AUDIT_PII_JOURS` (730), `DELAI_RECOURS_JOURS` (60). Un contrôle système
   refuse au démarrage une durée non entière, `< 1` (conservation) ou `< 0` (recours).
2. **Fin d'activité** d'une candidature : la plus récente des dates suivantes — dépôt, dernière
   décision humaine, clôture de la cible (poste de concours : date et heure limites en UTC+1
   fixe, KAN-46 ; offre : date limite à 23:59:59), dernière mise à jour du profil à la source
   (spontanée, `mise_a_jour_source_le`).
3. Sans date de clôture connue, un concours **non terminé** et une offre **ouverte** sont « en
   cours » : la candidature n'est jamais purgée (compteur `date_cloture_inconnue`). Un concours
   « Terminé » sans date utilise sa date de dernière modification ; une offre fermée ou pourvue
   sans date limite, la sienne.
4. Une candidature est purgeable quand `fin d'activité + CONSERVATION_CANDIDATS_JOURS` est
   dépassée et, pour un concours, quand `clôture + DELAI_RECOURS_JOURS` l'est aussi (on ne purge
   jamais un concours dans son délai de recours, même si la conservation est plus courte).
5. Une candidature sans décision et une candidature spontanée suivent la même règle.
6. Un candidat est supprimé quand **toutes** ses candidatures sont purgées ; un candidat sans
   aucune candidature (compte importé sans dépôt) l'est quand son import date de plus que la
   durée de conservation. Un candidat qui garde une candidature récente est conservé (seules ses
   anciennes candidatures sont purgées).
7. Une candidature dont une lecture, une notation ou une analyse IA est en file ou en cours est
   reportée au passage suivant (compteur `traitement_en_cours`).
8. `RETENTION_CANDIDATURE_SPONTANEE_MOIS` (KAN-39) reste l'indicateur d'affichage « conservation
   dépassée » de la liste des spontanées ; la purge effective applique la règle 4.

### B. Purge (KAN-22)

9. Point d'entrée unique de suppression (`apps.conformite.purge.supprimer_dossiers`), partagé
   par la purge automatique et le droit de suppression, dans une transaction, dans l'ordre
   imposé par les `PROTECT` : notations (`purger_notations`), décisions humaines, traces d'appels
   IA (entrée pseudonymisée et sortie), analyses d'adéquation, anomalies, vérifications
   d'éligibilité, extractions (texte et données structurées), pièces, souhaits d'une spontanée
   (dont le message libre), candidatures, candidats.
10. Les fichiers restent dans Spaces (lecture seule) : la purge ne lit ni ne supprime jamais un
    fichier ; l'application ne supprime que ses références.
11. L'historique de l'administration Django (`LogEntry`, libellé nominatif) des candidats,
    candidatures et pièces supprimés est supprimé.
12. Les décisions humaines d'un candidat purgé sont supprimées avec lui ; le journal d'audit en
    garde la trace anonymisée (règle 28).
13. Commande `manage.py purger_donnees_personnelles` : `--simulation` (aucune écriture),
    `--acteur` (administrateur actif, obligatoire hors simulation), `--sans-journal` (purge seule).
    Elle enchaîne la purge puis l'anonymisation du journal (règle 26).
14. Tâche Celery Beat quotidienne `conformite.purge_quotidienne` (02:47, heure du Maroc) : purge
    puis anonymisation ; acteur « purge automatique » ; résultat Celery limité aux compteurs.
15. Simulation : même code, transaction **annulée** ; compteurs exacts ; aucune écriture
    conservée, aucune entrée de journal.
16. Chaque purge réelle écrit une entrée `purge_donnees` : compteurs par type d'objet, objets
    ignorés par motif, durées appliquées, date de référence, contexte d'exécution (utilisateur
    système, machine) ; aucune donnée personnelle, aucun identifiant du site.

### C. Liste d'exclusion de la synchronisation (KAN-22)

17. Une candidature ou un candidat purgés ou supprimés ne sont **jamais** réimportés par la
    synchronisation, quelle que soit la source (`FixtureSource`, `DatabaseSource`, `ApiSource`) :
    le contrôle est dans `sync_from_source`, commun à toutes.
18. La liste (`ExclusionSynchronisation`) ne contient qu'un HMAC-SHA256 de `type:identifiant
    site`, clé `CONSERVATION_EXCLUSION_CLE` ou, à défaut, clé dérivée de `SECRET_KEY` (domaine
    séparé). Jamais d'identifiant en clair.
19. La synchronisation ignore les objets exclus et les compte (`exclusions` du rapport et de
    l'entrée `sync` : `candidats`, `candidatures`, `candidatures_candidat_exclu`, `levees`) ; les
    pièces d'une candidature exclue sont ignorées (`pieces_ignorees`).
20. Une **nouvelle** candidature (identifiant jamais importé) déposée **après** l'exclusion d'un
    candidat lève l'exclusion du candidat (nouvelle démarche de la personne) : le candidat est
    réimporté avec cette seule candidature. Les candidatures exclues le restent.

### D. Droit d'accès (KAN-22)

21. Écran « Droits des personnes » (`/conformite/droits/`, admin) : recherche par nom (sans
    accents ni casse), email, téléphone, CIN ou numéro de candidat, 2 caractères minimum, 50
    résultats au plus. La consultation est journalisée (`view`, `vue = droits_recherche`) avec le
    nombre de résultats, **sans le terme recherché**.
22. Fiche du candidat (`vue = droits_candidat`, `candidat_id`) : identité, candidatures, raisons
    de refus d'une suppression immédiate, formulaires d'export et de suppression.
23. Export JSON (`POST`, case de confirmation, ré-authentification récente) : identité (tous les
    champs détenus), candidatures et données déclarées, souhaits (dont le message libre), pièces
    (références, empreintes), extractions, vérifications d'éligibilité, notations, notes et
    corrections, analyses d'adéquation, anomalies, décisions, appels IA (texte envoyé, sortie),
    consultations et actions du journal concernant le dossier. Les auteurs internes sont désignés
    par leur rôle (« Mafoa (Direction) »), jamais par leur nom ou email.
24. L'export est journalisé (`droit_acces`) : `candidat_id`, format, version, compteurs.
    Le PDF n'est pas proposé (hors périmètre).

### E. Droit de suppression (KAN-22)

25. Suppression immédiate du candidat et de toutes ses données (règles 9 à 12), exclusion de la
    synchronisation (règle 17, motif `suppression`), anonymisation des entrées du journal liées
    (règle 28). `POST`, motif obligatoire (10 à 1 000 caractères), case de confirmation,
    ré-authentification récente.
26. Refus avec un message clair tant que : un poste de concours concerné n'est pas clos ou est
    dans son délai de recours (`delai_recours`) ; un concours concerné n'est pas « Terminé »
    (`concours_en_cours`, décisions en cours) ; une offre concernée est ouverte
    (`offre_en_cours`) ; une lecture, notation ou analyse IA est en cours (`traitement_en_cours`).
27. Forçage : case « Forcer » et motif renforcé (30 caractères minimum) ; possible pour les trois
    premiers motifs, jamais pour un traitement IA en cours (réessayer plus tard). Le forçage est
    journalisé (`force = true`, `blocages`, `motif_forcage`).
28. Entrée `droit_suppression` : `candidat_id` (interne, ne désigne plus personne), compteurs,
    `force`, `blocages`, motifs **masqués** (nom, email, téléphone et CIN du candidat, et tout
    email, téléphone ou CIN reconnu, remplacés par `[NOM_1]`, `[EMAIL_1]`… avec la
    pseudonymisation de `ai/`).

### F. Journal d'audit (KAN-31)

29. Le journal n'est **jamais** supprimé. Le trigger refuse toujours `DELETE`, et refuse tout
    `UPDATE` hors de la procédure d'anonymisation.
30. Procédure (`apps.audit.anonymisation`) : variable de session PostgreSQL
    `mafoa.audit_anonymisation = 'on'` posée par `set_config(..., true)` (locale à la transaction)
    et remise à `off` à la sortie ; le trigger n'accepte l'`UPDATE` que si cette variable est
    posée, `anonymise_le` renseignée, et l'identifiant, l'horodatage, l'acteur (`actor_id`,
    `actor_repr`), l'action, l'objet visé (`content_type`, `object_id`) et le navigateur sont
    inchangés. Seuls `metadata`, `before`, `after`, `object_repr`, `ip_address` et `anonymise_le`
    peuvent changer. Côté Django, `QuerySet.update/delete` et `save` restent refusés ; seule la
    méthode privée `_anonymiser` est utilisée par la procédure.
31. Anonymisation : toute valeur non vide d'une clé de l'inventaire (section suivante), à toute
    profondeur de `metadata`, `before` et `after`, devient « [anonymisé] » ; les adresses IP
    (colonne et clés `ip`) sont tronquées (/24 en IPv4, /48 en IPv6 ; illisible → vide ou
    « [anonymisé] ») ; le libellé d'un objet de dossier (candidat, candidature, pièce, souhaits,
    décision, anomalie, notation, vérification, extraction, analyse) devient « <Type> #<id> ».
32. Par ancienneté : entrées de plus de `CONSERVATION_AUDIT_PII_JOURS` non encore anonymisées,
    une fois par passage (tâche quotidienne, commande). Les entrées récentes sont intactes.
33. Par dossier : à la purge et à la suppression, les entrées liées au dossier (`candidat_id`,
    `candidature_id`, `piece_id` dans les métadonnées, ou objet visé) sont anonymisées
    immédiatement, quel que soit leur âge.
34. Chaque passage par ancienneté écrit une entrée `audit_anonymisation` (compteurs : examinées,
    anonymisées, valeurs remplacées, déjà anonymisées, limite) ; la purge et la suppression
    comptent les entrées anonymisées dans leur propre entrée. Simulation : aucune écriture.
35. L'écran du journal affiche « Anonymisée le » sur une entrée anonymisée.

### Inventaire des données personnelles du journal (KAN-31)

| Où | Contenu | Origine | Traitement |
|---|---|---|---|
| `metadata.recherche` (et `filtres`) | terme de recherche (nom, CIN…) | listes KAN-10, spontanées KAN-39, administration Django | « [anonymisé] » |
| `metadata.motif`, `motif_forcage`, `motif_resolution`, `after.motif` | texte libre | décisions (KAN-13/15), corrections de note (KAN-47), résolutions d'anomalie (KAN-42), acceptation d'empreinte (KAN-48), réinitialisation TOTP (KAN-18), forçage des disparitions (KAN-46), droit de suppression | « [anonymisé] » (y compris les motifs codés : perte acceptée) |
| `metadata.identifiant` | identifiant saisi à un échec de connexion | KAN-19 | « [anonymisé] » |
| `metadata.*.source_id` | identifiants du site (réidentifiables avec sa base) | synchronisation (`refusees_detail`, `absences_detail`, `dossier_modifie_source`…) | « [anonymisé] » |
| `before/after.donnees_declarees` | formation et expériences déclarées | KAN-46, règle 46 | « [anonymisé] » |
| `before/after` de l'administration | nom, prénom, email, téléphone, CIN, date de naissance, ville, région, sexe, clés normalisées, message et souhaits, nom et clé de fichier | KAN-40, règle 3 | « [anonymisé] » par clé |
| `object_repr` | libellé `str(objet)` nominatif (administration, anciennes entrées) | `log()` par défaut | « <Type> #<id> » pour un objet de dossier |
| `ip_address`, `metadata.filtres.ip` | adresse IP des salariés | toutes les requêtes | tronquée /24 ou /48 |
| `actor_repr`, `actor` | email du salarié auteur | toutes | **conservé** (traçabilité) |
| `user_agent` | navigateur | requêtes | **conservé** (Q6) |
| `metadata.utilisateur_systeme`, `machine` | compte système et machine d'une commande | commandes KAN-18, purge | conservé |
| identifiants internes (`candidature_id`, `candidat_id`, `piece_id`…) | numéros de l'application | KAN-14 | conservés (ne désignent plus personne après suppression) |

## Critères d'acceptation

- **CA1** — Étant donné une candidature de concours clos il y a 10 jours, quand la purge
  s'exécute à J+700, rien n'est supprimé ; à J+730, la candidature et le candidat le sont. Une
  décision plus récente repousse l'échéance ; une offre suit sa date limite et une spontanée sa
  dernière mise à jour à la source.
- **CA2** — Les durées viennent des variables d'environnement (défauts 730 / 730 / 60, présentes
  dans `.env.example`) ; une valeur invalide est refusée par le contrôle système.
- **CA3** — Un concours non terminé ou une offre ouverte sans date de clôture ne sont jamais
  purgés et sont comptés `date_cloture_inconnue` ; un concours terminé sans date est purgé
  d'après sa dernière modification.
- **CA4** — Avec une conservation plus courte que le délai de recours, une candidature de
  concours n'est purgée qu'après `clôture + DELAI_RECOURS_JOURS`.
- **CA5** — Un candidat est conservé tant qu'il garde une candidature non purgeable ; un candidat
  sans candidature est purgé après la durée de conservation.
- **CA6** — La purge supprime notations, notes, corrections, décisions, pièces, extractions,
  vérifications, anomalies, analyses, appels IA, souhaits et historique de l'administration ; les
  grilles restent ; aucun fichier n'est lu.
- **CA7** — Une candidature dont une lecture IA est en cours est reportée (`traitement_en_cours`).
- **CA8** — `--simulation` (service et commande) donne les mêmes compteurs que la purge réelle,
  sans aucune écriture ni entrée de journal.
- **CA9** — Hors simulation, la commande exige `--acteur` d'un administrateur actif (refus pour
  la direction) ; elle journalise `purge_donnees` (compteurs) et `audit_anonymisation`.
- **CA10** — La tâche `conformite.purge_quotidienne` est planifiée chaque jour dans
  `CELERY_BEAT_SCHEDULE`, s'exécute sous l'acteur « purge automatique » et ne renvoie que des
  compteurs.
- **CA11** — La liste d'exclusion ne contient que des HMAC (64 caractères hexadécimaux) ; la clé
  dédiée change l'empreinte ; l'ajout est idempotent.
- **CA12** — Après suppression ou purge d'un candidat importé, une synchronisation complète ou
  incrémentale ne réimporte ni le candidat ni ses candidatures ; le rapport et l'entrée `sync`
  comptent les objets ignorés, sans identifiant ni empreinte.
- **CA13** — Une nouvelle candidature déposée après l'exclusion lève l'exclusion du candidat ;
  ses anciennes candidatures restent exclues.
- **CA14** — Un admin trouve un candidat par nom, email, CIN ou téléphone ; la recherche est
  journalisée sans le terme ; la fiche est journalisée ; l'export exige confirmation et
  ré-authentification, contient toutes les données (dont le message libre, les extraits, les
  décisions, les appels IA et les consultations) et est journalisé `droit_acces` sans donnée
  personnelle ; les auteurs sont désignés par leur rôle.
- **CA15** — Direction : 403 journalisée sur les quatre URL, sans effet ; anonyme : redirection
  vers la connexion ; le lien de navigation n'apparaît qu'aux admins.
- **CA16** — La suppression (motif, confirmation, ré-authentification) supprime tout, ajoute les
  exclusions (motif `suppression`), journalise `droit_suppression` avec un motif masqué ;
  ensuite, le journal ne contient plus aucune donnée personnelle du candidat. Sans motif ou sans
  confirmation : 400, rien n'est supprimé.
- **CA17** — Pendant le délai de recours, ou si un concours n'est pas terminé ou une offre
  ouverte, la suppression est refusée avec un message clair ; le forçage sans motif renforcé est
  refusé ; avec, il est accepté et journalisé (`force`, `blocages`, motif masqué). Un traitement
  IA en cours n'est pas forçable.
- **CA18** — Le trigger refuse `UPDATE` et `DELETE` hors procédure (SQL direct) ; dans la
  procédure, `DELETE` et toute modification de l'action, de l'acteur, de l'objet, de
  l'horodatage ou du navigateur restent refusés, ainsi qu'un `UPDATE` sans `anonymise_le` ; la
  variable est remise à `off` après la procédure ; les protections Django sont inchangées.
- **CA19** — Une entrée plus ancienne que `CONSERVATION_AUDIT_PII_JOURS` voit ses valeurs
  personnelles remplacées, son IP tronquée et son libellé neutralisé, en gardant action, objet,
  horodatage, acteur et navigateur ; une entrée récente est intacte ; une entrée
  `audit_anonymisation` est écrite ; un second passage ne reprend pas les entrées déjà traitées ;
  la simulation n'écrit rien ; la durée est configurable.
- **CA20** — À la purge d'un dossier, les entrées du journal qui le concernent sont anonymisées
  immédiatement ; celles d'un autre dossier ne changent pas.
- **CA21** — Les entrées créées par la recherche, la fiche, la purge et l'anonymisation ne
  contiennent aucune donnée personnelle (nom, email, CIN, téléphone, message).
- **CA22** — Les migrations `audit/0007` et `conformite/0001` sont réversibles : au retour, la
  colonne et la table disparaissent et le trigger refuse inconditionnellement ; à l'aller, la
  procédure est rétablie.
- **CA23** — Le dossier `docs/conformite/transfert-hors-maroc.md` existe et liste les points à
  faire valider par la CNDP ou le DPO, marqués « à confirmer ».

## Cas limites et erreurs

- Candidature dont la cible n'a pas de date de clôture : jamais purgée automatiquement (règle 3) ;
  le droit de suppression reste possible (forçage si le concours n'est pas terminé).
- Doublon dont l'autre dossier est purgé : `Anomalie.candidature_liee` devient nulle (KAN-42).
- Purge interrompue (erreur) : transaction annulée, rien n'est supprimé, aucune entrée.
- Deux purges simultanées : verrou `select_for_update` sur les candidatures concernées.
- Clé `CONSERVATION_EXCLUSION_CLE` changée : les objets exclus seraient réimportés (documenté dans
  `.env.example`).
- Variable de session posée à la main en SQL : la procédure reste limitée aux colonnes
  anonymisables (règle 30) et l'`UPDATE` n'est pas journalisé ; c'est un accès d'administrateur
  de base de données, hors du périmètre applicatif (Q5).
- Recherche d'un candidat : un terme de moins de 2 caractères ne renvoie rien ; 50 résultats au
  plus.

## Traçabilité et conformité

- Journal : `purge_donnees`, `droit_acces`, `droit_suppression`, `audit_anonymisation`,
  consultations `droits_recherche` / `droits_candidat`, refus `access_denied` ; compteurs et
  identifiants internes uniquement ; motifs masqués.
- Données personnelles : l'export n'est accessible qu'aux admins, après ré-authentification ; le
  fichier JSON n'est pas conservé par l'application.
- IA : aucune. La pseudonymisation de `ai/` sert au masquage des motifs.
- Biais : aucun critère fondé sur le sexe, l'âge, la région, la photo ou la situation familiale.
- Transfert hors du Maroc : `docs/conformite/transfert-hors-maroc.md`.

## Hors périmètre

- Export PDF du droit d'accès ; envoi au candidat (fait par l'admin, hors application).
- Purge des fichiers sur Spaces (le site en est responsable).
- Droit de rectification (les données viennent du site, source de vérité).
- Tableau de bord des purges ; notification avant purge.

## Questions ouvertes

Toutes tranchées par défaut sur consigne du PO ; à confirmer.

- [x] **Q1 — Unité de purge** : *Défaut retenu* : par candidature (chaque candidature à son
  échéance), et le candidat quand il n'en reste aucune. *Alternative* : tout le candidat à
  l'échéance de sa dernière activité.
- [x] **Q2 — Cible sans date de clôture** : *Défaut retenu* : jamais purgée (comptée) ; un
  concours « Terminé » sans date utilise sa dernière modification.
- [x] **Q3 — Décision en cours** : *Défaut retenu* : concours non « Terminé » ou offre ouverte.
  *Conséquence* : un concours resté « Postulation terminée » bloque la suppression (forçable).
- [x] **Q4 — Exclusion d'un candidat** : *Défaut retenu* : levée par une nouvelle candidature
  postérieure ; les candidatures exclues (y compris un profil spontané `CP-…`) ne reviennent
  jamais, même si le profil est mis à jour sur le site.
- [x] **Q5 — Contournement du trigger** : *Défaut retenu* : variable de session `SET LOCAL`
  vérifiée par le trigger, limitée aux colonnes anonymisables. *Alternative* : fonction
  `SECURITY DEFINER` et rôle applicatif sans droit `UPDATE` (à prévoir avec l'hébergement).
- [x] **Q6 — Navigateur (`user_agent`)** : *Défaut retenu* : conservé. *Alternative* : effacé avec
  l'IP au-delà du délai.
- [x] **Q7 — Motifs codés** : *Défaut retenu* : toute clé `motif` est anonymisée, même un code
  technique (`doublon_poste`) : protection maximale, perte d'information acceptée.
- [x] **Q8 — Consultations dans l'export** : *Défaut retenu* : date, nature et rôle de l'auteur,
  jamais son nom.
- [x] **Q9 — Appels IA orphelins** (sans pièce ni candidature, antérieurs à KAN-41) : *Défaut
  retenu* : non traités par cette story (aucun lien au candidat) ; à purger par ancienneté si le
  PO le demande.
- [x] **Q10 — Indicateur des spontanées (KAN-39)** : *Défaut retenu* :
  `RETENTION_CANDIDATURE_SPONTANEE_MOIS` reste un indicateur d'affichage ; à aligner sur
  `CONSERVATION_CANDIDATS_JOURS` si le PO le souhaite.

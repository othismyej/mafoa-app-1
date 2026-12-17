# KAN-22 / KAN-31 — Conservation, purge, droits des personnes et anonymisation du journal

- **Tickets** : https://othmane-smyej.atlassian.net/browse/KAN-22 (conformité CNDP, loi 09-08)
  et https://othmane-smyej.atlassian.net/browse/KAN-31 (journal d'audit : anonymisation contrôlée)
- **Epic** : E8 — Sécurité, conformité et exploitation (à confirmer)
- **Statut** : validée — choix par défaut retenus par le PO (consigne : « prends les réponses
  recommandées par défaut, on avise après » ; voir « Questions ouvertes ») ; révisée après la
  relecture conformité défavorable (trigger d'effacement monotone, purge revalidée sous verrou
  et par lots, verrou commun avec la synchronisation, version de la clé HMAC, recherches et
  rapports de synchronisation anonymisés, appels IA orphelins, recherche en POST)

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
   - Il prend d'abord le **verrou consultatif commun** avec la synchronisation
     (`pg_advisory_xact_lock`, constante `VERROU_SYNC_SUPPRESSION` de
     `apps/conformite/verrous.py`), puis verrouille (`select_for_update`) les candidatures et
     les candidats visés.
   - Purge : il ne supprime **que** les candidatures sélectionnées (jamais une autre candidature
     du même candidat, même importée entre la sélection et la suppression) et **revalide** leur
     éligibilité à la purge sous ce verrou, dans la transaction (`conservation.purgeables`) ;
     une candidature devenue non purgeable est comptée `plus_purgeables_sous_verrou`.
   - Un candidat n'est supprimé que s'il ne lui reste aucune candidature après verrouillage.
   - Droit de suppression : toutes les candidatures du candidat, lues sous le verrou.
10. Les fichiers restent dans Spaces (lecture seule) : la purge ne lit ni ne supprime jamais un
    fichier ; l'application ne supprime que ses références.
11. L'historique de l'administration Django (`LogEntry`, libellé nominatif) des candidats,
    candidatures et pièces supprimés est supprimé, ainsi que leurs correspondances
    d'identifiants hérités (`IdentifiantHerite`, KAN-46). Le motif de résolution saisi sur
    l'anomalie d'un **autre** dossier liée à une candidature supprimée (doublon,
    `candidature_liee`) est masqué comme un motif de suppression (règle 28). Les autres textes
    libres d'autres dossiers ne sont pas parcourus (limite, CA16).
12. Les décisions humaines d'un candidat purgé sont supprimées avec lui ; le journal d'audit en
    garde la trace anonymisée (règle 28).
13. Commande `manage.py purger_donnees_personnelles` : `--simulation` (aucune écriture),
    `--acteur` (administrateur actif, obligatoire hors simulation), `--sans-journal` (purge seule).
    Elle enchaîne la purge puis l'anonymisation du journal (règle 26).
14. Tâche Celery Beat quotidienne `conformite.purge_quotidienne` (02:47, heure du Maroc) : purge
    puis anonymisation ; acteur « purge automatique » ; résultat Celery limité aux compteurs.
    **Le service Celery Beat est obligatoire en production** (sans lui, aucune purge ni
    anonymisation automatique : la durée de conservation ne serait pas respectée). Il est
    déclaré dans `docker-compose.yml` (développement) ; la configuration de production
    (`docker-compose.prod.yml`, KAN-23) doit le reprendre.
15. Lots : 200 candidatures au plus par transaction (`TAILLE_LOT_PURGE` ; un candidat n'est
    jamais coupé entre deux lots), puis les candidats sans candidature par lots de 200. Chaque
    lot écrit une entrée `purge_donnees` (`operation = purge_conservation_lot`, numéro du lot,
    nombre de lots, compteurs). Le dernier lot purge les traces d'appels IA **orphelines** (sans
    pièce ni candidature) plus anciennes que `CONSERVATION_CANDIDATS_JOURS` et écrit l'entrée
    récapitulative (`operation = purge_conservation`). Simulation : même code, **tous** les
    lots dans une seule transaction **annulée** ; compteurs exacts ; aucune écriture conservée,
    aucune entrée de journal.
16. L'entrée récapitulative `purge_donnees` contient : compteurs par type d'objet, appels IA
    orphelins, nombre de lots, objets ignorés par motif (dont `plus_purgeables_sous_verrou`),
    durées appliquées, date de référence, contexte d'exécution (utilisateur système, machine) ;
    aucune donnée personnelle, aucun identifiant du site.

### C. Liste d'exclusion de la synchronisation (KAN-22)

17. Une candidature ou un candidat purgés ou supprimés ne sont **jamais** réimportés par la
    synchronisation, quelle que soit la source (`FixtureSource`, `DatabaseSource`, `ApiSource`) :
    le contrôle est dans `sync_from_source`, commun à toutes.
18. La liste (`ExclusionSynchronisation`) ne contient qu'un HMAC-SHA256 de `type:identifiant
    site`. Jamais d'identifiant en clair.
    - **Clé** : `CONSERVATION_EXCLUSION_CLE`, **obligatoire en production** (32 octets minimum,
      refus au démarrage sinon, comme `MFA_ENCRYPTION_KEY`) ; en développement et en test
      seulement, clé dérivée de `SECRET_KEY` (domaine séparé) si elle est vide.
    - **Version de clé** : la première exclusion enregistre `VersionCleExclusion` (HMAC, par la
      clé, d'une constante : identifie la clé sans la révéler). Si la clé en service ne lui
      correspond plus, `exclure` et la synchronisation refusent de tourner avec un message
      clair (« Rétablir la clé d'origine »). La migration enregistre la version si des
      exclusions existent déjà.
    - **Rotation** : changer la clé (ou `SECRET_KEY` en développement, quand la clé dédiée est
      vide) sans autre précaution rend toutes les empreintes inopérantes ; le contrôle de
      version refuse alors la synchronisation. Les identifiants en clair n'étant pas conservés,
      la liste ne peut pas être recalculée : elle est **ré-enrobée**. Procédure (après une
      fuite de la clé, par exemple) : (1) ajouter l'ancienne clé en fin de
      `CONSERVATION_EXCLUSION_CLES_ENROBEES` (liste ordonnée, de la plus ancienne à la plus
      récente) et mettre la nouvelle dans `CONSERVATION_EXCLUSION_CLE` ; (2) lancer
      `manage.py reenrober_cle_exclusion --acteur <admin>` : chaque empreinte `e` devient
      `HMAC(nouvelle clé, e)`, la version de clé est mise à jour, sous le verrou de la
      synchronisation, et l'opération est journalisée ; (3) les nouvelles empreintes se
      calculent en chaîne (`HMAC(kn, … HMAC(k1, identifiant))`). Les anciennes clés restent
      nécessaires au calcul et se sauvegardent comme des secrets permanents ; une ancienne clé
      fuitée ne permet plus, seule, de tester un identifiant contre la liste.
19. La synchronisation ignore les objets exclus et les compte (`exclusions` du rapport et de
    l'entrée `sync` : `candidats`, `candidatures`, `candidatures_candidat_exclu`,
    `nouvelles_candidatures_en_attente`, `levees`, `levees_annulees`,
    `detectees_a_la_reverification`) ; les pièces d'une candidature exclue sont ignorées
    (`pieces_ignorees`).
20. Une **nouvelle** candidature (identifiant jamais importé) déposée **après** l'exclusion d'un
    candidat (nouvelle démarche de la personne) fait réimporter le candidat avec cette seule
    candidature ; l'exclusion du candidat n'est levée **qu'une fois la candidature
    effectivement créée** (sinon le candidat réimporté est retiré, `levees_annulees`). En
    synchronisation incrémentale, si le profil du candidat exclu n'est pas dans le lot, rien
    n'est importé et le cas est signalé (`nouvelles_candidatures_en_attente`) : la prochaine
    synchronisation complète le traite. Les candidatures exclues le restent.
20 bis. La synchronisation prend le verrou consultatif commun (règle 9) au début de sa
    transaction : elle ne s'entrelace jamais avec une purge ou une suppression. Les exclusions
    sont en outre **revérifiées en base** juste avant l'import de chaque candidat et de chaque
    nouvelle candidature (`detectees_a_la_reverification`).

### D. Droit d'accès (KAN-22)

21. Écran « Droits des personnes » (`/conformite/droits/`, admin) : recherche par nom (sans
    accents ni casse), email, téléphone, CIN ou numéro de candidat, 2 caractères minimum, 50
    résultats au plus. Formulaire en **POST** avec jeton CSRF : le terme n'apparaît jamais
    dans l'URL (historique, journaux du serveur et du mandataire, en-tête Referer) ; un `?q=`
    en GET est ignoré. La consultation est journalisée (`view`, `vue = droits_recherche`) avec le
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
26. Les blocages sont évalués **dans la transaction de suppression, sous le verrou commun**
    (aucune candidature ne peut être importée entre le contrôle et la suppression). Refus
    avec un message clair tant que : un poste de concours concerné n'est pas clos ou est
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

29. Le journal n'est **jamais** supprimé. Le trigger refuse toujours `DELETE` et `TRUNCATE`
    (trigger `BEFORE TRUNCATE`, migration `audit/0008` ; seule exception : une base de test
    Django, nommée `test_…`, que le lanceur de tests vide par `TRUNCATE`), et refuse tout
    `UPDATE` hors de la procédure d'anonymisation.
30. Procédure (`apps.audit.anonymisation`) : variable de session PostgreSQL
    `mafoa.audit_anonymisation = 'on'` posée par `set_config(..., true)` (locale à la
    transaction), remise à `off` à la sortie normale ; en cas d'erreur, aucune requête n'est
    envoyée (l'annulation rétablit la variable). Cette variable peut être posée par n'importe
    quelle session SQL : le trigger (migration `audit/0008`) n'admet donc, même variable posée,
    qu'un **effacement monotone** :
    - `metadata`, `before`, `after` : même structure (mêmes clés, mêmes longueurs de listes,
      mêmes types de conteneurs) ; chaque feuille modifiée vaut exactement `"[anonymisé]"` et
      se trouve **sous une clé de l'inventaire** (une clé ancêtre figure dans la liste figée
      dans la migration, fonction `audit_cles_effacables()` ; un test vérifie qu'elle est
      identique à l'inventaire Python) ; une feuille déjà effacée ne change plus (fonction
      `audit_jsonb_effacement_valide`). `decision`, `statut`, `candidature_id`, `force`… ne
      sont donc jamais effaçables ;
    - `ip_address` : inchangée, vidée, ou réseau /24 (IPv4) ou /48 (IPv6) de l'ancienne
      adresse, calculé par le trigger depuis l'ancienne valeur ;
    - `object_repr` : inchangé, ou **gabarit déterministe** `<modèle> #<identifiant>` : un nom
      de la liste figée dans la migration (`audit_modeles_libelle_neutre()` : candidat,
      candidature, piece…), une espace, `#`, l'ancien `object_id` (exemple :
      `candidature #42`), pour une entrée qui vise un objet. Le nom doit aussi être celui du
      type de contenu de l'entrée : une décision ne peut pas devenir « candidature #42 ».
      Renommer une ligne de `django_content_type` ne permet au mieux qu'un autre nom de la
      liste figée, jamais un libellé arbitraire ;
    - `anonymise_le` : si elle était vide, l'instant de la transaction (fenêtre d'une minute
      autour de `now()`), ou vide (effacement partiel d'un rapport de synchronisation, règle
      33) ; sinon inchangée ;
    - `anonymise_version` (version de l'inventaire appliquée) : ne peut que croître, sans
      dépasser la version courante figée dans la migration (une entrée ne peut pas être
      soustraite aux passages futurs), et seulement sur une entrée datée par `anonymise_le` ;
    - identifiant, horodatage, acteur (`actor_id`, `actor_repr`), action, objet visé
      (`content_type`, `object_id`), navigateur : immuables.
    Côté Django, `QuerySet.update/delete` et `save` restent refusés ; seule la méthode privée
    `_anonymiser` est utilisée par la procédure. **Contrôle** : à chaque nouvelle connexion,
    l'application refuse de fonctionner si la variable arrive déjà à `on` (rôle, base,
    `postgresql.conf`, `PGOPTIONS`) ; le contrôle système `conformite.E010`
    (`manage.py check --database default`, `migrate`) refuse aussi tout réglage de la variable
    au niveau d'un rôle ou d'une base (`ALTER ROLE / DATABASE ... SET`). La cible de
    production est décrite dans « Prérequis de production ».
    **Limite** : ces règles ne valent que contre le code applicatif et les requêtes SQL
    ordinaires. Tant que le rôle applicatif est **propriétaire** de la table, il peut
    supprimer ou désactiver le trigger (`DROP` / `ALTER TABLE ... DISABLE TRIGGER`) ou
    remplacer ses fonctions (`CREATE OR REPLACE FUNCTION`) : d'où le prérequis « le rôle
    applicatif n'est propriétaire d'aucune table ».
31. Anonymisation : toute feuille non vide sous une clé de l'inventaire (section suivante), à
    toute profondeur de `metadata`, `before` et `after`, devient « [anonymisé] » (structure
    conservée) ; dans le JSON, les clés d'adresse IP (`ip`, `ip_address`, `adresse_ip`) sont
    effacées de même ; la colonne `ip_address` est tronquée (/24 en IPv4, /48 en IPv6 ;
    illisible → vide) ; le libellé d'un objet de dossier (candidat, candidature, pièce,
    souhaits, décision, anomalie, notation, vérification, extraction, analyse) prend le
    gabarit de la règle 30.
32. Par ancienneté : entrées de plus de `CONSERVATION_AUDIT_PII_JOURS` non anonymisées, ou
    anonymisées avec une version antérieure de l'inventaire (`anonymise_version` <
    `VERSION_INVENTAIRE`, actuellement 2), ou seulement effacées en partie (`anonymise_le`
    vide) ; une fois par passage (tâche quotidienne, commande), **par lots** de 500 entrées,
    chacun dans sa propre transaction. Ajouter une clé à l'inventaire impose d'incrémenter
    `VERSION_INVENTAIRE` (et la liste figée, par une nouvelle migration) : les entrées déjà
    traitées sont alors reprises. Les entrées récentes sont intactes.
33. Par dossier : à la purge et à la suppression, sont anonymisées immédiatement, quel que soit
    leur âge :
    - les entrées liées au dossier (`candidat_id`, `candidature_id`, `piece_id` dans les
      métadonnées, ou objet visé) ;
    - dans les rapports de synchronisation (`sync`) qui citent un identifiant du site du
      candidat, de ses candidatures ou de ses pièces (listes `*_detail`), **seuls ces
      identifiants** sont remplacés par « [anonymisé] » : les éléments des autres candidats
      (identifiants, motifs) et le reste du rapport sont intacts jusqu'au passage par
      ancienneté (`rapports_sync_cites_effaces` dans l'entrée de la suppression) ;
    - pour un candidat supprimé, les entrées dont le terme de recherche
      (`metadata.recherche`) correspond à son identité, le terme comptant au moins 3 lettres
      ou chiffres : **tout son nom normalisé** contenu dans le terme (un mot isolé ne suffit
      pas), son email (complet, ou partiel s'il contient `@`), son téléphone (6 chiffres au
      moins) ou sa CIN (4 caractères au moins, fragment admis). La recherche d'un homonyme
      complet est aussi effacée.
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
| `metadata.*.source_id` | identifiants du site (réidentifiables avec sa base) | synchronisation (`refusees_detail`, `conflits_type_detail`, `objets_refuses_detail`, `absences_detail`, `dossier_modifie_source`…) | « [anonymisé] » |
| `metadata.souhaits_ignores_detail`, `metadata.pieces_trop_volumineuses_detail` | listes d'identifiants du site en clair | synchronisation (KAN-39, KAN-36) | chaque élément « [anonymisé] » |
| autres `*_detail` de la synchronisation (`empreintes_differentes_detail`, `cv_remplaces_detail`, `dossiers_modifies_source_detail`, `disparitions_detail`) | identifiants internes ou compteurs | synchronisation | conservés ; un test d'inventaire échoue si une nouvelle clé `*_detail` n'est pas classée |
| `before/after.donnees_declarees` | formation et expériences déclarées | KAN-46, règle 46 | « [anonymisé] » |
| `before/after` de l'administration | nom, prénom, email, téléphone, CIN, date de naissance, ville, région, sexe, clés normalisées, message et souhaits, nom et clé de fichier | KAN-40, règle 3 | « [anonymisé] » par clé |
| `object_repr` | libellé `str(objet)` nominatif (administration, anciennes entrées) | `log()` par défaut | gabarit `<modèle> #<id>` pour un objet de dossier |
| `ip_address` | adresse IP des salariés | toutes les requêtes | tronquée /24 ou /48 |
| `metadata.filtres.ip` (et toute clé `ip`) | adresse IP saisie comme filtre | journal (KAN-14) | « [anonymisé] » |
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
  la direction) ; elle journalise `purge_donnees` (une entrée par lot et une entrée
  récapitulative, compteurs) et `audit_anonymisation`.
- **CA10** — La tâche `conformite.purge_quotidienne` est planifiée chaque jour dans
  `CELERY_BEAT_SCHEDULE`, s'exécute sous l'acteur « purge automatique » et ne renvoie que des
  compteurs.
- **CA11** — La liste d'exclusion ne contient que des HMAC (64 caractères hexadécimaux) ; l'ajout
  est idempotent ; la version de la clé est enregistrée à la première exclusion ; une autre clé
  donne d'autres empreintes et est refusée tant que la liste existe.
- **CA12** — Après suppression ou purge d'un candidat importé, une synchronisation complète ou
  incrémentale ne réimporte ni le candidat ni ses candidatures ; le rapport et l'entrée `sync`
  comptent les objets ignorés, sans identifiant ni empreinte.
- **CA13** — Une nouvelle candidature déposée après l'exclusion lève l'exclusion du candidat ;
  ses anciennes candidatures restent exclues.
- **CA14** — Un admin trouve un candidat par nom, email, CIN ou téléphone ; la recherche passe en
  POST avec jeton CSRF (jamais le terme dans l'URL) et est journalisée sans le terme ; la fiche est journalisée ; l'export exige confirmation et
  ré-authentification, contient toutes les données (dont le message libre, les extraits, les
  décisions, les appels IA et les consultations) et est journalisé `droit_acces` sans donnée
  personnelle ; les auteurs sont désignés par leur rôle.
- **CA15** — Direction : 403 journalisée sur les URL (dont la recherche en GET et en POST), sans
  effet ; anonyme : redirection
  vers la connexion ; le lien de navigation n'apparaît qu'aux admins.
- **CA16** — La suppression (motif, confirmation, ré-authentification) supprime tout, ajoute les
  exclusions (motif `suppression`), journalise `droit_suppression` avec un motif masqué ;
  ensuite, les entrées du journal liées au dossier, les rapports de synchronisation citant ses
  identifiants du site et les recherches dont le terme correspond à son identité (règle 33)
  sont anonymisés. Sans motif ou sans confirmation : 400, rien n'est supprimé.
  **Limite exacte** : restent en clair jusqu'à l'anonymisation par ancienneté
  (`CONSERVATION_AUDIT_PII_JOURS`) les termes de recherche partiels ou mal orthographiés
  (mot isolé ou fragment du nom, moins de 6 chiffres d'un téléphone, moins de 4 caractères
  d'une CIN, terme de moins de 3 lettres ou chiffres), le reste des rapports de
  synchronisation qui citaient la personne (seuls ses identifiants y sont effacés), les
  recherches saisies ailleurs que dans `metadata.recherche`, et les **textes libres d'autres
  entrées** qui nommeraient la personne (motif d'une décision ou d'une correction sur le
  dossier d'un autre candidat, par exemple) : ils ne sont pas rattachables de façon fiable au
  candidat supprimé.
- **CA17** — Pendant le délai de recours, ou si un concours n'est pas terminé ou une offre
  ouverte, la suppression est refusée avec un message clair ; le forçage sans motif renforcé est
  refusé ; avec, il est accepté et journalisé (`force`, `blocages`, motif masqué). Un traitement
  IA en cours n'est pas forçable.
- **CA18** — Le trigger refuse `UPDATE`, `DELETE` et `TRUNCATE` hors procédure (SQL direct) ;
  **même variable posée**, il refuse `DELETE`, toute modification de l'action, de l'acteur, de
  l'objet, de l'horodatage ou du navigateur, et toute réécriture qui n'est pas un effacement
  monotone : `metadata = '{"motif":"autre"}'`, `after` modifié, valeur non personnelle
  changée, clé ajoutée ou retirée, liste raccourcie, conteneur remplacé, ré-anonymisation
  d'une valeur déjà effacée, IP arbitraire ou mal tronquée, libellé arbitraire,
  `anonymise_le` ancienne, future ou modifiée une fois posée. L'effacement conforme est
  accepté ; la procédure applicative n'en produit pas d'autre. La variable est remise à `off`
  après la procédure ; en cas d'erreur, l'erreur d'origine n'est pas masquée. Le contrôle à la
  connexion et le contrôle système refusent la variable posée hors procédure. Les protections
  Django sont inchangées.
- **CA19** — Une entrée plus ancienne que `CONSERVATION_AUDIT_PII_JOURS` voit ses valeurs
  personnelles remplacées, la colonne IP tronquée (les IP du JSON effacées) et son libellé
  neutralisé, en gardant action, objet,
  horodatage, acteur et navigateur ; une entrée récente est intacte ; une entrée
  `audit_anonymisation` est écrite ; un second passage ne reprend pas les entrées déjà traitées ;
  la simulation n'écrit rien ; la durée est configurable.
- **CA20** — À la purge d'un dossier, les entrées du journal qui le concernent sont anonymisées
  immédiatement ; celles d'un autre dossier ne changent pas.
- **CA21** — Les entrées créées par la recherche, la fiche, la purge et l'anonymisation ne
  contiennent aucune donnée personnelle (nom, email, CIN, téléphone, message).
- **CA22** — Les migrations `audit/0007`, `audit/0008`, `conformite/0001` et `conformite/0002`
  sont réversibles : au retour, la colonne, les tables, la fonction d'effacement et le trigger
  `TRUNCATE` disparaissent et le trigger refuse inconditionnellement ; à l'aller, tout est
  rétabli.
- **CA23** — Le dossier `docs/conformite/transfert-hors-maroc.md` existe et liste les points à
  faire valider par la CNDP ou le DPO, marqués « à confirmer ».

- **CA24** (relecture, point 2) — Une candidature du même candidat importée entre la sélection
  et la suppression n'est ni supprimée ni exclue, et le candidat est conservé ; une candidature
  devenue non purgeable depuis la sélection est conservée et comptée.
- **CA25** (points 3 et 13) — La synchronisation et la suppression détiennent le verrou commun ;
  une exclusion enregistrée après le chargement de l'index est détectée juste avant l'import ;
  en incrémentale, la nouvelle candidature d'un candidat exclu dont le profil manque est
  signalée et rien n'est importé ; une exclusion n'est levée qu'après la création effective.
- **CA26** (point 4) — La synchronisation refuse de tourner si la clé ne correspond plus à la
  liste ; en production, une clé absente ou de moins de 32 octets est refusée au démarrage.
- **CA27** (points 5 et 6) — Après une suppression, les recherches visant la personne (nom,
  email, téléphone, CIN) et les rapports de synchronisation citant ses identifiants du site
  sont anonymisés ; les autres sont intacts. Toute clé `*_detail` de `sync.py` est classée
  (test d'inventaire), et un rapport anonymisé ne contient plus aucun identifiant du site.
- **CA28** (points 7, 8, 11 et 12) — Les appels IA orphelins de plus de la durée sont purgés ;
  la purge procède par lots journalisés suivis d'un récapitulatif (simulation globale) ; les
  `IdentifiantHerite` des objets purgés sont supprimés ; le motif de résolution d'une anomalie
  liée d'un autre dossier est masqué.
- **CA29** (contre-relecture) — Même variable posée, le trigger refuse : un libellé obtenu en
  renommant le type de contenu (`django_content_type`) ; l'effacement d'une valeur hors des
  clés de l'inventaire (`decision`, `statut`, `candidature_id`, `force`) ; la liste SQL des
  clés effaçables est identique à l'inventaire Python. La suppression n'efface dans un rapport
  de synchronisation que les identifiants de la personne ; le passage par ancienneté reprend
  les entrées d'une version antérieure de l'inventaire et procède par lots ; une recherche
  « Zineb » seule n'est pas effacée, « Zineb Testkan » l'est. Une clé d'exclusion de 32
  espaces est refusée en production ; une base dont le nom commence par `test_` est refusée
  en production (`conformite.E011`) ; le ré-enrobage conserve l'exclusion des dossiers après
  rotation de la clé.

## Cas limites et erreurs

- Candidature dont la cible n'a pas de date de clôture : jamais purgée automatiquement (règle 3) ;
  le droit de suppression reste possible (forçage si le concours n'est pas terminé).
- Doublon dont l'autre dossier est purgé : `Anomalie.candidature_liee` devient nulle (KAN-42).
- Purge interrompue (erreur) : transaction annulée, rien n'est supprimé, aucune entrée.
- Deux purges simultanées, ou purge et synchronisation : verrou consultatif commun, puis
  `select_for_update` sur les lignes concernées.
- Clé `CONSERVATION_EXCLUSION_CLE` changée : synchronisation refusée (règle 18).
- Variable de session posée à la main en SQL : seul un effacement monotone est accepté (règle
  30) ; l'`UPDATE` n'est pas journalisé (c'est un accès direct à la base, à fermer par la cible
  de production ci-dessous).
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

## Prérequis de production

Reprise dans la checklist « avant données réelles » de `docs/deploiement.md` (§11), qui fait
référence :

- [ ] **Journal d'audit, variante cible (KAN-31)** : la fonction d'anonymisation en
  `SECURITY DEFINER`, appartenant à un **rôle dédié** (propriétaire de la table du journal),
  est le seul chemin d'`UPDATE` ; `REVOKE UPDATE, DELETE, TRUNCATE ON audit_journalaudit FROM`
  le rôle applicatif ; la variable de session n'est plus alors qu'une défense en profondeur.
  À mettre en place avec l'hébergement (droits de création de rôle nécessaires) ; d'ici là,
  le trigger d'effacement monotone et le contrôle `conformite.E010` s'appliquent.
- [ ] **Le rôle applicatif n'est propriétaire d'aucune table** (ni du schéma) : les migrations
  tournent avec un rôle propriétaire distinct ; sinon le trigger du journal peut être supprimé,
  désactivé ou ses fonctions remplacées par le compte applicatif (règle 30, limite).
- [ ] Le nom de la base de production ne commence pas par `test_` (la dérogation au refus de
  `TRUNCATE` du journal ne vaut que pour les bases de test ; contrôle `conformite.E011`).
- [ ] `mafoa.audit_anonymisation` ne figure ni dans `postgresql.conf`, ni dans `PGOPTIONS`, ni
  dans un `ALTER ROLE / DATABASE ... SET` (`manage.py check --database default` sans erreur).
- [ ] `CONSERVATION_EXCLUSION_CLE` (32 octets minimum, espaces exclus) générée, sauvegardée
  comme un secret permanent ; en cas de fuite, rotation par ré-enrobage (règle 18) et
  sauvegarde des anciennes clés (`CONSERVATION_EXCLUSION_CLES_ENROBEES`).
- [ ] Service Celery Beat déployé (règle 14) et surveillé : une entrée `purge_donnees`
  récapitulative par jour.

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
- [x] **Q5 — Contournement du trigger** : *Défaut retenu (révisé après relecture)* : variable
  de session `SET LOCAL` vérifiée par le trigger, qui n'admet qu'un effacement monotone, et
  contrôles de la variable ; cible de production : fonction `SECURITY DEFINER` d'un rôle
  dédié et `REVOKE UPDATE` au rôle applicatif (« Prérequis de production »).
- [x] **Q6 — Navigateur (`user_agent`)** : *Défaut retenu* : conservé. *Alternative* : effacé avec
  l'IP au-delà du délai.
- [x] **Q7 — Motifs codés** : *Défaut retenu* : toute clé `motif` est anonymisée, même un code
  technique (`doublon_poste`) : protection maximale, perte d'information acceptée.
- [x] **Q8 — Consultations dans l'export** : *Défaut retenu* : date, nature et rôle de l'auteur,
  jamais son nom.
- [x] **Q9 — Appels IA orphelins** (sans pièce ni candidature, antérieurs à KAN-41) : *Défaut
  retenu (révisé après relecture)* : purgés par ancienneté (`created_at` plus ancien que
  `CONSERVATION_CANDIDATS_JOURS`), au dernier lot de la purge.
- [x] **Q10 — Indicateur des spontanées (KAN-39)** : *Défaut retenu* :
  `RETENTION_CANDIDATURE_SPONTANEE_MOIS` reste un indicateur d'affichage ; à aligner sur
  `CONSERVATION_CANDIDATS_JOURS` si le PO le souhaite.
- [ ] **Q11 — Durée de conservation des empreintes HMAC** : *Défaut retenu* : illimitée (une
  empreinte ne doit jamais expirer, sinon le dossier serait réimporté tant qu'il existe sur le
  site). *À confirmer* avec le DPO / la CNDP : une empreinte à clé secrète est une donnée
  pseudonymisée, pas anonyme.
- [ ] **Q12 — Correspondance des recherches** (règle 33) : *Défaut retenu* (après
  contre-relecture) : nom complet, email, téléphone ou CIN (homonymes complets effacés aussi ;
  mots isolés effacés seulement par ancienneté). *Alternative* : correspondance plus large
  (mot isolé), au risque d'effacer les recherches d'autres personnes.

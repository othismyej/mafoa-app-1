# KAN-26 + KAN-27 — `DatabaseSource` (lecture seule) et lecture des pièces dans Spaces

- **Tickets** : https://othmane-smyej.atlassian.net/browse/KAN-26 et
  https://othmane-smyej.atlassian.net/browse/KAN-27
- **Epic** : E7 — Intégration du site (à confirmer dans Jira)
- **Statut** : validée par défaut (réponses recommandées du PO), le 2026-12-29. Aucune validation
  DPO requise à ce stade : aucune donnée réelle n'est lue (base du site **simulée**) ; la
  checklist « avant données réelles » (`docs/deploiement.md` §11) reste un préalable à l'activation.

## Contexte

Le contrat de lecture de la base du site existe (`docs/site/database-source.md`, KAN-46 lot 3) :
vues `mafoa_ro`, colonnes lues, conversions, privilèges, vérification. `FixtureSource` et le
module `correspondance.py` portent déjà les conversions vers les DTO (`dto.py`) et `sync.py`
importe, journalise et marque les retraits. Il manquait l'implémentation de `DatabaseSource`, la
lecture réelle des pièces dans DigitalOcean Spaces et tout ce qui rend l'ouverture de l'accès
sûre et rapide.

L'accès réel n'est pas encore obtenu. La story livre donc tout **contre une base du site simulée**
(schéma Django relevé dans le code du site, `docs/site/modeles-code.md`, et données 100 %
fictives), pour que, le jour de l'accès, il ne reste que des variables d'environnement, la
comparaison avec le schéma réel et des ajustements (contrat, §5).

## User story

En tant qu'administrateur de Mafoa AI, je veux que l'application lise les concours, offres,
candidatures et pièces directement depuis la base et le stockage du site, **sans jamais pouvoir y
écrire**, afin d'avoir des dossiers à jour sans ressaisie ni copie de fichiers.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | lance `verifier_acces_site` et `sync_site` (serveur, ligne de commande) ; aucune vue nouvelle |
| direction | aucun changement (consulte les dossiers importés, visionneuse KAN-12) |
| non connecté / autre rôle | aucun accès : la base du site n'est jamais exposée au navigateur |

## Règles métier

1. **Lecture seule à quatre niveaux** : (a) rôle PostgreSQL limité à `SELECT` sur le seul schéma
   `mafoa_ro` (§4 du contrat) ; (b) session `-c default_transaction_read_only=on` imposée par
   `configuration_base_site` (avec `statement_timeout=60s`) ; (c) garde `refuser_hors_lecture`
   posée sur chaque connexion `site` (seuls `SELECT` et `WITH … SELECT` passent) ; (d) router :
   aucune écriture ni migration sur `site`. Avant sa première lecture, `DatabaseSource` vérifie
   la session (lecture seule effective, aucun attribut d'administration du rôle) et refuse sinon
   (`AccesSiteNonSur`).
2. **Alias `site` conditionnel** : déclaré seulement si `SITE_DATABASE_URL` est défini
   (`ATOMIC_REQUESTS` faux, `AUTOCOMMIT`, `CONN_MAX_AGE=0`, pas de migration de test). Sans lui,
   `get_source("database")` lève `ImproperlyConfigured`. PostgreSQL seulement.
3. **Choix d'implémentation : SQL brut paramétré** sur les vues `mafoa_ro`, plutôt que des modèles
   `inspectdb` non gérés. Raisons : (a) les vues sont le contrat, et le SQL écrit la même chose
   que le §2 du contrat (relecture et revue directes) ; (b) aucun modèle ne peut servir par
   erreur à `save()`, à l'admin ou à une migration ; (c) les agrégats (`DISTINCT`, `UNION`, `=
   ANY`) et l'incrémental s'expriment plus simplement ; (d) l'ouverture de l'accès ne demande pas
   de régénérer ni de relire des modèles. Les colonnes lues sont déclarées dans
   `database_source.COLONNES_LUES` (contrôlées par `verifier_acces_site`) ; toutes les valeurs
   passent en paramètres, jamais par concaténation. Lecture par lots de 1 000 lignes.
4. **Conversions partagées** avec `FixtureSource` (`correspondance.py`, `identifiants.py`,
   `referentiels.py`) : mêmes DTO, mêmes identifiants (`ET-`, `OP-`, `CB-`, `PC-`, `JO-`, `U-`,
   `CA-`, `JA-`, `CP-`, `RR-`, `RN-`), même périmètre des spontanées (règle 54), même nom de
   fichier affiché et même version de CV (règle 48). Texte riche CKEditor : balises retirées
   (listes en tirets). Statut d'une offre : « fermée » si inactive ou date limite passée (heure du
   site, UTC+1).
5. **Incrémental (`since`)** : concours par `updated_at` ; offres par `applied_at` **ou** profil
   du compte modifié (CV remplacé) ; spontanées toujours relues en entier (sous-listes sans
   horodatage) ; candidats = comptes dont le profil a changé, comptes ayant une candidature
   déposée ou modifiée depuis `since`, et comptes des spontanées. Les retraits ne sont vérifiés
   qu'à la synchronisation complète. Calcul de `since` et planification : KAN-28 (rattrapage),
   hors de cette story.
6. **Pièces dans Spaces (KAN-27)** : client `boto3` dédié ; seules `HeadObject` et `GetObject`
   sont appelées (droit `s3:GetObject`), jamais `ListBucket`, aucune URL signée, aucune écriture.
   Avant tout appel : `cle_objet_autorisee`, contrôlée sur la forme **NFC** de la clé (liste
   blanche de préfixes, refus de `..`, `//`, segment `.`, `profile_picture/`, `tmp/`) ; seuls
   sont refusés les caractères des catégories Unicode Cc, Cf, Cs, Co, Cn, Zl et Zp (les espaces
   Zs comme U+00A0 et U+202F sont admis) ; une clé NFD est acceptée et la clé d'origine,
   **inchangée**, sert à `HeadObject` et `GetObject`. Taille bornée par
   `min(max_bytes, SPACES_LECTURE_MAX_BYTES)` (taille annoncée, puis lecture du corps limitée à
   borne + 1 octet) ; délai total `min(timeout, SPACES_TIMEOUT)`, ou `SPACES_TIMEOUT` sans
   `timeout` ; **toute** lecture (visionneuse, relecture, IA, synchronisation) passe, pour
   chaque appel, par un client à une seule tentative dont le délai de lecture ne dépasse pas le
   temps restant (clients réutilisés par paliers de 0,5 s arrondis vers le bas) ; identifiant
   et clé secrète jamais affichés (`repr`) ; empreinte SHA-256 vérifiée si connue
   (`EmpreinteDivergente`) ; contenu en mémoire seulement, jamais écrit sur disque. Pièce du
   site dont la clé est refusée : non importée, comptée à part (`pieces_cle_refusee`, compteur
   seul dans le journal) et signalée par une anomalie `piece_emplacement_non_autorise`
   (« Pièce présente mais illisible (emplacement non autorisé) », gravité moyenne, une par
   pièce, sans clé, nom de fichier ni identifiant du site). Les messages d'erreur ne contiennent jamais la clé
   de l'objet (elle peut contenir une CIN dans les anciens chemins).
7. **Configuration par l'environnement** : `SITE_DATABASE_URL`, `SPACES_ENDPOINT_URL`,
   `SPACES_BUCKET`, `SPACES_REGION`, `SPACES_ACCESS_KEY_ID`, `SPACES_SECRET_ACCESS_KEY`,
   `SPACES_LECTURE_MAX_BYTES`, `SPACES_TIMEOUT`. `.env.example` les liste **vides** (aucun
   secret). `SITE_DATABASE_URL` n'est jamais un réglage Django (lue dans une variable locale :
   elle contient le mot de passe). Contrôle système `site_source.E005` : `SITE_SOURCE=database`
   sans alias `site` (`DATABASES["site"]` absent) ou sans `SPACES_*` ; `E006` : alias `site`
   sans lecture seule imposée ou avec `ATOMIC_REQUESTS`. Erreur de base pendant une
   synchronisation (commande ou tâche Celery) : message réduit au type de l'erreur.
8. **Vérification des privilèges** (`python manage.py verifier_acces_site`) : configuration,
   schéma `mafoa_ro` présent (écart explicite sinon), session et rôle en lecture seule, aucun
   attribut d'administration, aucun droit de création (base, `public`, `mafoa_ro`,
   `TEMPORARY`), droit `USAGE` sur `mafoa_ro`, aucune appartenance à un rôle, aucun droit hors
   de `SELECT` sur `mafoa_ro` sur les tables **ni sur les colonnes** (`has_any_column_privilege`
   : `SELECT`, `INSERT`, `UPDATE`, `REFERENCES`), aucune séquence utilisable (`USAGE`,
   `UPDATE`), aucune fonction `SECURITY DEFINER` exécutable hors de `pg_catalog` et
   `information_schema` (`mafoa_ro` compris), vues aux colonnes **exactement** égales à
   `COLONNES_LUES` et aucune vue ni table non lue dans `mafoa_ro`, `security_barrier=true` (lu
   dans `pg_class.reloptions`) sur les vues filtrées (`VUES_SECURITY_BARRIER`), aucune colonne sensible, clés effectivement présentes dans
   `profile_snapshot` (échantillon de 500 par vue, sous-listes comprises) toutes dans la liste
   blanche `CLES_SNAPSHOT`, et **tentatives d'écriture réelles** (même après `SET TRANSACTION
   READ WRITE`), chacune dans une transaction annulée : toutes doivent échouer. Tout écart fait
   échouer la commande. Seul l'alias `site` est accepté (`--database` autre : refus). Le résultat est journalisé dans l'audit (action
   `verification_acces_site`, acteur système, codes des contrôles conformes et en écart, type
   d'erreur de connexion ; jamais le détail : noms d'objets, réglages, messages du pilote).
9. **Base du site simulée** (`integrations/site_source/simulation/`) : `schema_site.sql` (tables
   du site aux noms Django), `donnees_fictives.sql` (cas piégés : compte désactivé, profil sans
   CV, nom vide, CV `.docx`, formulaire simplifié, poste sans document, offre anonyme, concours
   à plusieurs postes, publication non publiée, anciens chemins avec CIN fictive),
   `vues_lecture.sql` : **le même texte** que le bloc SQL du §4 du contrat (un test l'impose).
   `python manage.py simuler_base_site` la crée en local (refusé en production) ; noms imposés
   (base : `mafoa_site_simule…` ou `test_site_simule…` ; rôle : `mafoa_lecture_simule…` ou
   `mafoa_lecture_t…`), jamais une base déclarée dans `DATABASES` ni le rôle courant (la
   commande supprime puis recrée).
10. **Garde SQL et session** : la garde refuse aussi les fonctions qui changent l'état de la
    session ou du serveur ou sortent de la base (`set_config`, `pg_terminate_backend`,
    `pg_cancel_backend`, `lo_*`, `dblink*`, verrous consultatifs, `nextval`/`setval`…) ;
    `DatabaseSource` contrôle la session avant la première requête de **chaque** connexion. Les
    vues filtrées sur des données personnelles sont `WITH (security_barrier)`. Aucune requête
    `SELECT *` : les colonnes lues sont générées depuis `COLONNES_LUES`.
11. **Jamais d'écriture dans la base du site**, aucune donnée réelle dans le dépôt.

## Critères d'acceptation

- **CA1** — Le bloc SQL du §4 du contrat est identique au caractère près à `vues_lecture.sql` ;
  chaque vue lue par `DatabaseSource` est créée par ce script et inversement ; les colonnes de
  chaque vue sont exactement `COLONNES_LUES` ; aucun `SELECT *` ; vues filtrées en
  `security_barrier`.
- **CA2** — Les données simulées sont fictives : e-mails `@exemple.test`, CIN `ZZ…`, téléphones
  `0600…`, noms contenant « Fictif ».
- **CA3** — Aucune colonne sensible (sexe, adresse, région, LinkedIn, salaire, photo) n'est
  exposée par les vues ; aucune CIN (ni e-mail, ni identité) dans les snapshots de candidature,
  dont les clés sont toutes dans la liste blanche ; CIN et date de naissance ne figurent que dans
  `mafoa_ro.profils`.
- **CA4** — `configuration_base_site` impose `default_transaction_read_only=on`, garde les options
  de l'URL, désactive `ATOMIC_REQUESTS` et les connexions persistantes, refuse un moteur autre que
  PostgreSQL.
- **CA5** — Sans `SITE_DATABASE_URL`, l'alias `site` n'existe pas et `get_source("database")`
  lève `ImproperlyConfigured` en citant la variable.
- **CA6** — Avec `SITE_DATABASE_URL`, l'alias est déclaré en lecture seule ; l'URL n'est
  jamais un réglage Django.
- **CA7** — Les contrôles système `E005` et `E006` signalent une configuration incomplète ou non
  sûre ; `E005` se fonde sur la présence de `DATABASES["site"]`.
- **CA8** — `get_source("database")` lit la base configurée ; la garde est posée sur la connexion.
- **CA9** — Les DTO produits respectent les conversions du contrat (texte riche, étapes, types de
  diplôme, offre anonyme, publications, nom complet jamais découpé, e-mail du profil, périmètre
  des spontanées, clés et versions de pièces, identifiants dont comptes désactivés).
- **CA10** — `since` limite les concours, offres, candidats et pièces aux changements, les
  spontanées étant toujours relues.
- **CA11** — Un CV remplacé fait relire la candidature à l'offre, sa nouvelle version de CV et le
  compte.
- **CA12** — Un concours sans établissement est rattaché à l'organisation publique
  « Établissement non renseigné ».
- **CA13** — Toute écriture est refusée par la garde avant la base ; sur la connexion brute, la
  base la refuse (lecture seule, puis droits) ; `SAVEPOINT` est refusé.
- **CA14** — Une connexion par un rôle trop privilégié ne lit rien (`AccesSiteNonSur`).
- **CA15** — Le router interdit toute migration sur `site`.
- **CA16** — `verifier_acces_site` est conforme sur le rôle simulé ; le résultat est journalisé
  (codes seulement).
- **CA17** — Avec un rôle qui peut écrire (droit `INSERT`, `TEMPORARY`, sans lecture seule par
  défaut), un droit sur **une seule colonne**, une séquence utilisable, une fonction `SECURITY
  DEFINER` exécutable (y compris dans `mafoa_ro`), une vue à colonne non lue, une vue non lue,
  une vue filtrée sans `security_barrier`, un snapshot à clé hors liste blanche ou un schéma
  `mafoa_ro` absent, la commande échoue et liste les écarts ; sans alias ou base
  injoignable, elle échoue ; un alias autre que `site` est refusé ; le journal ne contient ni
  détail ni message du pilote.
- **CA18** — Une lecture autorisée n'appelle que `HeadObject` et `GetObject` ; le code ne contient
  ni liste, ni écriture, ni URL signée, ni écriture disque.
- **CA19** — Préfixes refusés, `..`, `//`, segment `.`, caractère des catégories Cc, Cf, Cs, Co,
  Cn, Zl ou Zp, clé vide : `CleNonAutorisee` sans aucun appel réseau. Clé NFD, espaces
  U+00A0 et U+202F : acceptés ; la clé NFD est lue telle quelle.
- **CA20** — Taille annoncée trop grande, plafond global, objet grossi entre les deux appels :
  `PieceTooLarge`, jamais plus de borne + 1 octet lus.
- **CA21** — Empreinte connue différente : `EmpreinteDivergente`, sans la clé dans le message.
- **CA22** — Objet absent → `FileNotFoundError` ; accès refusé → `SpacesIndisponible` ; délai →
  `TimeoutError` ; messages sans la clé ; configuration incomplète → `SpacesNonConfigure` ;
  `.env.example` sans valeur ; `read_piece` passe par la garde ; toute lecture (avec ou sans
  `timeout`) : une seule tentative par appel, délai de lecture au plus égal au temps restant ;
  clés jamais dans `repr`.
- **CA23** — Une synchronisation complète `sync.py` depuis `DatabaseSource` (empreintes calculées
  par un `LecteurSpaces` stubbé) importe tout le jeu simulé sans refus, journalise sans donnée
  personnelle ; une seconde synchronisation (complète puis incrémentale) ne crée rien. Une
  pièce à clé refusée n'est pas importée, est comptée `pieces_cle_refusee` et produit une
  seule anomalie `piece_emplacement_non_autorise` (aucune clé dans l'anomalie ni le journal).
- **CA24** — Retraits sur la base simulée (candidature supprimée, compte désactivé, compte
  supprimé, CV retiré) : marques posées à la synchronisation complète, rien n'est supprimé.
- **CA25** — `sync_site` sur une base du site injoignable échoue par `CommandError` sans
  détail de connexion ; la tâche Celery lève une erreur dont le message ne garde que le type.
- **CA26** — La garde SQL refuse `set_config`, `pg_terminate_backend`, `lo_*`, `dblink*`… ; la
  session est contrôlée à nouveau après la réouverture d'une connexion.
- **CA28** — Avec `SITE_SOURCE=database`, `executer_synchronisation` (KAN-28) fait une
  première synchronisation complète, puis une incrémentale depuis la dernière réussite moins
  `SITE_SYNC_MARGE_SECONDES` (nouvelle candidature importée, aucun retrait), puis la complète
  quotidienne marque les retraits ; base injoignable ou non configurée : échec tracé par le
  seul type d'erreur. `sync_site --incremental` part de `rattrapage.calculer_depuis`
  (complète s'il n'y a encore aucune réussite) et refuse `--forcer-disparitions`.
- **CA27** — `simuler_base_site` refuse un nom de base ou de rôle hors des préfixes simulés,
  une base déclarée dans `DATABASES`, le rôle courant, et la production.

## Cas limites et erreurs

- Base du site injoignable ou session non sûre : `sync_site` échoue proprement
  (`CommandError`, sans reprendre le message du pilote qui peut citer l'hôte), rien n'est importé.
- Date invalide dans un snapshot ou une sous-liste : ignorée par le parseur tolérant (règle 45).
- Snapshot `jsonb` illisible : rendu tel quel, ignoré par la conversion.
- Profil sans nom (`full_name` vide) : candidat importé avec nom vide (doublons par e-mail et
  téléphone).
- Ancien chemin hors liste blanche (`concour_user_data/…`) : pièce ignorée et comptée.
- Copie ou restauration de la base : le `REVOKE TEMPORARY ON DATABASE` est perdu (droit de base,
  non copié) ; `verifier_acces_site` le détecte.

## Traçabilité et conformité

- Journal d'audit : inchangé (une entrée `sync` par synchronisation, avec `source=database` et
  l'état des disparitions — `incrementale` en mode incrémental —, sans donnée personnelle ni clé
  d'objet ; marques de retrait en `update`).
- Données personnelles : seules les colonnes du §2 sont lues ; les colonnes sensibles ne sont
  jamais exposées par les vues ; aucune copie permanente des fichiers (contenu en mémoire, puis
  texte extrait seulement).
- Secrets : `SITE_DATABASE_URL` et clés Spaces uniquement dans l'environnement ; jamais dans les
  messages, les journaux ou le dépôt.
- IA : non utilisée par cette story.
- Biais : aucun critère fondé sur le sexe, l'âge, la région, la photo ou la situation familiale ;
  ces colonnes ne sont pas lues.

## Hors périmètre

- `ApiSource` et webhooks (cible ; KAN suivants).
- Planification des synchronisations (rattrapage incrémental toutes les 15 min, complète
  quotidienne) et calcul de `since` avec marge : KAN-28 (`integrations/site_source/rattrapage.py`).
  Leur fonctionnement avec `DatabaseSource` est vérifié ici (CA28), et `sync_site --incremental`
  part de `rattrapage.calculer_depuis`.
- Ouverture réelle de l'accès (variables, exécution du §4 côté site) : §5 du contrat.
- Vue `mafoa_ro.biais` (vague 2).

## Questions ouvertes

Réponses recommandées appliquées par défaut (à confirmer avec le développeur du site) :

- [x] Référence d'un poste : vide (pas de colonne au site).
- [x] Date de candidature d'une spontanée : création du profil ; réception du CV : dernière
  modification du profil.
- [x] Pas de repli sur l'e-mail du compte (la vue `comptes` n'expose que `id` et `is_active`) :
  e-mail du profil seulement.
- [x] Vue `identifiants_pieces` : jointure sur `mafoa_ro.profils` (même périmètre que les pièces
  lues), au lieu de la table du site.
- [ ] Les clés Spaces « lecture » de DigitalOcean autorisent-elles aussi la liste du bucket ?
  (jamais utilisée par l'application ; à restreindre si possible).

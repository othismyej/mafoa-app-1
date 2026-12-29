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
   déposée ou modifiée depuis `since`, et comptes des spontanées. `since` de la tâche planifiée =
   dernière synchronisation réussie (journal `sync`) moins `SITE_SYNC_MARGE_MINUTES` (10).
   Les retraits ne sont vérifiés qu'à la synchronisation complète (nuit).
6. **Pièces dans Spaces (KAN-27)** : client `boto3` dédié ; seules `HeadObject` et `GetObject`
   sont appelées (droit `s3:GetObject`), jamais `ListBucket`, aucune URL signée, aucune écriture.
   Avant tout appel : `cle_objet_autorisee` (liste blanche de préfixes, refus de `..`, `//`,
   `profile_picture/`, `tmp/`) ; taille bornée par `min(max_bytes, SPACES_LECTURE_MAX_BYTES)`
   (taille annoncée, puis lecture du corps limitée à borne + 1 octet) ; délai total
   `SPACES_TIMEOUT` ; empreinte SHA-256 vérifiée si connue (`EmpreinteDivergente`) ; contenu en
   mémoire seulement, jamais écrit sur disque. Les messages d'erreur ne contiennent jamais la clé
   de l'objet (elle peut contenir une CIN dans les anciens chemins).
7. **Configuration par l'environnement** : `SITE_DATABASE_URL`, `SPACES_ENDPOINT_URL`,
   `SPACES_BUCKET`, `SPACES_REGION`, `SPACES_ACCESS_KEY_ID`, `SPACES_SECRET_ACCESS_KEY`,
   `SPACES_LECTURE_MAX_BYTES`, `SPACES_TIMEOUT`, `SITE_SYNC_MARGE_MINUTES`. `.env.example` les
   liste **vides** (aucun secret). Contrôle système `site_source.E002` : `SITE_SOURCE=database`
   sans alias `site` ou sans `SPACES_*` ; `E003` : alias `site` sans lecture seule imposée ou
   avec `ATOMIC_REQUESTS`.
8. **Vérification des privilèges** (`python manage.py verifier_acces_site`) : configuration,
   session et rôle en lecture seule, aucun attribut d'administration, aucun droit de création
   (base, `public`, `mafoa_ro`, `TEMPORARY`), droit `USAGE` sur `mafoa_ro`, aucune appartenance à
   un rôle, aucun droit hors `mafoa_ro`, vues et colonnes attendues présentes, aucune colonne
   sensible, et **tentatives d'écriture réelles** (même après `SET TRANSACTION READ WRITE`), chacune
   dans une transaction annulée : toutes doivent échouer. Tout écart fait échouer la commande.
9. **Base du site simulée** (`integrations/site_source/simulation/`) : `schema_site.sql` (tables
   du site aux noms Django), `donnees_fictives.sql` (cas piégés : compte désactivé, profil sans
   CV, nom vide, CV `.docx`, formulaire simplifié, poste sans document, offre anonyme, concours
   à plusieurs postes, publication non publiée, anciens chemins avec CIN fictive),
   `vues_lecture.sql` : **le même texte** que le bloc SQL du §4 du contrat (un test l'impose).
   `python manage.py simuler_base_site` la crée en local (refusé en production).
10. **Planification** (seulement avec `SITE_SOURCE=database`) : `site-sync-incrementale` toutes
    les 15 min et `site-sync-complete` chaque nuit (03 h 17).
11. **Jamais d'écriture dans la base du site**, aucune donnée réelle dans le dépôt.

## Critères d'acceptation

- **CA1** — Le bloc SQL du §4 du contrat est identique au caractère près à `vues_lecture.sql` ;
  chaque vue lue par `DatabaseSource` est créée par ce script et inversement.
- **CA2** — Les données simulées sont fictives : e-mails `@exemple.test`, CIN `ZZ…`, téléphones
  `0600…`, noms contenant « Fictif ».
- **CA3** — Aucune colonne sensible (sexe, adresse, région, LinkedIn, salaire, photo, CIN, e-mail
  de compte) n'est exposée par les vues, ni dans les snapshots de candidature.
- **CA4** — `configuration_base_site` impose `default_transaction_read_only=on`, garde les options
  de l'URL, désactive `ATOMIC_REQUESTS` et les connexions persistantes, refuse un moteur autre que
  PostgreSQL.
- **CA5** — Sans `SITE_DATABASE_URL`, l'alias `site` n'existe pas et `get_source("database")`
  lève `ImproperlyConfigured` en citant la variable.
- **CA6** — Avec `SITE_DATABASE_URL`, l'alias est déclaré en lecture seule ; avec
  `SITE_SOURCE=database`, les deux tâches planifiées existent (et seulement alors).
- **CA7** — Les contrôles système `E002` et `E003` signalent une configuration incomplète ou non
  sûre.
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
- **CA16** — `verifier_acces_site` est conforme sur le rôle simulé.
- **CA17** — Avec un rôle qui peut écrire (droit `INSERT`, `TEMPORARY`, sans lecture seule par
  défaut), la commande échoue et liste les écarts ; sans alias, elle échoue.
- **CA18** — Une lecture autorisée n'appelle que `HeadObject` et `GetObject` ; le code ne contient
  ni liste, ni écriture, ni URL signée, ni écriture disque.
- **CA19** — Préfixes refusés, `..`, `//`, clé vide : `CleNonAutorisee` sans aucun appel réseau.
- **CA20** — Taille annoncée trop grande, plafond global, objet grossi entre les deux appels :
  `PieceTooLarge`, jamais plus de borne + 1 octet lus.
- **CA21** — Empreinte connue différente : `EmpreinteDivergente`, sans la clé dans le message.
- **CA22** — Objet absent → `FileNotFoundError` ; accès refusé → `SpacesIndisponible` ; délai →
  `TimeoutError` ; messages sans la clé ; configuration incomplète → `SpacesNonConfigure` ;
  `.env.example` sans valeur ; `read_piece` passe par la garde.
- **CA23** — Une synchronisation complète `sync.py` depuis `DatabaseSource` (empreintes calculées
  par un `LecteurSpaces` stubbé) importe tout le jeu simulé sans refus, journalise sans donnée
  personnelle ; une seconde synchronisation incrémentale ne crée rien.
- **CA24** — Retraits sur la base simulée (candidature supprimée, compte désactivé, compte
  supprimé, CV retiré) : marques posées à la synchronisation complète, rien n'est supprimé ; la
  tâche Celery incrémentale fait une synchronisation complète la première fois.
- **CA25** — `sync_site` sur une base du site injoignable échoue par `CommandError` sans
  détail de connexion.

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
- Synchronisation plus longue que `SITE_SYNC_MARGE_MINUTES` : des changements pendant la
  synchronisation précédente pourraient être manqués jusqu'à la synchronisation complète de la nuit.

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

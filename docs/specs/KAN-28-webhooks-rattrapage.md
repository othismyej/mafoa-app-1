# KAN-28 — Webhooks signés du site et synchronisation de rattrapage

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-28
- **Epic** : E7 — Intégration du site
- **Statut** : validée par défaut (réponses recommandées du PO), le 2026-12-29

## Contexte

L'application importe les données du site par `sync_from_source` (`integrations/site_source/sync.py`),
à travers l'interface `SiteSource` (`FixtureSource` aujourd'hui ; `DatabaseSource` et `ApiSource`
à venir). Jusqu'ici, la synchronisation n'était lancée qu'à la main (`manage.py sync_site`) ;
`webhooks.py` n'était qu'un commentaire et la tâche `site_source.sync` n'était pas planifiée.

CLAUDE.md §4 prévoit : un POST signé HMAC-SHA256 du site sur `/integrations/webhooks/site/` à
chaque nouvelle candidature ou pièce (vérification de la signature, de l'horodatage, anti-rejeu,
traitement Celery) et une synchronisation de rattrapage toutes les 15 min.

Le site n'enverra des webhooks que lorsque son développeur les aura ajoutés (voir
`docs/site/webhooks-a-ajouter.md`). Cette story livre **le côté application seulement** ; la
synchronisation de rattrapage fonctionne seule, sans aucun webhook.

Existant réutilisé :

- verrou consultatif commun synchronisation / purge / droit de suppression (KAN-22,
  `apps/conformite/verrous.py`) ;
- synchronisation incrémentale (`since`) et complète (marques d'absence, KAN-46 règles 65 à 71) ;
- journal d'audit (`apps.audit.services.log`, action `sync`) et inventaire des clés personnelles
  (`apps/audit/anonymisation.py`).

## User story

En tant que membre de la direction, je veux que les candidatures et pièces déposées sur le site
apparaissent dans l'application quelques secondes après leur dépôt (webhook), et au plus tard
15 minutes après même si un webhook est perdu, afin de traiter les dossiers sans attendre une
synchronisation manuelle.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| serveur du site | `POST /integrations/webhooks/site/`, authentifié **uniquement** par la signature HMAC (aucune session, aucun CSRF) |
| admin | journal technique en lecture seule dans l'administration Django ; commande `etat_synchronisation` (accès serveur) |
| direction | aucun écran nouveau |
| non connecté / autre | webhook non signé ou mal signé : 401 ; aucune autre page nouvelle |

## Règles métier

1. **Endpoint désactivé par défaut** : sans `SITE_WEBHOOK_SECRET`, `/integrations/webhooks/site/`
   répond 404 (toute méthode), comme une URL inexistante.
2. **Contrat** (détail : `docs/site/webhooks-a-ajouter.md`) : `POST`, `Content-Type:
   application/json`, en-têtes `X-Mafoa-Timestamp` (secondes Unix) et `X-Mafoa-Signature`
   (`v1=<hex>`, plusieurs valeurs séparées par des virgules admises) ; signature =
   HMAC-SHA256(secret, `"<timestamp>." + corps brut`).
3. **Corps strict, identifiants seulement** : `{"event_id": "<uuid>", "type": "<type>",
   "object_id": "<source_id>"}` ; `object_id` obligatoire sauf pour `ping` ; toute autre clé est refusée (400). Types
   admis : `candidature.created`, `candidature.updated`, `candidature.deleted`, `piece.created`,
   `piece.updated`, `candidat.updated`, `ping` (test de configuration, aucune synchronisation).
   Un retrait (`candidature.deleted`) n'est vu que par la synchronisation complète quotidienne
   (une incrémentale ne voit pas les suppressions) : le webhook est accepté et tracé.
4. **Ordre des contrôles** : secret configuré (404) → méthode POST (405) → débit par adresse IP
   (429) → type de contenu (415) → taille annoncée et lue (411 / 413, `SITE_WEBHOOK_MAX_OCTETS`,
   16 Kio par défaut) → présence et format de la signature et de l'horodatage, signature,
   fenêtre d'horodatage (401 identique dans tous les cas) → corps (400) → rejeu (200).
5. **Signature** : comparaison à temps constant (`hmac.compare_digest`) ; secret courant puis
   secret précédent (`SITE_WEBHOOK_SECRET_PRECEDENT`) pendant une rotation ; le secret utilisé
   est noté (`courant` / `precedent`) et un avertissement est journalisé tant que le secret
   précédent sert.
6. **Horodatage** : obligatoire, fenêtre ± `SITE_WEBHOOK_TOLERANCE_SECONDES` (300 s), contrôlé
   après la signature (l'horodatage fait partie du message signé).
7. **Anti-rejeu** : l'`event_id` d'un webhook accepté est mémorisé **en base** (contrainte
   d'unicité partielle sur `WebhookRecu`). Un rejeu valide répond 200 (le site cesse de le
   renvoyer) sans relancer de synchronisation, et est tracé `rejeu`.
   Choix de la base plutôt que Redis : l'unicité est atomique et durable (Redis peut être vidé,
   ou ses clés évincées sous pression mémoire), la même table sert de journal technique et
   d'indicateur d'état, et le volume est faible (un événement par dépôt).
8. **Limitation de débit** : `SITE_WEBHOOK_LIMITE_PAR_MINUTE` (120) requêtes par minute et par
   adresse IPv4, ou par **réseau /64** en IPv6 (un hôte IPv6 dispose d'un /64 entier ; cache
   Redis partagé, clé = empreinte). Au-delà : 429, rien n'est écrit en base.
   **Avant une signature valide, aucune ligne par requête** : les refus (type de contenu,
   taille, signature absente, illisible ou invalide) sont comptés dans `RefusWebhookAgrege`,
   **une ligne par motif et par minute** ; au-delà de `SITE_WEBHOOK_PLAFOND_NON_SIGNEES_PAR_MINUTE`
   (300) refus par minute toutes adresses confondues, 429 sans aucune écriture (le journal
   technique ne peut pas être inondé, même depuis de nombreuses adresses). Un webhook
   correctement signé n'est jamais bloqué par ce plafond. Un horodatage hors fenêtre (requête
   signée mais périmée, par exemple rejouée) est aussi compté dans `RefusWebhookAgrege`. Seuls
   les webhooks signés dans la fenêtre ont une ligne `WebhookRecu` (accepté, corps invalide, et
   **une seule** ligne `rejeu` par événement : les rejeux suivants vont au compteur agrégé).
   Les réponses 429 (par adresse, plafond global) sont comptées par minute dans le cache
   (24 h, affichées par `etat_synchronisation`) avec au plus un message de journal par motif
   et par minute.
   Redis indisponible : 500 (le site renvoie plus tard ; le rattrapage couvre l'événement).
9. **Réponses sans détail** : corps `{"statut": "accepte"}` ou `{"statut": "refuse"}` ; seul le
   code HTTP distingue les cas ; `Cache-Control: no-store`.
10. **Aucun traitement lourd dans la requête** : un webhook accepté (202) programme, **après
    validation de la transaction**, la tâche `site_source.sync_webhook` avec un délai de
    regroupement (`SITE_WEBHOOK_DELAI_SECONDES`, 5 s). Une seule tâche est en file à la fois :
    la marque de regroupement est posée dans le rappel `on_commit` (jamais pour une transaction
    annulée), retirée si la mise en file échoue, et retirée au démarrage de la tâche (un webhook
    reçu pendant une synchronisation en programme une nouvelle). Broker indisponible : erreur
    journalisée, réponse inchangée (202), le rattrapage couvre l'événement.
11. **Synchronisation déclenchée par webhook** : **incrémentale** (`since`, règle 13) via la source
    configurée (`SITE_SOURCE`). Une synchronisation ciblée sur `object_id` n'est pas possible
    sans élargir l'interface `SiteSource` (lecture par identifiant) : hors périmètre ; l'identifiant
    reçu est validé mais ni conservé ni utilisé.
12. **Rattrapage** : tâche Celery Beat `site_source.rattrapage` toutes les 15 min (minutes 4, 19, 34,
    49), incrémentale ; tâche `site_source.sync_complete_quotidienne` chaque jour à 03 h 41
    (après la purge de 02 h 47), **complète** (marques d'absence et retraits).
13. **`since`** = début de la dernière synchronisation automatique **réussie de la source
    courante** (`SITE_SOURCE`, tout déclencheur) moins `SITE_SYNC_MARGE_SECONDES` (300 s).
    Aucune réussite encore pour cette source (premier passage ou changement de source) :
    synchronisation complète.
14. **Verrou** : chaque exécution prend **sans attendre** le verrou commun KAN-22
    (`pg_try_advisory_xact_lock`, même clé que la purge et le droit de suppression). Occupé :
    exécution « ignorée » ; nouvel essai 30 s plus tard pour un webhook (10 fois au plus), 10 min
    plus tard pour la quotidienne (6 fois au plus), aucun pour le rattrapage (le passage suivant
    rattrape). Deux synchronisations ne tournent donc jamais en même temps.
15. **Désactivable** : `SITE_SYNC_RATTRAPAGE` (vrai par défaut, **faux par défaut avec
    `SITE_SOURCE=fixture`**) : les deux tâches planifiées ne font alors rien et n'écrivent rien.
    Les webhooks dépendent seulement du secret (règle 1).
16. **Journal technique** (`ExecutionSynchronisation`) : déclencheur, mode, source, début, fin,
    `since`, statut (`en_cours`, `reussie`, `echec`, `ignoree`), code d'erreur
    (`verrou_occupe`, `source_indisponible`, `erreur_synchronisation`, `interrompue` ou nom de la
    classe d'exception — jamais le texte), compteurs créés / mis à jour par type d'objet. Une
    exécution restée « en cours » plus de deux fois la durée maximale de sa tâche passe en échec
    `interrompue`. Durées propres aux tâches de synchronisation : `SITE_SYNC_TIME_LIMIT`
    (15 min, webhook et rattrapage) et `SITE_SYNC_COMPLETE_TIME_LIMIT` (2 h, complète
    quotidienne), arrêt doux 60 s avant (échec `delai_depasse`). Conservation : `SITE_SYNC_JOURNAL_JOURS` (30 j, purge à chaque rattrapage ;
    la dernière réussite est toujours gardée).
17. **État** : commande `manage.py etat_synchronisation` (dernières réussites par mode, dernière
    exécution, dernier webhook accepté, refus par motif et erreurs récentes, avertissement à
    partir de deux exécutions `interrompue` sur la période) et administration Django en lecture
    seule (« Synchronisations automatiques », « Webhooks reçus », « Refus de webhooks »).
18. **Secrets** : facultatifs (aucune valeur obligatoire en production) ; s'ils sont renseignés,
    32 octets minimum (contrôle `site_source.E002`) ; secret précédent sans secret courant refusé
    (`E003`) ; identiques : avertissement (`W001`). Réglages numériques : entiers strictement
    positifs, sauf `SITE_SYNC_MARGE_SECONDES` et `SITE_WEBHOOK_DELAI_SECONDES` (≥ 0) (`E004`) ;
    fenêtre d'horodatage plus longue que la conservation du journal : avertissement (`W002`,
    un événement purgé pourrait être rejoué) ; secret défini hors `DEBUG` avec
    `TRUSTED_PROXY_COUNT=0` : avertissement (`W003`, la limitation par adresse verrait
    l'adresse de Caddy).
19. **Audit des synchronisations automatiques** : une synchronisation automatique
    **incrémentale sans aucun changement** (aucun objet créé ni réellement modifié, aucune
    candidature lue depuis `since`, aucun refus, aucune marque, aucune exclusion, rien mis en
    file)
    n'écrit **pas** d'entrée `sync` au journal d'audit ; elle reste tracée dans
    `ExecutionSynchronisation` (`compteurs.audit = false`). Les synchronisations manuelles,
    les complètes (dont la quotidienne) et toute synchronisation qui change quelque chose sont
    toujours journalisées. « Mis à jour » (`updated`) ne compte que les objets dont une valeur
    importée change réellement (comparaison avant / après dans `_upsert` : critère d'un poste,
    offre, organisation, publication republiée…) et les concours dont les dates ou le statut
    recalculés changent ; chaque objet n'est compté qu'une fois. Les candidatures gardent leur
    compte habituel (toute candidature lue est comptée).

## Critères d'acceptation

- **CA1** — Étant donné un secret configuré, quand le site envoie un webhook correctement signé,
  alors la réponse est 202, sans session ni jeton CSRF, aucune synchronisation n'est exécutée
  dans la requête et `site_source.sync_webhook` est programmée après validation de la transaction.
- **CA2** — Signature invalide, mal formée, corps modifié après signature ou en-têtes absents :
  401, corps identique quel que soit le défaut, refus tracé avec son motif, aucune tâche.
- **CA3** — Horodatage hors de ± 300 s ou illisible : 401 ; dans la fenêtre : accepté.
- **CA4** — Le même `event_id` renvoyé (même avec un autre horodatage signé) : 200, tracé `rejeu`,
  aucune nouvelle synchronisation.
- **CA5** — Corps au-delà de `SITE_WEBHOOK_MAX_OCTETS` : 413 ; taille absente : 411.
- **CA6** — Type de contenu autre que `application/json` : 415 ; méthode autre que POST : 405
  avec `Allow: POST`.
- **CA7** — Sans secret configuré : 404 pour toute méthode, rien n'est écrit.
- **CA8** — Rotation : un webhook signé avec `SITE_WEBHOOK_SECRET_PRECEDENT` est accepté et noté
  `precedent` (avertissement journalisé) ; sans secret précédent configuré, il est refusé ;
  plusieurs signatures dans l'en-tête sont admises.
- **CA9** — Corps non conforme (clé hors contrat comme `email` ou `nom`, type inconnu, `event_id`
  non UUID, `object_id` mal formé, JSON invalide) : 400, aucune tâche ; `ping` accepté sans
  synchronisation.
- **CA10** — Au-delà de la limite par minute et par adresse (réseau /64 en IPv6) : 429 et rien
  n'est écrit en base. Avant signature valide, aucune ligne par requête (compteur par motif et
  par minute) ; au-delà du plafond global, 429 sans écriture, un webhook signé passant toujours.
- **CA11** — Plusieurs webhooks rapprochés : une seule synchronisation programmée ; une fois la
  tâche démarrée, un nouveau webhook en programme une autre.
- **CA12** — Aucune donnée personnelle journalisée : ni l'identifiant d'objet, ni une valeur
  personnelle reçue par erreur, ni le secret n'apparaissent dans le journal technique, le journal
  d'audit ou les journaux applicatifs ; aucune colonne d'adresse IP ni de corps.
- **CA13** — Le premier rattrapage est complet ; les suivants sont incrémentaux avec `since` =
  début de la dernière réussite moins la marge ; les échecs ne déplacent pas `since`.
- **CA14** — La synchronisation quotidienne est toujours complète.
- **CA15** — `SITE_SYNC_RATTRAPAGE=false` : les tâches planifiées ne synchronisent rien et
  n'écrivent rien ; la valeur par défaut est faux avec `SITE_SOURCE=fixture`, vrai sinon.
- **CA16** — `CELERY_BEAT_SCHEDULE` planifie le rattrapage toutes les 15 min et la complète une
  fois par jour, après la purge ; les tâches sont enregistrées auprès de Celery.
- **CA17** — Verrou commun détenu par une autre session (purge, autre synchronisation) :
  exécution ignorée (`verrou_occupe`), sans attente ; nouvel essai programmé pour le webhook et la
  quotidienne, pas pour le rattrapage ; pendant la synchronisation, le verrou est détenu.
- **CA18** — Échec tracé avec un code (`erreur_synchronisation`, `source_indisponible`, nom de
  classe) sans le texte de l'exception ; exécution bloquée « en cours » marquée `interrompue`.
- **CA19** — Avec la source fictive, une complète puis une incrémentale réussissent ; chaque
  entrée d'audit `sync` porte `mode` et `declencheur`.
- **CA20** — Le journal technique est purgé au-delà de `SITE_SYNC_JOURNAL_JOURS`, la dernière
  réussite étant gardée.
- **CA21** — `etat_synchronisation` affiche l'état ; le journal technique est en lecture seule
  dans l'administration.
- **CA22** — Contrôles système des secrets (E002, E003, W001) ; les réglages de production se
  chargent sans secret de webhook.
- **CA23** — Relecture conformité : changement de source = synchronisation complète ; seul le
  chemin exact du webhook est public (test qui échoue si une route apparaît sous
  `/integrations/webhooks/`) ; durées maximales propres aux tâches ; marque de regroupement
  posée dans `on_commit` et retirée si la mise en file échoue ; `object_id` obligatoire sauf
  `ping` ; pas d'audit pour une synchronisation automatique sans changement.

## Cas limites et erreurs

- Webhook reçu avant que la transaction du site soit validée : le site doit envoyer dans
  `transaction.on_commit` (exemple fourni) ; à défaut, le rattrapage rattrape.
- Webhook arrivé pendant une synchronisation : nouvelle tâche, qui attend le verrou (essais 30 s).
- Horloges désynchronisées : fenêtre de 5 min, marge de `since` de 5 min.
- Purge (KAN-22) en cours : synchronisations ignorées puis reprises (règle 14).
- `SITE_SOURCE=database` ou `api` non encore disponibles : échec `source_indisponible` tracé à
  chaque passage (visible dans `etat_synchronisation`).
- Redirection HTTPS : le site doit appeler l'URL en `https://` (une redirection 301 transformerait
  le POST en GET).

## Traçabilité et conformité

- **Journal d'audit** : chaque synchronisation garde son entrée `sync` (compteurs et identifiants
  du site sous les clés déjà inventoriées), complétée par `mode` et `declencheur` (valeurs fixes,
  non personnelles), sauf une synchronisation automatique incrémentale sans aucun changement
  (règle 19). La réception d'un webhook n'est **pas** inscrite au journal d'audit : ce n'est
  ni une action d'un utilisateur ni une consultation de dossier, et le journal d'audit est en ajout
  seul et jamais supprimé (des refus en rafale l'encombreraient définitivement). Elle va au
  **journal technique** `WebhookRecu` (purgé après 30 j) et au journal applicatif
  `mafoa.site_source.webhooks` (motif seulement).
- **Données personnelles** : aucune. Le corps n'admet que des identifiants (règle 3) ; l'identifiant
  d'objet (réidentifiable avec la base du site, `source_id` dans l'inventaire KAN-31) n'est ni
  conservé ni journalisé ; l'adresse IP n'est pas conservée (seule son empreinte sert de clé de
  débit, une minute) ; les erreurs sont des codes, jamais des messages. Aucune nouvelle clé n'est
  ajoutée aux métadonnées d'audit qui relèverait de l'inventaire.
- **IA** : non utilisée par cette story. Mais une synchronisation automatique met en file, comme
  une synchronisation manuelle, la lecture IA des pièces nouvelles (KAN-41) : des pièces partent
  vers l'API Claude sans action humaine dès que la clé est renseignée. Désactivable par
  `AI_LECTURE_APRES_SYNC=false` (voir `docs/deploiement.md`, Supervision).
- **Biais** : sans objet.
- **Base du site** : jamais écrite (la synchronisation lit la source ; le webhook ne lit rien).

## À fournir au développeur du site

Document à transmettre tel quel : **`docs/site/webhooks-a-ajouter.md`** (format, signature,
codes de réponse, rotation du secret, exemple de code complet). Résumé :

- `POST https://<domaine>/integrations/webhooks/site/`, `Content-Type: application/json`,
  `Content-Length` obligatoire, 16 Kio au plus, aucune redirection suivie.
- En-têtes : `X-Mafoa-Timestamp: <secondes Unix, recalculées à chaque tentative>` et
  `X-Mafoa-Signature: v1=<hex(HMAC-SHA256(secret, "<timestamp>." + corps brut))>`.
- Corps minimal, **sans aucune donnée personnelle** :
  `{"event_id": "<uuid4, identique pour toutes les tentatives>", "type": "candidature.created",
  "object_id": "CA-<uuid>"}` (`JA-<id>` pour une offre, `U-<id du compte>` pour un profil).
- Côté site : signaux `post_save` / `post_delete` sur `ConcourApplication`, `JobApplication` et
  `CandidateProfile` → `transaction.on_commit` → tâche Celery qui envoie avec un délai
  (3 s connexion, 5 s lecture) et réessaie (backoff exponentiel, même `event_id`) sur erreur
  réseau, 429 ou 5xx ; jamais sur 4xx.
- Secret partagé de 32 octets minimum, en variable d'environnement des deux côtés, transmis
  par un canal sûr ; rotation avec secret précédent accepté pendant la bascule.

## Hors périmètre

- Code côté site (fourni en exemple dans `docs/site/webhooks-a-ajouter.md`, à intégrer par son
  développeur).
- Synchronisation ciblée sur un objet (`SiteSource.get_*` par identifiant).
- Écran de supervision dédié (la commande et l'administration suffisent au MVP).
- Liste blanche d'adresses IP du site (possible plus tard dans Caddy, voir `docs/deploiement.md`).

## Questions ouvertes

Réponses recommandées retenues par défaut (à confirmer par le PO, non bloquantes) :

- [x] Anti-rejeu en base ou dans Redis ? → **base** (règle 7).
- [x] Réception des webhooks au journal d'audit ? → **non**, journal technique (section Traçabilité).
- [x] Rattrapage actif en développement ? → **non** avec la source fictive (règle 15).
- [x] Secret obligatoire en production ? → **non** : endpoint désactivé tant qu'il est vide.

# Dossier de validation : transfert de données personnelles hors du Maroc

- **Tickets** : KAN-22 (conformité CNDP, loi 09-08), KAN-31 (journal d'audit)
- **Responsable du traitement** : Mafoa Management, Marrakech
- **Application** : Mafoa AI, outil interne réservé au top management (rôles `admin` et
  `direction`)
- **Statut** : document de travail, préparé par l'équipe technique ; **à valider par le DPO
  ou le conseil juridique, puis par la CNDP le cas échéant**, avant toute mise en production avec
  des données réelles

> Ce document décrit des faits techniques vérifiables dans le dépôt. Il ne tranche aucune
> question juridique : tout ce qui relève de l'interprétation de la loi 09-08, des procédures
> de la CNDP ou des engagements contractuels des prestataires est marqué **« à confirmer »**.

## 1. Finalité et personnes concernées

- **Finalité** : instruction des candidatures aux concours publics (e-Concours, ex. Sociétés
  Régionales Multiservices) et aux offres d'emploi gérés par Mafoa ; éligibilité, lecture des
  pièces, notation sur grille, analyse d'adéquation CV / offre. Aucune décision automatique :
  toute décision est humaine, motivée et journalisée.
- **Personnes concernées** : candidats inscrits sur mafoamanagement.com ; salariés de Mafoa
  utilisateurs de l'application (journal d'audit).
- **Base légale** : à confirmer (consentement recueilli par le site à l'inscription, exécution
  de mesures précontractuelles, mission confiée par le client public ?).

## 2. Données traitées

| Catégorie | Exemples | Source |
|---|---|---|
| Identité et contacts | nom complet, email, téléphone, date de naissance, CIN, ville | site (synchronisation) |
| Candidature | poste ou offre visé, date, données déclarées (formation, expériences), souhaits et message libre (spontanées) | site |
| Pièces | références des fichiers (CV, diplômes, attestations) et empreintes SHA-256 ; **pas les fichiers** | site |
| Données produites | textes extraits des pièces, verdicts d'éligibilité, notes et justifications, analyses d'adéquation, anomalies, décisions et motifs | application |
| Traces IA | modèle, version de prompt, texte envoyé (pseudonymisé si activé), sortie, durée | application |
| Journal d'audit | actions, consultations, adresse IP et navigateur des salariés, recherches | application |

Données jamais utilisées comme critère : sexe, âge, région, photo, situation familiale
(`CLAUDE.md` §6). Le sexe et la région ne sont plus importés du site (KAN-46, règle 38).

## 3. Flux et lieux de stockage

| Flux | Lieu | Données | Observations |
|---|---|---|---|
| Fichiers des candidats (stockage du site) | DigitalOcean Spaces, bucket `mafoamanagement.fra1.digitaloceanspaces.com`, région **Francfort (Allemagne)** | CV, diplômes, attestations (fichiers d'origine) | Hébergement choisi par le site, antérieur à l'application. L'application lit les fichiers **à la demande**, avec une clé en lecture seule, sans copie permanente. Localisation déduite du nom du bucket : **à confirmer** avec le développeur du site. |
| Base du site | probablement PostgreSQL ou MySQL chez DigitalOcean | comptes, candidatures | Hébergement et région **à confirmer** (`CLAUDE.md` §10). L'application n'y écrit jamais. |
| Base de l'application | PostgreSQL 16, hébergement **à confirmer** (même fournisseur, région Francfort envisagée) | toutes les données du §2 sauf les fichiers | Seule copie des données produites par l'application. |
| API Claude (Anthropic) | serveurs d'Anthropic ; **pays de traitement à confirmer** (vraisemblablement États-Unis) | voir §4 | Appel HTTPS sortant, à chaque lecture de pièce, notation ou analyse d'adéquation. |
| Navigateurs des utilisateurs | postes de Mafoa (Maroc) | pages consultées, exports | Pas de copie locale persistante (en-têtes `no-store`). |

## 4. Données envoyées à l'IA

| Traitement | Envoyé | Pseudonymisation (`AI_PSEUDONYMIZE=true`, défaut) |
|---|---|---|
| Lecture d'une pièce en mode texte (PDF texte, Word) | texte de la pièce | nom, prénom, email, téléphone, CIN, date de naissance remplacés par des jetons (`[NOM_1]`…) ; table de correspondance gardée sur le serveur |
| Lecture d'une pièce en **vision** (scan, image, PDF mêlant pages numérisées) | **le fichier en clair** (y compris la photo et la CIN visibles) | **impossible** : un document numérisé ne peut pas être pseudonymisé. Autorisée par `AI_VISION_NON_PSEUDONYMISEE=true`, **décision du PO du 2026-12-15** ; la trace IA est marquée « non pseudonymisée » et n'en garde que la description |
| Notation sur grille (KAN-47) | textes extraits et données déclarées du dossier | oui, mêmes jetons |
| Analyse d'adéquation CV / offre (KAN-43) | texte du CV extrait et fiche de poste | oui, mêmes jetons |
| Message libre d'une candidature spontanée | **jamais envoyé** (KAN-40, CA8 et CA9 ; test de garde) | sans objet |

**Limites de la pseudonymisation** :

- elle repose sur des valeurs connues (identité du candidat) et des motifs (email, téléphone
  marocain, CIN) ; un nom mal orthographié, une adresse postale, un nom de proche, un employeur
  rare ou une combinaison d'informations (poste, ville, dates) peuvent permettre une
  réidentification indirecte ;
- la vision transmet les documents en clair (décision du PO ci-dessus) ;
- elle se désactive par configuration (`AI_PSEUDONYMIZE=false`) : à interdire en production.

**Engagements du prestataire** (conservation des entrées et sorties par Anthropic, utilisation
pour l'entraînement, sous-traitants ultérieurs, clauses contractuelles, localisation) : **à
confirmer** sur la base du contrat et des conditions commerciales en vigueur au moment de la mise
en production.

## 5. Durées de conservation (KAN-22 / KAN-31)

| Donnée | Durée | Mise en œuvre |
|---|---|---|
| Dossier d'un candidat dans l'application | 2 ans (`CONSERVATION_CANDIDATS_JOURS=730`) après la dernière activité : clôture du poste ou de l'offre, dernière décision, dernière candidature ou mise à jour du profil | purge quotidienne automatique (Celery Beat) et commande `purger_donnees_personnelles` |
| Concours dans le délai de recours | jamais purgé avant `clôture + DELAI_RECOURS_JOURS` (60 jours, **durée à confirmer** au regard des délais de recours des concours publics) | contrôle de la purge et du droit de suppression |
| Données personnelles du journal d'audit | 2 ans (`CONSERVATION_AUDIT_PII_JOURS=730`) puis anonymisation (recherches, motifs, IP tronquées) ; le journal lui-même n'est jamais supprimé | même tâche |
| Traces IA d'un dossier | supprimées avec le dossier | cascade et purge |
| Fichiers sur Spaces | hors de l'application : **politique du site à confirmer** | — |
| Copies de sauvegarde de la base | **à définir et à confirmer** (durée, chiffrement, région) | — |

Les durées sont configurables par variables d'environnement ; les valeurs par défaut sont des
choix du PO (« réponses recommandées par défaut ») **à confirmer** par le DPO.

## 6. Droits des personnes

- **Accès** : écran « Droits des personnes » (admin) ; export JSON complet des données détenues
  par l'application, après ré-authentification ; action journalisée.
- **Suppression** : suppression immédiate du candidat et de toutes ses données, motif obligatoire,
  refusée pendant le délai de recours ou une décision en cours sauf forçage motivé et journalisé ;
  le candidat n'est plus réimporté depuis le site (liste d'exclusion par HMAC). La suppression
  côté site (compte, fichiers) relève du site : **procédure à confirmer** avec son développeur.
- **Information des candidats** (mention sur le site : finalité, destinataires, transfert,
  durées, droits) : **à rédiger et à confirmer**.
- **Délai de réponse** à une demande : **à confirmer**.

## 7. Mesures de sécurité

- Accès réservé aux comptes créés sur invitation ; double authentification TOTP obligatoire ;
  sessions courtes ; limitation des tentatives de connexion ; rôles vérifiés côté serveur.
- Journal d'audit en ajout seul (trigger PostgreSQL) : connexions, consultations de dossier,
  décisions, exports, purges, droits des personnes ; anonymisation contrôlée et elle-même tracée.
- Secrets uniquement en variables d'environnement ; secrets TOTP chiffrés en base.
- Lecture seule sur la base et le stockage du site ; aucune écriture côté site.
- Minimisation : noms de fichiers génériques (la CIN parfois présente dans le nom d'origine n'est
  pas conservée), recherches non exportées, journal sans nom dans les libellés.
- Chiffrement des flux (HTTPS) ; chiffrement au repos de la base et des sauvegardes : **à
  confirmer** avec l'hébergeur.

## 8. Points à faire valider par la CNDP ou le DPO

1. Qualification du transfert vers l'Allemagne (Spaces, base de l'application) et vers le pays de
   traitement de l'API Claude ; régime applicable (déclaration, autorisation préalable) — **à
   confirmer**.
2. Base légale du traitement et du transfert ; contenu de l'information des candidats et, le cas
   échéant, recueil du consentement — **à confirmer**.
3. Acceptabilité de l'envoi **en clair** des documents numérisés à l'IA (vision), décidé par le PO
   le 2026-12-15 ; à défaut, passer `AI_VISION_NON_PSEUDONYMISEE=false` (les scans sont alors lus
   par un humain) — **à confirmer**.
4. Suffisance de la pseudonymisation des textes (§4) — **à confirmer**.
5. Engagements contractuels d'Anthropic et de DigitalOcean (conservation, sous-traitants,
   sécurité, localisation) — **à confirmer**.
6. Durées de conservation (2 ans) et délai de recours (60 jours), y compris pour les clients
   publics — **à confirmer**.
7. Durée de conservation du journal d'audit et des adresses IP des salariés ; information des
   salariés — **à confirmer**.
8. Rôle de Mafoa vis-à-vis des clients publics (responsable de traitement ou sous-traitant) et
   conséquences sur les droits des personnes et les durées — **à confirmer**.
9. Procédure de réponse aux demandes (vérification d'identité, délai, canal) — **à confirmer**.

## 9. Paramètres de configuration concernés

| Variable | Défaut | Rôle |
|---|---|---|
| `AI_PSEUDONYMIZE` | `true` | pseudonymisation des textes envoyés à l'IA |
| `AI_VISION_NON_PSEUDONYMISEE` | `true` (décision PO) | autorise la vision (documents en clair) |
| `CONSERVATION_CANDIDATS_JOURS` | `730` | conservation des dossiers |
| `CONSERVATION_AUDIT_PII_JOURS` | `730` | anonymisation du journal |
| `DELAI_RECOURS_JOURS` | `60` | délai de recours des concours |
| `CONSERVATION_EXCLUSION_CLE` | dérivée de `DJANGO_SECRET_KEY` | clé HMAC de la liste d'exclusion |

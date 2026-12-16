# KAN-40 — Durcissements issus de la relecture KAN-39

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-40
- **Epic** : E2 — Écrans concours et éligibilité (durcissements de KAN-39, à confirmer dans Jira)
- **Nature** : ticket technique (aucun écran nouveau, aucun changement de rôle ni de permission).
- **Statut** : validée — choix par défaut retenus par le PO le 2026-12-16 (consigne : prendre
  les réponses recommandées par défaut, ajustement possible après).

## Contexte

La relecture sécurité et conformité de KAN-39 (candidatures spontanées) a relevé quatre points
qui ne reposaient que sur le parcours applicatif :

1. **Administration Django.** `CandidatureAdmin` laissait `statut` modifiable : un changement
   de statut depuis l'administration contourne la décision humaine motivée et journalisée
   (KAN-13, `apps.evaluation.decisions.record_decision`). Les décisions, scores, anomalies et
   grilles sont déjà en consultation seule ; restaient en écriture : la suppression d'une
   vérification d'éligibilité, l'édition complète des extractions (données lues par l'IA qui
   alimentent le verdict) et l'empreinte SHA-256 d'une pièce (dont la mise à jour passe par
   l'acceptation motivée de KAN-48).
2. **Immuabilité de `Candidature.type`** (KAN-39, règle 14) et **cohérence
   `DetailsSpontanee` ↔ type « spontanée »** (règle 7) : garanties par la synchronisation et par
   `DetailsSpontanee.save()`, mais pas par la base. Un `QuerySet.update()` cohérent ou du SQL
   brut passait (test « limite connue » `test_type_immuable_seulement_par_l_application`).
3. **Message libre des candidatures spontanées** (`DetailsSpontanee.message`, « À propos » du
   profil du site, KAN-46 règle 60) : texte libre pouvant contenir des données sensibles (santé,
   situation familiale, opinions…). Aucune règle écrite ne garantissait qu'il n'est jamais
   envoyé à l'IA.
4. **Lieu de travail souhaité** (`DetailsSpontanee.lieu_souhaite`) et son successeur dans les
   filtres, le **pays de recherche** (KAN-46, A5) : leur finalité (mobilité, jamais
   élimination) n'était écrite que dans la question Q9 de KAN-39.

Existant réutilisé : style du déclencheur d'ajout seul du journal d'audit
(`apps/audit/migrations/0002_append_only_trigger.py`), `LectureSeuleMixin` de
`apps/evaluation/admin.py`, garde-fou « aucun appel IA réel » de `tests/conftest.py`.

## User story

En tant que direction générale de Mafoa, je veux que les invariants de traçabilité et de
confidentialité des candidatures soient garantis par la base et par des tests, et non par le
seul parcours de l'interface, afin qu'aucun contournement (administration, script, SQL direct,
nouveau code IA) ne puisse fausser une décision ou exposer un message de candidat.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | inchangé ; administration Django : consultation seule des champs listés en règle 1 |
| direction | inchangé (pas d'accès à l'administration Django) |
| non connecté / autre rôle | inchangé (redirection connexion ou 403) |

## Règles métier

### Administration Django (point 1)

1. Dans l'administration Django, sont en **lecture seule** :
   - `Candidature.statut` (en plus de `type`, `concours`, des champs de synchronisation et du
     cycle de vie déjà en lecture seule) : un statut ne change que par une décision motivée de la
     fiche (KAN-13, KAN-15) ou par le moteur d'éligibilité ;
   - `VerificationEligibilite` : ni ajout, ni modification (déjà), **ni suppression** (nouveau) ;
   - `Extraction` : consultation seule (ni ajout, ni modification, ni suppression) ; une relecture
     passe par « Lire les pièces » / « Relire » (KAN-41) ;
   - `Candidature.candidat`, `poste_concours`, `offre` et `type` (Q3, Q5) : candidat et cible
     viennent de la synchronisation avec le site ; l'administration ne rattache jamais un dossier
     ailleurs ;
   - `Piece.candidature`, `type`, `nom_fichier` et `sha256` dans l'écran de la pièce : rattachement
     et nature viennent de la synchronisation ; la nouvelle empreinte s'accepte par la fiche, avec
     motif (KAN-48) ;
   - pièces affichées dans la candidature : consultation seule (ni ajout, ni modification, ni
     suppression) ;
   - ajout d'une candidature ou d'une pièce depuis l'administration : désactivé (données issues de
     la synchronisation).
2. Restent en consultation seule, sans changement : `Decision`, `Score` (et notes),
   `Anomalie`, `GrilleEvaluation` (et critères), `AppelIA`, `JournalAudit`, souhaits d'une
   spontanée (`DetailsSpontanee`, en ligne dans la candidature).
3. Restent modifiables sur ces deux écrans, pour correction d'une donnée importée : la date de
   candidature et les données déclarées (candidature) ; le type MIME, la taille, les dates de
   réception, de remplacement et d'absence du site (pièce). Toute modification enregistrée est
   **journalisée** (`update`, `before` / `after` limités aux champs modifiés,
   `metadata = {"operation": "administration", "champs": […]}`). Un enregistrement sans
   changement n'écrit aucune entrée.
4. Aucune vue, aucun rôle ni aucune permission de l'application ne change.

### Déclencheurs PostgreSQL (point 2)

5. Un déclencheur `BEFORE UPDATE OF type` sur `recruitment_candidature` refuse toute
   modification de `type` (`OLD.type IS DISTINCT FROM NEW.type`) ; un enregistrement qui
   réécrit le même type passe. Erreur SQLSTATE `23000` (`IntegrityError` côté Django), message
   « Le type d'une candidature est fixé à sa création (KAN-39, règle 14). »
6. Un déclencheur `BEFORE INSERT OR UPDATE OF candidature_id` sur
   `recruitment_detailsspontanee` refuse une ligne rattachée à une candidature dont le type
   n'est pas « spontanee » (ou introuvable). Erreur `23000`, message « Les souhaits ne
   concernent que les candidatures spontanées (KAN-39, règle 7). » Avec la règle 5, l'invariant
   ne peut plus être rompu ensuite (le type ne change plus).
7. Migration réversible (`RunSQL` avec SQL inverse qui supprime déclencheurs et fonctions), dans
   le style de `audit/0002_append_only_trigger`.
8. Le contrôle applicatif existant est conservé : `DetailsSpontanee.save()` lève `ValueError`
   avant l'écriture ; la synchronisation détecte et refuse un changement de type
   (`conflits_type`) sans tenter l'écriture.

### Message libre des spontanées et IA (point 3)

9. `DetailsSpontanee.message` n'est **jamais** envoyé à l'IA, ni en clair ni pseudonymisé, ni
   enregistré dans `AppelIA.entree`. Chemins vérifiés :
   - **lecture des pièces** (KAN-41) : fiche (« Lire les pièces » refusé pour une spontanée),
     après synchronisation (spontanées exclues), et désormais à l'exécution : une lecture mise en
     file pour une pièce de spontanée par un autre chemin est **ignorée** (motif `spontanee`)
     sans appel IA (nouvelle défense en profondeur) ; l'entrée envoyée ne contient que le
     contenu de la pièce et le prompt ;
   - **adéquation CV / offre** (KAN-43) : réservée aux candidatures à une offre (refus
     `hors_offre`, lancement unitaire et sur l'offre) et **revérifiée à l'exécution**
     (`executer_analyse` : une analyse dont la candidature n'est pas de type « offre » ou ne vise
     pas l'offre de l'analyse échoue avec le motif `hors_offre`, sans appel IA) ; l'entrée est
     construite à partir de l'offre et de l'extraction du CV, jamais des souhaits ;
   - **notation sur grille** (KAN-47) : lot 1 sans IA ; notation réservée aux concours (KAN-47,
     règle 4 : les spontanées n'ont ni section ni bouton). Le lot 2 (notation IA) devra
     conserver cette exclusion.
10. Un test de garde échoue si un **nouveau module** appelle l'IA (`AIClient(…)` ou
    `.structured(…)`) sans avoir été ajouté à la liste des chemins vérifiés, si un module hors de
    `ai/client.py` importe le SDK (`import anthropic`, `from anthropic`), ou si un module d'envoi
    à l'IA lit les souhaits d'une spontanée (`details_spontanee`, `DetailsSpontanee`) ou un
    attribut `.message` (seule exception : `self.message = message` dans les classes d'exception
    de ces modules).
11. **Purge (KAN-31 / KAN-22).** Le message est une donnée personnelle libre, potentiellement
    sensible, présente uniquement dans `DetailsSpontanee.message` (base de l'application ; jamais
    dans `AppelIA`, ni dans le journal d'audit, ni dans les exports). La politique de purge
    devra : le supprimer avec la candidature spontanée (cascade `DetailsSpontanee`) à
    l'échéance de conservation ; l'inclure dans le droit d'accès et de suppression du candidat ;
    ne jamais le recopier dans une trace de purge. Aucune copie hors de cette colonne n'est
    permise.

### Lieu de travail souhaité et pays de recherche (point 4)

12. `lieu_souhaite` et `pays_recherche` sont des **préférences de mobilité déclarées** par le
    candidat : elles servent à orienter un profil vers un poste, **jamais** à écarter un dossier
    (aucune décision « Rejetée » motivée par le lieu, aucun critère de grille ou d'éligibilité).
    Elles sont distinctes de la ville et de la région de résidence, qui restent non affichées et
    non filtrables.
13. Interface : un texte d'aide discret le rappelle :
    - sous le filtre « Pays de recherche » de la liste des spontanées : « Préférence de mobilité
      déclarée par le candidat : jamais un motif d’écartement. » ;
    - dans le bloc « Situation et souhaits » de la fiche : « Pays de recherche et lieu souhaité :
      préférence de mobilité déclarée par le candidat, jamais un motif d’écartement. »
14. **Vague 2** : le contrôle des écarts par région (tableau de bord des biais) devra inclure le
    lieu souhaité et le pays de recherche (répartition des décisions par valeur), pour vérifier
    a posteriori qu'ils ne servent pas d'élimination.

## Critères d'acceptation

- **CA1** — Étant donné un `admin` sur l'écran de modification d'une candidature dans
  l'administration Django, alors `statut`, `type`, `candidat`, `poste_concours` et `offre` ne
  sont pas des champs de saisie ; un formulaire complet et valide (valeurs courantes, plus
  `statut = retenue`, un autre poste, un autre candidat, une offre) est enregistré (302) sans
  rien changer de ces champs ni écrire d'entrée `update`. Une modification des données
  déclarées est journalisée avec l'avant et l'après. L'ajout est refusé.
- **CA2** — `VerificationEligibilite` : ajout, modification et suppression refusés (403 pour
  l'ajout et la suppression) dans l'administration ; la vérification existe toujours après un
  `POST` de suppression.
- **CA3** — `Extraction` : ajout, modification et suppression refusés dans l'administration ;
  un `POST` de modification ne change pas `donnees`.
- **CA4** — Écran d'une pièce dans l'administration : `candidature`, `type`, `nom_fichier` et
  `sha256` ne sont pas des champs de saisie ; un formulaire complet et valide qui les change est
  enregistré (302) sans les modifier ; une modification de la taille est journalisée avant /
  après. Les pièces affichées dans la candidature sont en consultation seule.
- **CA5** — `Candidature.objects.filter(pk=…).update(type=…, cible cohérente)` lève
  `IntegrityError` ; idem en SQL brut (`UPDATE recruitment_candidature SET type = …`) ; la
  candidature garde son type. Un `save()` qui ne change pas le type passe.
- **CA6** — Créer une `DetailsSpontanee` pour une candidature de concours ou d'offre : via
  `save()`, `ValueError` (contrôle applicatif) ; via `bulk_create`, `QuerySet.update(candidature=…)`
  ou SQL brut, `IntegrityError`.
- **CA7** — La migration est réversible : après retour à `recruitment.0010`, les déclencheurs
  n'existent plus ; après réapplication, ils existent de nouveau. Les deux fonctions PL/pgSQL ont
  un `search_path` fixé (`public`).
- **CA8** — Lecture des pièces : pour une spontanée dont le message contient un marqueur, le
  lancement depuis la fiche est refusé, la lecture après synchronisation l'exclut, et une
  lecture mise en file directement est ignorée (`spontanee`) ; dans tous les cas, aucun appel
  au transport IA et aucun `AppelIA` ne contient le marqueur.
- **CA9** — Adéquation : pour la même spontanée, lancement unitaire refusé (`hors_offre`),
  exclue du lancement sur une offre ; une analyse créée directement pour une spontanée ou un
  concours échoue à l'exécution (`hors_offre`) ; aucun appel IA ; aucun `AppelIA` ne contient
  le marqueur.
- **CA10** — Test de garde : la liste des modules qui appellent l'IA est exactement celle des
  chemins vérifiés (règle 10) ; seul `ai/client.py` importe le SDK `anthropic` ; aucun module
  d'entrée IA ne lit `details_spontanee` ni un attribut `.message`.
- **CA11** — La liste des spontanées affiche le texte d'aide de la règle 13 sous le filtre
  « Pays de recherche » ; la fiche d'une spontanée l'affiche dans « Situation et souhaits » ;
  le libellé figure dans le catalogue de traduction.

## Cas limites et erreurs

- `save()` d'une candidature existante sans changement de type : aucun refus (clause `WHEN`).
- `update_or_create` de la synchronisation sur une spontanée : le type n'est pas réécrit
  différemment, aucun refus.
- Migrations antérieures (KAN-39, 0003) qui renseignent le type : appliquées avant la création
  du déclencheur, non concernées.
- Correction exceptionnelle d'un type erroné : impossible sans retirer le déclencheur par une
  migration dédiée, revue et tracée (voulu).

## Traçabilité et conformité

- Journal d'audit : les modifications encore permises dans l'administration (candidature,
  pièce) sont journalisées (`update`, avant / après, règle 3) ; les contournements fermés
  (administration, SQL) étaient ceux qui échappaient au journal.
- Données personnelles : le message libre n'est jamais transmis à l'IA (règles 9 à 11).
- IA : aucun nouvel appel ; défense en profondeur sur la lecture des pièces et l'adéquation.
- Biais : lieu et pays souhaités documentés comme préférence de mobilité, jamais critère
  d'élimination ; à inclure au contrôle des écarts par région (vague 2).

## Hors périmètre

- Purge effective du message et durée de conservation (KAN-31 / KAN-22).
- Tableau de bord des écarts par sexe et région (vague 2).
- Lecture IA des CV des spontanées et recherche dans le vivier (vague 2).

## Questions ouvertes

Toutes tranchées le 2026-12-16 (réponses recommandées par défaut retenues par le PO).

- [x] **Q1 — Lecture des pièces d'une spontanée à l'exécution** : *Proposition par défaut* :
  ignorée (`spontanee`) même si une lecture est mise en file par un autre chemin (défense en
  profondeur, cohérent avec KAN-41 Q3). À revoir quand la vague 2 lira les CV du vivier (le test
  du message restera exigé).
- [x] **Q2 — Suppression d'une candidature depuis l'administration** : *Proposition par défaut* :
  inchangée dans ce ticket (une candidature avec décision est déjà protégée, `PROTECT`) ; à
  traiter avec la procédure de purge KAN-31, seule voie de suppression souhaitée.
- [x] **Q3 — Cible et candidat d'une candidature dans l'administration** : *Tranchée* :
  `candidat`, `poste_concours`, `offre`, `type` en lecture seule (candidature) ; `candidature`,
  `type`, `nom_fichier` en lecture seule (pièce) ; ajout désactivé ; champs restants journalisés
  (règles 1 et 3).
- [x] **Q4 — Texte d'aide** : *Proposition par défaut* : une ligne discrète sous le filtre et
  dans la fiche (règle 13) ; alternative : infobulle seulement.
- [x] **Q5 — Immuabilité de la cible** (poste ou offre, KAN-39 règle 14) : *Tranchée* : pas de
  déclencheur sur la cible dans ce ticket ; la cible n'est plus modifiable dans
  l'administration (Q3) et un changement de cible reste refusé par la synchronisation. Un
  déclencheur équivalent sur `poste_concours_id` et `offre_id` reste possible plus tard.

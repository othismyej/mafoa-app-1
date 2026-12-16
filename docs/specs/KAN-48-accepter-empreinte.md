# KAN-48 — Accepter une nouvelle empreinte de pièce après vérification humaine

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-48
- **Epic** : E3 — Lecture des pièces, IA et évaluation
- **Statut** : brouillon — décisions par défaut prises sur instruction du Product Owner
  (« prendre les recommandations par défaut »), **à confirmer** (voir « Questions ouvertes »).

## Contexte

Depuis KAN-35 (voir `docs/specs/durcissements-KAN-19-21-35-36.md`), quand le contenu d'une
pièce change à la source (même identifiant de pièce, contenu différent) :

- `Piece.sha256` et `Piece.taille` **initiales sont conservées** ;
- une anomalie `empreinte_differente` (gravité haute) est créée par
  `apps.recruitment.pieces.signaler_empreinte_differente`, au plus une par empreinte constatée,
  quelle que soit la voie (synchronisation `_signaler_empreinte_differente`, visionneuse, lecture
  IA). Sa description porte « Empreinte attendue : … » et « Empreinte constatée : <sha256>. »,
  ou « Empreinte constatée : non calculée (pièce de N octets, au-delà de la limite). » quand la
  synchronisation n'a pas pu lire la pièce (KAN-36) ;
- la visionneuse refuse l'aperçu (le **téléchargement** reste possible, pour vérification) et
  la lecture IA ignore la pièce (`empreinte_differente`).

Il manque l'action humaine qui, après vérification du nouveau contenu, l'accepte comme version de
référence de la pièce. Aujourd'hui, la seule issue est de résoudre l'anomalie (KAN-42), ce qui
laisse la pièce bloquée pour la visionneuse et la lecture IA.

Existant réutilisé : résolution d'anomalie (`apps/evaluation/anomalies/resolution.py`, champs
`resolue`, `resolue_par`, `resolue_le`, `issue_resolution`, `motif_resolution`), règles du motif
(`apps.evaluation.decisions.nettoyer_motif`, 10 à 2 000 caractères), lecture bornée
(`integrations.site_source.base.lire_piece`, `PieceTooLarge`), mise en file de la lecture IA
(`apps.documents.lecture.mettre_en_file`), bloc Anomalies de la fiche (`_anomalies.html`).

## User story

En tant que membre de la direction de Mafoa, je veux accepter, après l'avoir vérifiée, la
nouvelle version d'une pièce dont le contenu a changé à la source, afin qu'elle redevienne
consultable et lisible par l'IA, avec une trace complète de qui l'a acceptée, quand et pourquoi.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | accepter la nouvelle version (fiche candidature, bloc Anomalies) |
| direction | idem |
| consultant, client (vague 2) | refusé : 403, refus journalisé (`access_denied`) |
| non connecté | redirection vers la connexion ; sans TOTP, vers l'activation de la double authentification |

## Règles métier

1. **Point d'entrée.** Sur la fiche candidature, chaque anomalie `empreinte_differente` **non
   résolue** rattachée à une pièce propose « Accepter la nouvelle version » : un lien pour
   télécharger la version actuelle à la source (vérification), un motif obligatoire, une case de
   confirmation et le bouton « Accepter la nouvelle version ». Envoi `POST` (CSRF), en HTMX
   (bloc Anomalies rafraîchi) ou sans JavaScript (redirection vers la fiche avec message).
2. **Motif** : mêmes bornes et messages que les décisions et les résolutions d'anomalie
   (10 caractères minimum après suppression des espaces, 2 000 au plus).
3. **Confirmation** : la case « Je confirme avoir vérifié la nouvelle version de la pièce » est
   exigée **côté serveur** (`confirmation=1`) ; sans elle, rien n'est écrit (400).
4. **Relecture à la source au moment de l'action** : la pièce est lue via `SiteSource`
   (`lire_piece`, borne `PIECE_SYNC_MAX_BYTES`, délai `PIECE_SOURCE_TIMEOUT`) et son empreinte
   SHA-256 recalculée. Le contenu n'est jamais conservé (ni disque, ni cache, ni base).
5. **Empreinte à accepter** = l'empreinte constatée inscrite dans l'anomalie. Si l'empreinte
   recalculée en diffère (le contenu a encore changé depuis le constat, ou l'empreinte constatée
   n'a pas pu être calculée), l'action est refusée en **409** avec un message, et **rien n'est
   écrit**. Si le contenu est revenu à l'empreinte enregistrée, le message invite à résoudre
   l'anomalie normalement (KAN-42).
6. **Pièce trop volumineuse** (`PieceTooLarge`) : refus explicite (422) — on ne peut pas accepter
   ce qu'on ne peut pas lire. Autres échecs de lecture : clé non autorisée ou fichier introuvable
   (422), source indisponible (503), fichier vide (422). Rien n'est écrit.
7. **Écriture** (une seule transaction, verrou `select_for_update` sur la pièce puis sur
   l'anomalie, contrôles refaits sous verrou) :
   - `Piece.sha256` ← empreinte recalculée, `Piece.taille` ← taille lue ;
   - l'anomalie est **résolue** : `resolue = vrai`, `resolue_par`, `resolue_le`,
     `issue_resolution = confirmee` (« Vérifiée : anomalie confirmée et traitée »),
     `motif_resolution` = motif saisi ;
   - entrée de journal `update` **sur la pièce** : `before` / `after` limités à `sha256` et
     `taille` ; `metadata` : `operation = acceptation_empreinte`, `motif`, `anomalie_id`,
     `piece_id`, `candidature_id`, `decision_existante`, issue de la mise en file IA ;
   - entrée de journal `update` **sur l'anomalie** (historique de l'anomalie, comme une
     résolution KAN-42) : `before = {resolue: faux, issue_resolution: ""}`,
     `after = {resolue: vrai, issue_resolution: confirmee}`, `operation = acceptation_empreinte`.
8. **Relecture IA** : après l'écriture, la pièce est remise en file de lecture par le mécanisme
   existant (`mettre_en_file`, origine « fiche »), uniquement pour une candidature à un concours
   ou une offre (KAN-41, Q3) et un type de pièce lu. IA non configurée : l'acceptation est
   enregistrée, la relecture n'est pas lancée et le message l'indique.
9. **Anomalie déjà résolue** (double clic, autre utilisateur, résolution KAN-42) ou empreinte
   déjà acceptée : 409, fiche actualisée, rien n'est écrit.
10. **Humain dans la boucle** : aucune modification du statut de la candidature, du verdict ni
    des décisions. Si la candidature a au moins une décision humaine, le formulaire et le message
    de succès indiquent « Une décision existe déjà : elle n'est pas modifiée. » ; l'action reste
    possible.
11. **Concours terminé** : l'action reste autorisée. La règle de lecture seule de KAN-13
    (règle 11) ne porte que sur les décisions ; la résolution d'anomalies (KAN-42) reste ouverte
    sur un concours terminé, et accepter une empreinte est de même nature (traçabilité).
12. **Refus journalisés** : droits → `access_denied` (`deny`) ; motif invalide, confirmation
    absente, 409, lecture impossible, anomalie d'un autre type → entrée `update` sans écriture
    métier, `metadata.refus = <code>`, `operation = acceptation_empreinte`. Une anomalie d'une
    autre candidature que celle de l'URL → 404 et trace `anomalie_hors_candidature` (comme
    KAN-42).
13. **Données personnelles** : aucune entrée de journal ni message d'erreur ne contient de nom de
    fichier, de clé de stockage ni de donnée nominative ; seuls des identifiants internes, des
    empreintes, des tailles et le motif saisi par l'utilisateur.

14. **Empreinte affichée** : le formulaire montre les 8 premiers caractères de l'empreinte
    constatée et l'envoie en champ caché ; si elle ne correspond pas à celle de l'anomalie au
    moment de l'envoi → 409, rien n'est écrit.
15. **Constat périmé** : l'empreinte attendue inscrite dans l'anomalie doit être l'empreinte
    enregistrée de la pièce (contrôle avant lecture et de nouveau sous verrou) ; sinon → 409.
16. **Dédoublonnage des constats (modifie KAN-35, règle 2)** : une anomalie
    `empreinte_differente` est dédoublonnée sur le couple (empreinte attendue, empreinte
    constatée), parmi les anomalies créées après la dernière acceptation d'une nouvelle version
    de la pièce (marque `details.empreinte_acceptee`). Une séquence A → B (acceptée) → A
    (acceptée) → B produit donc toujours une anomalie ouverte ; une anomalie résolue sans
    acceptation (KAN-42) continue de dédoublonner ; la synchronisation et l'anomalie « non
    calculée » restent dédoublonnées entre synchronisations.
17. **Fiche** : après une acceptation en HTMX, le bloc Anomalies et le badge « anomalie » des
    pièces sont rafraîchis (remplacement hors bande).

## Critères d'acceptation

- **CA1** — Étant donné une anomalie `empreinte_differente` non résolue dont l'empreinte
  constatée correspond au contenu actuel à la source, quand un utilisateur `direction` (ou
  `admin`) envoie un motif valide et la confirmation, alors `Piece.sha256` et `Piece.taille`
  prennent les valeurs du contenu lu et l'anomalie est résolue (`resolue_par`, `resolue_le`,
  issue `confirmee`, motif).
- **CA2** — Le journal reçoit une entrée `update` sur la pièce, `before` / `after` limités à
  `{sha256, taille}`, avec `motif`, `anomalie_id`, `operation = acceptation_empreinte`, et une
  entrée `update` sur l'anomalie ; aucune ne contient le nom de fichier, la clé de stockage ni le
  nom du candidat.
- **CA3** — La relecture IA de la pièce est mise en file (`mettre_en_file` appelée avec la pièce,
  simulée dans les tests) ; IA non configurée : acceptation enregistrée, message « relecture non
  lancée ».
- **CA4** — Motif vide ou de moins de 10 caractères, ou confirmation absente : 400, message,
  formulaire réaffiché avec la saisie, rien n'est écrit, refus journalisé.
- **CA5** — Contenu à la source différent de l'empreinte constatée (re-modifié) : 409, message,
  pièce et anomalie inchangées, refus journalisé ; contenu revenu à l'empreinte enregistrée :
  409 avec invitation à résoudre l'anomalie.
- **CA6** — Pièce trop volumineuse à la lecture (`PieceTooLarge`) ou anomalie « non calculée » :
  refus explicite, rien n'est écrit ; source indisponible : 503.
- **CA7** — Anomalie déjà résolue : 409, rien n'est écrit.
- **CA8** — Le statut de la candidature et ses décisions sont inchangés ; si une décision
  existe, le formulaire et le message de succès l'indiquent.
- **CA9** — Concours terminé : l'action aboutit.
- **CA10** — Permissions : `consultant` / `client` → 403 et `access_denied` journalisé ;
  non connecté → redirection vers la connexion ; `GET` → 405 ; CSRF exigé.
- **CA11** — Anomalie d'une autre candidature → 404 tracé ; anomalie d'un autre type → 400,
  rien n'est écrit.
- **CA12** — Sur la fiche, le formulaire « Accepter la nouvelle version » n'apparaît que pour
  une anomalie `empreinte_differente` non résolue rattachée à une pièce ; sans JavaScript, le
  succès redirige vers la fiche avec un message.

- **CA13** — Empreinte du champ caché absente ou différente de celle de l'anomalie : 409, rien
  n'est écrit ; la fiche affiche les 8 premiers caractères de l'empreinte constatée.
- **CA14** — Empreinte enregistrée différente de l'empreinte attendue de l'anomalie (avant
  lecture ou sous verrou) : 409 « constat périmé », rien n'est écrit.
- **CA15** — Séquence A → B → A → B avec acceptations : chaque constat crée une anomalie ouverte ;
  un même constat répété n'en crée qu'une.

## Cas limites et erreurs

- Deux anomalies d'empreinte ouvertes sur la même pièce (deux contenus successifs) : seule
  celle dont l'empreinte constatée correspond au contenu actuel peut être acceptée ; l'autre
  reste ouverte (à résoudre selon KAN-42).
- Anomalie rouverte après acceptation (KAN-42) : l'empreinte enregistrée vaut déjà l'empreinte
  constatée → 409 « déjà acceptée ».
- Version de CV remplacée (KAN-46) ou pièce absente du site : l'action reste possible si la
  source sait encore lire la pièce ; sinon refus « introuvable ».
- Candidature spontanée : acceptation possible, pas de relecture IA (KAN-41, Q3).
- Comparaison des empreintes insensible à la casse.

## Traçabilité et conformité

- Journal d'audit : voir règles 7 et 12 (avant / après limité à `sha256` et `taille`).
- Données personnelles : rien de nominatif n'est ajouté à l'écran ni au journal ; le contenu de
  la pièce n'est pas conservé.
- IA : pas d'appel direct ; la relecture passe par la file existante (KAN-41 : pseudonymisation,
  version de prompt, traçabilité `AppelIA`). Appels simulés dans les tests.
- Biais : aucun critère fondé sur le sexe, l'âge, la région, la photo ou la situation familiale.
- Humain dans la boucle : action humaine, motivée, sans effet sur statut ni décisions.

## Hors périmètre

- Acceptation en lot ; acceptation depuis l'administration Django (lecture seule).
- Conservation d'un historique des versions du fichier (seules les empreintes sont tracées).
- Remise en cause automatique de l'éligibilité ou du score (la relecture IA relance ce qui est
  déjà prévu par KAN-41).

## Questions ouvertes

Décisions par défaut, **à confirmer par le Product Owner** :

- [ ] **Q1** — Rôles : `admin` et `direction` (comme la résolution d'anomalie).
- [ ] **Q2** — Motif obligatoire (10 caractères min.) et confirmation par case à cocher exigée
  côté serveur.
- [ ] **Q3** — Relecture bornée par `PIECE_SYNC_MAX_BYTES` ; pièce trop volumineuse → refus
  (on n'accepte pas ce qu'on ne peut pas lire) ; anomalie « non calculée » → refus.
- [ ] **Q4** — Contenu re-modifié entre le constat et l'action → 409, rien n'est écrit.
- [ ] **Q5** — Issue de résolution enregistrée : `confirmee` (pas de nouvelle valeur d'issue).
- [ ] **Q6** — Deux entrées de journal (pièce et anomalie) plutôt qu'une seule.
- [ ] **Q7** — Décision humaine existante : action possible, avertissement non bloquant.
- [ ] **Q8** — Concours terminé : action autorisée (la lecture seule KAN-13 ne vise que les
  décisions).
- [ ] **Q9** — Refus de validation (motif, confirmation, 409, lecture impossible) journalisés en
  `update` avec `metadata.refus`, comme les envois forgés de KAN-42.

# KAN-49 — Listes officielles PDF/Excel (éligibles, convoqués, résultats) et courriers aux candidats

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-49
- **Epic** : listes et exports (cas d'usage 4 du MVP)
- **Statut** : validée par défaut (réponses recommandées du PO) ; format à ajuster sur modèle SRM.
  Les questions ouvertes ci-dessous sont tranchées par la proposition par défaut ; la mise en
  page sera remplacée par le modèle fourni par une SRM (gabarit remplaçable, règle 14).

## Contexte

Les e-Concours publics (SRM) publient plusieurs listes officielles par poste : candidats
éligibles après vérification, candidats convoqués à l'oral, résultats. Les candidats reçoivent
aussi des courriers individuels (convocation à l'oral, lettre de non-retenue). Aujourd'hui ces
documents sont faits à la main à partir de l'export Excel KAN-37.

Existant réutilisé :

- **Décisions humaines** (KAN-13) : `Decision` (auteur, décision, motif, date), jamais modifiée ;
  la plus récente est « en vigueur ». Le moteur d'éligibilité ne reclasse **jamais** une
  candidature qui a une décision humaine (`run_eligibility`), mais il peut poser seul les statuts
  « éligible », « non éligible », « à vérifier » sur une candidature sans décision.
- **Statuts** (`Candidature.Statut`) : reçue, en analyse, éligible, non éligible, à vérifier,
  présélectionnée, convoquée, retenue, rejetée (« conservée au vivier » : spontanées seulement).
  Il n'existe **pas** de statut « liste d'attente ».
- **Export Excel** (KAN-37, `apps/exports/candidatures.py`) : neutralisation des cellules
  (`sanitize`), styles d'en-tête, écriture seule openpyxl, nom de fichier sans donnée
  personnelle, `Cache-Control: no-store`, journalisation `export`.
- **Audit** (KAN-14) : `role_required_logged` (refus en `access_denied`), `log_consultation`.
- **Polices auto-hébergées** (KAN-32, KAN-34) : `static/fonts/` (Roboto, Poppins, Noto Sans
  Arabic, woff2).

## User story

En tant que membre de la direction, je veux éditer, pour un poste de concours, les listes
officielles (éligibles, convoqués à l'oral, résultats) en PDF et en Excel, et générer les
courriers individuels (convocation à l'oral, lettre de non-retenue) un par un ou en lot, afin de
publier les étapes du concours et d'informer les candidats sans ressaisie, à partir des seules
décisions humaines enregistrées.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | Page « Listes et courriers » d'un poste, listes PDF/Excel, courriers unitaires et en lot. |
| direction | Idem. |
| `consultant`, `client` (vague 2) | Refusé : 403, refus journalisé (`access_denied`), aucun fichier. |
| non connecté | Redirection vers la connexion (`LoginRequiredMiddleware`), rien n'est journalisé. |

## Règles métier

### A. Contenu des listes (par poste de concours)

1. **Uniquement des décisions humaines.** Une candidature figure dans une liste si et seulement
   si sa **décision humaine en vigueur** (la plus récente) appartient aux statuts de la liste
   **et** que son statut actuel est égal à cette décision. Un statut posé par le moteur seul
   (verdict « éligible » sans décision) n'y figure jamais.
2. **Liste des candidats éligibles** : décision en vigueur « éligible », « présélectionnée »,
   « convoquée » ou « retenue » (le candidat a franchi l'éligibilité et n'a pas été écarté
   depuis).
3. **Liste des candidats convoqués à l'oral** : décision en vigueur « convoquée » ou « retenue »
   (un candidat retenu a été convoqué).
4. **Liste des résultats** : décision en vigueur « retenue ». La **liste d'attente** n'existe pas
   (aucun statut ne la porte) : hors périmètre, à ajouter avec un statut dédié (Q4).
5. Les listes reflètent l'**état au moment de l'édition** : un candidat rejeté après l'oral
   n'apparaît plus dans les éligibles ni les convoqués d'une édition ultérieure. Le fichier
   publié fait foi et doit être archivé par Mafoa.
6. **Colonnes** (PDF et Excel) : N° d'ordre (1, 2, 3…), N° de dossier (identifiant interne de
   la candidature, celui de l'export KAN-37), Nom et prénom (`nom_affiche`, KAN-46 règle 36).
   **Jamais** CIN, date de naissance, âge, sexe, région, ville, photo, email, téléphone,
   situation familiale, motif, verdict ou score.
7. **Tri** : alphabétique (`nom_normalise`, puis numéro de dossier) pour les trois listes. Aucun
   classement de mérite n'existe dans l'application (Q3).
8. Liste vide : document valide avec la mention « Aucun candidat dans cette liste. »

### B. Mise en page des listes

9. **En-tête** (première page et pages suivantes, répété) : entité organisatrice, intitulé du
   concours, poste (« référence — intitulé »), intitulé de la liste, date d'édition
   (JJ/MM/AAAA, heure de Casablanca), nombre de candidats et la mention « Document généré par
   Mafoa AI ».
10. **Pied de page PDF** : « Page x / y » sur chaque page, mention « Document généré par Mafoa
    AI ». En-tête de tableau répété à chaque page ; une ligne n'est jamais coupée entre deux
    pages.
11. **PDF** : A4 portrait, marges 18 mm, polices Roboto et Poppins auto-hébergées, couleurs
    neutres (anthracite et gris) ; **aucune charte d'un client réel**, aucun logo client.
12. **Excel** : un onglet nommé comme la liste ; lignes de titre (entité, concours, poste, liste,
    date d'édition, mention), une ligne vide, puis l'en-tête du tableau (gras, fond gris clair,
    figé) et une ligne par candidat ; neutralisation des cellules comme KAN-37 (règle 16) ;
    N° d'ordre et N° de dossier en nombres.
13. Langue des documents : **français** (langue des documents officiels des clients) ; tous les
    textes sont traduisibles (`{% translate %}`), une version arabe pourra être activée plus tard.
14. **Gabarit remplaçable** : les gabarits PDF sont dans un dossier unique
    (`templates/exports/pdf/<thème>/`, thème `mafoa` par défaut, réglage `EXPORTS_PDF_THEME`) et
    la feuille d'impression dans `static/exports/<thème>/impression.css`. Adopter le modèle d'une
    SRM = ajouter un thème, sans toucher aux vues ni aux règles. Le nom du thème compose des
    chemins : il doit respecter `^[a-z0-9_-]+$` (contrôle système en erreur `exports.E001`,
    revalidé à chaque rendu).

### C. Courriers individuels (PDF)

15. **Convocation à l'oral** : destinataires = candidatures dont la décision en vigueur est
    « convoquée » (règle 1). L'utilisateur saisit au moment de la génération la **date**, l'**heure**
    et le **lieu** de l'oral, tous obligatoires ; la date ne peut pas être antérieure à la date du
    jour (heure de Casablanca) ; lieu de 3 à 300 caractères. Le courrier reprend : entité
    organisatrice, concours, poste, N° de dossier, nom et prénom, date, heure et lieu, rappel
    « se munir d'une pièce d'identité et de la présente convocation ».
16. **Lettre de non-retenue** : destinataires = décision en vigueur « non éligible » ou
    « rejetée » (règle 1 : un verdict du moteur seul ne suffit jamais). **Motif générique** :
    « votre candidature n'a pas été retenue à l'issue de la procédure de sélection » ; jamais le
    motif interne de la décision, le verdict, la note ni les anomalies.
17. Ni CIN, ni date de naissance, ni contacts dans les courriers ; formule d'appel neutre
    « Madame, Monsieur ».
18. **Génération unitaire** : depuis la page « Listes et courriers », un bouton par destinataire →
    un PDF. **Génération en lot** : un bouton → une archive ZIP contenant un PDF par destinataire,
    dans l'ordre alphabétique. Pour la convocation, date, heure et lieu sont saisis une fois et
    valent pour le lot comme pour l'unitaire.
19. Une candidature qui n'est pas (ou plus) destinataire du courrier demandé → 404, aucun fichier.
    Lot sans destinataire → retour à la page avec un avertissement, aucun fichier, rien de
    journalisé.
20. **Plafonds** (rendus PDF faits dans la requête, temps et mémoire mesurés dans
    `docs/deploiement.md`) : liste PDF `EXPORT_LISTES_PDF_MAX` (3 000 par défaut ; au-delà,
    avertissement invitant à utiliser l'Excel) ; liste Excel `EXPORT_CANDIDATURES_MAX_ROWS`
    (KAN-37) ; lot de courriers `EXPORT_COURRIERS_MAX` (200 par défaut). Au-delà : aucun
    fichier, retour à la page avec un avertissement, rien de journalisé. Un lot est mis en page
    **par tranches** de `EXPORT_COURRIERS_TRANCHE` courriers (25 par défaut) pour borner la
    mémoire.
20 bis. **Anti double génération** : un seul rendu PDF (liste PDF, courrier unitaire ou lot) à
    la fois par utilisateur et par poste, par un verrou dans le cache (`EXPORT_VERROU_SECONDES`,
    300 s par défaut, libéré à la fin du rendu, même en erreur). Une seconde demande pendant le
    rendu : aucun fichier, retour à la page avec « Une génération de document est déjà en cours
    pour ce poste… », rien de journalisé. Les exports Excel ne sont pas verrouillés. Dans
    l'interface, les boutons de génération sont désactivés après le premier clic (script local
    `static/js/generation.js`, conforme à la CSP).

### D. Sécurité, journal, fichiers

21. Toutes les vues : `admin` et `direction` uniquement, contrôle côté serveur ; page et listes
    en `GET` seulement (405 sinon, `HEAD` compris : un `HEAD` ne produit ni document ni entrée
    de journal) ; courriers en `POST` avec jeton CSRF (405 en `GET`) ; poste d'un
    autre concours ou type inconnu → 404.
22. **Journal** : chaque document produit crée exactement une entrée `export` : objet = le poste
    (lot, liste) ou la candidature (courrier unitaire, libellé « Candidature #id » sans nom),
    `metadata` = `vue` (`liste_officielle` / `courrier`), `liste` ou `courrier` (type), `format`
    (`pdf`, `xlsx`, `zip`), `mode` (`unitaire` / `lot`, courriers), `concours_id`, `poste_id`,
    `nb_lignes` (listes) ou `nb_courriers` ; pour une convocation `date_oral` et `heure_oral`
    (jamais le lieu, texte libre). **Aucun** nom, CIN, email ni liste des candidatures dans
    `metadata`. La page « Listes et courriers » (qui affiche des noms) est une consultation
    journalisée (`view`, `vue = listes_courriers`).
23. Réponses : `Content-Disposition: attachment`, `Cache-Control: no-store`, types
    `application/pdf`, `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`,
    `application/zip`.
24. **Noms de fichiers sans donnée personnelle** :
    `liste-<type>-poste-<id>-AAAAMMJJ-HHMM.pdf|.xlsx`,
    `convocation-poste-<id>-dossier-<id>-AAAAMMJJ-HHMM.pdf`,
    `non-retenue-poste-<id>-dossier-<id>-AAAAMMJJ-HHMM.pdf`,
    `convocations-poste-<id>-AAAAMMJJ-HHMM.zip`, `non-retenues-poste-<id>-AAAAMMJJ-HHMM.zip`
    (fichiers du ZIP : `<type>-dossier-<id>.pdf`). Seul le numéro de dossier interne apparaît.
25. **Aucun accès réseau** pendant la génération PDF : le chargeur de ressources de WeasyPrint
    n'accepte que les fichiers statiques locaux (feuille d'impression, polices) ; toute autre URL
    (http, https, file hors statiques, data) est refusée et la ressource ignorée. Parmi les
    fichiers statiques, seuls les dossiers `exports/` et `fonts/` et les extensions `.css`,
    `.woff2`, `.woff`, `.ttf`, `.png`, `.svg` sont acceptés.

### E. Écrans

26. Liste des candidatures d'un poste : bouton secondaire « Listes et courriers » dans l'en-tête.
27. Page « Listes et courriers » du poste (fil d'Ariane : Tableau de bord › concours › poste ›
    Listes et courriers) :
    - carte « Listes officielles » : une ligne par liste (intitulé, règle d'inclusion, nombre de
      candidats, boutons « PDF » et « Excel ») et le rappel « Seules les décisions humaines en
      vigueur sont prises en compte ; un verdict du moteur n'est jamais une décision » ;
    - carte « Convocations à l'oral » : formulaire date / heure / lieu, bouton principal
      « Générer toutes les convocations (ZIP) », puis la liste des destinataires (N° de dossier,
      nom) avec un bouton « PDF » chacun ;
    - carte « Lettres de non-retenue » : rappel du motif générique, bouton « Générer toutes les
      lettres (ZIP) » et liste des destinataires avec un bouton « PDF » chacun.

## Critères d'acceptation

Jeu de données fictif : concours C (SRM fictive) avec poste P1 et poste P2 ; candidatures de P1 :
E1 (décision « éligible »), E2 (décision « présélectionnée »), V (décision « convoquée »), R
(décision « retenue »), N (décision « non éligible »), J (décision « rejetée »), M (statut
« éligible » posé par le moteur, sans décision), X (décision « convoquée » puis « rejetée ») ;
utilisateurs `dir1` (direction), `admin1`, `cons1` (consultant).

**Permissions**

- **CA1** — Un utilisateur non connecté est redirigé vers la connexion pour chaque URL.
- **CA2** — `cons1` reçoit 403 sur chaque URL, sans fichier, et une entrée `access_denied` est
  créée.
- **CA3** — `admin1` et `dir1` obtiennent la page, les listes et les courriers.

**Listes**

- **CA4** — La liste des éligibles contient E1, E2, V, R, ni N, J, M, X ; celle des convoqués V
  et R ; celle des résultats R seulement.
- **CA5** — Les lignes sont triées par ordre alphabétique du nom, numérotées 1, 2, 3…
- **CA6** — Aucun en-tête ni cellule ne contient CIN, date de naissance, sexe, région, ville,
  email ou téléphone (valeurs repères).
- **CA7** — Le PDF est un PDF valide (lu par pypdf), avec l'en-tête (entité, concours, poste,
  intitulé de liste, date d'édition, mention « Document généré par Mafoa AI ») et « Page 1 / n » ;
  une liste longue tient sur plusieurs pages, chaque page porte « Page x / n ».
- **CA8** — L'Excel a un onglet, les lignes de titre, l'en-tête (« N° d'ordre », « N° de
  dossier », « Nom et prénom ») figé et une ligne par candidat ; un nom commençant par `=` est
  neutralisé.
- **CA9** — Une liste vide produit un document valide avec « Aucun candidat dans cette liste. ».

**Courriers**

- **CA10** — Convocation unitaire de V avec date, heure et lieu : un PDF contenant le nom, le N°
  de dossier, la date, l'heure et le lieu.
- **CA11** — Convocation sans date, sans heure, sans lieu, ou avec une date passée : aucun
  fichier, la page est réaffichée avec l'erreur, rien n'est journalisé.
- **CA12** — Convocation en lot : un ZIP avec un PDF par candidature « convoquée » (V seulement,
  pas R) ; lettres de non-retenue en lot : N et J, jamais M.
- **CA13** — La lettre de non-retenue ne contient pas le motif interne de la décision.
- **CA14** — Courrier demandé pour une candidature non destinataire (M, ou une candidature de
  P2) : 404.

**Journal, fichiers, réseau**

- **CA15** — Chaque génération crée exactement une entrée `export` avec les métadonnées de la
  règle 22, sans nom, CIN, email ni identifiants de candidatures dans `metadata`.
- **CA16** — Les noms de fichiers suivent la règle 24 et ne contiennent aucun nom de candidat.
- **CA17** — Toutes les réponses portent `Cache-Control: no-store` et `Content-Disposition:
  attachment`.
- **CA18** — Pendant la génération, aucune connexion réseau n'est ouverte ; une ressource
  externe (`https://…`) dans un gabarit est refusée par le chargeur.
- **CA19** — `POST` ou `HEAD` sur la page ou une liste et `GET` sur un courrier répondent 405
  (aucun journal) ; un poste d'un autre concours répond 404.
- **CA20** — La page « Listes et courriers » affiche les compteurs, les boutons et les
  destinataires ; sa consultation est journalisée (`view`, `listes_courriers`).
- **CA21** — Au-delà de `EXPORT_LISTES_PDF_MAX`, la liste PDF est refusée avec un
  avertissement, l'Excel reste disponible ; au-delà de `EXPORT_COURRIERS_MAX`, le lot est
  refusé ; un lot est rendu par tranches de `EXPORT_COURRIERS_TRANCHE`.
- **CA22** — Une génération PDF en cours pour le même utilisateur et le même poste fait refuser
  la seconde (avertissement, aucun fichier, aucun journal) ; le verrou est libéré après le rendu,
  même en erreur ; les boutons sont désactivés après le premier clic.
- **CA23** — Un thème `EXPORTS_PDF_THEME` hors `^[a-z0-9_-]+$` lève l'erreur système
  `exports.E001` ; le chargeur refuse un fichier statique hors `exports/` / `fonts/` ou d'une
  extension non autorisée.

## Cas limites et erreurs

- **Décision en vigueur différente du statut** (données importées) : la candidature est exclue
  (règle 1).
- **Candidature absente du site** (KAN-46) : la décision humaine reste valable, elle figure dans
  les listes.
- **Nom vide** : « Candidat #id » (`nom_affiche`).
- **Concours terminé** : listes et courriers restent disponibles (lecture).
- **Police introuvable** (gabarit de thème incomplet) : WeasyPrint se rabat sur une police
  système ; jamais de téléchargement.
- **Très gros lot ou très longue liste** : plafonds (règle 20) ; au-delà, export Excel ou
  génération en plusieurs fois (liste filtrée côté client hors périmètre).
- **Double clic, onglet dupliqué** : verrou (règle 20 bis).

## Traçabilité et conformité

- **Journal d'audit** : action `export` par document (règle 22) ; consultation de la page en
  `view` ; refus en `access_denied`.
- **Données personnelles (loi 09-08 / CNDP)** : minimisation stricte — nom et prénom et numéro
  de dossier seulement (listes destinées à être publiées) ; ni CIN ni date de naissance par
  défaut. Nom de fichier anonyme, `no-store`. Les documents quittent ensuite l'application :
  leur publication et leur conservation relèvent des procédures de Mafoa et du client.
- **IA** : non utilisée. Les listes ne reposent que sur des décisions humaines (CLAUDE.md §6,
  humain dans la boucle).
- **Biais** : aucun critère ni colonne fondé sur le sexe, l'âge, la région, la photo ou la
  situation familiale.

## Hors périmètre

- Modèle officiel d'une SRM (logo, charte, mentions légales) : à intégrer comme thème (règle 14)
  dès réception du modèle.
- Liste d'attente (pas de statut), classement par ordre de mérite, publication sur le site.
- Envoi des courriers par email ou WhatsApp (vague 2), signature électronique.
- Listes et courriers pour les offres d'emploi (recrutement privé).
- Documents en arabe (textes prêts à traduire).
- Archivage dans l'application des documents publiés.

## Questions ouvertes

Toutes tranchées par la proposition par défaut (réponses recommandées du PO).

- [x] **Q1 — Identifiant du candidat dans les listes** : *Défaut* : numéro de dossier interne,
  pas de CIN (même masquée). *Alternative* : CIN partiellement masquée si un client l'exige.
- [x] **Q2 — Qui figure dans « éligibles » et « convoqués »** : *Défaut* : statuts atteints et
  non remis en cause (règles 2 et 3), état au moment de l'édition.
- [x] **Q3 — Tri** : *Défaut* : alphabétique pour les trois listes (pas de classement de mérite).
- [x] **Q4 — Liste d'attente** : *Défaut* : non livrée (pas de statut) ; story à créer.
- [x] **Q5 — Format des courriers** : *Défaut* : PDF unitaire et ZIP d'un PDF par candidat.
- [x] **Q6 — Mise en page** : *Défaut* : sobre et neutre « Mafoa AI », remplaçable par thème.

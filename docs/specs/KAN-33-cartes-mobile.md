# KAN-33 — Liste des candidatures en cartes sur mobile

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-33
- **Epic** : E2 — Écrans concours et éligibilité (suite de KAN-32 ; à confirmer dans Jira)
- **Statut** : validée — choix par défaut retenus par le PO le 2026-12-16 (consigne : prendre
  les réponses recommandées, ajustement possible après).

## Contexte

Depuis KAN-32, les listes de candidatures sont des tableaux `.table-wrap` + `.table-data`
qui défilent horizontalement sur mobile. Sur un écran de 390 px, seules les colonnes
« Candidat » et « Date de candidature » sont visibles : le statut, le verdict d'éligibilité et
les anomalies — l'essentiel de l'explicabilité — sont hors écran.

Listes concernées (même gabarit de résultats, même fragment HTMX) :

- liste des candidatures d'un poste de concours (`recruitment/_candidatures_resultats.html`,
  incluse par `poste_candidatures.html`, avec cases d'actions en lot KAN-15) ;
- liste des candidatures d'une offre d'emploi (même gabarit, incluse par `offre_detail.html`,
  colonne « Adéquation » en plus, sans actions en lot) ;
- liste des candidatures spontanées (`recruitment/_spontanees_resultats.html`, KAN-39), de
  structure identique (tri par en-tête, pagination, fragment HTMX).

## User story

En tant que membre de la direction consultant l'application sur mon téléphone, je veux voir
chaque candidature sous forme de carte lisible sans défilement horizontal, afin de repérer
d'un coup d'œil son statut, son verdict et ses anomalies.

## Rôles et permissions

Inchangés (KAN-10, KAN-38, KAN-39) :

| Rôle | Accès |
|---|---|
| admin | liste (page et fragment HTMX) |
| direction | liste (page et fragment HTMX) |
| non connecté / consultant / client | refusé (redirection connexion ou 403), aucune donnée |

## Règles métier

1. **Un seul balisage** : la carte est le même `<tr>` que la ligne du tableau, mis en forme
   par CSS sous le point de rupture `md` (< 768 px). Aucune donnée n'est dupliquée dans le
   HTML : une seule case de sélection par candidature (pas de double envoi `ids` vers le
   formulaire `lot`), un seul lien vers la fiche.
2. **À partir de `md` (≥ 768 px), le tableau est strictement inchangé** : les règles de carte
   sont toutes dans une requête média `max-md` de `frontend/app.css`.
3. Contenu d'une carte : case de sélection (si les actions en lot sont actives), nom du
   candidat (lien vers la fiche, seul lien de la carte), puis une ligne « libellé : valeur »
   par colonne du tableau, dans le même ordre : date de candidature, statut (avec le badge
   « absente du site » le cas échéant), verdict, anomalies (nombre + gravité maximale, ou
   « Aucune anomalie »), et « Adéquation » sur la page d'une offre. Les candidatures spontanées gardent
   leurs colonnes (situation actuelle, secteur, pays de recherche, pièces, statut, anomalies).
4. **Minimisation** : aucune donnée supplémentaire par rapport au tableau (ni CIN, ni date de
   naissance, ni ville, ni région, ni sexe, ni email, ni téléphone).
5. Les libellés des lignes viennent d'attributs `data-label` traduits (`{% translate %}`)
   et sont affichés par CSS (`content: attr(data-label)`). Seule exception : sans anomalie,
   la cellule contient le texte « Aucune anomalie » réservé aux lecteurs d'écran dans le
   tableau (`sr-only`) et rendu visible en carte (`visible-en-carte`), comme pour les
   spontanées. **Sémantique de tableau explicite** : `display: block` faisant perdre la sémantique de
   tableau à Safari et Firefox, le balisage porte des rôles ARIA explicites (`role="table"`,
   `rowgroup`, `row`, `columnheader`, `cell`), sans effet sur le rendu bureau.
6. Le tri reste disponible sur mobile : l'en-tête du tableau devient une barre « Trier par »
   avec les mêmes liens (`data-tri`), l'état actif restant porté par `aria-sort`. Les colonnes
   non triables (spontanées) n'apparaissent pas dans cette barre. La case « tout sélectionner »
   (actions en lot, affichée par `lot.js`) y occupe sa propre ligne avec le libellé visible
   « Tout sélectionner » (`data-libelle-carte`).
7. Une candidature au verdict « à vérifier » garde son liseré ambre de début de ligne,
   porté par la carte entière (`data-a-verifier`).
8. Accessibilité : la carte n'est pas un lien (pas de lien imbriqué), cibles ≥ 36 px pour la
   case et les liens de tri, focus visible ; mise en page en propriétés logiques (prête RTL).
9. Aucun JavaScript nouveau, aucun style ni script en ligne (CSP inchangée).

## Critères d'acceptation

- **CA1** — Étant donné la liste d'un poste, quand elle est rendue, alors chaque ligne
  `tr[data-candidature-id]` porte la classe de carte (conteneur `.table-cartes`) et ses
  cellules date, statut, verdict et anomalies portent un `data-label` non vide
  (« Date de candidature », « Statut », « Verdict d’éligibilité », « Anomalies »).
- **CA2** — La cellule du nom (`data-col="candidat"`) contient exactement un lien, vers la
  fiche candidature ; la ligne `tr` n'est ni un lien ni dans un lien.
- **CA3** — Avec les actions en lot actives (poste), chaque ligne contient exactement une case
  `input[name=ids][form=lot]` ; la page n'en contient pas plus que de candidatures affichées.
- **CA4** — Une candidature sans anomalie a une cellule anomalies dont le seul contenu est
  `<span class="sr-only visible-en-carte">Aucune anomalie</span>` ; une candidature au
  verdict « à vérifier » porte `data-a-verifier`.
- **CA4 bis** — Le tableau porte `role="table"`, `thead`/`tbody` `role="rowgroup"`, chaque
  `tr` `role="row"`, chaque `th` `role="columnheader"`, chaque `td` `role="cell"`
  (poste, offre, spontanées).
- **CA5** — Les valeurs affichées (nom, date, statut, verdict, anomalies) sont identiques à
  celles du tableau KAN-10 ; aucune donnée sensible (CIN, date de naissance, ville, région,
  email, téléphone) n'apparaît dans la page ni dans le fragment.
- **CA6** — Le fragment HTMX (`HX-Request`) contient les mêmes cartes, toujours sans
  `<html>` ; les attributs `hx-target="#resultats"` de la page et le formulaire `filtres`
  sont inchangés ; l'en-tête de tri porte `data-libelle-tri` et garde ses liens `data-tri` ;
  la case « tout sélectionner » porte `data-libelle-carte="Tout sélectionner"`.
- **CA7** — La page d'une offre affiche la même mise en carte, avec `data-label="Adéquation"`,
  sans case de sélection.
- **CA8** — La liste des candidatures spontanées est mise en carte, chaque cellule de
  données a un `data-label` ; les en-têtes non triables portent `data-sans-tri`.
- **CA9** — Permissions inchangées : consultant et client 403 (page et fragment), non
  connecté redirigé vers la connexion.
- **CA10** — Gabarits : libellés via `{% translate %}`, aucune classe `ml-`/`mr-`/`pl-`/`pr-`/
  `left-`/`right-`/`text-left`/`text-right`, aucun attribut `style` ni gestionnaire `on…`.
- **CA11** — `static/css/app.css` compilé contient les règles `.table-cartes` dans une
  requête média limitée aux écrans < 768 px ; à 1280 px, le rendu est identique au pixel près
  à celui de `main` (contrôle visuel Playwright).

## Cas limites et erreurs

- Liste vide, aucun résultat après filtre : messages actuels inchangés (pas de carte).
- Nom très long : retour à la ligne dans la carte (pas de troncature sur mobile).
- Plusieurs badges (statut + absente du site) : ils passent à la ligne dans la valeur.

## Traçabilité et conformité

- Journal d'audit : inchangé (consultation de liste déjà journalisée par les vues).
- Données personnelles : uniquement celles déjà affichées dans le tableau ; minimisation.
- IA : non utilisée.
- Biais : sans objet.

## Hors périmètre

- Autres tableaux (journal d'audit, offres, dossiers à vérifier, grilles) : à traiter dans
  une story distincte si besoin.
- Tri par menu déroulant ou bouton « Filtres » repliable sur mobile.

## Questions ouvertes

- [x] Inclure la liste des candidatures spontanées : **oui** (même structure).
- [x] Ordre des lignes dans la carte : **ordre des colonnes du tableau**, la date vient juste
  après le nom.
- [x] Barre « Trier par » sur mobile : **conservée**.

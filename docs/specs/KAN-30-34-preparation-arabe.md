# KAN-30 et KAN-34 — Préparation de l’interface arabe

- **Tickets** : https://othmane-smyej.atlassian.net/browse/KAN-30 (libellés en dur) et
  https://othmane-smyej.atlassian.net/browse/KAN-34 (police arabe, ordre bidirectionnel)
- **Epic** : E2 — Écrans (suite de KAN-32 ; à confirmer dans Jira)
- **Statut** : validée — choix par défaut retenus par le PO le 2026-12-16 (consigne : prendre
  les réponses recommandées, ajustement possible après).

## Contexte

L’interface est en français, i18n Django activée, `ar` déclaré dans `LANGUAGES` et `base.html`
positionne `dir="rtl"` pour l’arabe (KAN-32). Trois manques empêchent d’ouvrir l’arabe :

1. des textes visibles sont écrits en dur dans certains gabarits, donc absents du catalogue
   (`locale/ar/LC_MESSAGES/django.po`) ;
2. aucune police arabe n’est servie : la pile se replie sur les polices système
   (`Segoe UI`, `Tahoma`), absentes ou disparates selon les postes ;
3. en `rtl`, les valeurs mixtes sont réordonnées par l’algorithme bidi Unicode : une date avec
   heure « 15/09/2026 22:25 » s’affiche « 22:25 15/09/2026 », un seuil « ≥ 5,00 an(s) »
   devient « an(s) 5,00 ≤ », un compteur « 0 / 2000 » devient « 2000 / 0 ».

Le PO a décidé d’activer l’arabe **après** la mise en production : la traduction des chaînes
relève d’un traducteur humain. Ce ticket prépare le terrain sans rien traduire.

## User story

En tant que membre de la direction lisant l’application en arabe (à terme), je veux une
interface entièrement traduisible, une typographie arabe soignée et des dates, notes et
identifiants lisibles dans le bon ordre, afin de travailler aussi bien qu’en français.

## Rôles et permissions

Inchangés : aucune vue, aucune URL, aucune permission n’est modifiée.

| Rôle | Accès |
|---|---|
| admin | inchangé |
| direction | inchangé |
| non connecté / autre rôle | inchangé (redirection connexion ou 403) |

## Règles métier

### KAN-30 — Libellés

1. Tout texte visible d’un gabarit (`templates/**/*.html`) passe par `{% translate %}` ou
   `{% blocktranslate %}`, y compris les attributs `title`, `aria-label`, `placeholder`, `alt`
   et le `value` des boutons `<input type="submit|button|reset">`.
2. Exceptions documentées (dans le test) : noms de marque « Mafoa Management », « Mafoa AI »,
   « AI ». Les valeurs techniques (`value` des champs cachés, codes) ne sont pas des textes.
3. Gabarits traités : page de connexion (phrase d’accès réservé), activation d’invitation,
   fiche utilisateur et réinitialisation TOTP de l’administration Django, pied d’analyse
   d’adéquation (« prompt », « p. » avec contexte `page`). Le tableau de bord, cité par le
   ticket, était déjà traduit sur `main` : il est couvert par le test.
4. Un test analyse les fichiers et échoue si un texte français en dur réapparaît.
5. Le catalogue arabe est mis à jour par `makemessages` ; **les `msgstr` restent vides**
   (traducteur humain, activation après la mise en production).
6. Le rendu français est **inchangé au pixel près** (msgid = texte d’origine).

### KAN-34 — Police arabe

7. Noto Sans Arabic (SIL Open Font License 1.1, `@fontsource/noto-sans-arabic` 5.3.1),
   auto-hébergée en woff2 dans `static/fonts/`, licence copiée à côté
   (`LICENSE-noto-sans-arabic.txt`). Graisses 400, 500, 600, 700 ; **sous-ensembles arabe et
   latin uniquement** (8 fichiers, environ 250 Ko au total).
8. `@font-face` avec `font-display: swap` et `unicode-range` : une page en français ne
   télécharge aucun fichier Noto. Aucun CDN : la CSP reste `font-src 'self'`.
9. Quand `lang="ar"`, Noto Sans Arabic est **en tête de pile** pour le texte courant et les
   titres (`html:lang(ar)` et éléments `font-sans` / `font-display` / composants de titre) :
   lettres arabes et latines dans une même famille, Roboto en repli. La pile française
   (Roboto, Poppins) est inchangée.
10. En arabe, l’interlettrage (`tracking-*`, sur-titres, en-têtes de tableau) est neutralisé :
    il casse la liaison des lettres arabes.

### KAN-34 — Ordre bidirectionnel

11. Les valeurs mixtes sont isolées du sens du paragraphe par deux filtres de gabarit
    (`apps/recruitment/templatetags/bidi.py`, `{% load bidi %}`) :
    - `|ltr` : toujours de gauche à droite (dates, heures, identifiants, CIN, email,
      téléphone, empreintes, numéros de page) — caractères Unicode LRI … PDI ;
    - `|isole` : sens du premier caractère fort (texte libre mêlant chiffres et mots :
      « attendu », « constaté », « raison » des critères, tailles de fichier, dates
      extraites, clôture d’un poste « 15/10/2026 à 22:59 » construite en Python) —
      caractères FSI … PDI.
12. **Toutes** les dates affichées passent par `|ltr` (57 occurrences), y compris dans les
    `{% blocktranslate with d=…|date:"…"|ltr %}`. Exceptions : valeurs ISO des champs
    `<input type="date">` et l’infobulle `title` de la marque d’absence (date seule).
13. Les blocs numériques déjà isolés par `dir="ltr"` (notes « 83,3 / 100 », pondérations,
    adresses IP) sont conservés ; ajout de `dir="ltr"` sur les compteurs de motif
    (« 0 / 2000 »), le score des analyses d’adéquation précédentes et le couple
    « note / 100 · contribution » des critères d’adéquation.
14. Choix technique : caractères d’isolement plutôt qu’un élément `<bdi>`. Un élément coupe
    le texte en segments mis en forme séparément, ce qui décalait d’une fraction de pixel
    certains glyphes en français (constaté aux captures) ; les caractères d’isolement,
    invisibles et sans chasse, n’ont pas cet effet.
15. **Isolants en langue RTL uniquement** (`get_language_bidi()`) : en français, les filtres
    rendent la valeur telle quelle. Les caractères invisibles partiraient sinon avec un
    copier-coller (email dans un client mail, CIN dans une recherche, date dans Excel). Les
    `dir="ltr"` sont des attributs, sans effet sur le texte copié : ils restent dans toutes
    les langues. Les exports (Excel, CSV) et les données JSON (journal d’audit, détails
    d’éligibilité) n’en contiennent jamais, quelle que soit la langue.
16. Aucun style ni script en ligne ; aucun JavaScript nouveau.

## Critères d’acceptation

- **CA1** — Aucun gabarit HTML ne contient de texte visible en dur (texte, `title`,
  `aria-label`, `placeholder`, `alt`, `value` de bouton), hors exceptions de marque.
- **CA2** — L’analyse repère un texte en dur dans un gabarit d’essai et ignore traductions,
  commentaires, scripts, champs cachés et marque.
- **CA3** — Le catalogue `ar` contient les nouvelles chaînes, `msgstr` vides.
- **CA4** — Huit fichiers woff2 Noto Sans Arabic (arabe et latin, 400 à 700) et la licence
  OFL sont présents ; aucun autre sous-ensemble.
- **CA5** — Le CSS source et compilé déclarent huit `@font-face` Noto Sans Arabic locaux
  avec `font-display: swap` et `unicode-range`, sans URL externe ; `font-src` reste `'self'`.
- **CA6** — Avec `lang="ar"`, Noto Sans Arabic est la première police du texte courant et
  des titres ; la pile française est inchangée.
- **CA7** — En arabe, sur la fiche et la liste des candidatures, une date avec heure est
  rendue isolée (`LRI 15/09/2026 22:25 PDI`) ; jamais « 22:25 15/09/2026 ».
- **CA7 bis** — En français, la fiche, la liste des candidatures, le détail du concours, les
  spontanées et le tableau de bord ne contiennent aucun caractère U+2066 à U+2069.
- **CA7 ter** — Exports Excel (poste, concours, journal), CSV du journal et JSON stockés
  (journal d’audit, détails d’éligibilité) : aucun caractère d’isolement, en français comme
  en arabe.
- **CA8** — Toute date affichée dans les gabarits passe par `|ltr` (hors exceptions 12).
- **CA9** — En arabe, email et CIN sont isolés en `ltr` ; attendu / constaté des critères sont isolés.
- **CA10** — À 1280 px (et 390 px), le rendu français des écrans principaux est identique
  au pixel près avant et après (captures Playwright, `deviceScaleFactor` 1).

## Cas limites et erreurs

- Valeur vide : les filtres la renvoient telle quelle pour que `|default:"—"` s’applique.
- Textes produits en Python (raisons d’anomalie, messages flash, libellés de choix) : hors
  de ce ticket (gabarits seulement) ; ils restent en français et ne sont pas isolés.
- Copier-coller : en français, rien n’est ajouté ; en arabe, les caractères d’isolement
  invisibles sont copiés avec la valeur (prix de l’ordre correct à l’écran).
- Valeur contenant du HTML (`<script>` dans un email ou un « constaté ») : échappée puis
  isolée en arabe (test d’intégration) ; les filtres respectent `{% autoescape off %}`
  (`needs_autoescape`, échappement seulement si l’autoescape est actif).
- Futures traductions : un test échoue si un `msgstr` non vide n’a pas exactement les mêmes
  balises HTML et variables (`%(x)s`, `{x}`) que son `msgid` ; une forme plurielle arabe peut
  omettre le nombre (formes zéro, un, deux) mais jamais inventer de variable.

## Note pour l’activation de l’arabe

À relire avant d’ouvrir l’arabe aux utilisateurs : dans l’interface arabe, un email, une CIN,
un téléphone ou une date **copiés depuis l’écran** emportent les caractères d’isolement
invisibles (U+2066 à U+2069). Collés dans un client mail, une recherche ou Excel, ils peuvent
faire échouer l’envoi, la recherche ou la saisie. Pistes à trancher à ce moment-là : bouton
« Copier » qui copie la valeur brute (`copier.js` existe déjà), information des utilisateurs,
ou nettoyage côté réception (recherche de l’application qui ignore U+2066 à U+2069). Les
exports Excel / CSV et les données JSON n’en contiennent jamais.

## Traçabilité et conformité

- Journal d’audit : aucun changement.
- Données personnelles : aucune donnée supplémentaire affichée.
- IA : non utilisée.
- Biais : sans objet.

## Hors périmètre

- Traduction arabe des chaînes (traducteur humain) et activation du sélecteur de langue.
- Chaînes Python non marquées pour traduction (`apps/**`), JavaScript (`static/js/`).
- Chiffres arabes orientaux (٠١٢…) : les chiffres restent occidentaux, comme sur le site.

## Questions ouvertes

- [x] Isolement par caractères Unicode plutôt que `<bdi>` : retenu pour le rendu français
  inchangé au pixel près.
- [ ] Graisses Noto : 400 à 700 (comme Poppins) ; 500 utile pour `font-medium`. À réduire
  si le poids des pages devient un sujet.

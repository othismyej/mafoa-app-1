# KAN-50 — Textes traduisibles produits en Python et en JavaScript

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-50
- **Epic** : E2 — Écrans (suite de KAN-30 et KAN-34 ; à confirmer dans Jira)
- **Statut** : validée par défaut le 2026-12-29 (consigne du PO : choix recommandés retenus,
  ajustables après relecture).

## Contexte

KAN-30 a rendu traduisibles tous les textes des gabarits. Restent les textes **produits en
Python** (libellés de modèles et de choix, messages, erreurs de formulaires, textes construits
dans les vues et services) et **en JavaScript** (`static/js/*.js`). Beaucoup passaient déjà par
`gettext` (messages flash, refus HTMX, filtres, présentation des anomalies) ; ce ticket couvre le
reste et pose des tests qui empêchent toute régression. C’est la dernière étape avant
d’ouvrir l’arabe, **activé après la mise en production** (traducteur humain) : rien n’est
traduit ni activé ici.

## User story

En tant que membre de la direction lisant l’application en arabe (à terme), je veux que les
libellés, statuts, messages et erreurs produits par le serveur et par le navigateur soient
traduisibles, afin que l’interface arabe ne mêle pas de français.

## Rôles et permissions

Inchangés : aucune vue ni permission modifiée. Une seule URL ajoutée, le catalogue JavaScript.

| Rôle | Accès |
|---|---|
| admin | inchangé |
| direction | inchangé |
| non connecté / autre rôle | inchangé ; `/i18n/js/` est public comme le reste de `/i18n/` (aucune donnée) |

## Règles métier

### Python

1. **Modèles** : `verbose_name` (positionnel ou nommé), `verbose_name_plural`, `help_text`,
   libellés des `TextChoices` / `IntegerChoices`, `choices` en liste, `violation_error_message`
   des contraintes et `ValidationError` passent par `gettext_lazy` (évalués à l’import).
   Noms des applications (`AppConfig.verbose_name`) aussi.
2. **Administration** : titres des groupes de champs (`fieldsets`), `@admin.display(description=…)`,
   messages et titres des vues d’administration propres (réinitialisation TOTP, lien
   d’invitation).
3. **Formulaires** : `label`, `help_text`, erreurs (`add_error`, `ValidationError`).
4. **Messages et refus** : `messages.*`, refus de suppression d’un candidat (KAN-22),
   refus de réinitialisation TOTP (KAN-18), création de compte par invitation.
5. **Textes construits** : sources de la vérification d’éligibilité (« Données déclarées »,
   « Pièces extraites », « p. » avec le contexte `page`), libellés des blocages de suppression.
6. **Contextes** (`pgettext`) pour les mots ambigus : « modèle » au sens « modèle de données »
   (`pgettext_lazy("modèle de données", "modèle")`), « p. » (`page`), comme « Note »
   (`note sur grille`) dans KAN-30. Les autres libellés courts des modèles sont des noms de
   champ sans ambiguïté dans leur écran.
7. Gabarit des phrases : variables nommées (`%(n)s`) et jamais de concaténation de morceaux
   traduits, pour que le traducteur puisse réordonner la phrase.

### Valeurs stockées : traduire à l’affichage, jamais à l’écriture

8. Aucun texte écrit en base ne change de valeur. Les libellés de choix étant désormais
   traduisibles, tout ce qui est **stocké, envoyé à l’IA ou sert d’empreinte** est produit dans
   la **langue de stockage** (`LANGUAGE_CODE`, le français), quelle que soit la langue de
   l’utilisateur (`apps/langue.py` : `langue_de_stockage()`, `@en_langue_de_stockage`) :
   - journal d’audit : `object_repr` (y compris `str(obj)` et `consultation_repr`, qui
     utilise le `verbose_name`), acteur, avant / après et métadonnées (libellés traduisibles
     figés en texte, clés comprises) ;
   - export CSV (en flux, consommé après la vue) et Excel du journal d’audit : colonnes
     « Action » et « Type d’objet » en français (`row_for`) ;
   - consultation d’une liste de l’administration (« Administration : <modèle> ») ;
   - export du droit d’accès remis au candidat (KAN-22) ;
   - exports Excel des candidatures (KAN-37, poste et concours) : documents remis aux clients,
     générés sous `translation.override("fr")` comme les listes et courriers PDF de KAN-49 ;
   - descriptions des anomalies détectées (KAN-42), y compris l’anomalie « pièce présente mais
     illisible (emplacement non autorisé) » créée par la synchronisation (KAN-27) ;
   - entrée de l’IA : poste et critères envoyés à la notation (KAN-47 : `poste_envoye`,
     `criteres_envoyes`), valeurs propres au candidat interdites en sortie
     (`valeurs_candidat` : libellé du sexe comparé à la réponse de l’IA), exigences de l’offre et leur
     empreinte (KAN-43), analyse d’adéquation stockée, préparation de la lecture d’une pièce
     (KAN-41).
9. Explications fixes des moteurs, stockées en français : traduites **à l’affichage** si elles
   sont connues (`apps/evaluation/libelles_stockes.py`) — libellés des critères d’éligibilité,
   raisons fixes du moteur d’éligibilité, raisons d’état d’une note sur grille. La
   correspondance porte sur le texte stocké lui-même (jamais sur le code du critère : un
   libellé stocké différent, par exemple d’une ancienne version du moteur, reste affiché tel
   quel). Un texte inconnu (phrase composée de valeurs, texte de l’IA, saisie humaine) est
   affiché tel quel, jamais passé au catalogue.
10. Les phrases composées de valeurs et stockées (raisons détaillées d’éligibilité,
    descriptions d’anomalies, analyses d’adéquation) **restent en français** : les traduire
    exigerait de stocker un code et ses paramètres (voir Hors périmètre).

### JavaScript

11. Les chaînes affichées par `static/js/*.js` passent par le catalogue JavaScript de Django
    (`JavaScriptCatalog`, domaine `djangojs`, URL `/i18n/js/`) : `gettext`, `ngettext`,
    `interpolate`. Seule chaîne concernée aujourd’hui : le compteur des actions en lot
    (`lot.js`), dont le pluriel suit désormais la règle de la langue (six formes en arabe) ;
    en français, 0 reste au singulier comme le filtre `accord`.
12. CSP respectée : le catalogue est un fichier de script de la même origine (`script-src
    'self'`), chargé par `<script src defer>` avant `lot.js`, uniquement sur les pages qui en ont
    besoin ; aucun script en ligne, aucune modification de la CSP.
13. Les autres scripts n’affichent aucun texte propre : le bouton « Copier » lit son message
    dans un attribut `data-copie-ok` traduit par le gabarit (KAN-30).

### Catalogue

14. `locale/ar/LC_MESSAGES/django.po` régénéré et `djangojs.po` ajouté par `makemessages`
    (dossiers ignorés : `.venv`, `node_modules`, `tests`, `config`, `ai`, `integrations`,
    `deploy`, et `static/vendor` pour le JavaScript) ; **`msgstr` vides**.

## Critères d’acceptation

- **CA1** — Une analyse AST d’`apps/` échoue si un littéral français est passé sans `gettext`
  à `messages.*`, à `ValidationError`, à un `label=` de champ de formulaire, à `verbose_name`
  (nommé, positionnel ou en `Meta`), `verbose_name_plural`, `help_text`, ou comme libellé de
  choix ; exceptions listées et justifiées dans le test.
- **CA2** — L’analyse repère un littéral en dur dans un code d’essai et ignore les textes
  traduits.
- **CA3** — Aucun littéral français affiché dans `static/js/*.js` hors d’un appel `gettext` /
  `ngettext` / `pgettext` ; `lot.js` utilise `ngettext`.
- **CA4** — `/i18n/js/` répond un script JavaScript (sans `<script>` en ligne ni `eval`) ; les
  pages des lots le chargent avant `lot.js`, depuis la même origine.
- **CA5** — Langue `ar` forcée avec un catalogue de test : un libellé de choix, un
  `verbose_name`, un message flash, un libellé de critère d’éligibilité stocké et une chaîne
  JavaScript sont rendus traduits.
- **CA6** — Langue `ar` forcée : le journal d’audit, l’export du droit d’accès et les entrées de
  l’IA restent en français.
- **CA9** — Langue `ar` forcée avec un catalogue de test : les en-têtes et noms d’onglets des
  exports Excel KAN-37 (poste, concours et « Synthèse ») restent en français.
- **CA7** — Le catalogue `ar` contient les nouvelles chaînes, `msgstr` vides ; `djangojs.po`
  existe.
- **CA8** — Rendu français inchangé : tous les tests existants passent ;
  `makemigrations --check` est vide (les libellés paresseux sont sérialisés à l’identique).

## Cas limites et erreurs

- `gettext("")` renvoie l’en-tête du catalogue : un texte stocké vide n’est jamais traduit.
- Catalogue JavaScript non chargé (erreur réseau) : le compteur reste juste, en repli sur le
  nombre suivi du libellé neutre « candidature(s) sélectionnée(s) », traduit par le gabarit
  (attribut `data-repli`) ; aucun texte en dur dans le JavaScript. Testé avec node (si présent).
- Exceptions techniques (gardes `ValueError` des modèles, erreurs de configuration, contrôles
  système, journaux applicatifs) : non affichées à l’utilisateur, non traduites.

## Traçabilité et conformité

- Journal d’audit : aucune action nouvelle ; valeurs stockées toujours en français (règle 8).
- Données personnelles : aucune donnée supplémentaire affichée ; le catalogue JavaScript n’en
  contient aucune.
- IA : entrées et empreintes inchangées (toujours en français).
- Biais : sans objet.

## Hors périmètre

- Traduction arabe (traducteur humain) et activation du sélecteur de langue.
- Traduction des documents officiels : PDF KAN-49 et exports Excel KAN-37 restent en français
  (règle 8) ; journal
  d’audit et ses exports ; prompts IA ; messages des commandes de gestion.
- Phrases composées et stockées (règle 10) : ticket à ouvrir pour stocker un code et des
  paramètres (raisons d’éligibilité, descriptions d’anomalies) et les traduire à l’affichage.
- Référentiels du site (niveaux d’études, tranches d’expérience, fonctions) utilisés par le
  moteur d’éligibilité, code pur sans Django : ce sont des données du site.
- Noms par défaut stockés (« Grille — … », échelle par défaut d’un critère) : données éditables.

## Questions ouvertes

- [ ] Ticket de suivi pour la traduction des phrases stockées (règle 10).

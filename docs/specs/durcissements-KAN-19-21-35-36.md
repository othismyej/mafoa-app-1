# Durcissements techniques — KAN-19, KAN-21, KAN-35, KAN-36

- **Tickets** : [KAN-19](https://othmane-smyej.atlassian.net/browse/KAN-19),
  [KAN-21](https://othmane-smyej.atlassian.net/browse/KAN-21),
  [KAN-35](https://othmane-smyej.atlassian.net/browse/KAN-35),
  [KAN-36](https://othmane-smyej.atlassian.net/browse/KAN-36)
- **Nature** : tickets techniques (pas d'écran nouveau, pas de changement de rôle).
- **Statut** : brouillon technique, à relire par le Product Owner.

Pour chaque ticket : ce qui existait déjà (stories ultérieures), règles, critères d'acceptation.
Aucune donnée réelle ; l'IA est simulée dans les tests.

## KAN-19 — Limitation des tentatives de connexion dans Redis

### Contexte

Les limites de django-allauth sont configurées depuis le bootstrap (`ACCOUNT_RATE_LIMITS` :
`login_failed` 5 échecs / 5 min par IP et 5 / 15 min par compte, `login` 20 / min par IP,
`reset_password`). La double authentification (`allauth.mfa`) réutilise l'action
`login_failed` avec la clé `mfa-auth-user-<id>` : un code TOTP erroné est compté comme un
échec de connexion. **Déjà fait** : les limites et leur valeur. **Manquant** : aucun `CACHES`
n'était déclaré, donc les compteurs vivaient dans le cache mémoire **de chaque processus**
(LocMemCache par défaut) : remis à zéro à chaque redémarrage et non partagés entre les
processus gunicorn — un attaquant pouvait multiplier ses essais par le nombre de processus.

### Règles

1. En développement et en production, le cache Django par défaut est Redis
   (`django.core.cache.backends.redis.RedisCache`), URL `REDIS_CACHE_URL`, à défaut
   `REDIS_URL` (même instance que Celery), préfixe de clés `mafoa`.
2. En test, cache mémoire local (`LocMemCache`) : aucun Redis requis pour la suite.
3. Les compteurs d'allauth (connexion, échecs, MFA, mot de passe oublié) passent par le cache
   par défaut : aucun réglage propre à allauth n'est nécessaire.
4. Aucune donnée de pièce n'est jamais mise en cache (règle KAN-12 inchangée).

### Critères d'acceptation

- **CA1** — `config.settings.base.CACHES["default"]` utilise `RedisCache` sur `REDIS_URL` (ou
  `REDIS_CACHE_URL`) ; les settings de test utilisent `LocMemCache`.
- **CA2** — Limites actives (cache locmem) : après 5 mots de passe erronés pour un compte, la
  6ᵉ tentative, même avec le bon mot de passe et depuis un nouveau client (autre session),
  est refusée ; le compteur est bien stocké dans le cache par défaut.
- **CA3** — Après 5 codes TOTP erronés, un 6ᵉ code (même valide) est refusé.
- **CA4** — README et `.env.example` documentent `REDIS_CACHE_URL` et le rôle du cache.

## KAN-21 — Repli quand l'IA refuse

### Contexte

**Déjà fait (KAN-41, Q8)** : `AI_FALLBACKS` (vrai par défaut) active le repli côté serveur
(`server-side-fallback-2026-07-01`, `fallbacks="default"`, routage par catégorie de refus) ;
`stop_reason == "refusal"` lève `AIRefusal` (code `refus`, affiché « Lecture refusée par
l'IA ») ; un repli réussi est tracé dans `AppelIA` (`modele` = modèle réellement servi,
`modele_demande`, `repli`). **Manquant** : quand toute la chaîne refuse, la trace gardait le
modèle demandé et `repli = faux` (le modèle qui a refusé en dernier et le passage par le repli
étaient perdus) ; le refus et sa catégorie n'étaient lisibles que dans le texte d'erreur.

### Règles

1. Un refus final (`stop_reason == "refusal"` après repli éventuel) lève `AIRefusal` portant
   le modèle qui a répondu (`response.model`), le passage par le repli et la catégorie de
   refus (`stop_details.category`, ou vide).
2. `AppelIA` trace : `statut = erreur`, `refus = vrai`, `refus_categorie`, `modele` = modèle
   qui a refusé en dernier, `repli` = vrai si le repli a été tenté. L'explication
   (`stop_details.explanation`) n'est jamais conservée (elle peut citer l'entrée).
3. La catégorie est une valeur courte de l'API (`cyber`, `bio`…) : seuls lettres, chiffres,
   `_` et `-` sont gardés, 50 caractères au plus.
4. Repli désactivé (`AI_FALLBACKS=false`) : appel sans paramètre `fallbacks` ; un refus est
   tracé de la même façon, `repli = faux`.
5. Aucun changement d'écran : le refus reste affiché « Lecture refusée par l'IA » ; aucune
   élimination automatique (humain dans la boucle).

### Critères d'acceptation

- **CA1** — Transport réel (SDK simulé), repli activé : la requête passe par
  `client.beta.messages.parse` avec `fallbacks="default"` ; un refus final avec bloc `fallback`
  lève `AIRefusal` (`modele` = modèle de repli, `repli` vrai, `categorie` lue).
- **CA2** — Repli désactivé : `client.messages.parse` sans `fallbacks` ; refus →
  `AIRefusal(repli=faux)`.
- **CA3** — `AIClient.structured` sur refus : `AppelIA` en erreur avec `refus`,
  `refus_categorie`, `modele` servi, `modele_demande`, `repli` ; aucune explication stockée.
- **CA4** — Une erreur autre qu'un refus laisse `refus = faux`.
- **CA5** — Migration réversible des deux champs.

## KAN-35 — Changement d'empreinte SHA-256 d'une pièce à la synchronisation

### Contexte

**Déjà fait** : le type d'anomalie `empreinte_differente` existe (KAN-12, migration
`evaluation.0003`) ; la visionneuse (KAN-12) et la lecture IA (KAN-41) comparent le contenu lu
à `Piece.sha256` sans jamais la modifier et créent l'anomalie via
`apps.recruitment.pieces.signaler_empreinte_differente` (au plus une par empreinte constatée).
Depuis KAN-46, un CV **remplacé** sur le site arrive sous un **nouvel** identifiant de pièce
(`<candidature>-cv-<n>`) et l'ancienne version est marquée `remplacee_le` : ce cas est normal
et hors de ce ticket. **Manquant** : la synchronisation (`_sync_pieces`, avec calcul des
empreintes) écrasait silencieusement `sha256` et `taille` quand le contenu d'une **même**
pièce (même `source_id`) changeait, et relançait sa lecture IA.

### Règles

1. Une pièce déjà connue avec une empreinte enregistrée garde son empreinte **initiale** et sa
   taille initiale si la synchronisation lit un contenu différent (comparaison insensible à la
   casse). Une empreinte vide (pièce importée sans calcul) est simplement renseignée.
2. L'anomalie `empreinte_differente` (gravité haute, sans donnée nominative) est créée par le
   même service que la visionneuse : une seule par empreinte constatée, quelle que soit la
   voie qui l'a constatée (synchronisation, visionneuse, lecture IA).
3. Le journal d'audit reçoit, à la création de l'anomalie, une entrée `update` sur la pièce
   avec `before = {"sha256": <initiale>}` et `after = {"sha256": <constatée>}` — empreintes
   seules (ni nom de fichier, ni clé de stockage), acteur « synchronisation (<source>) ».
   Une synchronisation suivante qui constate la même empreinte n'ajoute rien.
4. La pièce n'est **pas** relue par l'IA (la lecture échouerait sur le contrôle d'empreinte) ;
   le rapport de synchronisation compte les pièces concernées (`empreintes_differentes`).
5. Les autres champs de la pièce (type, nom générique, dates) restent mis à jour ; aucune
   décision ni statut de candidature n'est modifié (humain dans la boucle).

### Critères d'acceptation

- **CA1** — Même `source_id`, contenu modifié : `sha256` et `taille` inchangés, une anomalie
  `empreinte_differente` (haute) rattachée à la pièce, une entrée d'audit `update`
  avant/après limitée aux empreintes ; la pièce n'est pas dans
  `pieces_nouvelles_ou_modifiees`.
- **CA2** — Une deuxième synchronisation identique ne crée ni anomalie ni entrée d'audit.
- **CA3** — Pièce sans empreinte : l'empreinte est renseignée, aucune anomalie.
- **CA4** — CV remplacé (nouvel identifiant `-cv-<n>`) : aucune anomalie d'empreinte, ancienne
  version marquée `remplacee_le` (comportement KAN-46 inchangé).
- **CA5** — Synchronisation sans calcul d'empreintes : rien n'est comparé ni modifié.

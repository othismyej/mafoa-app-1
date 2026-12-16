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

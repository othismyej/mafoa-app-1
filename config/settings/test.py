"""Settings des tests (pytest)."""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-not-secret")
os.environ.setdefault("DATABASE_URL", "postgres://mafoa:mafoa@localhost:5432/mafoa")
# Clé Fernet de test (factice, publique) : permet aussi d'importer prod.py dans les tests.
os.environ.setdefault("MFA_ENCRYPTION_KEY", "dGVzdC1vbmx5LW1mYS1rZXktbm90LXNlY3JldC0wMDA=")
# Clé HMAC des exclusions (factice, publique, 32 octets et plus) : idem pour prod.py (KAN-22).
os.environ.setdefault("CONSERVATION_EXCLUSION_CLE", "test-only-exclusion-key-not-secret-000000")
# Valeurs factices exigées par prod.py (KAN-23) quand un test l'importe : hôte explicite et
# Redis avec mot de passe. Aucun Redis n'est contacté par les tests (cache mémoire, Celery eager).
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "testserver")
os.environ.setdefault("REDIS_URL", "redis://:test-only-not-secret@localhost:6379/0")

from .base import *  # noqa: E402, F403

# Jamais la base du site depuis les tests (KAN-26) : même si SITE_DATABASE_URL est dans .env,
# l'alias « site » n'est déclaré que par les tests eux-mêmes, sur une base simulée jetable.
DATABASES.pop("site", None)  # noqa: F405
SITE_DATABASE_URL = ""
SITE_SOURCE = "fixture"

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
CELERY_TASK_ALWAYS_EAGER = True
# Les tests vérifient le comportement de production : jamais lu depuis .env.
MFA_REQUIRED = True
ACCOUNT_RATE_LIMITS = False
# Cache mémoire local : aucun Redis requis pour les tests (KAN-19). Les tests des limites de
# connexion réactivent ACCOUNT_RATE_LIMITS et vident ce cache.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
ANTHROPIC_API_KEY = ""
# WhiteNoise inutile en test (et STATIC_ROOT n'existe pas avant collectstatic).
MIDDLEWARE = [m for m in MIDDLEWARE if m != "whitenoise.middleware.WhiteNoiseMiddleware"]  # noqa: F405
# Nom de la base de test surchargeable : permet de lancer plusieurs suites en parallèle
# (agents, worktrees) sans qu'elles se marchent dessus.
if os.environ.get("TEST_DATABASE_NAME"):
    DATABASES["default"]["TEST"] = {"NAME": os.environ["TEST_DATABASE_NAME"]}  # noqa: F405

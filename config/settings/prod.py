"""Settings de production : HTTPS obligatoire, cookies sécurisés, HSTS.

Contexte (KAN-23, docs/deploiement.md) : l'application tourne derrière un reverse proxy
(Caddy) qui termine TLS et transmet ``X-Forwarded-Proto``. Les en-têtes de sécurité (HSTS,
CSP, X-Frame-Options, nosniff, Referrer-Policy, COOP) sont posés par Django uniquement ; le
proxy n'en duplique aucun.
"""

from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import (
    ALLOWED_HOSTS,
    CONSERVATION_EXCLUSION_CLE,
    CSRF_TRUSTED_ORIGINS,
    DATABASES,
    MFA_ENCRYPTION_KEY,
    REDIS_CACHE_URL,
    REDIS_URL,
    env,
)

DEBUG = False

# --- Hôtes et origines ------------------------------------------------------
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS est obligatoire en production (nom de domaine exact, jamais « * »)."
    )
for _origine in CSRF_TRUSTED_ORIGINS:
    if not _origine.startswith("https://"):
        raise ImproperlyConfigured(
            "DJANGO_CSRF_TRUSTED_ORIGINS : origines en https:// uniquement en production."
        )

# --- HTTPS derrière le reverse proxy ----------------------------------------
# Le proxy (Caddy) écrase toujours X-Forwarded-Proto : l'en-tête n'est jamais celui du client.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True)
SECURE_HSTS_PRELOAD = env.bool("DJANGO_SECURE_HSTS_PRELOAD", default=True)

# Contrôles système propres à la production (KAN-22 : base de test refusée, conformite.E011).
MAFOA_PRODUCTION = True

# --- Cookies ----------------------------------------------------------------
# Préfixe « __Host- » : le navigateur exige Secure, Path=/ et aucun attribut Domain.
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "__Host-sessionid"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_NAME = "__Host-csrftoken"
LANGUAGE_COOKIE_SECURE = True
LANGUAGE_COOKIE_HTTPONLY = True
LANGUAGE_COOKIE_SAMESITE = "Lax"

# --- Base de données ----------------------------------------------------------
# Connexions persistantes, vérifiées avant réutilisation (base managée ou conteneur).
# Copie : ne jamais modifier le dictionnaire de base.py (partagé avec les autres settings).
DATABASES = {
    **DATABASES,
    "default": {
        **DATABASES["default"],
        "CONN_MAX_AGE": env.int("DATABASE_CONN_MAX_AGE", default=60),
        "CONN_HEALTH_CHECKS": True,
    },
}

# --- Redis ------------------------------------------------------------------
# Redis porte le broker Celery et les compteurs de limitation des tentatives : jamais sans mot
# de passe en production (redis://:motdepasse@hote:6379/0, ou rediss:// pour un Redis managé).
for _url in {REDIS_URL, REDIS_CACHE_URL}:
    if not urlsplit(_url).password:
        raise ImproperlyConfigured(
            "REDIS_URL / REDIS_CACHE_URL : mot de passe obligatoire en production."
        )

# --- E-mails (réinitialisation du mot de passe) -----------------------------
EMAIL_BACKEND = env("DJANGO_EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@example.com")
SERVER_EMAIL = env("SERVER_EMAIL", default=DEFAULT_FROM_EMAIL)

# --- Double authentification ------------------------------------------------
# Toujours obligatoire en production, quelle que soit la configuration.
MFA_REQUIRED = True

# Secrets de double authentification chiffrés avec une clé dédiée (KAN-18) : jamais la clé
# dérivée de SECRET_KEY en production.
if not MFA_ENCRYPTION_KEY:
    raise ImproperlyConfigured(
        "MFA_ENCRYPTION_KEY est obligatoire en production (voir .env.example)."
    )

# Clé HMAC de la liste d'exclusion de la synchronisation (KAN-22) : dédiée et d'au moins
# 32 octets en production, jamais dérivée de SECRET_KEY (une rotation de SECRET_KEY rendrait
# sinon la liste inopérante et les dossiers purgés seraient réimportés).
if len(CONSERVATION_EXCLUSION_CLE.strip().encode()) < 32:
    raise ImproperlyConfigured(
        "CONSERVATION_EXCLUSION_CLE est obligatoire en production (32 octets minimum, voir "
        ".env.example)."
    )

# --- Celery -----------------------------------------------------------------
# Le worker garde la configuration LOGGING ci-dessous (JSON) au lieu de la sienne.
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
# Les résultats de tâche (stockés dans Redis) ne sont jamais relus par l'application et peuvent
# contenir des données du dossier : conservation courte (1 h par défaut).
CELERY_RESULT_EXPIRES = env.int("CELERY_RESULT_EXPIRES", default=3600)

# --- Journaux ---------------------------------------------------------------
# JSON sur la sortie standard (collectés par Docker, taille limitée dans
# docker-compose.prod.yml). Aucune donnée personnelle : voir config/journalisation.py.
# LOG_FORMAT=texte pour un format lisible lors d'un diagnostic ponctuel.
LOG_LEVEL = env("LOG_LEVEL", default="INFO")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {"()": "config.journalisation.JsonFormatter"},
        "texte": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"},
    },
    "filters": {
        "donnees_personnelles": {"()": "config.journalisation.FiltreDonneesPersonnelles"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "texte" if env("LOG_FORMAT", default="json") == "texte" else "json",
            # Texte des exceptions retiré des messages celery.* et django.db.*.
            "filters": ["donnees_personnelles"],
        }
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        # « Task … succeeded in …: <résultat> » : le résultat d'une tâche peut contenir des
        # données du dossier. Seuls les échecs (WARNING et plus) sont écrits.
        "celery.app.trace": {"level": "WARNING"},
        # Requêtes SQL et paramètres : jamais écrits, même avec LOG_LEVEL=DEBUG.
        "django.db.backends": {"level": "INFO"},
        # Rendu PDF (KAN-49) : au niveau INFO, fontTools écrit les glyphes de chaque police,
        # donc les lettres des noms imprimés. Seuls les avertissements sont écrits.
        "weasyprint": {"level": "WARNING"},
        "fontTools": {"level": "WARNING"},
    },
}

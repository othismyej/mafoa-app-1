"""Settings de production : HTTPS obligatoire, cookies sécurisés, HSTS."""

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import CONSERVATION_EXCLUSION_CLE, MFA_ENCRYPTION_KEY, env

DEBUG = False
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
EMAIL_BACKEND = env("DJANGO_EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@example.com")

# Contrôles système propres à la production (KAN-22 : base de test refusée, conformite.E011).
MAFOA_PRODUCTION = True

# Double authentification toujours obligatoire en production, quelle que soit la configuration.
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

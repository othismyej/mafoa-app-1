"""Settings communs à tous les environnements.

Tous les secrets proviennent des variables d'environnement (voir .env.example).
"""

from pathlib import Path

import environ
from celery.schedules import crontab
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Tiers
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "csp",
    # Apps Mafoa
    "apps.accounts",
    "apps.audit",
    "apps.recruitment",
    "apps.documents",
    "apps.evaluation",
    "apps.adequation",
    "apps.exports",
    "apps.conformite",
    "integrations.site_source",
    "ai",
]

MIDDLEWARE = [
    # En tête (KAN-23) : /sante/ répond avant Host, HTTPS, session, connexion et journaux.
    "config.sante.SanteMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "csp.middleware.CSPMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "apps.accounts.middleware.LoginRequiredMiddleware",
    "apps.accounts.middleware.MFARequiredMiddleware",
    "apps.accounts.middleware.NoStoreForAuthenticatedMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["ATOMIC_REQUESTS"] = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
# Base du site (KAN-26) : l'alias « site » n'est déclaré que si SITE_DATABASE_URL est défini
# (utilisateur en lecture seule sur le seul schéma mafoa_ro, voir docs/site/database-source.md) ;
# session en lecture seule imposée, jamais de transaction de requête. Le router y interdit toute
# écriture et toute migration (KAN-46, règle 78).
# Variable locale (jamais un réglage Django : elle contient un mot de passe et les réglages
# peuvent être affichés, par exemple par la page de débogage ou diffsettings).
_site_database_url = env("SITE_DATABASE_URL", default="").strip()
if _site_database_url:
    from integrations.site_source.configuration import configuration_base_site

    DATABASES["site"] = configuration_base_site(_site_database_url)
del _site_database_url
DATABASE_ROUTERS = ["integrations.site_source.router.SiteRouter"]

# --- Authentification -------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "account_login"

# django-allauth : connexion par email, aucune inscription publique (voir AccountAdapter).
ACCOUNT_ADAPTER = "apps.accounts.adapters.AccountAdapter"
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_EMAIL_VERIFICATION = "none"  # comptes créés par invitation : email déjà connu
ACCOUNT_SESSION_REMEMBER = False
ACCOUNT_LOGOUT_ON_GET = False
ACCOUNT_RATE_LIMITS = {
    "login_failed": "5/5m/ip,5/15m/key",
    "login": "20/m/ip",
    "reset_password": "5/h/ip,3/h/key",
}
# Double authentification obligatoire. Désactivable uniquement en développement
# (voir dev.py) ; toujours forcée en production (voir prod.py).
MFA_REQUIRED = env.bool("MFA_REQUIRED", default=True)
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = "Mafoa AI"
MFA_ADAPTER = "apps.accounts.adapters.MFAAdapter"
MFA_FORMS = {"activate_totp": "apps.accounts.forms.ActivationTOTPForm"}
# Tolérance de décalage d'horloge (KAN-18, RFC 6238 §5.2) : nombre de périodes de 30 s
# acceptées avant et après la période courante. allauth vaut 0 par défaut (codes refusés dès
# que le téléphone dérive de quelques secondes) ; 1 = ± 30 s. Un code déjà accepté reste
# refusé pendant toute la fenêtre (anti-rejeu d'allauth, dans le cache Redis).
MFA_TOTP_TOLERANCE = env.int("MFA_TOTP_TOLERANCE", default=1)
if MFA_TOTP_TOLERANCE not in (0, 1, 2):
    raise ImproperlyConfigured("MFA_TOTP_TOLERANCE doit valoir 0, 1 ou 2.")
# Codes de récupération : 10 codes à usage unique, consultables à nouveau après
# ré-authentification et téléchargeables (KAN-18, règle 8).
MFA_RECOVERY_CODE_COUNT = 10
MFA_RECOVERY_CODES_SHOW_ONCE = False
# Chiffrement en base des secrets TOTP et des graines des codes de récupération (KAN-18,
# Fernet, voir apps/accounts/mfa_crypto.py). Clé dédiée, obligatoire en production (prod.py) ;
# vide en développement et en test : clé dérivée de SECRET_KEY. Rotation : nouvelle clé dans
# MFA_ENCRYPTION_KEY, anciennes dans MFA_ENCRYPTION_KEYS_ANCIENNES, puis
# « manage.py rechiffrer_mfa ».
MFA_ENCRYPTION_KEY = env("MFA_ENCRYPTION_KEY", default="").strip()
MFA_ENCRYPTION_KEYS_ANCIENNES = [
    c.strip() for c in env.list("MFA_ENCRYPTION_KEYS_ANCIENNES", default=[]) if c.strip()
]
for _cle in [MFA_ENCRYPTION_KEY, *MFA_ENCRYPTION_KEYS_ANCIENNES]:
    if _cle:
        try:
            Fernet(_cle)
        except (ValueError, TypeError) as _exc:
            raise ImproperlyConfigured(
                "MFA_ENCRYPTION_KEY / MFA_ENCRYPTION_KEYS_ANCIENNES : clé Fernet invalide."
            ) from _exc

# Nombre de proxys de confiance devant l'application (load balancer…). 0 = aucun :
# l'en-tête X-Forwarded-For, falsifiable, est alors ignoré (audit et limitation des tentatives).
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)
ALLAUTH_TRUSTED_PROXY_COUNT = TRUSTED_PROXY_COUNT

# --- Journal d'audit (KAN-14) ----------------------------------------------
# Plafond de lignes d'un export du journal : au-delà, aucun fichier n'est produit.
AUDIT_EXPORT_MAX_ROWS = env.int("AUDIT_EXPORT_MAX_ROWS", default=50_000)
# Plafond de candidatures par fichier Excel (export par poste ou par concours, KAN-37).
EXPORT_CANDIDATURES_MAX_ROWS = env.int("EXPORT_CANDIDATURES_MAX_ROWS", default=20_000)
# Listes officielles et courriers (KAN-49). Rendus PDF faits dans la requête : plafonds bornant
# le temps et la mémoire (mesures dans docs/deploiement.md). L'Excel d'une liste garde
# EXPORT_CANDIDATURES_MAX_ROWS.
EXPORT_LISTES_PDF_MAX = env.int("EXPORT_LISTES_PDF_MAX", default=3000)
EXPORT_COURRIERS_MAX = env.int("EXPORT_COURRIERS_MAX", default=200)
# Courriers mis en page par tranches (mémoire bornée par la tranche).
EXPORT_COURRIERS_TRANCHE = env.int("EXPORT_COURRIERS_TRANCHE", default=25)
# Verrou anti double génération (par utilisateur et par poste), en secondes.
EXPORT_VERROU_SECONDES = env.int("EXPORT_VERROU_SECONDES", default=300)
# Thème des gabarits PDF (templates/exports/pdf/<thème>/, static/exports/<thème>/impression.css),
# ^[a-z0-9_-]+$ (contrôle système exports.E001).
EXPORTS_PDF_THEME = env.str("EXPORTS_PDF_THEME", default="mafoa")

# --- Sessions et cookies ----------------------------------------------------
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=8 * 3600)
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

# CSP : tout est servi localement (CSS Tailwind compilé, polices, HTMX) ; aucune origine externe.
CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": ["'self'"],
        "script-src": ["'self'"],
        "style-src": ["'self'", "'unsafe-inline'"],
        "font-src": ["'self'"],
        "img-src": ["'self'", "data:"],
        "frame-ancestors": ["'none'"],
        "base-uri": ["'self'"],
        "object-src": ["'none'"],
        "form-action": ["'self'"],
    }
}

# --- i18n -------------------------------------------------------------------
LANGUAGE_CODE = "fr"
LANGUAGES = [("fr", "Français"), ("ar", "العربية")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "Africa/Casablanca"
USE_I18N = True
USE_TZ = True

# --- Fichiers statiques -----------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# --- Cache (KAN-19) ---------------------------------------------------------
# Redis partagé par tous les processus : les compteurs de limitation des tentatives
# d'allauth (connexion, échecs, MFA, mot de passe oublié) survivent aux redémarrages et ne
# sont pas multipliés par le nombre de processus. Aucune pièce n'y est jamais mise (KAN-12).
REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")
# Une variable présente mais vide (cas de .env.example) vaut « non définie ».
REDIS_CACHE_URL = env("REDIS_CACHE_URL", default="").strip() or REDIS_URL
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_CACHE_URL,
        "KEY_PREFIX": "mafoa",
        "TIMEOUT": 300,
        # Redis indisponible : les vues limitées (connexion, TOTP, mot de passe oublié) échouent
        # en erreur, sans contourner la limite (« fail closed »). Délais courts pour ne pas
        # bloquer les processus web jusqu'au délai de gunicorn.
        "OPTIONS": {"socket_connect_timeout": 3, "socket_timeout": 3},
    }
}

# --- Celery -----------------------------------------------------------------
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = CELERY_BROKER_URL
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_TIME_LIMIT = 15 * 60
CELERY_TIMEZONE = TIME_ZONE
# Tâches périodiques (Celery Beat). KAN-22 / KAN-31 : purge des données personnelles puis
# anonymisation du journal d'audit, une fois par jour, hors des heures de bureau.
CELERY_BEAT_SCHEDULE = {
    "conformite-purge-quotidienne": {
        "task": "conformite.purge_quotidienne",
        "schedule": crontab(hour=2, minute=47),
    },
    # KAN-28 : rattrapage incrémental toutes les 15 min (webhooks perdus) et synchronisation
    # complète quotidienne (retraits), après la purge. Sans effet si SITE_SYNC_RATTRAPAGE=false.
    "site-source-rattrapage": {
        "task": "site_source.rattrapage",
        "schedule": crontab(minute="4,19,34,49"),
    },
    "site-source-complete-quotidienne": {
        "task": "site_source.sync_complete_quotidienne",
        "schedule": crontab(hour=3, minute=41),
    },
}

# --- Intégration site -------------------------------------------------------
# "fixture" (données fictives), "database" (base du site en lecture seule, KAN-26 : exige
# SITE_DATABASE_URL et les variables SPACES_*), plus tard "api".
SITE_SOURCE = env("SITE_SOURCE", default="fixture")
SITE_SOURCE_FIXTURE_SEED = env.int("SITE_SOURCE_FIXTURE_SEED", default=20260101)
# Pièces du site dans DigitalOcean Spaces (KAN-27) : clé en LECTURE SEULE limitée au bucket,
# jamais dans le dépôt. Lecture GetObject (et HeadObject) uniquement, jamais ListBucket.
SPACES_ENDPOINT_URL = env("SPACES_ENDPOINT_URL", default="").strip()
SPACES_BUCKET = env("SPACES_BUCKET", default="").strip()
SPACES_REGION = env("SPACES_REGION", default="").strip()
SPACES_ACCESS_KEY_ID = env("SPACES_ACCESS_KEY_ID", default="").strip()
SPACES_SECRET_ACCESS_KEY = env("SPACES_SECRET_ACCESS_KEY", default="").strip()
# Plafond absolu d'une lecture (octets, 50 Mo) et délai total d'une lecture (secondes).
SPACES_LECTURE_MAX_BYTES = env.int("SPACES_LECTURE_MAX_BYTES", default=50 * 1024 * 1024)
SPACES_TIMEOUT = env.float("SPACES_TIMEOUT", default=30.0)
# Garde-fou des disparitions (KAN-46, règle 71) : au-delà de ce pourcentage d'objets d'un même
# type absents de la source, aucune marque n'est posée (entier de 1 à 100, contrôle au démarrage).
SYNC_DISPARITIONS_MAX_POURCENT = env.int("SYNC_DISPARITIONS_MAX_POURCENT", default=20)
# Synchronisation automatique (KAN-28) : rattrapage incrémental toutes les 15 min et
# synchronisation complète quotidienne (Celery Beat). Par défaut active sauf avec la source
# fictive (en développement, aucune synchronisation périodique inutile).
# Une variable présente mais vide (cas de .env.example) vaut « non définie ».
SITE_SYNC_RATTRAPAGE = (
    env.bool("SITE_SYNC_RATTRAPAGE")
    if env("SITE_SYNC_RATTRAPAGE", default="").strip()
    else SITE_SOURCE != "fixture"
)
# Recouvrement du rattrapage (secondes) : ``since`` = début de la dernière synchronisation
# réussie moins cette marge (horloges, transactions du site encore ouvertes).
SITE_SYNC_MARGE_SECONDES = env.int("SITE_SYNC_MARGE_SECONDES", default=300)
# Durée maximale (secondes) d'une synchronisation automatique : incrémentale (webhook,
# rattrapage) et complète quotidienne. Arrêt « doux » 60 s avant (échec tracé) ; au-delà, le
# worker tue la tâche (exécution marquée « interrompue » au passage suivant).
SITE_SYNC_TIME_LIMIT = env.int("SITE_SYNC_TIME_LIMIT", default=15 * 60)
SITE_SYNC_COMPLETE_TIME_LIMIT = env.int("SITE_SYNC_COMPLETE_TIME_LIMIT", default=2 * 3600)
# Webhooks du site (KAN-28) : secret HMAC-SHA256 partagé avec le site. Vide = endpoint
# désactivé (404). Rotation : l'ancien secret dans SITE_WEBHOOK_SECRET_PRECEDENT, le temps que
# le site bascule. 32 octets minimum (contrôle système site_source.E002).
SITE_WEBHOOK_SECRET = env("SITE_WEBHOOK_SECRET", default="").strip()
SITE_WEBHOOK_SECRET_PRECEDENT = env("SITE_WEBHOOK_SECRET_PRECEDENT", default="").strip()
# Fenêtre d'horodatage (± secondes), taille maximale du corps (octets), requêtes admises par
# minute et par adresse IP (réseau /64 en IPv6), délai de regroupement des webhooks avant synchronisation (s),
# conservation du journal technique des webhooks et des synchronisations (jours).
SITE_WEBHOOK_TOLERANCE_SECONDES = env.int("SITE_WEBHOOK_TOLERANCE_SECONDES", default=300)
SITE_WEBHOOK_MAX_OCTETS = env.int("SITE_WEBHOOK_MAX_OCTETS", default=16 * 1024)
SITE_WEBHOOK_LIMITE_PAR_MINUTE = env.int("SITE_WEBHOOK_LIMITE_PAR_MINUTE", default=120)
# Plafond global (toutes adresses) des requêtes refusées avant une signature valide, par
# minute : au-delà, 429 sans aucune écriture en base.
SITE_WEBHOOK_PLAFOND_NON_SIGNEES_PAR_MINUTE = env.int(
    "SITE_WEBHOOK_PLAFOND_NON_SIGNEES_PAR_MINUTE", default=300
)
SITE_WEBHOOK_DELAI_SECONDES = env.int("SITE_WEBHOOK_DELAI_SECONDES", default=5)
SITE_SYNC_JOURNAL_JOURS = env.int("SITE_SYNC_JOURNAL_JOURS", default=30)
# Actions en lot (KAN-15) : plafond d'un lot, seuil de la relance synchrone, durée du jeton.
LOT_TAILLE_MAX = env.int("LOT_TAILLE_MAX", default=500)
LOT_ELIGIBILITE_SYNC_MAX = env.int("LOT_ELIGIBILITE_SYNC_MAX", default=50)
LOT_JETON_DUREE = 30 * 60
# Grilles d'évaluation (KAN-47, règle 8) : nombre maximal de critères par grille.
GRILLE_CRITERES_MAX = env.int("GRILLE_CRITERES_MAX", default=10)
# Notation sur grille (KAN-47, règles 35 et 47) : plafond d'un lancement en lot et taille
# maximale du texte du dossier envoyé à l'IA (au-delà : échec, jamais de troncature).
GRILLE_LOT_MAX = env.int("GRILLE_LOT_MAX", default=200)
GRILLE_TEXTE_MAX = env.int("GRILLE_TEXTE_MAX", default=60_000)

# Visionneuse des pièces (KAN-12) : taille maximale lue en mémoire et délai de lecture (s).
PIECE_VIEWER_MAX_BYTES = env.int("PIECE_VIEWER_MAX_BYTES", default=20 * 1024 * 1024)
PIECE_SOURCE_TIMEOUT = env.float("PIECE_SOURCE_TIMEOUT", default=10.0)
# Synchronisation (KAN-36) : taille maximale lue pour calculer l'empreinte d'une pièce ; au-delà,
# la pièce est importée sans empreinte (``PieceTooLarge``) et la synchronisation continue.
PIECE_SYNC_MAX_BYTES = env.int("PIECE_SYNC_MAX_BYTES", default=50 * 1024 * 1024)

# Candidatures spontanées (KAN-39, loi 09-08) : durée de conservation en mois, à compter de la
# date de candidature (ou de la dernière mise à jour à la source). Purge effective : KAN-31.
RETENTION_CANDIDATURE_SPONTANEE_MOIS = env.int("RETENTION_CANDIDATURE_SPONTANEE_MOIS", default=24)

# Conservation et droits des personnes (KAN-22 / KAN-31, loi 09-08), en jours :
# - données des candidats : après la dernière activité du dossier (clôture du poste ou de
#   l'offre, dernière décision, dernière candidature) ;
# - données personnelles du journal d'audit : après la date de l'entrée (anonymisation, jamais
#   de suppression) ;
# - délai de recours : après la clôture d'un poste de concours, la suppression à la demande
#   est refusée (sauf forçage motivé et journalisé).
CONSERVATION_CANDIDATS_JOURS = env.int("CONSERVATION_CANDIDATS_JOURS", default=730)
CONSERVATION_AUDIT_PII_JOURS = env.int("CONSERVATION_AUDIT_PII_JOURS", default=730)
DELAI_RECOURS_JOURS = env.int("DELAI_RECOURS_JOURS", default=60)
# Clé HMAC de la liste d'exclusion de la synchronisation (identifiants purgés, jamais en
# clair). Obligatoire en production (32 octets minimum, voir prod.py). Vide (développement et
# tests) : clé dérivée de DJANGO_SECRET_KEY. Ne jamais la changer : les objets déjà exclus
# seraient réimportés ; la synchronisation refuse de tourner si elle ne correspond plus.
CONSERVATION_EXCLUSION_CLE = env("CONSERVATION_EXCLUSION_CLE", default="").strip()
# Rotation après une fuite (ré-enrobage, voir `manage.py reenrober_cle_exclusion`) : clés
# précédentes, de la plus ancienne à la plus récente ; jamais à retirer ensuite.
CONSERVATION_EXCLUSION_CLES_ENROBEES = [
    c.strip() for c in env.list("CONSERVATION_EXCLUSION_CLES_ENROBEES", default=[]) if c.strip()
]
# Vrai seulement dans config/settings/prod.py (contrôles système propres à la production).
MAFOA_PRODUCTION = False

# Détection des anomalies (KAN-42) : seuils et périmètre, voir docs/specs/KAN-42-anomalies.md.
DOUBLONS_SEUIL_GROUPE = env.int("DOUBLONS_SEUIL_GROUPE", default=5)
CHEVAUCHEMENT_SEUIL_JOURS = env.int("CHEVAUCHEMENT_SEUIL_JOURS", default=180)
EXTRACTION_CONFIANCE_MIN = env.float("EXTRACTION_CONFIANCE_MIN", default=0.7)
DETECTION_LOT_TAILLE = env.int("DETECTION_LOT_TAILLE", default=500)
# Pièces obligatoires par type de candidature quand ni le poste, ni le concours, ni l'offre
# n'en précisent (règle 14, Q5).
PIECES_OBLIGATOIRES_DEFAUT = {
    "concours": ["cv", "diplome"],
    "offre": ["cv"],
    "spontanee": ["cv"],
}

# --- IA ---------------------------------------------------------------------
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", default="")
AI_MODEL = env("AI_MODEL", default="claude-opus-5-5")
AI_PSEUDONYMIZE = env.bool("AI_PSEUDONYMIZE", default=True)
# Effort (low | medium | high | xhigh | max) et repli serveur en cas de refus (KAN-41, Q8).
AI_EFFORT = env("AI_EFFORT", default="medium")
AI_FALLBACKS = env.bool("AI_FALLBACKS", default=True)
AI_TIMEOUT = env.float("AI_TIMEOUT", default=120.0)

# Lecture des pièces par l'IA (KAN-41).
# Un scan ou une image ne peut pas être pseudonymisé : la vision n'est permise, quand
# AI_PSEUDONYMIZE est actif, que si ce réglage l'autorise explicitement (règle 5, Q1).
# Décision du PO (2026-12-15) : autorisée par défaut. Avant toute donnée réelle, la validation
# CNDP du transfert hors du Maroc reste requise ; mettre false tant qu'elle n'est pas acquise.
AI_VISION_NON_PSEUDONYMISEE = env.bool("AI_VISION_NON_PSEUDONYMISEE", default=True)
AI_PIECE_MAX_BYTES = env.int("AI_PIECE_MAX_BYTES", default=10 * 1024 * 1024)
AI_PDF_MAX_PAGES = env.int("AI_PDF_MAX_PAGES", default=20)
AI_TEXTE_MIN_CARACTERES = env.int("AI_TEXTE_MIN_CARACTERES", default=80)
AI_TEXTE_MAX_CARACTERES = env.int("AI_TEXTE_MAX_CARACTERES", default=60_000)
AI_CONFIANCE_MIN = env.float("AI_CONFIANCE_MIN", default=0.7)
AI_LECTURE_APRES_SYNC = env.bool("AI_LECTURE_APRES_SYNC", default=True)
# Au-delà, une lecture « en attente » est considérée comme perdue (worker arrêté).
AI_LECTURE_ATTENTE_MAX_MINUTES = env.int("AI_LECTURE_ATTENTE_MAX_MINUTES", default=30)
# Expérience établie sur le seul CV, sans attestation de travail (déclaratif) : « eligible »
# (défaut, décision du PO du 2026-12-15 : verdict conservé avec la mention « déclaratif (CV
# seul) ») ou « a_verifier » (le critère passe « à vérifier ») (KAN-41, Q14).
ELIGIBILITE_EXPERIENCE_CV_SEUL = env(
    "ELIGIBILITE_EXPERIENCE_CV_SEUL",
    default="eligible",
)
if ELIGIBILITE_EXPERIENCE_CV_SEUL not in ("a_verifier", "eligible"):
    raise ImproperlyConfigured(
        "ELIGIBILITE_EXPERIENCE_CV_SEUL doit valoir « a_verifier » ou « eligible »."
    )

# Analyse d'adéquation CV / offre (KAN-43) : texte du CV envoyé (caractères), plafond d'un
# lancement sur toute l'offre, délai au-delà duquel une analyse active est déclarée en échec.
ADEQUATION_TEXTE_MAX = env.int("ADEQUATION_TEXTE_MAX", default=60_000)
ADEQUATION_LOT_MAX = env.int("ADEQUATION_LOT_MAX", default=200)
ADEQUATION_DELAI_MINUTES = env.int("ADEQUATION_DELAI_MINUTES", default=20)
ADEQUATION_JETON_DUREE = 10 * 60

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
    # Rendu PDF (KAN-49) : WeasyPrint et fontTools détaillent chaque étape et chaque police au
    # niveau INFO (glyphes, donc lettres des noms imprimés) ; seuls les avertissements sont écrits.
    "loggers": {
        "weasyprint": {"level": "WARNING"},
        "fontTools": {"level": "WARNING"},
    },
}

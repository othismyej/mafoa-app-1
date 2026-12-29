"""Contrôles système de l'intégration du site."""

from __future__ import annotations

from django.conf import settings
from django.core import checks


@checks.register(checks.Tags.compatibility)
def check_disparitions_max_pourcent(app_configs=None, **kwargs) -> list[checks.CheckMessage]:
    """Seuil du garde-fou des disparitions (KAN-46, règle 71) : entier de 1 à 100.

    Une valeur nulle désactiverait toute marque d'absence ; une valeur hors bornes est refusée au
    démarrage (``manage.py check``, ``migrate``, ``runserver``).
    """
    valeur = getattr(settings, "SYNC_DISPARITIONS_MAX_POURCENT", None)
    if isinstance(valeur, bool) or not isinstance(valeur, int) or not 1 <= valeur <= 100:
        return [
            checks.Error(
                "SYNC_DISPARITIONS_MAX_POURCENT doit être un nombre entier de 1 à 100 "
                f"(valeur : {valeur!r}).",
                hint="Corriger la variable d'environnement SYNC_DISPARITIONS_MAX_POURCENT.",
                id="site_source.E001",
            )
        ]
    return []


@checks.register(checks.Tags.compatibility, checks.Tags.database)
def check_base_du_site(app_configs=None, **kwargs) -> list[checks.CheckMessage]:
    """Base du site (KAN-26) : lit la configuration seulement, sans connexion.

    - ``site_source.E005`` : ``SITE_SOURCE=database`` sans alias ``site`` déclaré
      (``SITE_DATABASE_URL`` vide) ou sans les variables ``SPACES_*`` (pièces illisibles) ;
    - ``site_source.E006`` : alias ``site`` déclaré sans session en lecture seule imposée ou avec
      ``ATOMIC_REQUESTS`` (déclaration faite à la main, hors de ``configuration_base_site``).
    """
    from .configuration import lecture_seule_imposee
    from .router import SITE_ALIAS
    from .spaces import ConfigurationSpaces

    erreurs = []
    config = settings.DATABASES.get(SITE_ALIAS)
    if getattr(settings, "SITE_SOURCE", "fixture") == "database":
        manquantes = [] if config is not None else ["SITE_DATABASE_URL"]
        manquantes += ConfigurationSpaces(
            endpoint_url=settings.SPACES_ENDPOINT_URL,
            bucket=settings.SPACES_BUCKET,
            region=settings.SPACES_REGION,
            access_key_id=settings.SPACES_ACCESS_KEY_ID,
            secret_access_key=settings.SPACES_SECRET_ACCESS_KEY,
            max_bytes=settings.SPACES_LECTURE_MAX_BYTES,
            timeout=settings.SPACES_TIMEOUT,
        ).manquantes()
        if manquantes:
            erreurs.append(
                checks.Error(
                    "SITE_SOURCE=database : variables non renseignées ("
                    + ", ".join(manquantes)
                    + ").",
                    hint="Renseigner les variables (docs/deploiement.md) ou SITE_SOURCE=fixture.",
                    id="site_source.E005",
                )
            )
    if config is not None and not lecture_seule_imposee(config):
        erreurs.append(
            checks.Error(
                "Alias « site » : la session en lecture seule n'est pas imposée "
                "(OPTIONS « -c default_transaction_read_only=on », ATOMIC_REQUESTS faux).",
                hint="Déclarer la base du site par SITE_DATABASE_URL uniquement.",
                id="site_source.E006",
            )
        )
    return erreurs


#: Longueur minimale d'un secret de webhook (KAN-28), en octets.
WEBHOOK_SECRET_MIN_OCTETS = 32


@checks.register(checks.Tags.security)
def check_webhook_secrets(app_configs=None, **kwargs) -> list[checks.CheckMessage]:
    """Secrets des webhooks du site (KAN-28) : facultatifs (vide = endpoint désactivé), mais
    d'au moins 32 octets s'ils sont renseignés, et distincts l'un de l'autre."""
    erreurs = []
    courant = getattr(settings, "SITE_WEBHOOK_SECRET", "")
    precedent = getattr(settings, "SITE_WEBHOOK_SECRET_PRECEDENT", "")
    for nom, valeur in (
        ("SITE_WEBHOOK_SECRET", courant),
        ("SITE_WEBHOOK_SECRET_PRECEDENT", precedent),
    ):
        if valeur and len(valeur.encode()) < WEBHOOK_SECRET_MIN_OCTETS:
            erreurs.append(
                checks.Error(
                    f"{nom} : {WEBHOOK_SECRET_MIN_OCTETS} octets minimum.",
                    hint='Générer : python -c "import secrets; print(secrets.token_urlsafe(48))"',
                    id="site_source.E002",
                )
            )
    if precedent and not courant:
        erreurs.append(
            checks.Error(
                "SITE_WEBHOOK_SECRET_PRECEDENT sans SITE_WEBHOOK_SECRET : rotation incomplète.",
                id="site_source.E003",
            )
        )
    elif precedent and precedent == courant:
        erreurs.append(
            checks.Warning(
                "SITE_WEBHOOK_SECRET_PRECEDENT identique à SITE_WEBHOOK_SECRET.",
                id="site_source.W001",
            )
        )
    for nom in (
        "SITE_WEBHOOK_TOLERANCE_SECONDES",
        "SITE_WEBHOOK_MAX_OCTETS",
        "SITE_WEBHOOK_LIMITE_PAR_MINUTE",
        "SITE_WEBHOOK_PLAFOND_NON_SIGNEES_PAR_MINUTE",
        "SITE_SYNC_JOURNAL_JOURS",
        "SITE_SYNC_TIME_LIMIT",
        "SITE_SYNC_COMPLETE_TIME_LIMIT",
    ):
        if not _entier(getattr(settings, nom, None), minimum=1):
            erreurs.append(
                checks.Error(
                    f"{nom} doit être un entier strictement positif.", id="site_source.E004"
                )
            )
    for nom in ("SITE_SYNC_MARGE_SECONDES", "SITE_WEBHOOK_DELAI_SECONDES"):
        if not _entier(getattr(settings, nom, None), minimum=0):
            erreurs.append(
                checks.Error(f"{nom} doit être un entier positif ou nul.", id="site_source.E004")
            )
    if courant and not settings.DEBUG and getattr(settings, "TRUSTED_PROXY_COUNT", 0) == 0:
        # Derrière Caddy sans proxy de confiance déclaré, toutes les requêtes semblent venir
        # de la même adresse : la limitation par adresse devient une limite globale.
        erreurs.append(
            checks.Warning(
                "SITE_WEBHOOK_SECRET défini avec TRUSTED_PROXY_COUNT=0 : la limitation de débit "
                "des webhooks verra l'adresse du reverse proxy, pas celle de l'émetteur.",
                hint="Mettre TRUSTED_PROXY_COUNT=1 derrière Caddy (docs/deploiement.md).",
                id="site_source.W003",
            )
        )
    tolerance = getattr(settings, "SITE_WEBHOOK_TOLERANCE_SECONDES", None)
    jours = getattr(settings, "SITE_SYNC_JOURNAL_JOURS", None)
    if _entier(tolerance, 1) and _entier(jours, 1) and tolerance > jours * 86400:
        # L'anti-rejeu s'appuie sur les événements conservés : un horodatage encore admis
        # après la purge de son événement pourrait être rejoué.
        erreurs.append(
            checks.Warning(
                "SITE_WEBHOOK_TOLERANCE_SECONDES dépasse la conservation du journal technique "
                "(SITE_SYNC_JOURNAL_JOURS) : un événement purgé pourrait être rejoué.",
                id="site_source.W002",
            )
        )
    return erreurs


def _entier(valeur, minimum: int) -> bool:
    return not isinstance(valeur, bool) and isinstance(valeur, int) and valeur >= minimum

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

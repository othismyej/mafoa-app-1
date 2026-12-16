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

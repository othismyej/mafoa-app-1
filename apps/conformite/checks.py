"""Contrôles système de la conformité (KAN-22 / KAN-31)."""

from __future__ import annotations

from django.conf import settings
from django.core import checks

#: Paramètres de durée, en jours, et leur minimum.
DUREES = {
    "CONSERVATION_CANDIDATS_JOURS": 1,
    "CONSERVATION_AUDIT_PII_JOURS": 1,
    "DELAI_RECOURS_JOURS": 0,
}


@checks.register(checks.Tags.compatibility)
def check_durees_conservation(app_configs=None, **kwargs) -> list[checks.CheckMessage]:
    """Une durée nulle ou négative purgerait tout dès la réception : refus au démarrage."""
    erreurs = []
    for i, (nom, minimum) in enumerate(DUREES.items(), start=1):
        valeur = getattr(settings, nom, None)
        if isinstance(valeur, bool) or not isinstance(valeur, int) or valeur < minimum:
            erreurs.append(
                checks.Error(
                    f"{nom} doit être un nombre entier de jours supérieur ou égal à {minimum} "
                    f"(valeur : {valeur!r}).",
                    hint=f"Corriger la variable d'environnement {nom}.",
                    id=f"conformite.E00{i}",
                )
            )
    return erreurs

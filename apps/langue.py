"""Langue des valeurs stockées (KAN-50).

L'interface est traduisible, mais les textes écrits en base, envoyés à l'IA ou servant à une
empreinte restent en français, quelle que soit la langue de l'utilisateur : traduire à
l'affichage, jamais à l'écriture.
"""

from __future__ import annotations

from functools import wraps

from django.conf import settings
from django.utils import translation


def langue_de_stockage():
    """Contexte : active la langue de stockage (``LANGUAGE_CODE``, le français)."""
    return translation.override(settings.LANGUAGE_CODE)


def en_langue_de_stockage(func):
    """Décorateur : exécute ``func`` dans la langue de stockage.

    Un contexte neuf à chaque appel (``translation.override`` utilisé directement comme
    décorateur partagerait son état entre fils d'exécution).
    """

    @wraps(func)
    def wrapper(*args, **kwargs):
        with langue_de_stockage():
            return func(*args, **kwargs)

    return wrapper

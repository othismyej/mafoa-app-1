"""Opérateur des commandes de gestion sensibles (KAN-18) : ``reinitialiser_totp``,
``rechiffrer_mfa``, ``debloquer_connexions``.

``--acteur`` doit désigner un compte administrateur actif, rattaché comme acteur de l'entrée
du journal ; l'utilisateur système et la machine qui lancent la commande sont aussi tracés.
"""

from __future__ import annotations

import getpass
import socket

from django.core.management.base import CommandError

from apps.accounts.models import Role, User

AIDE_ACTEUR = "E-mail d'un compte administrateur actif (le vôtre)."


def compte_admin_actif(acteur: str) -> User:
    """Compte admin actif désigné par ``--acteur`` ; ``CommandError`` sinon."""
    email = (acteur or "").strip()
    compte = (
        User.objects.filter(email__iexact=email, role=Role.ADMIN, is_active=True).first()
        if email
        else None
    )
    if compte is None:
        raise CommandError(
            f"--acteur {acteur!r} ne correspond à aucun compte administrateur actif."
        )
    return compte


def contexte_execution() -> dict[str, str]:
    """Utilisateur système et machine qui lancent la commande (traçabilité)."""
    try:
        utilisateur = getpass.getuser()
    except Exception:  # noqa: BLE001 — variable d'environnement absente, uid sans nom…
        utilisateur = "inconnu"
    try:
        machine = socket.gethostname()
    except Exception:  # noqa: BLE001
        machine = "inconnue"
    return {"utilisateur_systeme": utilisateur[:150], "machine": machine[:255]}

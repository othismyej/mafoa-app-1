"""Réinitialisation de la double authentification d'un utilisateur (KAN-18, règles 12 à 18).

Point d'entrée unique, utilisé par l'administration des comptes et par la commande
``reinitialiser_totp`` : supprime les authentificateurs, invalide les sessions, journalise.
Aucun secret ni code n'est jamais journalisé.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module

from allauth.mfa.models import Authenticator
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.audit.models import AuditAction
from apps.audit.services import log

from .models import Role, User

MOTIF_MAX = 500


class ReinitialisationRefusee(Exception):
    """La réinitialisation n'est pas permise ; le message est destiné à l'utilisateur."""


@dataclass(frozen=True)
class ResultatReinitialisation:
    types_supprimes: list[str]
    sessions_invalidees: int


def a_une_double_authentification(user: User) -> bool:
    return Authenticator.objects.filter(user=user).exists()


def est_seul_admin(user: User) -> bool:
    return not User.objects.filter(role=Role.ADMIN, is_active=True).exclude(pk=user.pk).exists()


def verifier_reinitialisation_admin(acteur: User, cible: User) -> None:
    """Règles propres à l'administration des comptes (16, 17). Lève ``ReinitialisationRefusee``."""
    if acteur.pk == cible.pk:
        if est_seul_admin(acteur):
            raise ReinitialisationRefusee(
                _(
                    "Vous ne pouvez pas réinitialiser votre propre double authentification. Vous "
                    "êtes le seul administrateur : utilisez la commande serveur "
                    "« manage.py reinitialiser_totp --email … --acteur … --motif … »."
                )
            )
        raise ReinitialisationRefusee(
            _(
                "Vous ne pouvez pas réinitialiser votre propre double authentification : "
                "demandez-le à un autre administrateur."
            )
        )
    if not a_une_double_authentification(cible):
        raise ReinitialisationRefusee(
            _("Ce compte n’a aucune double authentification active : rien à réinitialiser.")
        )


def invalider_sessions(user: User) -> int:
    """Supprime toutes les sessions en base de ``user`` ; renvoie leur nombre."""
    engine = import_module(settings.SESSION_ENGINE)
    store_class = engine.SessionStore
    if not hasattr(store_class, "get_model_class"):
        raise RuntimeError(
            "Invalidation des sessions impossible : SESSION_ENGINE doit stocker les sessions "
            "en base (db ou cached_db)."
        )
    model = store_class.get_model_class()
    user_id = str(user.pk)
    nombre = 0
    for session in model.objects.filter(expire_date__gt=timezone.now()).iterator():
        data = store_class().decode(session.session_data)
        if str(data.get("_auth_user_id")) == user_id:
            store_class(session_key=session.session_key).delete()
            nombre += 1
    return nombre


@transaction.atomic
def reinitialiser_totp(
    cible: User,
    *,
    motif: str,
    origine: str,
    acteur: User | None = None,
    acteur_repr: str = "",
    request=None,
    contexte: dict | None = None,
) -> ResultatReinitialisation:
    """Supprime les authentificateurs de ``cible``, invalide ses sessions et journalise.

    ``origine`` : ``"admin"`` (administration des comptes) ou ``"commande"``.
    ``contexte`` : métadonnées d'exécution ajoutées au journal (utilisateur système, machine).
    """
    motif = (motif or "").strip()
    if not motif:
        raise ReinitialisationRefusee(_("Le motif est obligatoire."))
    if len(motif) > MOTIF_MAX:
        raise ReinitialisationRefusee(
            _("Le motif ne doit pas dépasser %(n)s caractères.") % {"n": MOTIF_MAX}
        )
    if not a_une_double_authentification(cible):
        raise ReinitialisationRefusee(
            _("Ce compte n’a aucune double authentification active : rien à réinitialiser.")
        )
    # Verrou sur l'utilisateur : deux réinitialisations simultanées ne se croisent pas.
    User.objects.select_for_update().get(pk=cible.pk)
    authentificateurs = Authenticator.objects.filter(user=cible)
    types = sorted({a.type for a in authentificateurs})
    authentificateurs.delete()
    sessions = invalider_sessions(cible)
    log(
        AuditAction.MFA_RESET,
        actor=acteur,
        actor_repr=acteur_repr,
        obj=cible,
        request=request,
        metadata={
            "operation": "reinitialiser_totp",
            "origine": origine,
            "motif": motif,
            "types_supprimes": types,
            "sessions_invalidees": sessions,
            **(contexte or {}),
        },
    )
    return ResultatReinitialisation(types_supprimes=types, sessions_invalidees=sessions)

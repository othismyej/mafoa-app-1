"""Rechiffre les secrets de double authentification avec la clé principale (KAN-18, règle 21).

À lancer après une rotation : nouvelle clé dans ``MFA_ENCRYPTION_KEY``, ancienne(s) dans
``MFA_ENCRYPTION_KEYS_ANCIENNES`` ; une fois la commande passée, les anciennes clés peuvent
être retirées. ``--verifier`` (après chaque déploiement) compte les secrets encore en clair,
n'écrit rien et sort en erreur s'il y en a. Aucun secret n'est affiché ni journalisé.
"""

from allauth.mfa.models import Authenticator
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.management.operateur import (
    AIDE_ACTEUR,
    compte_admin_actif,
    contexte_execution,
)
from apps.accounts.mfa_crypto import appliquer, compter_en_clair, rechiffrer_data
from apps.audit.models import AuditAction
from apps.audit.services import log


class Command(BaseCommand):
    help = "Rechiffre les secrets TOTP et codes de récupération avec MFA_ENCRYPTION_KEY."

    def add_arguments(self, parser):
        parser.add_argument("--acteur", help=AIDE_ACTEUR + " Obligatoire sauf avec --verifier.")
        parser.add_argument(
            "--verifier",
            action="store_true",
            help="Compte les secrets encore en clair, sans rien modifier (code de sortie 1 "
            "s'il y en a).",
        )

    def handle(self, *args, acteur=None, verifier=False, **options):
        if verifier:
            return self._verifier()
        if not acteur:
            raise CommandError("--acteur est obligatoire pour rechiffrer.")
        compte = compte_admin_actif(acteur)
        with transaction.atomic():
            nombre = appliquer(Authenticator.objects.select_for_update(), rechiffrer_data)
            log(
                AuditAction.UPDATE,
                actor=compte,
                actor_repr=f"commande rechiffrer_mfa ({compte.email})"[:255],
                object_repr="Secrets de double authentification",
                metadata={
                    "operation": "rechiffrer_mfa",
                    "authentificateurs": nombre,
                    **contexte_execution(),
                },
            )
        self.stdout.write(f"{nombre} authentificateur(s) rechiffré(s).")

    def _verifier(self):
        en_clair = compter_en_clair(Authenticator.objects.all())
        if en_clair:
            raise CommandError(
                f"{en_clair} secret(s) de double authentification en clair : lancer "
                "« manage.py migrate » ou « manage.py rechiffrer_mfa --acteur … ».",
                returncode=1,
            )
        self.stdout.write("Aucun secret de double authentification en clair.")

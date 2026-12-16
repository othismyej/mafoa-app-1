"""Rechiffre les secrets de double authentification avec la clé principale (KAN-18, règle 21).

À lancer après une rotation : nouvelle clé dans ``MFA_ENCRYPTION_KEY``, ancienne(s) dans
``MFA_ENCRYPTION_KEYS_ANCIENNES`` ; une fois la commande passée, les anciennes clés peuvent
être retirées. Aucun secret n'est affiché ni journalisé.
"""

from allauth.mfa.models import Authenticator
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.accounts.mfa_crypto import appliquer, rechiffrer_data
from apps.audit.models import AuditAction
from apps.audit.services import log


class Command(BaseCommand):
    help = "Rechiffre les secrets TOTP et codes de récupération avec MFA_ENCRYPTION_KEY."

    def add_arguments(self, parser):
        parser.add_argument("--acteur", required=True, help="E-mail de l'opérateur.")

    @transaction.atomic
    def handle(self, *args, acteur, **options):
        nombre = appliquer(Authenticator.objects.select_for_update(), rechiffrer_data)
        log(
            AuditAction.UPDATE,
            actor_repr=f"commande rechiffrer_mfa ({acteur})"[:255],
            object_repr="Secrets de double authentification",
            metadata={"operation": "rechiffrer_mfa", "authentificateurs": nombre},
        )
        self.stdout.write(f"{nombre} authentificateur(s) rechiffré(s).")

"""Rotation de la clé HMAC de la liste d'exclusion après une fuite (KAN-22, règle 18).

Préalable (variables d'environnement, puis redémarrage) : ajouter l'ancienne clé en service
**à la fin** de ``CONSERVATION_EXCLUSION_CLES_ENROBEES`` et mettre la nouvelle clé dans
``CONSERVATION_EXCLUSION_CLE``. La commande remplace chaque empreinte ``e`` par
``HMAC(nouvelle_clé, e)``, sans jamais connaître les identifiants en clair, puis enregistre la
nouvelle version de clé. Action journalisée ; ``--acteur`` (administrateur actif) obligatoire.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.management.operateur import (
    AIDE_ACTEUR,
    compte_admin_actif,
    contexte_execution,
)
from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.conformite.exclusions import ReenrobageImpossible, reenrober


class Command(BaseCommand):
    help = "Ré-enrobe la liste d'exclusion par la nouvelle clé HMAC (rotation). Journalisé."

    def add_arguments(self, parser):
        parser.add_argument("--acteur", required=True, help=AIDE_ACTEUR)

    def handle(self, *args, acteur, **options):
        compte = compte_admin_actif(acteur)
        try:
            nombre = reenrober()
        except ReenrobageImpossible as exc:
            raise CommandError(str(exc)) from exc
        log(
            AuditAction.UPDATE,
            actor=compte,
            actor_repr=f"commande reenrober_cle_exclusion ({compte.email})"[:255],
            object_repr="Liste d'exclusion de la synchronisation",
            metadata={
                "operation": "reenrobage_cle_exclusion",
                "empreintes": nombre,
                **contexte_execution(),
            },
        )
        self.stdout.write(f"{nombre} empreinte(s) ré-enrobée(s) par la nouvelle clé.")

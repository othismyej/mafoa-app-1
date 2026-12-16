"""Commande de secours : réinitialise la double authentification d'un compte (KAN-18, règle 18).

Pour le cas où aucun autre administrateur ne peut le faire depuis l'administration des comptes
(par exemple le seul administrateur a perdu son téléphone). Mêmes effets et même trace que
l'action de l'administration (origine « commande ») ; aucun secret n'est affiché ni journalisé.
"""

import getpass
import socket

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.mfa_reset import ReinitialisationRefusee, reinitialiser_totp
from apps.accounts.models import Role, User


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


class Command(BaseCommand):
    help = (
        "Réinitialise la double authentification (TOTP et codes de récupération) d'un compte "
        "et ferme ses sessions. Action journalisée."
    )

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True, help="E-mail du compte à réinitialiser.")
        parser.add_argument(
            "--acteur",
            required=True,
            help="E-mail d'un compte administrateur actif (le vôtre ; le même que --email si "
            "vous êtes le seul administrateur).",
        )
        parser.add_argument("--motif", required=True, help="Motif de la réinitialisation.")

    def handle(self, *args, email, acteur, motif, **options):
        compte_acteur = User.objects.filter(
            email__iexact=acteur.strip(), role=Role.ADMIN, is_active=True
        ).first()
        if not acteur.strip() or compte_acteur is None:
            raise CommandError(
                f"--acteur {acteur!r} ne correspond à aucun compte administrateur actif."
            )
        try:
            cible = User.objects.get(email__iexact=email.strip())
        except User.DoesNotExist:
            raise CommandError(f"Aucun compte pour {email}.") from None
        try:
            resultat = reinitialiser_totp(
                cible,
                motif=motif,
                origine="commande",
                acteur=compte_acteur,
                acteur_repr=f"commande reinitialiser_totp ({compte_acteur.email})"[:255],
                contexte=contexte_execution(),
            )
        except ReinitialisationRefusee as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(
            f"Double authentification de {cible.email} réinitialisée "
            f"({resultat.sessions_invalidees} session(s) fermée(s)). Le compte devra la "
            "réactiver à sa prochaine connexion."
        )

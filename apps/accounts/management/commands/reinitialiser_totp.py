"""Commande de secours : réinitialise la double authentification d'un compte (KAN-18, règle 18).

Pour le cas où aucun autre administrateur ne peut le faire depuis l'administration des comptes
(par exemple le seul administrateur a perdu son téléphone). Mêmes effets et même trace que
l'action de l'administration (origine « commande ») ; aucun secret n'est affiché ni journalisé.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.mfa_reset import ReinitialisationRefusee, reinitialiser_totp
from apps.accounts.models import User


class Command(BaseCommand):
    help = (
        "Réinitialise la double authentification (TOTP et codes de récupération) d'un compte "
        "et ferme ses sessions. Action journalisée."
    )

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True, help="E-mail du compte à réinitialiser.")
        parser.add_argument("--acteur", required=True, help="E-mail de l'opérateur.")
        parser.add_argument("--motif", required=True, help="Motif de la réinitialisation.")

    def handle(self, *args, email, acteur, motif, **options):
        acteur = acteur.strip()
        if not acteur:
            raise CommandError("L'acteur est obligatoire.")
        try:
            cible = User.objects.get(email__iexact=email.strip())
        except User.DoesNotExist:
            raise CommandError(f"Aucun compte pour {email}.") from None
        try:
            resultat = reinitialiser_totp(
                cible,
                motif=motif,
                origine="commande",
                acteur_repr=f"commande reinitialiser_totp ({acteur})"[:255],
            )
        except ReinitialisationRefusee as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(
            f"Double authentification de {cible.email} réinitialisée "
            f"({resultat.sessions_invalidees} session(s) fermée(s)). Le compte devra la "
            "réactiver à sa prochaine connexion."
        )

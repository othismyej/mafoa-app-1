"""Commande de secours : réinitialise la double authentification d'un compte (KAN-18, règle 18).

Pour le cas où aucun autre administrateur ne peut le faire depuis l'administration des comptes
(par exemple le seul administrateur a perdu son téléphone). Mêmes effets et même trace que
l'action de l'administration (origine « commande ») ; aucun secret n'est affiché ni journalisé.
Un administrateur ne peut se réinitialiser lui-même que s'il est le seul administrateur actif.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.management.operateur import (
    AIDE_ACTEUR,
    compte_admin_actif,
    contexte_execution,
)
from apps.accounts.mfa_reset import ReinitialisationRefusee, est_seul_admin, reinitialiser_totp
from apps.accounts.models import User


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
            help=AIDE_ACTEUR + " Le même que --email seulement si vous êtes le seul "
            "administrateur actif.",
        )
        parser.add_argument("--motif", required=True, help="Motif de la réinitialisation.")

    def handle(self, *args, email, acteur, motif, **options):
        compte_acteur = compte_admin_actif(acteur)
        try:
            cible = User.objects.get(email__iexact=email.strip())
        except User.DoesNotExist:
            raise CommandError(f"Aucun compte pour {email}.") from None
        contexte = contexte_execution()
        if cible.pk == compte_acteur.pk:
            if not est_seul_admin(compte_acteur):
                raise CommandError(
                    "Un administrateur ne peut pas réinitialiser sa propre double "
                    "authentification : demandez-le à un autre administrateur."
                )
            contexte["auto_reinitialisation_seul_admin"] = True
        try:
            resultat = reinitialiser_totp(
                cible,
                motif=motif,
                origine="commande",
                acteur=compte_acteur,
                acteur_repr=f"commande reinitialiser_totp ({compte_acteur.email})"[:255],
                contexte=contexte,
            )
        except ReinitialisationRefusee as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(
            f"Double authentification de {cible.email} réinitialisée "
            f"({resultat.sessions_invalidees} session(s) fermée(s)). Le compte devra la "
            "réactiver à sa prochaine connexion."
        )

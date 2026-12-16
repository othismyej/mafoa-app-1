"""Vues allauth MFA ajustées (KAN-18). Montées sur les mêmes chemins qu'allauth, avant lui
dans ``config/urls.py`` : les noms d'URL d'allauth (``mfa_activate_totp``…) restent valables.
"""

from allauth.mfa.recovery_codes.views import DownloadRecoveryCodesView
from allauth.mfa.totp.views import ActivateTOTPView
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from .adapters import clear_totp_activated, mark_totp_activated


class ActivationTOTPView(ActivateTOTPView):
    """Après une activation réussie, la page des codes de récupération s'affiche sans
    nouvelle authentification, pour cet utilisateur et cette session (règle 8)."""

    def form_valid(self, form):
        response = super().form_valid(form)
        mark_totp_activated(self.request)
        return response


class TelechargementCodesView(DownloadRecoveryCodesView):
    """Fichier des codes en ``text/plain; charset=utf-8`` (allauth n'indique pas le jeu de
    caractères)."""

    content_type = "text/plain; charset=utf-8"


activate_totp = ActivationTOTPView.as_view()
download_recovery_codes = TelechargementCodesView.as_view()


@require_POST
def codes_conserves(request):
    """« J'ai conservé mes codes » : referme la fenêtre sans ré-authentification (règle 8)."""
    clear_totp_activated(request)
    return redirect("dashboard")

import time

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.internal.flows.login import get_authentication_records
from allauth.core import context
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.utils import is_mfa_enabled
from django.utils.translation import gettext_lazy as _

FIRST_SETUP_WINDOW_SECONDS = 300
# Horodatage, dans la session, de l'activation du TOTP (KAN-18, règle 8).
TOTP_ACTIVATED_SESSION_KEY = "mafoa.mfa.totp_activated_at"
RECOVERY_CODES_VIEWS = ("mfa_view_recovery_codes", "mfa_download_recovery_codes")


def _just_activated_totp(request) -> bool:
    activated_at = request.session.get(TOTP_ACTIVATED_SESSION_KEY)
    return bool(activated_at) and time.time() - activated_at < FIRST_SETUP_WINDOW_SECONDS


def _is_recovery_codes_view(request) -> bool:
    match = getattr(request, "resolver_match", None)
    return match is not None and match.url_name in RECOVERY_CODES_VIEWS


class AccountAdapter(DefaultAccountAdapter):
    """Aucune inscription publique : les comptes sont créés uniquement par invitation."""

    def is_open_for_signup(self, request) -> bool:
        return False

    def is_reauthentication_required(self, *, app: str, **kwargs) -> bool:
        # Première configuration du TOTP juste après la connexion : pas de seconde saisie
        # du mot de passe. Toute modification ultérieure de la MFA reste protégée.
        request = getattr(context, "request", None)
        user = getattr(request, "user", None)
        if (
            app == "allauth.mfa"
            and user is not None
            and user.is_authenticated
            and not is_mfa_enabled(user)
        ):
            records = get_authentication_records(request, user)
            if records and time.time() - records[-1]["at"] < FIRST_SETUP_WINDOW_SECONDS:
                return False
        # Codes de récupération présentés juste après l'activation, dans la même session :
        # consultation et téléchargement sans nouvelle saisie (régénération toujours protégée).
        if (
            app == "allauth.mfa"
            and user is not None
            and user.is_authenticated
            and _is_recovery_codes_view(request)
            and _just_activated_totp(request)
        ):
            return False
        return super().is_reauthentication_required(app=app, **kwargs)


class MFAAdapter(DefaultMFAAdapter):
    """Messages de double authentification explicites (KAN-18, règle 6)."""

    error_messages = {
        **DefaultMFAAdapter.error_messages,
        "incorrect_code": _(
            "Code refusé. Vérifiez que la date et l’heure de votre téléphone sont réglées "
            "automatiquement, puis saisissez le code actuellement affiché par l’application "
            "(un code déjà utilisé n’est plus accepté)."
        ),
    }

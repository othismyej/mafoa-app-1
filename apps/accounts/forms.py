import time

from allauth.core import context
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.forms import ActivateTOTPForm
from allauth.mfa.totp.internal import auth as totp_auth
from django import forms
from django.contrib.auth import password_validation
from django.utils.translation import gettext_lazy as _


class AcceptInvitationForm(forms.Form):
    full_name = forms.CharField(label="Nom complet", max_length=150)
    password1 = forms.CharField(label="Mot de passe", widget=forms.PasswordInput, strip=False)
    password2 = forms.CharField(
        label="Confirmation du mot de passe", widget=forms.PasswordInput, strip=False
    )

    def __init__(self, *args, invitation, **kwargs):
        self.invitation = invitation
        super().__init__(*args, **kwargs)

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Les deux mots de passe ne correspondent pas.")
        if p1:
            from .models import User

            candidate = User(email=self.invitation.email, full_name=data.get("full_name", ""))
            try:
                password_validation.validate_password(p1, candidate)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data


def marquer_code_totp_utilise(user, code: str) -> bool:
    """Inscrit ``code`` dans l'anti-rejeu d'allauth pour ``user`` (KAN-18, règle 2).

    Même clé et même durée que ``TOTP.validate_code`` : le code ne pourra pas resservir pendant
    la fenêtre de tolérance. Renvoie ``False`` si le code était déjà marqué.
    """
    instance = Authenticator(user_id=user.pk, type=Authenticator.Type.TOTP)
    return totp_auth.TOTP(instance)._mark_code_used(code)


class ActivationTOTPForm(ActivateTOTPForm):
    """Activation du TOTP (KAN-18).

    Différences avec allauth :

    - le secret n'est **pas régénéré** à chaque affichage : recharger la page (ou l'ouvrir dans
      un second onglet) après avoir scanné le QR code ne rend plus tous les codes invalides
      (règle 4). Il reste propre à la session et en est retiré à l'activation ;
    - le code d'activation est marqué comme utilisé : il ne peut pas servir à se connecter
      (règle 2).
    """

    code = forms.CharField(
        label=_("Code à 6 chiffres affiché par l’application"),
        max_length=16,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "placeholder": "123 456",
                "autofocus": True,
            }
        ),
    )

    def __init__(self, *args, **kwargs) -> None:
        self.user = kwargs.pop("user")
        forms.Form.__init__(self, *args, **kwargs)
        self.secret = totp_auth.get_totp_secret(regenerate=False)

    def clean_code(self) -> str:
        code = super().clean_code()
        marquer_code_totp_utilise(self.user, code)
        # Les codes de récupération s'affichent ensuite sans nouvelle authentification (règle 8).
        from .adapters import TOTP_ACTIVATED_SESSION_KEY

        context.request.session[TOTP_ACTIVATED_SESSION_KEY] = time.time()
        return code

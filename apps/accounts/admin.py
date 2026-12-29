from allauth.account.internal.flows.reauthentication import is_reauthentication_required
from allauth.account.models import EmailAddress
from allauth.core.exceptions import ReauthenticationRequired
from django import forms
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from apps.audit.models import AuditAction
from apps.audit.services import deny, log, snapshot

from .mfa_reset import (
    MOTIF_MAX,
    ReinitialisationRefusee,
    a_une_double_authentification,
    reinitialiser_totp,
    verifier_reinitialisation_admin,
)
from .models import ACTIVE_ROLES, Invitation, User

# Inutiles ici : les droits découlent du rôle et l'email est porté par l'utilisateur.
admin.site.unregister(Group)
admin.site.unregister(EmailAddress)

ROLE_CHOICES = [(r.value, r.label) for r in ACTIVE_ROLES]


class ReinitialisationTOTPForm(forms.Form):
    motif = forms.CharField(
        label=_("Motif"),
        max_length=MOTIF_MAX,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "Obligatoire, inscrit au journal d'audit (ex. « téléphone perdu, "
            "demande reçue par téléphone le … »)."
        ),
    )
    confirmation = forms.BooleanField(
        label=_(
            "Je confirme : l'utilisateur sera déconnecté partout et devra réactiver sa "
            "double authentification à sa prochaine connexion."
        ),
    )

    def clean_motif(self):
        motif = self.cleaned_data["motif"].strip()
        if not motif:
            raise forms.ValidationError(_("Le motif est obligatoire."))
        return motif


class UserChangeForm(forms.ModelForm):
    role = forms.ChoiceField(label=_("Rôle"), choices=ROLE_CHOICES)

    class Meta:
        model = User
        fields = ("email", "full_name", "role", "is_active")


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    """Gestion des comptes. Pas de création directe : passer par une invitation."""

    form = UserChangeForm
    list_display = ("email", "full_name", "role", "is_active", "last_login")
    list_filter = ("role", "is_active")
    search_fields = ("email", "full_name")
    ordering = ("email",)
    readonly_fields = ("last_login", "date_joined", "double_authentification")
    fieldsets = (
        (None, {"fields": ("email", "full_name")}),
        (_("Accès"), {"fields": ("role", "is_active", "double_authentification")}),
        (_("Dates"), {"fields": ("last_login", "date_joined")}),
    )
    filter_horizontal = ()
    change_form_template = "admin/accounts/user/change_form.html"

    @admin.display(description=_("Double authentification"))
    def double_authentification(self, obj):
        if obj is None or obj.pk is None:
            return "—"
        return _("Activée") if a_une_double_authentification(obj) else _("Non activée")

    def get_urls(self):
        # Hors ``admin_site.admin_view`` : un rôle non admin reçoit un 403 journalisé (et non
        # une redirection vers la connexion de l'admin). Connexion et TOTP sont exigés par les
        # middlewares ; CSRF par le middleware et ``csrf_protect``.
        return [
            path(
                "<int:user_id>/reinitialiser-totp/",
                self.reinitialiser_totp_view,
                name="accounts_user_reinitialiser_totp",
            ),
            *super().get_urls(),
        ]

    @method_decorator(never_cache)
    @method_decorator(csrf_protect)
    @method_decorator(require_http_methods(["GET", "POST"]))
    def reinitialiser_totp_view(self, request, user_id: int):
        """Réinitialisation du TOTP d'un utilisateur par un admin (KAN-18, règles 12 à 17)."""
        if not request.user.is_authenticated or not request.user.is_admin:
            return deny(
                request,
                object_repr="Réinitialisation de la double authentification",
                utilisateur_id=int(user_id),
            )
        cible = get_object_or_404(User, pk=user_id)
        fiche = reverse("admin:accounts_user_change", args=[cible.pk])
        # Ré-authentification récente de l'admin exigée (mot de passe ou code), y compris pour
        # afficher le formulaire ; une soumission interrompue reprend après la saisie.
        if is_reauthentication_required(request, app=""):
            raise ReauthenticationRequired()
        try:
            verifier_reinitialisation_admin(request.user, cible)
        except ReinitialisationRefusee as exc:
            messages.error(request, str(exc))
            return redirect(fiche)
        form = ReinitialisationTOTPForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            try:
                resultat = reinitialiser_totp(
                    cible,
                    motif=form.cleaned_data["motif"],
                    origine="admin",
                    acteur=request.user,
                    request=request,
                )
            except ReinitialisationRefusee as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request,
                    _(
                        "Double authentification de %(email)s réinitialisée : %(n)s session(s) "
                        "fermée(s). L'utilisateur devra la réactiver à sa prochaine connexion."
                    )
                    % {"email": cible.email, "n": resultat.sessions_invalidees},
                )
                return redirect(fiche)
        context = {
            **self.admin_site.each_context(request),
            "title": _("Réinitialiser la double authentification"),
            "opts": self.model._meta,
            "original": cible,
            "cible": cible,
            "form": form,
            "fiche_url": fiche,
        }
        return TemplateResponse(request, "admin/accounts/user/reinitialiser_totp.html", context)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        # On désactive un compte, on ne le supprime pas (traçabilité).
        return False

    def save_model(self, request, obj, form, change):
        before = snapshot(User.objects.get(pk=obj.pk)) if change else None
        super().save_model(request, obj, form, change)
        log(
            AuditAction.UPDATE if change else AuditAction.CREATE,
            obj=obj,
            before=_strip_secret(before),
            after=_strip_secret(snapshot(obj)),
            request=request,
        )


def _strip_secret(data):
    if data:
        data.pop("password", None)
    return data


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    list_display = ("email", "role", "invited_by", "created_at", "expires_at", "accepted_at")
    list_filter = ("role",)
    search_fields = ("email",)
    fields = ("email", "role", "expires_at", "invitation_link", "accepted_at")
    readonly_fields = ("invitation_link", "accepted_at")

    @admin.display(description=_("Lien d'invitation"))
    def invitation_link(self, obj):
        if not obj.pk:
            return _("Généré à l'enregistrement.")
        if not obj.is_usable:
            return _("Invitation utilisée ou expirée.")
        return reverse("accept_invitation", args=[obj.token])

    def has_change_permission(self, request, obj=None):
        return obj is None or obj.accepted_at is None

    def save_model(self, request, obj, form, change):
        if not change:
            obj.invited_by = request.user
            obj.email = obj.email.lower()
        super().save_model(request, obj, form, change)
        if not change:
            log(
                AuditAction.INVITATION_CREATED,
                obj=obj,
                after={"email": obj.email, "role": obj.role},
                request=request,
            )
            link = request.build_absolute_uri(reverse("accept_invitation", args=[obj.token]))
            messages.info(
                request,
                _("Lien à transmettre à %(email)s : %(lien)s") % {"email": obj.email, "lien": link},
            )

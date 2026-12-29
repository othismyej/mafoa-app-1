from allauth.account.decorators import secure_admin_login
from django.contrib import admin
from django.urls import include, path
from django.views.i18n import JavaScriptCatalog

from apps.accounts import mfa_views
from apps.accounts import views as account_views

admin.site.site_header = "Mafoa AI — Administration"
admin.site.site_title = "Mafoa AI"
admin.site.index_title = "Administration"
# La connexion à l'admin passe par allauth : double authentification obligatoire.
admin.site.login = secure_admin_login(admin.site.login)

urlpatterns = [
    path("", account_views.dashboard, name="dashboard"),
    path("invitation/<str:token>/", account_views.accept_invitation, name="accept_invitation"),
    path("", include("apps.recruitment.urls")),
    path("", include("apps.audit.urls")),
    path("", include("apps.exports.urls")),
    path("", include("apps.conformite.urls")),
    # KAN-18 : vues MFA ajustées, sur les chemins d'allauth (résolues avant lui ; les noms
    # d'URL d'allauth restent utilisés pour reverse()).
    path("accounts/2fa/totp/activate/", mfa_views.activate_totp),
    path("accounts/2fa/recovery-codes/download/", mfa_views.download_recovery_codes),
    path(
        "accounts/2fa/recovery-codes/conserves/",
        mfa_views.codes_conserves,
        name="mfa_codes_conserves",
    ),
    path("accounts/", include("allauth.urls")),
    path("integrations/", include("integrations.site_source.urls")),
    path("admin/", admin.site.urls),
    # KAN-50 : catalogue des chaînes JavaScript (domaine ``djangojs``), servi comme un fichier
    # de script de la même origine : compatible avec la CSP (``script-src 'self'``, aucun
    # script en ligne). Public comme le reste de ``/i18n/`` (aucune donnée personnelle).
    path("i18n/js/", JavaScriptCatalog.as_view(), name="javascript-catalog"),
    path("i18n/", include("django.conf.urls.i18n")),
]

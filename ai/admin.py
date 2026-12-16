from django.contrib import admin

from apps.audit.admin_mixins import ConsultationLoggingAdminMixin

from .models import AppelIA


@admin.register(AppelIA)
class AppelIAAdmin(ConsultationLoggingAdminMixin, admin.ModelAdmin):
    """Traces des appels IA, en lecture seule ; chaque consultation est journalisée (KAN-14) :
    l'entrée et la sortie portent des données de dossier (pseudonymisées ou non)."""

    list_display = (
        "created_at",
        "tache",
        "modele",
        "repli",
        "refus",
        "prompt_version",
        "statut",
        "duree_ms",
    )
    list_filter = ("tache", "modele", "repli", "refus", "statut")
    raw_id_fields = ("piece", "candidature")

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

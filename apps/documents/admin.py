from django.contrib import admin

from apps.audit.admin_mixins import ConsultationLoggingAdminMixin

from .models import Extraction


@admin.register(Extraction)
class ExtractionAdmin(ConsultationLoggingAdminMixin, admin.ModelAdmin):
    list_display = ("piece", "type_piece", "methode", "statut", "code", "confiance", "created_at")
    list_filter = ("methode", "statut", "type_piece", "origine")
    raw_id_fields = ("piece", "appel_ia", "declenchee_par")

    # Consultation seule (KAN-40, règle 1) : les données lues alimentent le verdict
    # d'éligibilité ; une relecture passe par « Lire les pièces » / « Relire » (KAN-41).
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

"""Journal technique de l'intégration (KAN-28), en lecture seule dans l'administration."""

from django.contrib import admin

from .models import ExecutionSynchronisation, RefusWebhookAgrege, WebhookRecu


class _LectureSeule(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ExecutionSynchronisation)
class ExecutionSynchronisationAdmin(_LectureSeule):
    list_display = ("debut", "fin", "declencheur", "mode", "source", "statut", "erreur")
    list_filter = ("statut", "declencheur", "mode")
    date_hierarchy = "debut"


@admin.register(WebhookRecu)
class WebhookRecuAdmin(_LectureSeule):
    list_display = ("recu_le", "statut", "motif", "type_evenement", "secret_utilise")
    list_filter = ("statut", "motif", "type_evenement", "secret_utilise")
    date_hierarchy = "recu_le"


@admin.register(RefusWebhookAgrege)
class RefusWebhookAgregeAdmin(_LectureSeule):
    list_display = ("minute", "motif", "nombre")
    list_filter = ("motif",)
    date_hierarchy = "minute"

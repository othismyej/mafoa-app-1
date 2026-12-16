from django.contrib import admin

from apps.audit.admin_mixins import ConsultationLoggingAdminMixin

from .models import (
    Anomalie,
    Critere,
    Decision,
    GrilleEvaluation,
    Score,
    ScoreCritere,
    VerificationEligibilite,
)


class LectureSeuleMixin:
    """Consultation seule (KAN-47, règle 52) : l'éditeur de grille et la fiche candidature sont
    les seuls points d'écriture, par la couche de services journalisée."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class CritereInline(LectureSeuleMixin, admin.TabularInline):
    model = Critere
    fields = (
        "ordre",
        "code",
        "libelle",
        "ponderation",
        "bareme_max",
        "echelle",
        "sources_attendues",
        "consignes_ia",
    )
    readonly_fields = fields
    extra = 0


@admin.register(GrilleEvaluation)
class GrilleEvaluationAdmin(ConsultationLoggingAdminMixin, LectureSeuleMixin, admin.ModelAdmin):
    list_display = ("nom", "version", "statut", "concours", "poste_concours", "figee_le")
    list_filter = ("statut",)
    raw_id_fields = ("concours", "poste_concours", "modele_source")
    inlines = [CritereInline]


@admin.register(VerificationEligibilite)
class VerificationEligibiliteAdmin(ConsultationLoggingAdminMixin, admin.ModelAdmin):
    list_display = ("candidature", "resultat", "moteur_version", "created_at")
    list_filter = ("resultat",)
    raw_id_fields = ("candidature",)

    # Produites uniquement par le moteur d'éligibilité, jamais saisies à la main ni supprimées :
    # le verdict fonde le statut et reste la trace d'un éventuel recours (KAN-40, règle 1).
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ScoreCritereInline(LectureSeuleMixin, admin.TabularInline):
    model = ScoreCritere
    extra = 0
    raw_id_fields = ("piece",)


@admin.register(Score)
class ScoreAdmin(ConsultationLoggingAdminMixin, LectureSeuleMixin, admin.ModelAdmin):
    list_display = ("candidature", "grille", "note_globale", "origine", "created_at")
    list_filter = ("origine",)
    raw_id_fields = ("candidature",)
    inlines = [ScoreCritereInline]


@admin.register(Anomalie)
class AnomalieAdmin(ConsultationLoggingAdminMixin, admin.ModelAdmin):
    """Consultation seule (KAN-42, règle 32) : la fiche candidature est le seul point de
    résolution, motivée et journalisée."""

    list_display = ("candidature", "type", "code", "gravite", "resolue", "created_at")
    list_filter = ("type", "gravite", "resolue")
    raw_id_fields = ("candidature", "candidature_liee", "piece")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Decision)
class DecisionAdmin(ConsultationLoggingAdminMixin, admin.ModelAdmin):
    """Consultation seule : la fiche candidature est le seul point d'entrée des décisions."""

    list_display = ("candidature", "decision", "auteur", "created_at")
    list_filter = ("decision",)
    raw_id_fields = ("candidature",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

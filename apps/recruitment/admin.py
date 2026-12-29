from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from apps.audit.admin_mixins import ConsultationLoggingAdminMixin
from apps.audit.models import AuditAction
from apps.audit.services import log

from .models import (
    Candidat,
    Candidature,
    Concours,
    DetailsSpontanee,
    IdentifiantHerite,
    OffreEmploi,
    Organisation,
    Piece,
    PosteConcours,
    PublicationPoste,
    ReferentielSite,
)

SOURCE_FIELDS = ("source_id", "source_synced_at")


class PiecesObligatoiresAuditMixin:
    """Journalise toute modification des pièces obligatoires (KAN-42, règle 14) : ``update``
    avec la valeur avant et après. La détection n'est pas relancée (règle 16)."""

    def save_model(self, request, obj, form, change):
        avant = None
        if change and obj.pk:
            avant = (
                type(obj)
                .objects.filter(pk=obj.pk)
                .values_list("pieces_obligatoires", flat=True)
                .first()
            )
        super().save_model(request, obj, form, change)
        apres = obj.pieces_obligatoires
        if (change and avant != apres) or (not change and apres is not None):
            log(
                AuditAction.UPDATE,
                obj=obj,
                request=request,
                before={"pieces_obligatoires": avant},
                after={"pieces_obligatoires": apres},
                metadata={"operation": "pieces_obligatoires"},
            )


class ModificationJournaliseeAdminMixin:
    """Journalise toute modification depuis l'administration (KAN-40, règle 3) : ``update`` avec
    les valeurs avant et après des seuls champs modifiés. Ajout désactivé : ces données viennent
    de la synchronisation avec le site."""

    def has_add_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        champs = [f for f in form.changed_data if f in form.base_fields]
        avant = None
        if change and obj.pk and champs:
            avant = type(obj).objects.filter(pk=obj.pk).values(*champs).first()
        super().save_model(request, obj, form, change)
        if change and champs:
            log(
                AuditAction.UPDATE,
                obj=obj,
                request=request,
                before=avant,
                after={f: getattr(obj, f) for f in champs},
                metadata={"operation": "administration", "champs": champs},
            )


@admin.register(Organisation)
class OrganisationAdmin(admin.ModelAdmin):
    list_display = ("nom", "type", "ville")
    list_filter = ("type",)
    search_fields = ("nom",)


class PosteConcoursInline(admin.TabularInline):
    model = PosteConcours
    fields = ("reference", "intitule", "fonction", "nombre_postes", "niveau_etudes_min")
    extra = 0
    show_change_link = True


@admin.register(Concours)
class ConcoursAdmin(PiecesObligatoiresAuditMixin, admin.ModelAdmin):
    list_display = ("intitule", "organisation", "date_publication", "date_limite", "statut")
    list_filter = ("statut", "organisation")
    search_fields = ("intitule",)
    readonly_fields = SOURCE_FIELDS
    inlines = [PosteConcoursInline]


@admin.register(PosteConcours)
class PosteConcoursAdmin(PiecesObligatoiresAuditMixin, admin.ModelAdmin):
    list_display = (
        "reference",
        "intitule",
        "concours",
        "fonction",
        "nombre_postes",
        "niveau_etudes_min",
        "experience_min_annees",
    )
    list_filter = ("concours", "fonction", "niveau_etudes_min")
    search_fields = ("intitule", "reference")
    readonly_fields = (
        *SOURCE_FIELDS,
        "niveau_etudes_code_site",
        "secteur_id_site",
        "fonction_id_site",
        "fonction_libelle_site",
        "types_diplome_acceptes",
        "etapes",
    )
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "concours",
                    "reference",
                    "intitule",
                    "slug",
                    "secteur",
                    "fonction",
                    "nombre_postes",
                    "mode_travail",
                    "ville",
                    "date_publication",
                    "date_limite",
                    "heure_limite",
                )
            },
        ),
        (
            _("Référentiels du site (KAN-46)"),
            {
                "fields": (
                    "niveau_etudes_code_site",
                    "secteur_id_site",
                    "fonction_id_site",
                    "fonction_libelle_site",
                    "types_diplome_acceptes",
                    "etapes",
                )
            },
        ),
        (_("Contenu"), {"fields": ("description", "missions")}),
        (
            _("Critères d'éligibilité"),
            {
                "fields": (
                    "niveau_etudes_min",
                    "specialites_acceptees",
                    "experience_min_annees",
                    "experience_max_annees",
                    "autres_criteres",
                )
            },
        ),
        (_("Pièces obligatoires (KAN-42)"), {"fields": ("pieces_obligatoires",)}),
        (_("Synchronisation"), {"fields": SOURCE_FIELDS}),
    )


@admin.register(OffreEmploi)
class OffreEmploiAdmin(PiecesObligatoiresAuditMixin, admin.ModelAdmin):
    list_display = ("intitule", "organisation", "ville", "type_contrat", "statut")
    list_filter = ("statut", "type_contrat", "fonction")
    search_fields = ("intitule",)
    readonly_fields = SOURCE_FIELDS


@admin.register(Candidat)
class CandidatAdmin(ConsultationLoggingAdminMixin, admin.ModelAdmin):
    list_display = ("nom_complet", "nom", "prenom", "email", "telephone", "ville")
    search_fields = ("nom_complet", "nom", "prenom", "email", "telephone", "cin")
    readonly_fields = (
        "email_normalise",
        "telephone_normalise",
        "nom_normalise",
        "cle_identite",
        *SOURCE_FIELDS,
        "compte_absent_le",
        "compte_desactive_le",
    )


class PieceInline(admin.TabularInline):
    """Pièces importées du site : consultation seule dans la candidature (KAN-40, règle 1)."""

    model = Piece
    fields = ("type", "nom_fichier", "taille", "sha256")
    readonly_fields = fields
    extra = 0
    max_num = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class DetailsSpontaneeInline(admin.StackedInline):
    """Souhaits d'une candidature spontanée (KAN-39), importés du site : lecture seule."""

    model = DetailsSpontanee
    extra = 0
    max_num = 0
    can_delete = False
    readonly_fields = (
        # KAN-46, règle 60 : situation actuelle et pays de recherche du profil CVthèque.
        "poste_actuel",
        "fonction_actuelle",
        "fonction_actuelle_brute",
        "secteur_actuel",
        "pays_recherche",
        "experience_declaree",
        "niveau_declare",
        "fonction_souhaitee",
        "fonction_souhaitee_brute",
        "secteur_souhaite",
        "lieu_souhaite",
        "disponibilite",
        "message",
        "message_tronque",
        "consentement_vivier",
        "consentement_le",
        "mise_a_jour_source_le",
    )
    fields = readonly_fields


@admin.register(Candidature)
class CandidatureAdmin(
    ConsultationLoggingAdminMixin, ModificationJournaliseeAdminMixin, admin.ModelAdmin
):
    list_display = ("candidat", "type", "cible_display", "date_candidature", "statut")
    list_filter = ("type", "statut", "concours")
    search_fields = (
        "candidat__nom_complet",
        "candidat__nom",
        "candidat__prenom",
        "candidat__email",
    )
    # Le type est fixé à la création et ne change jamais (KAN-39, règles 3 et 14 ; déclencheur
    # en base, KAN-40). Le statut ne change que par une décision motivée et journalisée de la
    # fiche ou par le moteur d'éligibilité ; candidat et cible viennent de la synchronisation :
    # l'administration ne rattache jamais un dossier ailleurs (KAN-40, règle 1). Les champs
    # restants (date, données déclarées) sont journalisés (règle 3).
    readonly_fields = (
        "candidat",
        "type",
        "poste_concours",
        "offre",
        "statut",
        "concours",
        *SOURCE_FIELDS,
        # Marques du cycle de vie (KAN-46, règles 56-57 et 67) : posées par la synchronisation.
        "absente_du_site_le",
        "motif_absence",
        "hors_perimetre_le",
        "motif_hors_perimetre",
    )
    inlines = [DetailsSpontaneeInline, PieceInline]

    @admin.display(description=_("Poste / offre"))
    def cible_display(self, obj):
        return obj.cible_libelle


@admin.register(Piece)
class PieceAdmin(
    ConsultationLoggingAdminMixin, ModificationJournaliseeAdminMixin, admin.ModelAdmin
):
    list_display = ("nom_fichier", "type", "candidature", "taille")
    list_filter = ("type",)
    search_fields = ("nom_fichier", "sha256")
    # Rattachement, type et nom viennent de la synchronisation ; l'empreinte de référence ne
    # change que par l'acceptation motivée et journalisée de la fiche (KAN-48) (KAN-40,
    # règle 1). Les champs restants sont journalisés (règle 3).
    readonly_fields = ("candidature", "type", "nom_fichier", "sha256", *SOURCE_FIELDS)
    # KAN-46 : la clé de stockage (chemin du site, qui peut contenir la CIN) sert à la lecture,
    # jamais affichée.
    exclude = ("storage_key",)


class LectureSeuleAdmin(admin.ModelAdmin):
    """Données importées du site : consultables, jamais modifiées dans l'application."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReferentielSite)
class ReferentielSiteAdmin(LectureSeuleAdmin):
    """Référentiels importés du site (KAN-46, règle 18), en lecture seule."""

    list_display = ("type", "id_site", "libelle", "actif", "source_synced_at")
    list_filter = ("type", "actif")
    search_fields = ("libelle",)


@admin.register(PublicationPoste)
class PublicationPosteAdmin(LectureSeuleAdmin):
    """Publications des postes (KAN-46, règle 28) : titre et date seulement."""

    list_display = ("titre", "nature", "poste", "date_publication", "retiree_du_site_le")
    list_filter = ("nature",)
    search_fields = ("titre",)


@admin.register(IdentifiantHerite)
class IdentifiantHeriteAdmin(LectureSeuleAdmin):
    """Correspondance des identifiants migrés (KAN-46, règle 4) : jamais purgée, consultable en
    lecture seule par le rôle ``admin`` seul (rapprochement des anciennes entrées d'audit)."""

    list_display = ("modele", "objet_id", "ancien", "nouveau")
    list_filter = ("modele",)
    search_fields = ("ancien", "nouveau")

    def has_view_permission(self, request, obj=None):
        return bool(getattr(request.user, "is_admin", False))

    def has_module_permission(self, request):
        return self.has_view_permission(request)

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _


class AnalyseAdequation(models.Model):
    """Analyse d'adéquation d'une candidature avec son offre d'emploi (spec KAN-43, règle 30).

    Aide à la décision seulement : ne crée jamais de ``Decision`` et ne modifie jamais le statut
    de la candidature. En ajout seul : une relance crée une nouvelle ligne (historique) ; seule
    la ligne en cours d'exécution est mise à jour (statut, résultat). Supprimée avec la
    candidature (``CASCADE``, loi 09-08).
    """

    class Statut(models.TextChoices):
        EN_ATTENTE = "en_attente", _("En attente")
        EN_COURS = "en_cours", _("En cours")
        TERMINEE = "terminee", _("Terminée")
        ECHEC = "echec", _("Échec")
        #: Sortie écartée par le contrôle de conformité (règle 37) : rien n'est affiché.
        ECARTEE = "ecartee", _("Écartée (contrôle de conformité)")

    class SourceExperience(models.TextChoices):
        CV = "cv", _("CV")
        DONNEES_DECLAREES = "donnees_declarees", _("Données déclarées")

    #: Statuts d'une analyse active (au plus une par candidature, règle 24).
    STATUTS_ACTIFS = (Statut.EN_ATTENTE, Statut.EN_COURS)

    candidature = models.ForeignKey(
        "recruitment.Candidature",
        verbose_name=_("candidature"),
        on_delete=models.CASCADE,
        related_name="analyses_adequation",
    )
    offre = models.ForeignKey(
        "recruitment.OffreEmploi",
        verbose_name=_("offre d'emploi"),
        on_delete=models.PROTECT,
        related_name="analyses_adequation",
    )
    statut = models.CharField(
        _("statut"), max_length=20, choices=Statut.choices, default=Statut.EN_ATTENTE
    )
    #: Code du motif d'échec (``services.MOTIFS``) ; jamais de contenu du dossier.
    motif_echec = models.CharField(_("motif d'échec"), max_length=60, blank=True)
    #: En attente de la lecture du CV par l'IA (KAN-41) avant de pouvoir s'exécuter (règle 6).
    attente_lecture = models.BooleanField(_("en attente de la lecture du CV"), default=False)
    score_global = models.PositiveSmallIntegerField(_("score global"), null=True, blank=True)
    couverture = models.PositiveSmallIntegerField(_("couverture (%)"), null=True, blank=True)
    criteres = models.JSONField(
        _("détail par critère"), default=list, blank=True, encoder=DjangoJSONEncoder
    )
    points_forts = models.JSONField(_("points forts"), default=list, blank=True)
    ecarts = models.JSONField(_("écarts"), default=list, blank=True)
    questions = models.JSONField(_("questions d'entretien"), default=list, blank=True)
    nb_elements_ecartes = models.PositiveSmallIntegerField(
        _("éléments écartés faute de source vérifiable"), default=0
    )
    #: Mentions calculées (CV tronqué, confiance de lecture, etc.).
    mentions = models.JSONField(_("mentions"), default=list, blank=True)
    empreinte_offre = models.CharField(_("empreinte de l'offre"), max_length=64, blank=True)
    extraction = models.ForeignKey(
        "documents.Extraction",
        verbose_name=_("lecture du CV utilisée"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    cv_piece = models.ForeignKey(
        "recruitment.Piece",
        verbose_name=_("pièce CV utilisée"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    #: Pages du CV dans un dossier combiné (« 1-2 »), vide pour une pièce CV simple.
    cv_pages = models.CharField(_("pages du CV"), max_length=20, blank=True)
    piece_sha256 = models.CharField(_("empreinte du CV"), max_length=64, blank=True)
    cv_confiance = models.FloatField(_("confiance de lecture du CV"), null=True, blank=True)
    source_experience = models.CharField(
        _("source des dates d'expérience"),
        max_length=20,
        choices=SourceExperience.choices,
        blank=True,
    )
    appel_ia = models.ForeignKey(
        "ai.AppelIA",
        verbose_name=_("appel IA"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    modele = models.CharField(_("modèle IA"), max_length=100, blank=True)
    prompt_version = models.CharField(_("version du prompt"), max_length=20, blank=True)
    ponderations_version = models.CharField(_("version des pondérations"), max_length=20)
    adequation_version = models.CharField(_("version du calcul"), max_length=20)
    moteur_version = models.CharField(_("version du moteur d'éligibilité"), max_length=20)
    #: Version des lexiques de retrait et de contrôle (règles 36, 37, 37 bis) : traçabilité en
    #: cas de recours ; une analyse faite avec d'anciens lexiques n'est plus « à jour ».
    lexiques_version = models.CharField(_("version des lexiques"), max_length=20, blank=True)
    lance_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("lancée par"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    lot_id = models.UUIDField(_("lot"), null=True, blank=True, editable=False, db_index=True)
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)
    demarree_le = models.DateTimeField(_("démarrée le"), null=True, blank=True)
    terminee_le = models.DateTimeField(_("terminée le"), null=True, blank=True)

    class Meta:
        verbose_name = _("analyse d'adéquation")
        verbose_name_plural = _("analyses d'adéquation")
        ordering = ["-created_at", "-id"]
        constraints = [
            # Une seule analyse active par candidature, garanti en base (règle 24, CA15).
            models.UniqueConstraint(
                fields=["candidature"],
                condition=Q(statut__in=["en_attente", "en_cours"]),
                name="adequation_une_active_par_candidature",
                violation_error_message=_("Une analyse est déjà en cours pour cette candidature."),
            ),
            models.CheckConstraint(
                condition=Q(score_global__isnull=True) | Q(score_global__lte=100),
                name="adequation_score_borne",
            ),
        ]
        indexes = [
            # Dernière analyse d'une candidature (fiche, liste de l'offre, tri).
            models.Index(
                fields=["candidature", "-created_at", "-id"], name="adequation_cand_dernier_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"Analyse d'adéquation #{self.pk} (Candidature #{self.candidature_id})"

    @property
    def active(self) -> bool:
        return self.statut in self.STATUTS_ACTIFS

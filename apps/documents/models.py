from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.recruitment.models import Piece


class Extraction(models.Model):
    """Résultat de lecture d'une pièce : texte brut et données structurées (KAN-41).

    Une extraction « en attente » est créée à la mise en file ; la tâche Celery la complète.
    Les extractions précédentes d'une pièce sont conservées (historique des lectures).
    """

    class Methode(models.TextChoices):
        PDF_TEXTE = "pdf_texte", _("PDF texte")
        DOCX_TEXTE = "docx_texte", _("Word (texte extrait localement)")
        VISION = "vision", _("Vision IA (scan/image)")
        MANUELLE = "manuelle", _("Saisie manuelle")

    class Statut(models.TextChoices):
        EN_ATTENTE = "en_attente", _("En attente")
        #: Réservée par une tâche (``UPDATE … WHERE statut = 'en_attente'``) : un seul appel IA.
        EN_COURS = "en_cours", _("En cours")
        TERMINEE = "terminee", _("Terminée")
        ECHEC = "echec", _("Échec")
        IGNOREE = "ignoree", _("Ignorée")

    class Origine(models.TextChoices):
        FICHE = "fiche", _("Fiche candidature")
        SYNCHRONISATION = "synchronisation", _("Synchronisation du site")

    piece = models.ForeignKey(
        Piece, verbose_name=_("pièce"), on_delete=models.CASCADE, related_name="extractions"
    )
    type_piece = models.CharField(_("type de pièce lu"), max_length=30, blank=True)
    methode = models.CharField(_("méthode"), max_length=20, choices=Methode.choices, blank=True)
    statut = models.CharField(
        _("statut"), max_length=20, choices=Statut.choices, default=Statut.EN_ATTENTE
    )
    #: Motif d'un échec ou d'une lecture ignorée (``apps.documents.lecture.MOTIFS``).
    code = models.CharField(_("motif"), max_length=40, blank=True)
    texte = models.TextField(_("texte extrait"), blank=True)
    donnees = models.JSONField(_("données structurées"), default=dict, blank=True)
    modele = models.CharField(_("modèle IA"), max_length=100, blank=True)
    prompt_nom = models.CharField(_("prompt"), max_length=100, blank=True)
    prompt_version = models.CharField(_("version du prompt"), max_length=20, blank=True)
    empreinte = models.CharField(_("empreinte du contenu lu"), max_length=64, blank=True)
    confiance = models.FloatField(_("confiance"), null=True, blank=True)
    #: Pages sans couche texte non lues (PDF mêlant texte et scans, vision non permise).
    pages_non_lues = models.JSONField(_("pages non lues"), default=list, blank=True)
    #: Champs dont l'extrait cité est introuvable dans le texte envoyé (mode texte) :
    #: chemins dans ``donnees`` (« experiences.0 », « segments.2.attestation.periodes.0 »…).
    #: Le critère qu'ils alimentent passe « à vérifier » (KAN-41, règle 9 ter).
    extraits_non_sources = models.JSONField(_("extraits non sourcés"), default=list, blank=True)
    erreur = models.TextField(_("erreur"), blank=True)
    appel_ia = models.ForeignKey(
        "ai.AppelIA", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    forcee = models.BooleanField(_("relecture forcée"), default=False)
    origine = models.CharField(
        _("origine"), max_length=20, choices=Origine.choices, default=Origine.FICHE
    )
    declenchee_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name=_("déclenchée par"),
    )
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)
    demarree_le = models.DateTimeField(_("démarrée le"), null=True, blank=True)
    terminee_le = models.DateTimeField(_("terminée le"), null=True, blank=True)

    class Meta:
        verbose_name = _("extraction")
        verbose_name_plural = _("extractions")
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["piece", "statut", "-created_at"], name="extraction_piece_statut_idx"
            ),
        ]

    #: Statuts d'une lecture non close (en file ou réservée par une tâche).
    STATUTS_OUVERTS = (Statut.EN_ATTENTE, Statut.EN_COURS)

    def __str__(self) -> str:
        return f"Extraction #{self.pk} — pièce #{self.piece_id} ({self.get_statut_display()})"

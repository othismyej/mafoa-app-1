"""Modèles de la conformité CNDP (loi 09-08) : KAN-22 et KAN-31."""

from django.db import models
from django.utils.translation import gettext_lazy as _


class ExclusionSynchronisation(models.Model):
    """Objet du site purgé ou supprimé, à ne plus jamais réimporter (KAN-22, règles 17 à 20).

    Ne contient **aucun** identifiant en clair : seulement un HMAC-SHA256 de l'identifiant côté
    site (``apps.conformite.exclusions.empreinte``), dont la clé n'est pas en base.
    """

    class TypeObjet(models.TextChoices):
        CANDIDAT = "candidat", _("Candidat")
        CANDIDATURE = "candidature", _("Candidature")

    class Motif(models.TextChoices):
        PURGE = "purge", _("Purge (durée de conservation dépassée)")
        SUPPRESSION = "suppression", _("Droit de suppression")

    type_objet = models.CharField(_("type d'objet"), max_length=20, choices=TypeObjet.choices)
    empreinte = models.CharField(_("empreinte HMAC-SHA256 de l'identifiant site"), max_length=64)
    motif = models.CharField(_("motif"), max_length=20, choices=Motif.choices)
    created_at = models.DateTimeField(_("exclu le"), auto_now_add=True)

    class Meta:
        verbose_name = _("exclusion de la synchronisation")
        verbose_name_plural = _("exclusions de la synchronisation")
        constraints = [
            models.UniqueConstraint(
                fields=["type_objet", "empreinte"], name="uniq_exclusion_sync_empreinte"
            ),
            models.CheckConstraint(
                condition=models.Q(empreinte__regex=r"^[0-9a-f]{64}$"),
                name="exclusion_sync_empreinte_hex",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_type_objet_display()} exclu ({self.get_motif_display()})"


class VersionCleExclusion(models.Model):
    """Empreinte de la clé HMAC de la liste d'exclusion (KAN-22, relecture : point 4).

    Une seule ligne : HMAC-SHA256, par la clé en service, d'une constante. Si la clé change
    (``CONSERVATION_EXCLUSION_CLE`` modifiée, ou ``SECRET_KEY`` changée quand la clé dédiée est
    vide), les empreintes existantes ne reconnaissent plus aucun identifiant : la
    synchronisation refuse alors de tourner plutôt que de réimporter des dossiers purgés.
    """

    empreinte_version = models.CharField(_("empreinte de la version de clé"), max_length=64)
    created_at = models.DateTimeField(_("enregistrée le"), auto_now_add=True)

    class Meta:
        verbose_name = _("version de la clé d'exclusion")
        verbose_name_plural = _("versions de la clé d'exclusion")
        constraints = [
            models.CheckConstraint(condition=models.Q(pk=1), name="version_cle_exclusion_unique"),
            models.CheckConstraint(
                condition=models.Q(empreinte_version__regex=r"^[0-9a-f]{64}$"),
                name="version_cle_exclusion_hex",
            ),
        ]

    def __str__(self) -> str:
        return "Version de la clé d'exclusion"

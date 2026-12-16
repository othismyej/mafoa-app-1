"""Modèles de la conformité CNDP (loi 09-08) : KAN-22 et KAN-31."""

from django.db import models


class ExclusionSynchronisation(models.Model):
    """Objet du site purgé ou supprimé, à ne plus jamais réimporter (KAN-22, règles 17 à 20).

    Ne contient **aucun** identifiant en clair : seulement un HMAC-SHA256 de l'identifiant côté
    site (``apps.conformite.exclusions.empreinte``), dont la clé n'est pas en base.
    """

    class TypeObjet(models.TextChoices):
        CANDIDAT = "candidat", "Candidat"
        CANDIDATURE = "candidature", "Candidature"

    class Motif(models.TextChoices):
        PURGE = "purge", "Purge (durée de conservation dépassée)"
        SUPPRESSION = "suppression", "Droit de suppression"

    type_objet = models.CharField("type d'objet", max_length=20, choices=TypeObjet.choices)
    empreinte = models.CharField("empreinte HMAC-SHA256 de l'identifiant site", max_length=64)
    motif = models.CharField("motif", max_length=20, choices=Motif.choices)
    created_at = models.DateTimeField("exclu le", auto_now_add=True)

    class Meta:
        verbose_name = "exclusion de la synchronisation"
        verbose_name_plural = "exclusions de la synchronisation"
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

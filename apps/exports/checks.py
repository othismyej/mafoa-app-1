"""Contrôles système des exports (KAN-49)."""

from django.conf import settings
from django.core.checks import Error, register

from . import pdf


@register()
def verifier_theme_pdf(app_configs=None, **kwargs):
    """``EXPORTS_PDF_THEME`` compose des chemins : seul ``^[a-z0-9_-]+$`` est permis."""
    valeur = getattr(settings, "EXPORTS_PDF_THEME", "mafoa")
    if pdf.theme_valide(valeur):
        return []
    return [
        Error(
            "EXPORTS_PDF_THEME invalide : lettres minuscules, chiffres, « _ » et « - » seulement.",
            hint="Exemple : EXPORTS_PDF_THEME=mafoa (dossier templates/exports/pdf/mafoa/).",
            id="exports.E001",
        )
    ]

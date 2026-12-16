from django import forms
from django.utils.translation import gettext_lazy as _

from .droits import MOTIF_FORCAGE_MIN, MOTIF_MAX, MOTIF_MIN


class ExportForm(forms.Form):
    confirmation = forms.BooleanField(
        label=_(
            "Je confirme que la demande émane de la personne concernée (identité vérifiée) ou "
            "de son représentant habilité."
        )
    )


class SuppressionForm(forms.Form):
    motif = forms.CharField(
        label=_("Motif (obligatoire)"),
        min_length=MOTIF_MIN,
        max_length=MOTIF_MAX,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "Ex. « demande reçue par courrier le …, identité vérifiée ». N’inscrivez ni nom, ni "
            "CIN, ni coordonnées : ils seraient de toute façon masqués dans le journal."
        ),
    )
    forcer = forms.BooleanField(
        label=_("Forcer la suppression malgré le délai de recours ou une décision en cours"),
        required=False,
    )
    motif_forcage = forms.CharField(
        label=_("Motif renforcé du forçage"),
        required=False,
        max_length=MOTIF_MAX,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "Obligatoire pour forcer (%(n)s caractères minimum) : base légale, accord du client "
            "concerné, avis du DPO…"
        )
        % {"n": MOTIF_FORCAGE_MIN},
    )
    confirmation = forms.BooleanField(
        label=_(
            "Je confirme : toutes les données de ce candidat détenues par l’application seront "
            "supprimées définitivement et ne seront plus réimportées depuis le site."
        )
    )

    def clean_motif(self):
        motif = self.cleaned_data["motif"].strip()
        if len(motif) < MOTIF_MIN:
            raise forms.ValidationError(_("Le motif est obligatoire."))
        return motif

    def clean(self):
        data = super().clean()
        if (
            data.get("forcer")
            and len((data.get("motif_forcage") or "").strip()) < MOTIF_FORCAGE_MIN
        ):
            self.add_error(
                "motif_forcage",
                _("Le forçage exige un motif renforcé de %(n)s caractères minimum.")
                % {"n": MOTIF_FORCAGE_MIN},
            )
        return data

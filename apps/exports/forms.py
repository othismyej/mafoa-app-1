"""Saisie des informations de convocation à l'oral (spec KAN-49, règle 15)."""

from __future__ import annotations

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

LIEU_MIN, LIEU_MAX = 3, 300


class ConvocationForm(forms.Form):
    date = forms.DateField(
        label=_("Date de l’oral"),
        widget=forms.DateInput(attrs={"type": "date", "class": "field-input"}, format="%Y-%m-%d"),
        error_messages={"required": _("La date de l’oral est obligatoire.")},
    )
    heure = forms.TimeField(
        label=_("Heure"),
        widget=forms.TimeInput(attrs={"type": "time", "class": "field-input"}, format="%H:%M"),
        error_messages={"required": _("L’heure de l’oral est obligatoire.")},
    )
    lieu = forms.CharField(
        label=_("Lieu"),
        min_length=LIEU_MIN,
        max_length=LIEU_MAX,
        widget=forms.TextInput(attrs={"class": "field-input"}),
        error_messages={"required": _("Le lieu de l’oral est obligatoire.")},
    )

    def clean_date(self):
        valeur = self.cleaned_data["date"]
        if valeur < timezone.localdate():
            raise forms.ValidationError(
                _("La date de l’oral ne peut pas être antérieure à aujourd’hui.")
            )
        return valeur

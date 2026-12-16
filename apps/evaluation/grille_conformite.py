"""Contrôle de conformité des critères d'une grille (KAN-47, règles 9, 10 et 12).

Réutilise le lexique « offre » de KAN-43 (``categories_discriminatoires``, liste blanche
comprise) et lui ajoute un **complément propre aux critères**, versionné à part
(``COMPLEMENT_VERSION``) pour ne pas modifier les résultats ni la version des lexiques de
l'analyse d'adéquation (``LEXIQUES_VERSION``). Un critère porte sur la **personne** notée :
« pratique religieuse », « absence de handicap » ou « beauté » y sont toujours discriminants,
alors qu'une offre peut citer le secteur du handicap.

Contrôle déterministe ; le journal ne reçoit **que la catégorie**, jamais le texte saisi.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from django.utils.translation import gettext_lazy as _

from apps.adequation.confidentialite import (
    LEXIQUES_VERSION,
    _formes_masquees,
    annee_diplome_exigee,
    categories_discriminatoires,
    normaliser,
)

COMPLEMENT_VERSION = "g1"
#: Version du contrôle inscrite au journal : lexiques KAN-43 + complément des grilles.
CONFORMITE_VERSION = f"{LEXIQUES_VERSION}+{COMPLEMENT_VERSION}"

#: Complément des critères (formes normalisées, mots entiers, pluriel simple toléré).
COMPLEMENT = {
    "religion": ("religieux", "religieuse", "croyance", "croyances religieuses"),
    "sante": (
        "handicap",
        "handicape",
        "handicapee",
        "maladie chronique",
        "maladies chroniques",
        "sans maladie",
        "absence de maladie",
        "aucune maladie",
        "invalidite",
        "infirmite",
    ),
    "apparence": ("beaute", "taille et poids", "allure"),
}
_COMPLEMENT = [
    (categorie, re.compile(rf"(?<!\w){re.escape(normaliser(t))}s?(?!\w)"))
    for categorie, termes in COMPLEMENT.items()
    for t in termes
]

#: Libellés des catégories dans le message de refus (règle 9).
LIBELLES_CATEGORIES = {
    "sexe": _("le sexe ou le genre"),
    "age": _("l’âge"),
    "region": _("la région ou l’origine géographique"),
    "nationalite": _("la nationalité ou l’origine"),
    "famille": _("la situation familiale ou matrimoniale"),
    "religion": _("la religion"),
    "grossesse": _("la grossesse"),
    "apparence": _("la photo ou l’apparence"),
    "sante": _("la santé ou le handicap"),
}


def categories_texte(texte: str) -> list[str]:
    """Catégories discriminantes d'un texte de critère (lexique KAN-43 + complément)."""
    if not (texte or "").strip():
        return []
    out = list(categories_discriminatoires(texte))
    formes = [f for f in _formes_masquees(texte) if f.strip()]
    for categorie, motif in _COMPLEMENT:
        if categorie not in out and any(motif.search(f) for f in formes):
            out.append(categorie)
    return out


def textes_critere(critere) -> list[str]:
    """Textes analysés d'un critère (dict saisi ou instance) : libellé, description, consignes,
    libellés et descripteurs d'échelle."""
    get = critere.get if isinstance(critere, dict) else lambda k, d="": getattr(critere, k, d)
    textes = [get("libelle", ""), get("description", ""), get("consignes_ia", "")]
    for niveau in get("echelle", None) or []:
        if isinstance(niveau, dict):
            textes += [str(niveau.get("libelle", "")), str(niveau.get("descripteur", ""))]
    return [t for t in textes if t]


def categories_critere(critere) -> list[str]:
    out: list[str] = []
    for texte in textes_critere(critere):
        for c in categories_texte(texte):
            if c not in out:
                out.append(c)
    return out


def annee_diplome_critere(critere) -> bool:
    return any(annee_diplome_exigee(t) for t in textes_critere(critere))


def message_refus(categories: Iterable[str]) -> str:
    noms = ", ".join(str(LIBELLES_CATEGORIES.get(c, c)) for c in categories)
    return str(
        _(
            "Critère non autorisé : il fait référence à %(categorie)s (aucun critère fondé sur le "
            "sexe, l’âge, la région, l’origine, la situation familiale, la religion, la santé ou "
            "l’apparence)."
        )
    ) % {"categorie": noms}


def criteres_non_conformes(grille) -> list[tuple[object, list[str]]]:
    """Défense en profondeur (règle 12) : critères d'une grille enregistrée devenus non
    conformes (lexique enrichi, donnée importée par une autre voie)."""
    return [(c, cats) for c in grille.criteres.all() if (cats := categories_critere(c))]

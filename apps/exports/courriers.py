"""Courriers individuels aux candidats : convocation à l'oral et lettre de non-retenue (KAN-49).

Règles 15 à 19 : destinataires issus d'une décision humaine en vigueur ; motif générique pour la
non-retenue ; génération unitaire (un PDF) ou en lot (ZIP d'un PDF par destinataire).

Un lot est mis en page **par tranches** (``EXPORT_COURRIERS_TRANCHE`` courriers par document
HTML, un courrier par saut de page), puis chaque tranche est découpée en un PDF par courrier grâce
à l'ancre ``courrier-<id>`` de sa première page : la mémoire reste bornée par la tranche.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date, time

from django.conf import settings
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy

from apps.recruitment.models import Candidature, PosteConcours

from . import listes, pdf

ZIP_CONTENT_TYPE = "application/zip"


@dataclass(frozen=True)
class TypeCourrier:
    code: str
    titre: str
    statuts: tuple[str, ...]
    gabarit: str
    prefixe: str  # nom de fichier unitaire
    prefixe_lot: str  # nom de l'archive


COURRIERS: dict[str, TypeCourrier] = {
    t.code: t
    for t in (
        TypeCourrier(
            "convocation",
            gettext_lazy("Convocation à l’oral"),
            listes.STATUTS_CONVOCATION,
            "convocation.html",
            "convocation",
            "convocations",
        ),
        TypeCourrier(
            "non_retenue",
            gettext_lazy("Lettre de non-retenue"),
            listes.STATUTS_NON_RETENUE,
            "non_retenue.html",
            "non-retenue",
            "non-retenues",
        ),
    )
}


@dataclass(frozen=True)
class Convocation:
    """Date, heure et lieu de l'oral, saisis au moment de la génération (règle 15)."""

    date: date
    heure: time
    lieu: str


def destinataires(poste: PosteConcours, code: str) -> QuerySet[Candidature]:
    return listes.decidees(poste, COURRIERS[code].statuts)


def _ancre(candidature_pk: int) -> str:
    return f"courrier-{candidature_pk}"


def rendre(
    poste: PosteConcours,
    code: str,
    candidatures: list[Candidature],
    convocation: Convocation | None = None,
) -> list[tuple[Candidature, bytes]]:
    """Un PDF par candidature, dans l'ordre donné."""
    t = COURRIERS[code]
    html = pdf.rendre_html(
        t.gabarit,
        {
            "type": t,
            "poste": poste,
            "concours": poste.concours,
            "organisation": poste.concours.organisation,
            "courriers": [{"ancre": _ancre(c.pk), "candidature": c} for c in candidatures],
            "convocation": convocation,
            "editee_le": timezone.localtime(),
            "mention": listes.MENTION,
        },
    )
    doc = pdf.document(html)
    debuts: dict[str, int] = {}
    for i, page in enumerate(doc.pages):
        for ancre in page.anchors:
            debuts.setdefault(ancre, i)
    indices = [debuts[_ancre(c.pk)] for c in candidatures]
    bornes = [*indices[1:], len(doc.pages)]
    return [
        (c, doc.copy(doc.pages[debut:fin]).write_pdf())
        for c, debut, fin in zip(candidatures, indices, bornes, strict=True)
    ]


def nom_fichier(code: str, poste_pk: int, candidature_pk: int) -> str:
    """Règle 24 : numéro de dossier interne seulement."""
    prefixe = COURRIERS[code].prefixe
    return f"{prefixe}-poste-{poste_pk}-dossier-{candidature_pk}-{listes.horodatage()}.pdf"


def nom_archive(code: str, poste_pk: int) -> str:
    return f"{COURRIERS[code].prefixe_lot}-poste-{poste_pk}-{listes.horodatage()}.zip"


def archive(
    poste: PosteConcours,
    code: str,
    candidatures: list[Candidature],
    convocation: Convocation | None = None,
    taille_tranche: int | None = None,
) -> bytes:
    """ZIP d'un PDF par candidature, mis en page **par tranches** (règle 20) : la mémoire est
    bornée par la taille d'une tranche, chaque document WeasyPrint étant libéré avant le
    suivant."""
    taille = max(1, taille_tranche or settings.EXPORT_COURRIERS_TRANCHE)
    prefixe = COURRIERS[code].prefixe
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for debut in range(0, len(candidatures), taille):
            tranche = candidatures[debut : debut + taille]
            for c, contenu in rendre(poste, code, tranche, convocation):
                zf.writestr(f"{prefixe}-dossier-{c.pk}.pdf", contenu)
    return buffer.getvalue()

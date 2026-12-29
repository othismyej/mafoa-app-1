"""Listes officielles d'un poste de concours et destinataires des courriers (spec KAN-49).

Règle 1 : une candidature n'y figure que si sa **décision humaine en vigueur** (la plus récente)
appartient aux statuts visés **et** que son statut actuel lui est égal. Un statut posé par le
moteur d'éligibilité seul n'y figure jamais.

Colonnes (règle 6) : N° d'ordre, N° de dossier, Nom et prénom. Jamais CIN, date de naissance,
sexe, région, ville, photo ni contacts.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import datetime

from django.db.models import F, OuterRef, QuerySet, Subquery
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils import get_column_letter

from apps.audit.exports import sanitize
from apps.evaluation.models import Decision
from apps.recruitment.models import Candidature, PosteConcours

from .candidatures import ALIGN_ENTETE, FILL_ENTETE, FONT_ENTETE, FONT_TOTAL
from .pdf import MENTION

S = Candidature.Statut

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@dataclass(frozen=True)
class TypeListe:
    code: str
    titre: str
    onglet: str
    regle: str
    statuts: tuple[str, ...]


#: Les trois listes officielles (règles 2 à 4), dans l'ordre d'affichage.
LISTES: dict[str, TypeListe] = {
    t.code: t
    for t in (
        TypeListe(
            "eligibles",
            gettext_lazy("Liste des candidats éligibles"),
            gettext_lazy("Éligibles"),
            gettext_lazy("Décision en vigueur : éligible, présélectionnée, convoquée ou retenue."),
            (S.ELIGIBLE, S.PRESELECTIONNEE, S.CONVOQUEE, S.RETENUE),
        ),
        TypeListe(
            "convoques",
            gettext_lazy("Liste des candidats convoqués à l’oral"),
            gettext_lazy("Convoqués"),
            gettext_lazy("Décision en vigueur : convoquée ou retenue."),
            (S.CONVOQUEE, S.RETENUE),
        ),
        TypeListe(
            "resultats",
            gettext_lazy("Liste des candidats retenus (résultats)"),
            gettext_lazy("Résultats"),
            gettext_lazy("Décision en vigueur : retenue."),
            (S.RETENUE,),
        ),
    )
}

#: Destinataires des courriers (règles 15 et 16).
STATUTS_CONVOCATION = (S.CONVOQUEE,)
STATUTS_NON_RETENUE = (S.NON_ELIGIBLE, S.REJETEE)


def decidees(poste: PosteConcours, statuts: tuple[str, ...]) -> QuerySet[Candidature]:
    """Candidatures du poste dont la décision humaine en vigueur est dans ``statuts`` et égale au
    statut actuel (règle 1), triées par nom puis numéro de dossier (règle 7)."""
    en_vigueur = (
        Decision.objects.filter(candidature=OuterRef("pk"))
        .order_by("-created_at", "-id")
        .values("decision")[:1]
    )
    return (
        Candidature.objects.filter(poste_concours=poste, statut__in=statuts)
        .annotate(decision_en_vigueur=Subquery(en_vigueur))
        .filter(decision_en_vigueur=F("statut"))
        .select_related("candidat")
        .order_by("candidat__nom_normalise", "pk")
    )


@dataclass(frozen=True)
class Ligne:
    ordre: int
    dossier: int
    nom: str


@dataclass
class ListeOfficielle:
    type: TypeListe
    poste: PosteConcours
    lignes: list[Ligne]
    editee_le: datetime

    @property
    def organisation(self) -> str:
        return self.poste.concours.organisation.nom

    @property
    def poste_libelle(self) -> str:
        return str(self.poste)


def liste_officielle(poste: PosteConcours, code: str) -> ListeOfficielle:
    t = LISTES[code]
    lignes = [
        Ligne(i, c.pk, c.candidat.nom_affiche)
        for i, c in enumerate(decidees(poste, t.statuts), start=1)
    ]
    return ListeOfficielle(t, poste, lignes, timezone.localtime())


def compter(poste: PosteConcours) -> dict[str, int]:
    return {code: decidees(poste, t.statuts).count() for code, t in LISTES.items()}


# --------------------------------------------------------------------------------------
# Excel (règle 12)
# --------------------------------------------------------------------------------------

LARGEURS = (12, 14, 50)


def _texte(ws, valeur, font=None):
    cell = WriteOnlyCell(ws, value=sanitize(str(valeur)) if valeur else None)
    if font is not None:
        cell.font = font
    return cell


def classeur(liste: ListeOfficielle) -> bytes:
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(str(liste.type.onglet))
    for i, largeur in enumerate(LARGEURS, start=1):
        ws.column_dimensions[get_column_letter(i)].width = largeur
    entetes = [_("N° d’ordre"), _("N° de dossier"), _("Nom et prénom")]
    titre = [
        (_("Entité organisatrice"), liste.organisation),
        (_("Concours"), liste.poste.concours.intitule),
        (_("Poste"), liste.poste_libelle),
        (_("Liste"), liste.type.titre),
        (_("Date d’édition"), f"{liste.editee_le:%d/%m/%Y %H:%M}"),
        (_("Nombre de candidats"), str(len(liste.lignes))),
        ("", MENTION),
    ]
    nb_titre = len(titre) + 2  # lignes de titre, ligne vide, en-tête
    ws.freeze_panes = f"A{nb_titre + 1}"
    for libelle, valeur in titre:
        ws.append([_texte(ws, libelle, FONT_TOTAL), _texte(ws, "", None), _texte(ws, valeur)])
    ws.append([])
    header = []
    for texte in entetes:
        cell = WriteOnlyCell(ws, value=texte)
        cell.font, cell.fill, cell.alignment = FONT_ENTETE, FILL_ENTETE, ALIGN_ENTETE
        header.append(cell)
    ws.append(header)
    for ligne in liste.lignes:
        ws.append([ligne.ordre, ligne.dossier, _texte(ws, ligne.nom)])
    if not liste.lignes:
        ws.append([_texte(ws, _("Aucun candidat dans cette liste."))])
    ws.auto_filter.ref = f"A{nb_titre}:C{nb_titre + max(len(liste.lignes), 1)}"
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def horodatage() -> str:
    return f"{timezone.localtime():%Y%m%d-%H%M}"


def nom_fichier_liste(code: str, poste_pk: int, extension: str) -> str:
    """Règle 24 : aucun nom de candidat."""
    return f"liste-{code}-poste-{poste_pk}-{horodatage()}.{extension}"

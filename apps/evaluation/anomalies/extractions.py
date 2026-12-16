"""Lecture des données extraites des pièces par l'IA (KAN-41) — point de branchement unique.

Spec KAN-42, règle 13 : le détecteur d'anomalies compare des données **déjà extraites** ; il
n'appelle jamais l'IA. Les données viennent de l'API de lecture de KAN-41
(``apps.documents.services``) : extraction **courante** de chaque pièce (``courante``,
règle 14 de KAN-41) et ses documents (``documents_de`` : pièce simple ou segment de dossier
combiné, comme ``documents_lus``), avec les noms des titulaires lus (``noms_titulaires`` de
``profil_extrait``), la confiance et les extraits non sourcés. Le chargement est fait **en lot**
(deux requêtes quel que soit le nombre de candidatures, règle 33).

Les lectures non abouties (format non lu, pièce trop volumineuse, scan sans vision… :
``Extraction.code``) et les pages non lues d'une lecture terminée (``pages_non_lues``) sont
renvoyées sous forme de :class:`LectureNonAboutie` : anomalie « pièce non lue
automatiquement », à confirmer par un humain.

:func:`signaler_extraction_terminee` est appelée par ``apps.documents.lecture`` à la fin de
chaque lecture close (terminée ou non aboutie).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

#: API de lecture de KAN-41 branchée.
KAN41_DISPONIBLE = True

#: Échecs définitifs d'une lecture (fichier illisible) : comme une lecture ignorée, la pièce
#: n'est pas lue automatiquement. Les autres échecs (IA ou source indisponible, lecture
#: interrompue…) sont transitoires : la lecture sera relancée, aucune anomalie.
ECHECS_DEFINITIFS = ("pdf_illisible", "docx_illisible", "image_illisible")
#: Code d'une lecture terminée dont des pages n'ont pas été lues.
PAGES_NON_LUES = "pages_non_lues"


@dataclass(frozen=True)
class ChampExtrait:
    """Valeur lue sur une pièce, avec la confiance du modèle (0 à 1), l'extrait cité et sa
    référence dans la pièce (« n° 12 », « n° 12 p. 3-4 »).

    L'extrait n'est jamais recopié dans une anomalie : il est relu à l'affichage par
    :func:`extrait_cite` (minimisation)."""

    valeur: Any
    confiance: float
    extrait: str = ""
    reference: str = ""


@dataclass(frozen=True)
class DiplomeExtrait:
    intitule: ChampExtrait | None = None
    niveau: ChampExtrait | None = None
    specialite: ChampExtrait | None = None
    annee_obtention: ChampExtrait | None = None


@dataclass(frozen=True)
class PieceExtraite:
    """Un document lu : pièce simple, ou segment d'un dossier combiné (``pages``).

    ``type_piece`` : type du **document** lu (``cv``, ``diplome``, ``attestation_travail``),
    qui peut différer du type de la pièce pour un dossier combiné. ``periodes`` (attestations) :
    un ``ChampExtrait`` par période, dont la valeur est un dictionnaire ``{"employeur",
    "poste", "debut", "fin"}`` (dates ISO, ``fin`` vide = en cours).
    """

    piece_id: int
    type_piece: str
    extraction_id: int
    modele: str = ""
    prompt_version: str = ""
    extrait_le: datetime | None = None
    titulaire: ChampExtrait | None = None
    diplome: DiplomeExtrait | None = None
    periodes: tuple[ChampExtrait, ...] = field(default_factory=tuple)
    pages: tuple[int, int] | None = None

    @property
    def ancre(self) -> str:
        """Partie de clé d'idempotence désignant le document (non nominative)."""
        if not self.pages:
            return f"piece={self.piece_id}"
        return f"piece={self.piece_id}:p={self.pages[0]}-{self.pages[1]}"


@dataclass(frozen=True)
class LectureNonAboutie:
    """Pièce (ou pages d'une pièce) non lue automatiquement.

    ``code`` : motif de KAN-41 (``Extraction.code`` : ``format_non_lu``,
    ``trop_volumineuse``…) ou :data:`PAGES_NON_LUES` ; ``detail`` : précision non nominative
    (ex. « archive ZIP ») ; ``pages`` : pages non lues."""

    piece_id: int
    extraction_id: int
    code: str
    detail: str = ""
    pages: tuple[int, ...] = ()


@dataclass(frozen=True)
class DossierLu:
    """Dossier combiné dont la lecture courante est terminée (KAN-46, règle 50) : types des
    documents trouvés dans ses segments (« autre » compris), pour le contrôle des pièces
    obligatoires d'une candidature de concours."""

    piece_id: int
    extraction_id: int
    types: frozenset[str] = frozenset()


def _confiance(valeur) -> float:
    try:
        return float(valeur) if valeur is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _champ(valeur, confiance: float, extrait: str, reference: str, fiable: bool = True):
    if valeur in (None, ""):
        return None
    return ChampExtrait(valeur, confiance if fiable else 0.0, extrait or "", reference)


def _piece_extraite(extraction, doc) -> PieceExtraite | None:
    """Convertit un ``DocumentLu`` de KAN-41. Un élément « non sourcé » (extrait cité
    introuvable, règle 9 ter de KAN-41) est rendu de confiance nulle : il est ignoré."""
    from ai.schemas import LectureAttestation, LectureDiplome

    data = doc.donnees
    if data is None:  # document « autre » d'un dossier
        return None
    conf = _confiance(doc.confiance)
    ref = doc.reference
    ns = doc.non_sources
    titulaire = _champ(getattr(data, "nom_titulaire", None), conf, "", ref)
    diplome = None
    periodes: list[ChampExtrait] = []
    if isinstance(data, LectureDiplome):
        fiable = "extrait" not in ns
        diplome = DiplomeExtrait(
            intitule=_champ(data.intitule, conf, data.extrait, ref, fiable),
            niveau=_champ(data.niveau, conf, data.extrait, ref, fiable),
            specialite=_champ(data.specialite, conf, data.extrait, ref, fiable),
            annee_obtention=_champ(data.annee_obtention, conf, data.extrait, ref, fiable),
        )
    elif isinstance(data, LectureAttestation):
        for i, p in enumerate(data.periodes):
            # Ni fin ni « en cours » : période non comptable (KAN-41), ignorée.
            fiable = f"periodes.{i}" not in ns and (bool(p.fin) or p.en_cours)
            periodes.append(
                ChampExtrait(
                    {
                        "employeur": data.employeur or "",
                        "poste": p.poste or "",
                        "debut": p.debut,
                        "fin": None if p.en_cours else p.fin,
                    },
                    conf if fiable else 0.0,
                    p.extrait or "",
                    ref,
                )
            )
    prompt = (
        f"{extraction.prompt_nom}.v{extraction.prompt_version}"
        if extraction.prompt_nom
        else extraction.prompt_version
    )
    return PieceExtraite(
        piece_id=doc.piece_id,
        type_piece=doc.type,
        extraction_id=doc.extraction_id,
        modele=extraction.modele,
        prompt_version=prompt,
        extrait_le=extraction.terminee_le or extraction.created_at,
        titulaire=titulaire,
        diplome=diplome,
        periodes=tuple(periodes),
        pages=doc.pages,
    )


def _non_aboutie(piece, closes) -> LectureNonAboutie | None:
    """Dernière lecture close non transitoire de la pièce, si elle n'a pas abouti."""
    from apps.documents.models import Extraction

    for e in closes:  # plus récentes d'abord
        if e.statut == Extraction.Statut.ECHEC and e.code not in ECHECS_DEFINITIFS:
            continue  # échec transitoire : la lecture sera relancée
        if e.statut == Extraction.Statut.TERMINEE:
            return None  # lecture terminée (courante ou obsolète, en attente de relecture)
        attendue = (piece.sha256 or "").strip().lower()
        if e.empreinte and attendue and e.empreinte != attendue:
            return None  # contenu modifié depuis : la lecture n'est plus d'actualité
        detail = (e.erreur or "")[:100] if e.code == "format_non_lu" else ""
        return LectureNonAboutie(piece.pk, e.pk, e.code or e.statut, detail)
    return None


def extractions_par_candidature(candidature_ids: Iterable[int]) -> dict[int, list]:
    """Documents lus (:class:`PieceExtraite`) et lectures non abouties
    (:class:`LectureNonAboutie`), par candidature. Deux requêtes pour tout le lot."""
    from django.db.models import Prefetch

    from apps.documents.models import Extraction
    from apps.documents.services import TYPES_LUS, courante, documents_de
    from apps.recruitment.models import Piece

    ids = list(candidature_ids)
    if not ids:
        return {}
    closes = (
        Extraction.objects.filter(
            statut__in=(
                Extraction.Statut.TERMINEE,
                Extraction.Statut.IGNOREE,
                Extraction.Statut.ECHEC,
            )
        )
        .defer("texte")
        .order_by("-created_at", "-id")
    )
    # Pièces courantes seulement (KAN-46, règle 49) : une version remplacée ou absente du site
    # n'est plus lue ni comparée.
    pieces = (
        Piece.objects.filter(candidature_id__in=ids, type__in=TYPES_LUS)
        .courantes()
        .only("id", "candidature_id", "type", "sha256")
        .order_by("id")
        .prefetch_related(Prefetch("extractions", queryset=closes, to_attr="_closes"))
    )
    out: dict[int, list] = defaultdict(list)
    for piece in pieces:
        e = courante(piece, piece._closes)
        if e is None:
            non_lue = _non_aboutie(piece, piece._closes)
            if non_lue is not None:
                out[piece.candidature_id].append(non_lue)
            continue
        e.piece = piece
        docs = documents_de(e)
        for doc in docs:
            px = _piece_extraite(e, doc)
            if px is not None:
                out[piece.candidature_id].append(px)
        if piece.type == Piece.Type.DOSSIER:
            out[piece.candidature_id].append(
                DossierLu(piece.pk, e.pk, frozenset(d.type for d in docs))
            )
        pages = tuple(sorted(p for p in (e.pages_non_lues or []) if isinstance(p, int)))
        if pages:
            out[piece.candidature_id].append(
                LectureNonAboutie(piece.pk, e.pk, PAGES_NON_LUES, pages=pages)
            )
    return dict(out)


def extractions_candidature(candidature) -> list:
    """Interface de la spec (règle 13) pour une candidature."""
    return extractions_par_candidature([candidature.pk]).get(candidature.pk, [])


def extrait_cite(
    extraites: list, extraction_id, chemin: str, pages: Iterable[int] | None = None
) -> str | None:
    """Extrait cité du champ ``chemin`` (``"diplome.niveau"``, ``"periodes.0"``…) de
    l'extraction ``extraction_id`` (segment ``pages`` pour un dossier combiné), relu dans
    ``extraites`` (dernières extractions de la candidature). ``None`` si l'extraction n'est plus
    la courante ou si le champ est absent : l'extrait n'est alors pas affiché. Ne lève jamais
    d'erreur."""
    try:
        segment = tuple(int(p) for p in pages) if pages else None
    except (TypeError, ValueError):
        return None
    px = next(
        (
            x
            for x in extraites
            if isinstance(x, PieceExtraite)
            and x.extraction_id == extraction_id
            and (x.pages or None) == segment
        ),
        None,
    )
    if px is None or not chemin:
        return None
    nom, _sep, suite = chemin.partition(".")
    champ: Any = None
    if (
        nom == "diplome"
        and px.diplome is not None
        and suite
        in (
            "intitule",
            "niveau",
            "specialite",
            "annee_obtention",
        )
    ):
        champ = getattr(px.diplome, suite)
    elif nom == "periodes" and suite.isdigit() and int(suite) < len(px.periodes):
        champ = px.periodes[int(suite)]
    if not isinstance(champ, ChampExtrait) or not isinstance(champ.extrait, str):
        return None
    return champ.extrait or None


def signaler_extraction_terminee(piece) -> None:
    """Déclencheur « après extraction » (règle 22) : appelé par ``apps.documents.lecture`` à la
    fin d'une lecture close. La détection de la candidature de la pièce est mise en file à la
    validation de la transaction (contrôles des extractions et pièces en double)."""
    from .declencheurs import planifier_detection

    planifier_detection([piece.candidature_id], declencheur="extraction")

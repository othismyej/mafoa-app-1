"""Données d'entrée de l'analyse d'adéquation (spec KAN-43, règles 5 à 8 et 35).

- exigences de l'offre (et seulement elles) et leur empreinte ;
- CV utilisé : pièce « CV » la plus récente, sinon segment « CV » d'un dossier combiné (le champ
  « Documents » unique du site), lu par l'IA (KAN-41, ``apps.documents.services``) ;
- vérification déterministe des extraits cités (même principe que KAN-41, règle 9 ter).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from ai.schemas import LectureCV
from apps.documents.lecture import texte_segment
from apps.documents.models import Extraction
from apps.documents.services import DocumentLu, documents_de, est_courante
from apps.evaluation.eligibility.levels import normalize_text
from apps.langue import en_langue_de_stockage
from apps.recruitment.models import Candidature, OffreEmploi, Piece

from .confidentialite import (
    EXIGENCE_RETIREE,
    annee_diplome_exigee,
    est_discriminatoire,
    retirer_exigences_discriminatoires,
)

# --------------------------------------------------------------------------------------
# Exigences de l'offre (règles 7, 8, 12, 13)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CompetenceOffre:
    libelle: str
    souhaitee: bool = False


def competences_offre(offre: OffreEmploi) -> list[CompetenceOffre]:
    """Compétences de l'offre (Q5) : un texte = requise ; ``{"libelle", "type": "souhaitee"}``
    = souhaitée. Doublons (même libellé normalisé) et valeurs illisibles ignorés."""
    out: list[CompetenceOffre] = []
    vues: set[str] = set()
    for item in offre.competences or []:
        if isinstance(item, str):
            libelle, souhaitee = item, False
        elif isinstance(item, dict) and isinstance(item.get("libelle"), str):
            libelle, souhaitee = item["libelle"], item.get("type") == "souhaitee"
        else:
            continue
        libelle = libelle.strip()
        cle = normalize_text(libelle)
        if not cle or cle in vues:
            continue
        vues.add(cle)
        out.append(CompetenceOffre(libelle, souhaitee))
    return out


def _decimal(value) -> str | None:
    """Forme canonique (« 5 », « 2.5 ») : même empreinte pour 5, 5.0 ou Decimal("5.0")."""
    if value is None:
        return None
    texte = f"{Decimal(str(value)):f}"
    return texte.rstrip("0").rstrip(".") if "." in texte else texte


# KAN-50 : entrée de l'IA et empreinte toujours en français (libellés de choix compris).
@en_langue_de_stockage
def exigences_offre(offre: OffreEmploi) -> dict:
    """Champs de l'offre utilisés par l'analyse (règle 7) — jamais l'organisation, la ville ni
    le salaire. Sérialisation stable : sert aussi à l'empreinte (règle 8)."""
    return {
        "intitule": offre.intitule or "",
        "fonction": offre.get_fonction_display() if offre.fonction else "",
        "secteur": offre.secteur or "",
        "fiche_de_poste": offre.fiche_de_poste or "",
        "competences": [
            {"libelle": c.libelle, "type": "souhaitee" if c.souhaitee else "requise"}
            for c in competences_offre(offre)
        ],
        "niveau_etudes_min": offre.get_niveau_etudes_min_display()
        if offre.niveau_etudes_min is not None
        else None,
        "specialites_acceptees": [s for s in (offre.specialites_acceptees or []) if s],
        "experience_min_annees": _decimal(offre.experience_min_annees),
        "experience_max_annees": _decimal(offre.experience_max_annees),
        "date_reference": offre.date_limite.isoformat() if offre.date_limite else None,
    }


def empreinte_offre(offre: OffreEmploi) -> str:
    canon = json.dumps(exigences_offre(offre), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


_FORME_JURIDIQUE = re.compile(
    r"[\s,]+(?:s\.?\s?a\.?\s?r\.?\s?l\.?(?:\s*a\.?\s?u\.?)?|sarlau|s\.?\s?a\.?\s?s\.?(?:\s?u\.?)?"
    r"|s\.?\s?a\.?|s\.?\s?n\.?\s?c\.?|s\.?\s?c\.?\s?a\.?|g\.?i\.?e\.?|ltd\.?|llc|inc\.?|gmbh"
    r"|plc|holding)$",
    re.IGNORECASE,
)
_PREFIXE = re.compile(r"^(?:groupe|group|soci[ée]t[ée]|st[ée]|compagnie|cie)\s+", re.IGNORECASE)
_MOTS_VIDES = {"de", "des", "du", "la", "le", "les", "l", "d", "et", "en", "pour", "&", "and", "of"}
#: Mots génériques : un nom partiel n'en contient jamais que ceux-là (« Ressources Humaines »
#: d'un « Groupe Ressources Humaines Maroc » n'est pas retiré d'une spécialité).
_GENERIQUES = {
    "ressources",
    "humaines",
    "conseil",
    "conseils",
    "consulting",
    "services",
    "service",
    "solutions",
    "industrie",
    "industries",
    "international",
    "maroc",
    "morocco",
    "afrique",
    "africa",
    "management",
    "gestion",
    "finance",
    "finances",
    "group",
    "groupe",
    "holding",
    "technologies",
    "technology",
    "systemes",
    "systems",
    "distribution",
    "transport",
    "logistique",
    "construction",
    "energie",
    "nord",
    "sud",
    "est",
    "ouest",
    "centre",
}


def _mots(texte: str) -> list[str]:
    return [w for w in re.split(r"[\s\-’'.]+", texte) if w]


def _significatif(mot: str) -> bool:
    return mot.casefold() not in _MOTS_VIDES


def _sans_accents(mot: str) -> str:
    nfkd = unicodedata.normalize("NFKD", mot)
    return "".join(c for c in nfkd if not unicodedata.combining(c)).casefold()


def _noms_partiels(base: str) -> set[str]:
    """Noms partiels distinctifs : les premiers mots du nom (sans préfixe ni forme juridique),
    jusqu'à au moins 2 mots significatifs dont un non générique (« Atlas Fictif » de « Atlas
    Fictif Industrie », écrit aussi « Atlas-Fictif »)."""
    mots = _mots(base)
    out = set()
    nb = 0
    for i, mot in enumerate(mots):
        if not _significatif(mot):
            continue
        nb += 1
        partiel = mots[: i + 1]
        significatifs = [w for w in partiel if _significatif(w)]
        if nb >= 2 and any(_sans_accents(w) not in _GENERIQUES for w in significatifs):
            out.add(" ".join(partiel))
    return out


def variantes_organisation(nom: str) -> tuple[list[str], list[str]]:
    """Formes du nom de l'organisation à retirer : (variantes, sigles). Variantes : nom complet,
    sans forme juridique (SA, SARL, SAS…), sans « Groupe » / « Société », partie entre
    parenthèses, noms partiels distinctifs (2 mots significatifs ou plus, en tête du nom) ;
    sigles (comparés à la casse près) : initiales des mots significatifs (au moins 3 lettres),
    calculées **avant et après** le retrait du préfixe (« Société Marocaine de Fiction » →
    « SMF »), et sigle entre parenthèses ou en majuscules."""
    nom = re.sub(r"\s+", " ", (nom or "").strip())
    variantes: set[str] = set()
    sigles: set[str] = set()
    if len(nom) < 2:
        return [], []
    bases = [nom]
    m = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", nom)
    if m:
        bases = [m.group(1), m.group(2)]
    for base in bases:
        courant = base.strip()
        formes = []
        for _ in range(3):
            variantes.add(courant)
            sans_forme = _FORME_JURIDIQUE.sub("", courant).strip(" ,")
            formes.append(sans_forme)
            sans_prefixe = _PREFIXE.sub("", sans_forme).strip()
            if sans_prefixe == courant:
                break
            variantes.add(sans_forme)
            courant = sans_prefixe
        for forme in formes:
            significatifs = [w for w in _mots(forme) if _significatif(w)]
            if len(significatifs) >= 3:
                sigles.add("".join(w[0] for w in significatifs).upper())
        variantes.update(_noms_partiels(courant))
        sigles.update(w for w in _mots(courant) if len(w) >= 3 and w.isupper() and w.isalpha())
    variantes = {v for v in variantes if len(v) >= 3}
    sigles = {s for s in sigles if len(s) >= 3}
    return sorted(variantes, key=len, reverse=True), sorted(sigles, key=len, reverse=True)


def _motif_souple(valeur: str) -> str:
    """Espaces, tirets, points et apostrophes interchangeables (« Atlas-Fictif », « Atlas
    Fictif »)."""
    morceaux = [re.escape(p) for p in re.split(r"[\s\-.’']+", valeur) if p]
    return r"[\s\-.’']*".join(morceaux)


#: Possessif anglais (« Atlas Fictif's team ») : retiré avec le nom.
_POSSESSIF = r"(?:['’]s)?"


def sans_organisation(texte: str, offre: OffreEmploi) -> str:
    """Retire le nom de l'organisation et ses variantes d'un texte de l'offre (règle 7)."""
    nom = (offre.organisation.nom or "").strip() if offre.organisation_id else ""
    variantes, sigles = variantes_organisation(nom)
    if not texte or not (variantes or sigles):
        return texte
    for v in variantes:
        texte = re.sub(
            rf"{_ARTICLE}(?<!\w){_motif_souple(v)}{_POSSESSIF}(?!\w)",
            _remplacer,
            texte,
            flags=re.IGNORECASE,
        )
    for sigle in sigles:
        pointe = r"\.?".join(re.escape(c) for c in sigle) + r"\.?"
        texte = re.sub(
            rf"{_ARTICLE}(?<!\w)(?:{re.escape(sigle)}|{pointe}){_POSSESSIF}(?!\w)",
            _remplacer,
            texte,
        )
    return texte


#: Article qui précède le nom, absorbé (« la SMF » → « l’entreprise », jamais « la
#: l’entreprise » ; « du » → « de l’entreprise », « au » → « à l’entreprise »).
_ARTICLE = r"(?:(?<!\w)(?P<art>(?i:la|le|les|l['’]|d['’]|du|au|aux|the))\s*(?<=\s|['’]))?"
_SUBSTITUTS = {
    "du": "de l’entreprise",
    "d'": "de l’entreprise",
    "d’": "de l’entreprise",
    "au": "à l’entreprise",
    "aux": "à l’entreprise",
}


def _remplacer(m: re.Match[str]) -> str:
    article = m.group("art") or ""
    out = _SUBSTITUTS.get(article.casefold(), "l’entreprise")
    if article[:1].isupper():
        out = out[0].upper() + out[1:]
    return out


def exigences_sans_organisation(exigences: dict, offre: OffreEmploi) -> dict:
    """Exigences envoyées à l'IA : ``sans_organisation`` appliqué à **chaque** champ textuel
    (intitulé, fonction, secteur, fiche, compétences, spécialités)."""

    def n(valeur):
        if isinstance(valeur, str):
            return sans_organisation(valeur, offre)
        if isinstance(valeur, list):
            return [n(v) for v in valeur]
        if isinstance(valeur, dict):
            return {k: n(v) for k, v in valeur.items()}
        return valeur

    return {k: (v if k == "date_reference" else n(v)) for k, v in exigences.items()}


def _textes_exigences(exigences: dict) -> list[str]:
    return [
        exigences.get("intitule") or "",
        exigences.get("fonction") or "",
        exigences.get("secteur") or "",
        exigences.get("fiche_de_poste") or "",
        *(c["libelle"] for c in exigences.get("competences") or []),
        *(exigences.get("specialites_acceptees") or []),
    ]


def offre_discriminatoire(offre: OffreEmploi) -> bool:
    """L'offre contient-elle une exigence discriminatoire (sexe, situation familiale, religion,
    nationalité ou origine, âge, grossesse, apparence) ? (règle 37 bis ; affichage seulement)"""
    return any(est_discriminatoire(t) for t in _textes_exigences(exigences_offre(offre)))


def offre_annee_diplome(offre: OffreEmploi) -> bool:
    """L'offre exige-t-elle une année de diplôme (« Diplômé après 2015 ») ? Possible critère
    d'âge indirect : signalé à l'humain, jamais retiré (règle 37 bis)."""
    return any(annee_diplome_exigee(t) for t in _textes_exigences(exigences_offre(offre)))


def exigences_sans_discrimination(exigences: dict) -> tuple[dict, bool]:
    """Exigences envoyées à l'IA sans les segments discriminatoires de l'offre (règle 37 bis) :
    segment retiré des textes (intitulé, fonction, secteur, fiche), compétence ou spécialité
    discriminatoire supprimée (jamais notée ni reconnue). Renvoie aussi ``True`` si un retrait a
    eu lieu."""
    out = dict(exigences)
    retire = False
    for cle in ("intitule", "fonction", "secteur", "fiche_de_poste"):
        out[cle], r = retirer_exigences_discriminatoires(exigences.get(cle) or "")
        retire = retire or r
    competences = [
        c for c in exigences.get("competences") or [] if not est_discriminatoire(c["libelle"])
    ]
    specialites = [
        s for s in exigences.get("specialites_acceptees") or [] if not est_discriminatoire(s)
    ]
    retire = retire or len(competences) != len(exigences.get("competences") or [])
    retire = retire or len(specialites) != len(exigences.get("specialites_acceptees") or [])
    out["competences"], out["specialites_acceptees"] = competences, specialites
    return out, retire


def a_des_exigences_envoyees(exigences: dict) -> bool:
    """Reste-t-il une exigence exploitable après retrait des segments discriminatoires ?"""
    fiche = (exigences.get("fiche_de_poste") or "").replace(EXIGENCE_RETIREE, "")
    return bool(
        re.search(r"\w", fiche)
        or exigences.get("competences")
        or (exigences.get("secteur") or "").replace(EXIGENCE_RETIREE, "").strip()
        or exigences.get("niveau_etudes_min") is not None
        or exigences.get("specialites_acceptees")
        or exigences.get("experience_min_annees") is not None
    )


def a_des_exigences(offre: OffreEmploi) -> bool:
    """L'offre exprime-t-elle au moins une exigence exploitable ? (cas limite de la spec)."""
    return bool(
        (offre.fiche_de_poste or "").strip()
        or competences_offre(offre)
        or (offre.secteur or "").strip()
        or offre.niveau_etudes_min is not None
        or [s for s in (offre.specialites_acceptees or []) if s]
        or offre.experience_min_annees is not None
    )


# --------------------------------------------------------------------------------------
# CV utilisé (règles 5, 6, 27)
# --------------------------------------------------------------------------------------

AUCUN = "aucun"  # aucune pièce CV ni dossier
NON_LU = "non_lu"  # CV présent, jamais lu
EN_LECTURE = "en_lecture"  # lecture KAN-41 en file ou en cours
ECHEC_LECTURE = "echec_lecture"  # dernière lecture en échec ou ignorée
LU = "lu"

TYPES_CV = (Piece.Type.CV, Piece.Type.DOSSIER)


@dataclass
class CVUtilise:
    etat: str
    piece: Piece | None = None
    extraction: Extraction | None = None
    document: DocumentLu | None = None
    #: Pièces CV présentes (pour le message « CV non lu »).
    pieces: list[Piece] = field(default_factory=list)

    @property
    def donnees(self) -> LectureCV | None:
        data = self.document.donnees if self.document else None
        return data if isinstance(data, LectureCV) else None

    @property
    def extraction_id(self) -> int | None:
        return self.extraction.pk if self.extraction else None

    @property
    def pages(self) -> str:
        if not (self.document and self.document.pages):
            return ""
        a, b = self.document.pages
        return str(a) if a == b else f"{a}-{b}"

    def texte(self) -> str:
        """Texte du CV lu (segment de pages pour un dossier combiné). Les repères de page sont
        reconstruits ; un repère forgé dans le contenu est neutralisé et ne peut pas déplacer
        le segment (même règle que la notation sur grille, KAN-47)."""
        if self.extraction is None:
            return ""
        pages = self.document.pages if self.document and self.document.pages else None
        return texte_segment(self.extraction.texte or "", pages)


_ORIGINE = datetime(1900, 1, 1, tzinfo=UTC)


def _recence(piece: Piece):
    return (piece.recue_le or _ORIGINE, piece.pk)


def _limite_lecture():
    return timezone.now() - timedelta(minutes=settings.AI_LECTURE_ATTENTE_MAX_MINUTES)


def _extractions(piece: Piece) -> list[Extraction]:
    """Extractions de la pièce, plus récentes d'abord (pré-chargées si possible)."""
    return sorted(piece.extractions.all(), key=lambda e: (e.created_at, e.pk), reverse=True)


def _etat_lecture(extractions: list[Extraction]) -> str:
    """État d'une pièce sans lecture courante : en lecture, en échec, ou non lue (jamais lue,
    ou lue pour un autre contenu)."""
    limite = _limite_lecture()
    if any(e.statut in Extraction.STATUTS_OUVERTS and e.created_at >= limite for e in extractions):
        return EN_LECTURE
    closes = [e for e in extractions if e.statut not in Extraction.STATUTS_OUVERTS]
    if closes and closes[0].statut != Extraction.Statut.TERMINEE:
        return ECHEC_LECTURE
    return NON_LU


def cv_utilise(pieces: list[Piece]) -> CVUtilise:
    """CV d'une candidature à partir de ses pièces (extractions pré-chargées ou non).

    La pièce « CV » la plus récente (``recue_le`` puis identifiant décroissants) ; à défaut, le
    segment « CV » du dossier combiné le plus récent qui en contient un (un dossier non encore
    lu est d'abord à lire ; un dossier en échec de lecture n'empêche pas d'utiliser un plus
    ancien).
    """
    cvs = sorted((p for p in pieces if p.type == Piece.Type.CV), key=_recence, reverse=True)
    dossiers = sorted(
        (p for p in pieces if p.type == Piece.Type.DOSSIER), key=_recence, reverse=True
    )
    presentes = cvs + dossiers
    if cvs:
        piece = cvs[0]
        extractions = _extractions(piece)
        courante = next((e for e in extractions if est_courante(e, piece)), None)
        if courante is None:
            return CVUtilise(_etat_lecture(extractions), piece, pieces=presentes)
        docs = documents_de(_avec_piece(courante, piece))
        return CVUtilise(LU, piece, courante, docs[0] if docs else None, presentes)
    echec: CVUtilise | None = None
    for piece in dossiers:
        extractions = _extractions(piece)
        courante = next((e for e in extractions if est_courante(e, piece)), None)
        if courante is None:
            etat = _etat_lecture(extractions)
            if etat != ECHEC_LECTURE:
                return CVUtilise(etat, piece, pieces=presentes)
            echec = echec or CVUtilise(etat, piece, pieces=presentes)
            continue
        docs = [d for d in documents_de(_avec_piece(courante, piece)) if d.type == Piece.Type.CV]
        if docs:
            return CVUtilise(LU, piece, courante, docs[0], presentes)
    # Dossiers lus sans segment « CV » : aucun CV reçu.
    return echec or CVUtilise(AUCUN, pieces=presentes)


def _avec_piece(extraction: Extraction, piece: Piece) -> Extraction:
    extraction.piece = piece
    return extraction


def pieces_cv(candidature_ids: list[int], *, avec_texte: bool = False) -> dict[int, list[Piece]]:
    """Pièces CV et dossiers des candidatures, avec leurs extractions (deux requêtes)."""
    from django.db.models import Prefetch

    extractions = Extraction.objects.order_by("-created_at", "-id")
    if not avec_texte:
        extractions = extractions.defer("texte")
    out: dict[int, list[Piece]] = {pk: [] for pk in candidature_ids}
    for piece in (
        Piece.objects.filter(candidature_id__in=candidature_ids, type__in=TYPES_CV)
        .courantes()  # KAN-46, règle 52 : une version remplacée du CV n'est jamais analysée
        .order_by("id")
        .prefetch_related(Prefetch("extractions", queryset=extractions))
    ):
        out.setdefault(piece.candidature_id, []).append(piece)
    return out


def cv_de(candidature: Candidature, *, avec_texte: bool = False) -> CVUtilise:
    return cv_utilise(pieces_cv([candidature.pk], avec_texte=avec_texte)[candidature.pk])


# --------------------------------------------------------------------------------------
# Vérification des extraits cités (règle 19)
# --------------------------------------------------------------------------------------

_TYPO = str.maketrans(
    {
        "’": "'",
        "‘": "'",
        "‛": "'",
        "ʼ": "'",
        "´": "'",
        "`": "'",
        "«": '"',
        "»": '"',
        "“": '"',
        "”": '"',
        "„": '"',
        "‹": '"',
        "›": '"',
        "–": "-",
        "—": "-",
        "‑": "-",
        "‐": "-",
        " ": " ",
        " ": " ",
    }
)


def typo(texte: str) -> str:
    """Ponctuation typographique ramenée à sa forme simple (apostrophes, guillemets, tirets,
    espaces insécables)."""
    return (texte or "").translate(_TYPO)


def _norm(texte: str) -> str:
    return re.sub(r"\s+", " ", typo(texte)).strip().casefold()


_PREFIXE_PAGE = re.compile(r"^\s*p(?:age|\.)?\s*\d+(?:\s*[-–—]\s*\d+)?\s*[:–—-]\s*", re.I)
_ELLIPSE = re.compile(r"…|\.{3}|\[\.\.\.\]|\[…\]")
#: Fragments d'un extrait avec ellipse : nombre maximal et fenêtre du texte qui les contient.
FRAGMENTS_MAX = 3
FENETRE_FRAGMENTS = 300
OCCURRENCES_MAX = 20
#: Segments d'un texte : lignes, puis phrases d'une ligne.
_PHRASE = re.compile(r"(?<=[.!?])\s+")


def fragments(extrait: str) -> list[str]:
    """Fragments normalisés d'un extrait : repère de page initial (« p. 3 : ») ignoré, ellipse
    (« … », « ... », « […] ») = séparation entre fragments. Propre à l'adéquation (KAN-43) :
    ``apps.documents.lecture.extrait_source`` (KAN-41) n'est pas modifié."""
    extrait = _PREFIXE_PAGE.sub("", typo(extrait or ""))
    return [f for f in (_norm(x) for x in _ELLIPSE.split(extrait)) if f]


def _motif_entier(fragment: str) -> re.Pattern[str]:
    """Recherche en **mots entiers** : « paie » ne se trouve pas dans « paiement »."""
    avant = r"(?<!\w)" if fragment[:1].isalnum() else ""
    apres = r"(?!\w)" if fragment[-1:].isalnum() else ""
    return re.compile(avant + re.escape(fragment) + apres)


class Source:
    """Texte de référence d'une vérification d'extraits (CV envoyé ou fiche de poste).

    ``suspect`` : motif d'instructions adressées à l'IA (injection) ; un segment (ligne ou
    phrase) du texte qui le contient n'est **jamais** accepté comme source d'un extrait."""

    def __init__(self, texte: str, suspect: re.Pattern[str] | None = None):
        morceaux: list[str] = []
        self.suspects: list[tuple[int, int]] = []
        position = 0
        for ligne in (texte or "").splitlines():
            for phrase in _PHRASE.split(ligne):
                norm = _norm(phrase)
                if not norm:
                    continue
                if morceaux:
                    position += 1  # espace de jonction
                if suspect is not None and suspect.search(phrase):
                    self.suspects.append((position, position + len(norm)))
                morceaux.append(norm)
                position += len(norm)
        self.norm = " ".join(morceaux)

    def _occurrences(self, fragment: str) -> list[tuple[int, int]]:
        return [
            (m.start(), m.end())
            for m in _motif_entier(fragment).finditer(self.norm)
            if not any(a < m.end() and m.start() < b for a, b in self.suspects)
        ][:OCCURRENCES_MAX]

    def contient(self, extrait: str) -> bool:
        """Chaque fragment de l'extrait figure-t-il mot pour mot (mots entiers) dans le texte,
        à la casse, aux espaces et à la ponctuation typographique près, hors segment suspect ?
        Au plus ``FRAGMENTS_MAX`` fragments, tous dans une fenêtre de ``FENETRE_FRAGMENTS``
        caractères du texte (pas de collage de mots épars). Un extrait vide n'est jamais
        sourcé."""
        morceaux = fragments(extrait)
        if not self.norm or not morceaux or len(morceaux) > FRAGMENTS_MAX:
            return False
        occurrences = [self._occurrences(f) for f in morceaux]
        if not all(occurrences):
            return False
        if len(morceaux) == 1:
            return True
        return any(
            max(b for _, b in choix) - min(a for a, _ in choix) <= FENETRE_FRAGMENTS
            for choix in itertools.product(*occurrences)
        )

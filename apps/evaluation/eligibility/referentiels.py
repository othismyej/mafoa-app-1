"""Référentiels du site (KAN-44, absorbé par KAN-46, règles 7 à 21) : correspondances uniques.

Code pur, sans dépendance Django ni accès à la base : niveaux d'études (9 codes), tranches
d'expérience, mentions, types de contrat, modes de travail, fonctions. Toute valeur non reconnue
est conservée brute par l'appelant et ne produit jamais un verdict défavorable.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .levels import INCONNU, NiveauEtudes, NiveauLu, normalize_text

# --------------------------------------------------------------------------------------
# Niveaux d'études (règles 7 et 8)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CodeNiveau:
    code: str
    libelle: str
    candidat: NiveauLu
    poste: NiveauLu
    #: Constaté affiché par le moteur (« Niveau Bac+2 (Bac validé) »).
    constate: str


_N = NiveauEtudes
NIVEAUX_SITE: dict[str, CodeNiveau] = {
    c.code: c
    for c in (
        CodeNiveau("SANS", "Sans", INCONNU, INCONNU, "Sans"),
        CodeNiveau(
            "QUALIFICATION_AVANT_BAC",
            "Qualification avant Bac",
            NiveauLu(_N.INFRA_BAC),
            NiveauLu(_N.INFRA_BAC),
            "Qualification avant Bac (Infra-Bac)",
        ),
        CodeNiveau(
            "NIVEAU_BAC",
            "Niveau Bac",
            NiveauLu(_N.INFRA_BAC, True),
            NiveauLu(_N.INFRA_BAC, True),
            "Niveau Bac (Bac non validé)",
        ),
        CodeNiveau("Bac", "Bac", NiveauLu(_N.BAC), NiveauLu(_N.BAC), "Bac"),
        CodeNiveau(
            "NIVEAU_BAC+2",
            "Niveau Bac+2",
            NiveauLu(_N.BAC, True),
            NiveauLu(_N.BAC, True),
            "Niveau Bac+2 (Bac validé)",
        ),
        CodeNiveau("Bac+2", "Bac+2", NiveauLu(_N.BAC_2), NiveauLu(_N.BAC_2), "Bac+2"),
        CodeNiveau("Bac+3", "Bac+3", NiveauLu(_N.BAC_3), NiveauLu(_N.BAC_3), "Bac+3"),
        CodeNiveau("Bac+5", "Bac+5", NiveauLu(_N.BAC_5), NiveauLu(_N.BAC_5), "Bac+5"),
        CodeNiveau(
            "Plus Bac+5",
            "Plus Bac+5",
            NiveauLu(_N.BAC_5),
            NiveauLu(_N.BAC_5),
            "Plus Bac+5 (au moins Bac+5)",
        ),
    )
}


def _cle_libelle(texte: str) -> str:
    """Casse, accents, ponctuation et espaces (dont ceux autour du « + ») ignorés."""
    return normalize_text(texte or "").replace(" ", "")


_NIVEAUX_PAR_LIBELLE = {}
for _c in NIVEAUX_SITE.values():
    _NIVEAUX_PAR_LIBELLE[_cle_libelle(_c.code)] = _c.code
    _NIVEAUX_PAR_LIBELLE[_cle_libelle(_c.libelle)] = _c.code


def niveau_candidat(code: str | None) -> NiveauLu:
    """Niveau retenu pour un candidat d'après un code du site (comparé tel quel)."""
    c = NIVEAUX_SITE.get(code or "")
    return c.candidat if c else INCONNU


def niveau_poste(code: str | None) -> NiveauLu:
    """Minimum d'un poste ou d'une offre d'après un code du site (``SANS`` : aucun minimum)."""
    c = NIVEAUX_SITE.get(code or "")
    return c.poste if c else INCONNU


def code_niveau_connu(code: str | None) -> bool:
    return (code or "") in NIVEAUX_SITE


def libelle_niveau_site(code: str | None) -> str:
    c = NIVEAUX_SITE.get(code or "")
    return c.libelle if c else (code or "")


def constate_niveau_site(code: str | None) -> str:
    c = NIVEAUX_SITE.get(code or "")
    return c.constate if c else (code or "")


def code_niveau_depuis_libelle(libelle: str | None) -> str | None:
    """Libellé du snapshot (« Bac +5 », « Niveau Bac +2 »…) → code ; ``None`` si inconnu."""
    return _NIVEAUX_PAR_LIBELLE.get(_cle_libelle(libelle or "")) if libelle else None


# --------------------------------------------------------------------------------------
# Tranches d'expérience (règles 12 à 14)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tranche:
    code: str
    libelle: str
    minimum: Decimal
    maximum: Decimal | None
    minimum_exclu: bool = False
    maximum_exclu: bool = False


TRANCHES: dict[str, Tranche] = {
    t.code: t
    for t in (
        Tranche("0", "Aucune expérience", Decimal(0), Decimal(0)),
        Tranche("<1", "Moins d'un an d'expérience", Decimal(0), Decimal(1), maximum_exclu=True),
        Tranche("1-2", "De 1 à 2 ans d'expérience", Decimal(1), Decimal(2)),
        Tranche("3-5", "De 3 à 5 ans d'expérience", Decimal(3), Decimal(5)),
        Tranche("5-10", "De 5 à 10 ans d'expérience", Decimal(5), Decimal(10)),
        Tranche(">10", "Plus de 10 ans d'expérience", Decimal(10), None, minimum_exclu=True),
    )
}
_TRANCHES_PAR_LIBELLE = {_cle_libelle(t.libelle): t.code for t in TRANCHES.values()}


def code_tranche_depuis_libelle(libelle: str | None) -> str | None:
    """Code exact (« 3-5 ») ou libellé affiché (« De 3 à 5 ans d'expérience ») → code."""
    texte = (libelle or "").strip()
    if not texte:
        return None
    if texte in TRANCHES:
        return texte
    return _TRANCHES_PAR_LIBELLE.get(_cle_libelle(texte))


def libelle_tranche(code: str | None) -> str:
    t = TRANCHES.get(code or "")
    return t.libelle if t else (code or "")


@dataclass(frozen=True)
class ExigenceOffre:
    """Exigence d'expérience d'une offre (règle 13) : borne basse seulement."""

    minimum: Decimal | None
    #: Texte à ajouter aux autres critères (tranche libre non reconnue), sinon vide.
    autres_criteres: str = ""


def exigence_offre(tranche: str | None, libre: str | None = None) -> ExigenceOffre:
    """``experience_level`` (prioritaire) puis ``libre_experience_level`` (« 1-2/3-5 »)."""
    t = TRANCHES.get((tranche or "").strip())
    if t is not None:
        return ExigenceOffre(t.minimum)
    libre = (libre or "").strip()
    if not libre:
        return ExigenceOffre(None)
    reconnues = [
        TRANCHES[c]
        for c in (code_tranche_depuis_libelle(x) for x in libre.split("/"))
        if c is not None
    ]
    if reconnues:
        return ExigenceOffre(min(t.minimum for t in reconnues))
    return ExigenceOffre(None, f"Expérience demandée (texte du site) : {libre}")


COMPATIBLE = "compatible"
INFERIEURE = "inferieure"
CHEVAUCHANT = "chevauchant"

LIBELLES_COMPARAISON = {
    COMPATIBLE: "tranche déclarée compatible",
    INFERIEURE: "tranche déclarée inférieure au minimum",
    CHEVAUCHANT: "tranche déclarée chevauchant le minimum",
}


def comparer_tranche(code: str, minimum: Decimal) -> str | None:
    """Position d'une tranche déclarée par rapport à un minimum (règle 14) ; ``None`` si la
    tranche est inconnue. Jamais convertie en nombre exact d'années."""
    t = TRANCHES.get(code or "")
    if t is None:
        return None
    if t.minimum >= minimum:
        return COMPATIBLE
    if t.maximum is not None and (
        t.maximum < minimum or (t.maximum_exclu and t.maximum <= minimum)
    ):
        return INFERIEURE
    return CHEVAUCHANT


# --------------------------------------------------------------------------------------
# Mentions, contrats, modes de travail (règles 19 et 21)
# --------------------------------------------------------------------------------------

#: Codes comparés tels quels (casse irrégulière du site).
MENTIONS = {
    "PASSABLE": "Passable",
    "Assez_Bien": "Assez bien",
    "BIEN": "Bien",
    "TRES_BIEN": "Très bien",
}


def libelle_mention(code: str | None) -> str:
    """Libellé d'une mention ; code inconnu conservé brut. Jamais un critère du moteur."""
    return MENTIONS.get(code or "", code or "")


CONTRATS = {"CDI": "CDI", "CDD": "CDD", "INTERNSHIP": "Stage", "INTERIME": "Intérim"}


def libelle_contrat(code: str | None) -> str:
    return CONTRATS.get((code or "").strip(), (code or "").strip())


#: Code du site → valeur de ``ModeTravail``.
MODES_TRAVAIL = {"NO": "presentiel", "YES": "teletravail", "HYBRID": "hybride"}
_MODES_APPLICATION = {"presentiel", "teletravail", "hybride"}


def mode_travail(code: str | None) -> str:
    """Code du site (ou valeur déjà convertie) → valeur de ``ModeTravail`` ; inconnu : brut."""
    code = (code or "").strip()
    if code in _MODES_APPLICATION:
        return code
    return MODES_TRAVAIL.get(code, code)


# --------------------------------------------------------------------------------------
# Fonctions (règle 16)
# --------------------------------------------------------------------------------------

#: Valeur de ``Fonction`` → libellé de la table du site (fonctions hiérarchiques 40 à 52).
FONCTIONS = {
    "directeur": "Directeur",
    "chef_departement": "Chef de département",
    "chef_division": "Chef de division",
    "chef_service": "Chef de service",
    "responsable": "Responsable",
    "ingenieur": "Ingénieur",
    "architecte": "Architecte",
    "technicien": "Technicien",
    "agent": "Agent",
    "ouvrier": "Ouvrier",
    "ingenieur_cadre": "Ingénieur / Cadre",
    "cadre": "Cadre",
    "employe": "Employé",
}
#: Seuls ids connus avec certitude (à confirmer à l'ouverture de l'accès, Q16).
IDS_FONCTIONS_CONNUS = {47: "cadre", 48: "employe"}


def cle_fonction(texte: str) -> str:
    return normalize_text(texte or "").replace(" ", "").replace("/", "").replace("_", "")


_FONCTIONS_PAR_CLE = {}
for _valeur, _libelle in FONCTIONS.items():
    _FONCTIONS_PAR_CLE[cle_fonction(_valeur)] = _valeur
    _FONCTIONS_PAR_CLE[cle_fonction(_libelle)] = _valeur


def fonction_depuis_libelle(libelle: str | None) -> str:
    """Libellé du site → valeur de ``Fonction`` ; famille de métiers ou inconnu : ``""``."""
    return _FONCTIONS_PAR_CLE.get(cle_fonction(libelle or ""), "") if libelle else ""

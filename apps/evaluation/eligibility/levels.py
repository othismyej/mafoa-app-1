"""Niveaux d'études : énumération ordonnée et normalisation des libellés.

Code pur, sans dépendance Django, partagé par les modèles et le moteur d'éligibilité.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import IntEnum


class NiveauEtudes(IntEnum):
    """Valeur = nombre d'années après le baccalauréat (comparaison directe).

    ``INFRA_BAC`` (-1) : études arrêtées avant le baccalauréat (codes du site
    « Qualification avant Bac », « Niveau Bac », KAN-46 règle 7).
    """

    INFRA_BAC = -1
    BAC = 0
    BAC_2 = 2
    BAC_3 = 3
    BAC_4 = 4
    BAC_5 = 5
    DOCTORAT = 8

    @property
    def label(self) -> str:
        return NIVEAU_LABELS[self]

    @classmethod
    def choices(cls) -> list[tuple[int, str]]:
        return [(n.value, n.label) for n in cls]


NIVEAU_LABELS = {
    NiveauEtudes.INFRA_BAC: "Infra-Bac",
    NiveauEtudes.BAC: "Bac",
    NiveauEtudes.BAC_2: "Bac+2",
    NiveauEtudes.BAC_3: "Bac+3",
    NiveauEtudes.BAC_4: "Bac+4",
    NiveauEtudes.BAC_5: "Bac+5",
    NiveauEtudes.DOCTORAT: "Doctorat (Bac+8)",
}


def normalize_text(value: str) -> str:
    """Minuscules, sans accents, ponctuation réduite à des espaces."""
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"[^a-z0-9+]+", " ", value.lower())
    return re.sub(r"\s+", " ", value).strip()


# Motifs testés dans l'ordre : le premier qui correspond l'emporte.
# Les libellés ambigus (ex. « licence » seule = Bac+3) sont explicites ici et testés.
_BAC_PLUS = re.compile(r"\bbac ?\+ ?(\d)\b")
_PATTERNS: list[tuple[re.Pattern[str], NiveauEtudes]] = [
    (re.compile(r"\b(doctorat|phd|docteur|these)\b"), NiveauEtudes.DOCTORAT),
    # Première année de master = Bac+4 : à tester avant le motif générique « master ».
    (re.compile(r"\b(master|mastere) ?(1|i|premiere annee)\b|\bm1\b"), NiveauEtudes.BAC_4),
    (
        re.compile(
            r"\b(master|mastere|msc|mba|ingenieur|ingenieur d etat|diplome d ingenieur"
            r"|dess|dea|ecole de commerce|grande ecole|architecte|pharmacie)\b"
        ),
        NiveauEtudes.BAC_5,
    ),
    (re.compile(r"\bmaitrise\b"), NiveauEtudes.BAC_4),
    (re.compile(r"\b(licence|bachelor|lp|licence professionnelle)\b"), NiveauEtudes.BAC_3),
    (re.compile(r"\b(dut|bts|deug|deust|technicien specialise|dts|ts)\b"), NiveauEtudes.BAC_2),
    (re.compile(r"\b(baccalaureat|bac)\b"), NiveauEtudes.BAC),
]


@dataclass(frozen=True)
class NiveauLu:
    """Niveau reconnu et marque « niveau partiel » (études suivies sans le diplôme visé)."""

    niveau: NiveauEtudes | None
    partiel: bool = False

    @property
    def rang(self) -> int | None:
        """Rang de comparaison : un niveau partiel se place entre son niveau et le suivant."""
        if self.niveau is None:
            return None
        return 2 * int(self.niveau) + (1 if self.partiel else 0)


INCONNU = NiveauLu(None)

# KAN-46, règle 9 : un libellé qui **commence** par « niveau » (« Niveau Bac+2 », « niveau bac
# en gestion ») = études non diplômées, jamais surclassées. « Diplôme de niveau Bac+5 »,
# « Master, niveau bac+5 » ou « titre de niveau … » qualifient un diplôme obtenu : non partiels.
_NIVEAU_PARTIEL = re.compile(r"^niveau (?:bac ?\+ ?(\d)|baccalaureat|bac)\b")
_QUALIFICATION = re.compile(r"\bqualification\b")
_SANS = re.compile(r"^sans( niveau| diplome)?$")
_PLUS_BAC5 = re.compile(r"\bplus bac ?\+ ?5\b|\bbac ?\+ ?5 et plus\b")


def _inferieur_strict(annees: int) -> NiveauEtudes:
    return max(n for n in NiveauEtudes if n.value < annees)


def lire_niveau(label: str | None) -> NiveauLu:
    """Niveau d'un libellé libre avec la marque « partiel » (KAN-46, règle 9).

    - « niveau bac+2 », « niveau bac » : niveau **diplômé inférieur**, marqué partiel ;
    - « qualification » : ``INFRA_BAC`` ; « sans » : inconnu ;
    - « plus bac+5 », « bac+5 et plus » : ``BAC_5`` (jamais un doctorat) ;
    - autres motifs : inchangés (``parse_niveau`` historique).
    """
    text = normalize_text(label or "")
    if not text:
        return INCONNU
    if _SANS.match(text):
        return INCONNU
    m = _NIVEAU_PARTIEL.search(text)
    if m:
        annees = int(m.group(1)) if m.group(1) else 0
        return NiveauLu(_inferieur_strict(min(annees, 8)), partiel=True)
    if _QUALIFICATION.search(text):
        return NiveauLu(NiveauEtudes.INFRA_BAC)
    if _PLUS_BAC5.search(text):
        return NiveauLu(NiveauEtudes.BAC_5)
    return NiveauLu(_parse_historique(text))


def parse_niveau(label: str | None) -> NiveauEtudes | None:
    """Convertit un libellé libre (« Bac+5 », « Master », « Ingénieur d'État »…) en niveau.

    Renvoie ``None`` si le libellé n'est pas reconnu : l'appelant doit alors
    traiter le cas comme « à vérifier », jamais comme non éligible. Un libellé « Niveau … »
    donne le niveau diplômé inférieur (voir ``lire_niveau`` pour la marque « partiel »).
    """
    return lire_niveau(label).niveau


def _parse_historique(text: str) -> NiveauEtudes | None:
    m = _BAC_PLUS.search(text)
    if m:
        years = int(m.group(1))
        if years >= 8:
            return NiveauEtudes.DOCTORAT
        eligible = [n for n in NiveauEtudes if n.value <= years]
        return max(eligible)
    for pattern, niveau in _PATTERNS:
        if pattern.search(text):
            return niveau
    return None

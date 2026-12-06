"""Calcul du score d'adéquation (spec KAN-43, règles 9 à 18).

Code pur : aucun accès base, aucun appel IA. Le score, la couverture et les contributions sont
toujours calculés ici, à partir des notes par critère ; l'IA ne fournit que des statuts et des
niveaux discrets (règle 18).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

#: Version du calcul (règle 11) : à incrémenter à toute modification de ce module.
ADEQUATION_VERSION = "1.0.0"
#: Pondérations par défaut, total 100 (règle 9, Q2), dans l'ordre d'affichage.
PONDERATIONS_VERSION = "1"
PONDERATIONS_ADEQUATION: dict[str, int] = {
    "competences": 35,
    "experience_pertinence": 20,
    "experience_duree": 15,
    "niveau": 10,
    "specialite": 10,
    "langues": 5,
    "secteur": 5,
}
CODES = tuple(PONDERATIONS_ADEQUATION)

EVALUE = "evalue"
NON_APPLICABLE = "non_applicable"
A_VERIFIER = "a_verifier"
ETATS = (EVALUE, NON_APPLICABLE, A_VERIFIER)

#: Niveaux IA 0 à 4 → note (règle 18).
NOTE_NIVEAU = {0: 0, 1: 25, 2: 50, 3: 75, 4: 100}
#: Valeur d'un statut de compétence (règle 12).
VALEUR_COMPETENCE = {"couverte": Decimal(1), "partielle": Decimal("0.5"), "non_trouvee": Decimal(0)}
POIDS_REQUISE = Decimal(1)
POIDS_SOUHAITEE = Decimal("0.5")
#: En dessous, le score est signalé « partiel » (Q3).
COUVERTURE_PARTIELLE = 70

_UN = Decimal("0.1")


def arrondi_entier(value: Decimal) -> int:
    """Arrondi à l'entier le plus proche, demi vers le haut (règle 11)."""
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def une_decimale(value: Decimal) -> Decimal:
    return value.quantize(_UN, rounding=ROUND_HALF_UP)


def note_niveau(niveau: int) -> Decimal:
    return Decimal(NOTE_NIVEAU[niveau])


def note_competences(items: Iterable[tuple[str, Decimal]]) -> Decimal | None:
    """Moyenne pondérée des statuts (``(statut, poids)``) × 100, une décimale ; ``None`` si
    aucun élément n'est évaluable (critère « à vérifier »)."""
    items = list(items)
    total = sum((poids for _statut, poids in items), Decimal(0))
    if not items or total == 0:
        return None
    valeur = sum((VALEUR_COMPETENCE[s] * poids for s, poids in items), Decimal(0))
    return une_decimale(valeur / total * 100)


def note_experience(annees: Decimal, minimum: Decimal) -> Decimal:
    """100 si les années atteignent le minimum, sinon au prorata (une décimale). Le maximum
    n'intervient jamais (règle 14, Q4)."""
    if minimum <= 0 or annees >= minimum:
        return Decimal(100)
    return une_decimale(annees / minimum * 100)


def note_langues(attestees: int, total: int) -> Decimal | None:
    if total <= 0:
        return None
    return une_decimale(Decimal(attestees) / Decimal(total) * 100)


@dataclass
class CritereCalcule:
    code: str
    etat: str
    note: Decimal | None = None
    ponderation: int = 0
    contribution: Decimal | None = None


@dataclass
class ResultatScore:
    score: int | None
    couverture: int | None
    criteres: list[CritereCalcule] = field(default_factory=list)

    @property
    def partiel(self) -> bool:
        return self.couverture is not None and self.couverture < COUVERTURE_PARTIELLE


def calculer_score(
    etats: dict[str, tuple[str, Decimal | None]],
    ponderations: dict[str, int] | None = None,
) -> ResultatScore:
    """Score global, couverture et contributions (règle 11).

    ``etats`` : ``{code: (état, note)}`` ; un critère absent est non applicable ; un critère
    « évalué » sans note est traité « à vérifier » (jamais noté 0 par défaut, règle 10).
    """
    ponderations = ponderations or PONDERATIONS_ADEQUATION
    criteres = []
    for code, poids in ponderations.items():
        etat, note = etats.get(code, (NON_APPLICABLE, None))
        if etat == EVALUE and note is None:
            etat = A_VERIFIER
        if etat not in ETATS:
            etat = A_VERIFIER
        criteres.append(
            CritereCalcule(code, etat, note if etat == EVALUE else None, poids)
        )
    evalues = [c for c in criteres if c.etat == EVALUE]
    applicables = sum(c.ponderation for c in criteres if c.etat != NON_APPLICABLE)
    poids_evalues = sum(c.ponderation for c in evalues)
    if not evalues or poids_evalues == 0:
        return ResultatScore(None, 0 if applicables else None, criteres)
    total = sum((c.note * c.ponderation for c in evalues), Decimal(0))
    for c in evalues:
        c.contribution = une_decimale(c.note * c.ponderation / poids_evalues)
    score = arrondi_entier(total / poids_evalues)
    couverture = arrondi_entier(Decimal(poids_evalues) / Decimal(applicables) * 100)
    return ResultatScore(score, couverture, criteres)

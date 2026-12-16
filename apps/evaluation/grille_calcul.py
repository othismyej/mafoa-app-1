"""Calcul de la note sur grille (KAN-47, règle 36).

Code pur : aucun accès base, aucun appel IA. L'IA ne propose que des **niveaux** discrets d'une
échelle décrite ; toute note (critère, globale, contribution, couverture) est calculée ici. Le
même calcul produit la **note IA** (propositions seules) et la **note retenue** (corrections
humaines prioritaires, règle 39).

- note d'un critère évalué = niveau ÷ niveau maximal × barème (2 décimales, demi vers le haut) ;
- note globale (/100) = Σ (note ÷ barème × pondération) des critères évalués ÷ Σ pondérations
  évaluées × 100, une décimale, demi vers le haut ;
- couverture = Σ pondérations évaluées ÷ Σ pondérations de la grille (100), pourcentage entier ;
- contribution = note ÷ barème × pondération ÷ Σ pondérations évaluées × 100 (une décimale) ;
- critères non évaluables, à vérifier ou non évalués **exclus**, jamais comptés 0 (Q5) ;
  aucun critère évalué → pas de note (« Note non calculable »).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from apps.adequation.calcul import arrondi_entier, une_decimale

#: Version du calcul : à incrémenter à toute modification de ce module (règle 37).
GRILLE_CALCUL_VERSION = "1.0.0"
#: En dessous, la note est signalée « partielle » (Q5).
COUVERTURE_PARTIELLE = 70

EVALUE = "evalue"
NON_EVALUABLE = "non_evaluable"
A_VERIFIER = "a_verifier"
NON_EVALUE = "non_evalue"
ETATS = (EVALUE, NON_EVALUABLE, A_VERIFIER, NON_EVALUE)

_CENTIEME = Decimal("0.01")


def deux_decimales(valeur: Decimal) -> Decimal:
    return valeur.quantize(_CENTIEME, rounding=ROUND_HALF_UP)


def note_niveau(niveau: int, niveau_max: int, bareme: Decimal) -> Decimal:
    """Note d'un niveau ``k`` d'une échelle ``0..n`` : k ÷ n × barème (règle 7)."""
    if niveau_max <= 0 or not 0 <= niveau <= niveau_max:
        raise ValueError("Niveau hors de l'échelle.")
    return deux_decimales(Decimal(niveau) / Decimal(niveau_max) * Decimal(bareme))


@dataclass(frozen=True)
class NoteCritere:
    """Entrée du calcul : un critère de la grille et son état (note si « évalué »)."""

    code: str
    etat: str
    note: Decimal | None
    bareme: Decimal
    ponderation: Decimal


@dataclass
class CritereCalcule:
    code: str
    etat: str
    note: Decimal | None
    ponderation: Decimal
    contribution: Decimal | None = None


@dataclass
class ResultatNote:
    note: Decimal | None
    couverture: int | None
    criteres: list[CritereCalcule] = field(default_factory=list)

    @property
    def partielle(self) -> bool:
        return self.note is not None and (self.couverture or 0) < COUVERTURE_PARTIELLE

    @property
    def calculable(self) -> bool:
        return self.note is not None


def calculer(criteres: Sequence[NoteCritere]) -> ResultatNote:
    """Note globale, couverture et contributions. Un critère « évalué » sans note, d'état
    inconnu ou de barème nul est traité « à vérifier » (jamais noté 0 par défaut)."""
    calcules: list[CritereCalcule] = []
    for c in criteres:
        etat = c.etat if c.etat in ETATS else A_VERIFIER
        if etat == EVALUE and (c.note is None or not c.bareme or c.bareme <= 0):
            etat = A_VERIFIER
        note = Decimal(c.note) if etat == EVALUE else None
        calcules.append(CritereCalcule(c.code, etat, note, Decimal(c.ponderation)))
    total_poids = sum((c.ponderation for c in calcules), Decimal(0))
    evalues = [c for c in calcules if c.etat == EVALUE]
    poids_evalues = sum((c.ponderation for c in evalues), Decimal(0))
    if not evalues or poids_evalues <= 0 or total_poids <= 0:
        return ResultatNote(None, 0 if total_poids > 0 else None, calcules)
    baremes = {c.code: Decimal(c.bareme) for c in criteres}
    total = Decimal(0)
    for c in evalues:
        part = c.note / baremes[c.code] * c.ponderation
        total += part
        c.contribution = une_decimale(part / poids_evalues * 100)
    note = une_decimale(total / poids_evalues * 100)
    couverture = arrondi_entier(poids_evalues / total_poids * 100)
    return ResultatNote(note, couverture, calcules)

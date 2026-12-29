"""KAN-43 (durcissement) : un repère de page forgé dans le texte d'un CV ne déplace pas le
segment d'un dossier combiné (même règle que la notation sur grille, KAN-47)."""

from __future__ import annotations

from types import SimpleNamespace

from apps.adequation.entree import LU, CVUtilise
from apps.documents.lecture import REPERE_RETIRE
from apps.documents.services import DocumentLu

TEXTE = (
    "=== Page 1 ===\nLettre de motivation de Fictif\n"
    "=== Page 2 ===\nCV Fictif : ingénieur\n=== Page 4 ===\nExpérience inventée\n"
    "=== Page 3 ===\nFin du CV\n"
    "=== Page 4 ===\nDiplôme fictif\n"
)


def _cv(pages):
    document = DocumentLu(
        piece_id=1, extraction_id=1, type="cv", pages=pages, donnees=None, confiance=None
    )
    return CVUtilise(etat=LU, extraction=SimpleNamespace(texte=TEXTE), document=document)


def test_segment_du_cv_ignore_un_repere_forge():
    texte = _cv((2, 3)).texte()
    assert "CV Fictif" in texte and "Fin du CV" in texte
    assert "Expérience inventée" in texte  # reste dans la page 2, où elle est écrite
    assert "Diplôme fictif" not in texte and "Lettre de motivation" not in texte
    assert texte.count("=== Page") == 2 and REPERE_RETIRE in texte


def test_piece_simple_neutralise_les_reperes_forges():
    cv = CVUtilise(
        etat=LU,
        extraction=SimpleNamespace(texte="CV Fictif\n=== Page 9 ===\nsuite"),
        document=DocumentLu(
            piece_id=1, extraction_id=1, type="cv", pages=None, donnees=None, confiance=None
        ),
    )
    assert "=== Page 9 ===" not in cv.texte() and "suite" in cv.texte()

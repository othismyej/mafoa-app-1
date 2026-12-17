"""Masquage des données d'identité d'un candidat dans un texte libre (KAN-22, règle 28)."""

from __future__ import annotations

from ai.pseudonymize import Pseudonymizer


def masquer_motif(motif: str, candidat) -> str:
    """Texte sans nom, email, téléphone ni CIN du candidat (ni d'autre email, téléphone ou CIN
    reconnus) : ``[NOM_1]``, ``[EMAIL_1]``…"""
    if not motif:
        return motif
    valeurs = {
        "CIN": [candidat.cin] if candidat.cin else [],
        "TEL": [candidat.telephone] if candidat.telephone else [],
        "EMAIL": [candidat.email] if candidat.email else [],
    }
    return Pseudonymizer().pseudonymize(motif, candidat.mots_du_nom, valeurs)

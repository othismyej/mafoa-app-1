"""Correspondance entre les enregistrements bruts du site et les données déclarées.

Lot 1 de KAN-46 : seule la règle 15 (liste vide ≠ aucune expérience) est posée ici. La
construction complète des données déclarées (``construire_donnees_declarees``, règles 42 à 46)
viendra au lot 2 et réutilisera ces fonctions. Code pur, sans accès à la base.
"""

from __future__ import annotations


def experiences_declarees(snapshot) -> list[dict] | None:
    """``snapshot.work_experiences`` → expériences déclarées, ou ``None`` (« non renseignée »).

    Une liste vide ou absente (formulaire simplifié, champ facultatif non rempli) n'est
    **jamais** « aucune expérience » : la clé ``experiences`` doit alors être absente des
    données déclarées, pour que le moteur ne conclue jamais « 0 an donc non éligible ».
    """
    brut = snapshot.get("work_experiences") if isinstance(snapshot, dict) else None
    if not isinstance(brut, list):
        return None
    experiences = [
        {
            "employeur": e.get("company") or "",
            "poste": e.get("job_title") or "",
            "debut": e.get("start_date"),
            "fin": e.get("end_date"),
        }
        for e in brut
        if isinstance(e, dict)
    ]
    return experiences or None


def donnees_experiences(snapshot) -> dict:
    """Fragment des données déclarées : ``{"experiences": [...]}`` ou ``{}`` (clé absente)."""
    experiences = experiences_declarees(snapshot)
    return {} if experiences is None else {"experiences": experiences}

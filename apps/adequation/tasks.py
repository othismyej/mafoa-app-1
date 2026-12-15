"""Tâche Celery de l'analyse d'adéquation (KAN-43, règle 26)."""

from __future__ import annotations

from celery import shared_task


@shared_task(name="adequation.analyser_adequation")
def analyser_adequation(analyse_id: int) -> dict:
    """Exécute une analyse « en attente » : un seul appel IA, même si la tâche est relivrée
    (réservation atomique) ; aucune nouvelle tentative automatique ; ne crée jamais de
    décision ni ne modifie le statut de la candidature."""
    from .services import executer_analyse

    analyse = executer_analyse(analyse_id)
    if analyse is None:
        return {"analyse_id": analyse_id, "statut": "sans_effet"}
    return {"analyse_id": analyse.pk, "statut": analyse.statut, "motif": analyse.motif_echec}

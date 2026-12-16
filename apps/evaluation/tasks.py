"""Tâches Celery de l'évaluation."""

from __future__ import annotations

from celery import shared_task


@shared_task(name="evaluation.relancer_eligibilite_lot")
def relancer_eligibilite_lot(
    *, lot_id, user_id, poste_id, candidature_ids, meta, ip=None, user_agent=""
) -> dict:
    """Relance en lot du calcul d'éligibilité au-delà du seuil synchrone (KAN-15, règle 25).

    Agit au nom de l'utilisateur qui a lancé le lot ; ne crée jamais de ``Decision`` et ne
    reclasse jamais une candidature déjà décidée (``run_eligibility``). Une transaction par
    candidature ; l'entrée ``lot`` de fin n'est écrite qu'une fois, même si la tâche est
    relivrée.
    """
    from .lots import relancer_en_tache

    rapport = relancer_en_tache(
        lot_id=lot_id,
        user_id=user_id,
        poste_id=poste_id,
        candidature_ids=candidature_ids,
        meta=meta,
        ip=ip,
        user_agent=user_agent,
    )
    return rapport.as_metadata()


@shared_task(name="evaluation.detecter_anomalies", ignore_result=True)
def detecter_anomalies_task(*, candidature_ids, declencheur, run_id=None) -> dict:
    """Détection des anomalies (KAN-42, règle 22), au nom du système.

    Idempotente : une tâche relivrée (``acks_late``) ne crée rien de plus ; seule l'entrée
    ``detection`` est répétée avec le même ``run_id``.
    """
    from .anomalies.service import detecter_anomalies

    return detecter_anomalies(candidature_ids, declencheur=declencheur, run_id=run_id).as_metadata()


@shared_task(name="evaluation.noter_sur_grille")
def noter_sur_grille(score_id: int) -> dict:
    """Exécute une notation sur grille « en attente » (KAN-47, règle 24) : un seul appel IA,
    même si la tâche est relivrée (réservation atomique) ; aucune nouvelle tentative
    automatique ; ne crée jamais de décision ni ne modifie le statut de la candidature."""
    from .notation import executer_notation

    score = executer_notation(score_id)
    if score is None:
        return {"score_id": score_id, "statut": "sans_effet"}
    return {"score_id": score.pk, "statut": score.statut, "motif": score.motif_echec}


@shared_task(name="evaluation.noter_grille_lot")
def noter_grille_lot(
    *, lot_id, user_id, poste_id, items, inclus, exclues, meta, ip=None, user_agent=""
) -> dict:
    """Notation sur grille en lot au-delà du seuil synchrone (KAN-47, règle 47 ; même schéma
    que la relance d'éligibilité KAN-15). Au nom de l'utilisateur qui a lancé le lot ; crée une
    notation « en attente » par candidature (idempotent par lot et candidature) ; ne crée
    jamais de ``Decision`` ni ne modifie un statut ; l'entrée ``lot`` de fin n'est écrite
    qu'une fois, même si la tâche est relivrée."""
    from .lots import noter_en_tache

    rapport = noter_en_tache(
        lot_id=lot_id,
        user_id=user_id,
        poste_id=poste_id,
        items=items,
        inclus=inclus,
        exclues=exclues,
        meta=meta,
        ip=ip,
        user_agent=user_agent,
    )
    return rapport.as_metadata()

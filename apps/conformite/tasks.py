from celery import shared_task

from apps.audit.anonymisation import anonymiser_journal

from .purge import purger_donnees_personnelles


@shared_task(name="conformite.purge_quotidienne")
def purge_quotidienne() -> dict:
    """Tâche Celery Beat quotidienne (KAN-22 / KAN-31) : purge puis anonymisation du journal.

    Ne renvoie que des compteurs (aucune donnée personnelle dans le résultat Celery)."""
    contexte = {"origine": "tache_planifiee"}
    purge = purger_donnees_personnelles(contexte=contexte)
    journal = anonymiser_journal(contexte=contexte)
    return {
        "purge": {
            **purge.compteurs,
            "lots": purge.lots,
            "appels_ia_orphelins": purge.appels_ia_orphelins,
        },
        "journal": journal.metadata(),
    }

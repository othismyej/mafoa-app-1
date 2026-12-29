from celery import shared_task
from django.db import DatabaseError

from .base import get_source
from .database_source import AccesSiteNonSur
from .sync import sync_from_source


class SyncSiteIndisponible(RuntimeError):
    """Base du site injoignable ou session non sûre (KAN-26). Le message ne garde que le type de
    l'erreur d'origine : celui du pilote peut citer l'hôte, l'utilisateur ou une requête, et les
    erreurs de tâche sont conservées par Celery (résultats, journaux du worker)."""


@shared_task(name="site_source.sync")
def sync_site_task(source_name: str | None = None) -> dict:
    """Synchronisation de rattrapage (prévue toutes les 15 min via Celery Beat)."""
    try:
        report = sync_from_source(get_source(source_name))
    except (AccesSiteNonSur, DatabaseError) as exc:
        raise SyncSiteIndisponible(
            f"Synchronisation du site interrompue ({type(exc).__name__})."
        ) from None
    return {"created": report.created, "updated": report.updated}

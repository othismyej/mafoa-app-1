from celery import shared_task

from .base import get_source
from .sync import since_incremental, sync_from_source


@shared_task(name="site_source.sync")
def sync_site_task(source_name: str | None = None, incremental: bool = False) -> dict:
    """Synchronisation du site. ``incremental`` (rattrapage toutes les 15 min) : objets modifiés
    depuis la dernière synchronisation réussie moins ``SITE_SYNC_MARGE_MINUTES`` ; complète
    (quotidienne, retraits) sinon, ou s'il n'y a encore eu aucune synchronisation."""
    source = get_source(source_name)
    since = since_incremental(source.name) if incremental else None
    report = sync_from_source(source, since=since)
    return {"created": report.created, "updated": report.updated, "incremental": since is not None}

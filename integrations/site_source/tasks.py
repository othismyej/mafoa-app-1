"""Tâches Celery de synchronisation du site.

KAN-28 : synchronisation déclenchée par un webhook (regroupée), rattrapage incrémental toutes
les 15 min et synchronisation complète quotidienne (Celery Beat, ``CELERY_BEAT_SCHEDULE``).
Les résultats ne contiennent que des statuts et des compteurs (aucune donnée personnelle).
"""

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError

from .base import get_source
from .database_source import AccesSiteNonSur
from .models import ExecutionSynchronisation
from .rattrapage import executer_synchronisation, purger_journal_technique
from .sync import sync_from_source

#: Clé de cache : une synchronisation déclenchée par webhook est déjà en file (regroupement).
CLE_WEBHOOK_EN_ATTENTE = "site_source:webhook:sync_en_attente"
#: Nouvelles tentatives quand le verrou commun (synchronisation / purge) est occupé.
WEBHOOK_REESSAIS, WEBHOOK_REESSAI_DELAI = 10, 30
QUOTIDIENNE_REESSAIS, QUOTIDIENNE_REESSAI_DELAI = 6, 10 * 60

Exe = ExecutionSynchronisation


def _resultat(exe: ExecutionSynchronisation) -> dict:
    return {"statut": exe.statut, "mode": exe.mode, "erreur": exe.erreur, "id": exe.pk}


class SyncSiteIndisponible(RuntimeError):
    """Base du site injoignable ou session non sûre (KAN-26). Le message ne garde que le type de
    l'erreur d'origine : celui du pilote peut citer l'hôte, l'utilisateur ou une requête, et les
    erreurs de tâche sont conservées par Celery (résultats, journaux du worker)."""


@shared_task(name="site_source.sync")
def sync_site_task(source_name: str | None = None) -> dict:
    """Synchronisation complète à la demande (sans journal technique KAN-28). Erreur de base
    du site : message réduit au type (KAN-26)."""
    try:
        report = sync_from_source(get_source(source_name))
    except (AccesSiteNonSur, DatabaseError) as exc:
        raise SyncSiteIndisponible(
            f"Synchronisation du site interrompue ({type(exc).__name__})."
        ) from None
    return {"created": report.created, "updated": report.updated}


def _limites(complete: bool = False) -> dict:
    """Durées maximales propres aux synchronisations (au lieu de ``CELERY_TASK_TIME_LIMIT``) :
    arrêt doux 60 s avant la limite dure (échec tracé ``delai_depasse``)."""
    limite = settings.SITE_SYNC_COMPLETE_TIME_LIMIT if complete else settings.SITE_SYNC_TIME_LIMIT
    return {"time_limit": limite, "soft_time_limit": max(1, limite - 60)}


@shared_task(name="site_source.sync_webhook", bind=True, max_retries=WEBHOOK_REESSAIS, **_limites())
def sync_webhook_task(self) -> dict:
    """Synchronisation incrémentale après un ou plusieurs webhooks acceptés.

    La marque « en attente » est retirée au démarrage : un webhook reçu pendant l'exécution
    met en file une nouvelle synchronisation. Verrou occupé : nouvel essai 30 s plus tard
    (10 fois au plus ; au-delà, le rattrapage des 15 min prend le relais)."""
    cache.delete(CLE_WEBHOOK_EN_ATTENTE)
    exe = executer_synchronisation(Exe.Declencheur.WEBHOOK)
    if exe.statut == Exe.Statut.IGNOREE and self.request.retries < self.max_retries:
        raise self.retry(countdown=WEBHOOK_REESSAI_DELAI)
    return _resultat(exe)


@shared_task(name="site_source.rattrapage", **_limites())
def rattrapage_task() -> dict:
    """Rattrapage incrémental (Celery Beat, toutes les 15 min) ; purge du journal technique.

    Sans effet si ``SITE_SYNC_RATTRAPAGE`` est faux (défaut avec la source fictive). Verrou
    occupé : rien n'est réessayé, le passage suivant rattrapera."""
    purge = purger_journal_technique()
    if not settings.SITE_SYNC_RATTRAPAGE:
        return {"statut": "desactivee", "purge": purge}
    return {**_resultat(executer_synchronisation(Exe.Declencheur.RATTRAPAGE)), "purge": purge}


@shared_task(
    name="site_source.sync_complete_quotidienne",
    bind=True,
    max_retries=QUOTIDIENNE_REESSAIS,
    **_limites(complete=True),
)
def sync_complete_quotidienne_task(self) -> dict:
    """Synchronisation complète quotidienne (retraits, KAN-46 règles 65 à 71). Verrou occupé
    (purge quotidienne encore en cours…) : nouvel essai 10 min plus tard, 6 fois au plus."""
    if not settings.SITE_SYNC_RATTRAPAGE:
        return {"statut": "desactivee"}
    exe = executer_synchronisation(Exe.Declencheur.QUOTIDIENNE, complete=True)
    if exe.statut == Exe.Statut.IGNOREE and self.request.retries < self.max_retries:
        raise self.retry(countdown=QUOTIDIENNE_REESSAI_DELAI)
    return _resultat(exe)

"""Synchronisations automatiques (KAN-28) : déclenchées par un webhook, par le rattrapage
toutes les 15 min ou par la synchronisation complète quotidienne.

Chaque exécution est inscrite dans ``ExecutionSynchronisation`` (hors de la transaction de la
synchronisation : un échec reste tracé). Le verrou commun avec la purge (KAN-22) est pris
**sans attendre** : si une synchronisation, une purge ou un droit de suppression est en cours,
l'exécution est « ignorée » (la tâche Celery décide de réessayer ou non).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.conformite.verrous import essayer_verrouiller_sync_suppression

from .models import ExecutionSynchronisation, WebhookRecu

logger = logging.getLogger("mafoa.site_source.synchronisation")

Exe = ExecutionSynchronisation

VERROU_OCCUPE = "verrou_occupe"
SOURCE_INDISPONIBLE = "source_indisponible"
ERREUR_SYNCHRONISATION = "erreur_synchronisation"
INTERROMPUE = "interrompue"


class _VerrouOccupe(Exception):
    pass


def derniere_reussie() -> ExecutionSynchronisation | None:
    return Exe.objects.filter(statut=Exe.Statut.REUSSIE).order_by("-debut", "-id").first()


def calculer_depuis() -> datetime | None:
    """``since`` d'une synchronisation incrémentale : début de la dernière synchronisation
    automatique réussie, moins ``SITE_SYNC_MARGE_SECONDES``. ``None`` (aucune) : complète."""
    derniere = derniere_reussie()
    if derniere is None:
        return None
    return derniere.debut - timedelta(seconds=settings.SITE_SYNC_MARGE_SECONDES)


def marquer_interrompues() -> int:
    """Exécutions restées « en cours » au-delà de deux fois la durée maximale d'une tâche
    (worker arrêté) : passées en échec ``interrompue``."""
    limite = timezone.now() - timedelta(seconds=2 * settings.CELERY_TASK_TIME_LIMIT)
    return Exe.objects.filter(statut=Exe.Statut.EN_COURS, debut__lt=limite).update(
        statut=Exe.Statut.ECHEC, erreur=INTERROMPUE, fin=timezone.now()
    )


def _compteurs(report) -> dict:
    return {"crees": dict(report.created), "mis_a_jour": dict(report.updated)}


def executer_synchronisation(
    declencheur: str, *, complete: bool = False, source_name: str | None = None
) -> ExecutionSynchronisation:
    """Lance une synchronisation (incrémentale par défaut, complète si ``complete`` ou si
    aucune synchronisation automatique n'a encore réussi) et l'inscrit au journal technique.

    Ne lève pas : le résultat est dans ``statut`` / ``erreur`` de l'exécution renvoyée."""
    from .base import get_source
    from .sync import SyncError, sync_from_source

    marquer_interrompues()
    depuis = None if complete else calculer_depuis()
    exe = Exe.objects.create(
        declencheur=declencheur,
        mode=Exe.Mode.COMPLETE if depuis is None else Exe.Mode.INCREMENTALE,
        source=(source_name or settings.SITE_SOURCE)[:20],
        debut=timezone.now(),
        depuis=depuis,
        statut=Exe.Statut.EN_COURS,
    )
    try:
        with transaction.atomic():
            if not essayer_verrouiller_sync_suppression():
                raise _VerrouOccupe
            source = get_source(source_name)
            report = sync_from_source(source, since=depuis, declencheur=declencheur)
    except _VerrouOccupe:
        exe.statut, exe.erreur = Exe.Statut.IGNOREE, VERROU_OCCUPE
    except NotImplementedError:
        exe.statut, exe.erreur = Exe.Statut.ECHEC, SOURCE_INDISPONIBLE
    except SyncError:
        exe.statut, exe.erreur = Exe.Statut.ECHEC, ERREUR_SYNCHRONISATION
    except Exception as exc:  # tracé, jamais propagé : le rattrapage suivant réessaiera
        exe.statut, exe.erreur = Exe.Statut.ECHEC, type(exc).__name__[:80]
    else:
        exe.statut, exe.compteurs = Exe.Statut.REUSSIE, _compteurs(report)
    exe.fin = timezone.now()
    exe.save(update_fields=["statut", "erreur", "compteurs", "fin"])
    # Code d'erreur seulement : le texte d'une exception peut citer une donnée du site.
    niveau = logging.WARNING if exe.statut == Exe.Statut.ECHEC else logging.INFO
    logger.log(
        niveau,
        "Synchronisation %s (%s, %s) : %s %s",
        declencheur,
        exe.mode,
        exe.source,
        exe.statut,
        exe.erreur,
    )
    return exe


def purger_journal_technique() -> dict[str, int]:
    """Supprime les webhooks reçus et les exécutions plus anciens que
    ``SITE_SYNC_JOURNAL_JOURS`` (journal technique, sans donnée personnelle). La dernière
    exécution réussie est toujours gardée (``since`` du rattrapage suivant)."""
    limite = timezone.now() - timedelta(days=settings.SITE_SYNC_JOURNAL_JOURS)
    webhooks, _ = WebhookRecu.objects.filter(recu_le__lt=limite).delete()
    anciennes = Exe.objects.filter(debut__lt=limite).exclude(statut=Exe.Statut.EN_COURS)
    garder = derniere_reussie()
    if garder is not None:
        anciennes = anciennes.exclude(pk=garder.pk)
    executions, _ = anciennes.delete()
    return {"webhooks": webhooks, "executions": executions}

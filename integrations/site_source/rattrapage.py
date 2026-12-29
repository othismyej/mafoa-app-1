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

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.conformite.verrous import essayer_verrouiller_sync_suppression

from .models import ExecutionSynchronisation, RefusWebhookAgrege, WebhookRecu

logger = logging.getLogger("mafoa.site_source.synchronisation")

Exe = ExecutionSynchronisation

VERROU_OCCUPE = "verrou_occupe"
SOURCE_INDISPONIBLE = "source_indisponible"
ERREUR_SYNCHRONISATION = "erreur_synchronisation"
INTERROMPUE = "interrompue"
DELAI_DEPASSE = "delai_depasse"


class _VerrouOccupe(Exception):
    pass


def _source(source_name: str | None) -> str:
    return (source_name or settings.SITE_SOURCE)[:20]


def derniere_reussie(source_name: str | None = None) -> ExecutionSynchronisation | None:
    """Dernière synchronisation automatique réussie **de la source courante** (une réussite
    d'une autre source ne dit rien des objets de celle-ci)."""
    return (
        Exe.objects.filter(statut=Exe.Statut.REUSSIE, source=_source(source_name))
        .order_by("-debut", "-id")
        .first()
    )


def calculer_depuis(source_name: str | None = None) -> datetime | None:
    """``since`` d'une synchronisation incrémentale : début de la dernière synchronisation
    automatique réussie de la source, moins ``SITE_SYNC_MARGE_SECONDES``. ``None`` (aucune,
    ou changement de source) : complète."""
    derniere = derniere_reussie(source_name)
    if derniere is None:
        return None
    return derniere.debut - timedelta(seconds=settings.SITE_SYNC_MARGE_SECONDES)


def marquer_interrompues() -> int:
    """Exécutions restées « en cours » au-delà de deux fois la durée maximale de leur tâche
    (``SITE_SYNC_TIME_LIMIT``, ``SITE_SYNC_COMPLETE_TIME_LIMIT`` ; tâche tuée, worker arrêté) :
    passées en échec ``interrompue``."""
    now = timezone.now()
    incr = now - timedelta(seconds=2 * settings.SITE_SYNC_TIME_LIMIT)
    comp = now - timedelta(seconds=2 * settings.SITE_SYNC_COMPLETE_TIME_LIMIT)
    return Exe.objects.filter(
        Q(mode=Exe.Mode.INCREMENTALE, debut__lt=incr) | Q(mode=Exe.Mode.COMPLETE, debut__lt=comp),
        statut=Exe.Statut.EN_COURS,
    ).update(statut=Exe.Statut.ECHEC, erreur=INTERROMPUE, fin=now)


def _compteurs(report) -> dict:
    return {
        "crees": dict(report.created),
        "mis_a_jour": dict(report.updated),
        "audit": report.audit_ecrit,
    }


def executer_synchronisation(
    declencheur: str, *, complete: bool = False, source_name: str | None = None
) -> ExecutionSynchronisation:
    """Lance une synchronisation (incrémentale par défaut, complète si ``complete`` ou si
    aucune synchronisation automatique n'a encore réussi) et l'inscrit au journal technique.

    Ne lève pas : le résultat est dans ``statut`` / ``erreur`` de l'exécution renvoyée."""
    from .base import get_source
    from .sync import SyncError, sync_from_source

    marquer_interrompues()
    depuis = None if complete else calculer_depuis(source_name)
    exe = Exe.objects.create(
        declencheur=declencheur,
        mode=Exe.Mode.COMPLETE if depuis is None else Exe.Mode.INCREMENTALE,
        source=_source(source_name),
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
    except SoftTimeLimitExceeded:
        exe.statut, exe.erreur = Exe.Statut.ECHEC, DELAI_DEPASSE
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
    """Supprime les webhooks reçus, les refus agrégés et les exécutions plus anciens que
    ``SITE_SYNC_JOURNAL_JOURS`` (journal technique, sans donnée personnelle). La dernière
    exécution réussie de chaque source est toujours gardée (``since`` du rattrapage suivant)."""
    limite = timezone.now() - timedelta(days=settings.SITE_SYNC_JOURNAL_JOURS)
    webhooks, _ = WebhookRecu.objects.filter(recu_le__lt=limite).delete()
    refus, _ = RefusWebhookAgrege.objects.filter(minute__lt=limite).delete()
    anciennes = Exe.objects.filter(debut__lt=limite).exclude(statut=Exe.Statut.EN_COURS)
    for source in Exe.objects.values_list("source", flat=True).distinct():
        garder = derniere_reussie(source)
        if garder is not None:
            anciennes = anciennes.exclude(pk=garder.pk)
    executions, _ = anciennes.delete()
    return {"webhooks": webhooks, "refus_agreges": refus, "executions": executions}

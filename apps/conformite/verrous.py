"""Verrou consultatif commun à la synchronisation et à la suppression (KAN-22).

La synchronisation du site (``integrations.site_source.sync.sync_from_source``) et toute
suppression de dossiers (``apps.conformite.purge.supprimer_dossiers`` : purge et droit de
suppression) prennent le même verrou PostgreSQL ``pg_advisory_xact_lock``, libéré à la fin de
la transaction : elles ne s'entrelacent jamais. Une synchronisation ne peut donc ni réimporter
un dossier en cours de suppression, ni importer une candidature qu'une suppression concurrente
effacerait sans l'avoir examinée.
"""

from __future__ import annotations

from django.db import connection, transaction

#: Clé du verrou (constante partagée, 64 bits signés) : « MAFOA » + numéro de story.
VERROU_SYNC_SUPPRESSION = 0x4D41464F_0022


def verrouiller_sync_suppression() -> None:
    """Attend puis prend le verrou jusqu'à la fin de la transaction en cours (obligatoire :
    hors transaction, un verrou ``xact`` serait aussitôt libéré)."""
    if not connection.in_atomic_block:
        raise transaction.TransactionManagementError(
            "Le verrou synchronisation / suppression exige une transaction."
        )
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [VERROU_SYNC_SUPPRESSION])


def essayer_verrouiller_sync_suppression() -> bool:
    """Prend le verrou sans attendre (KAN-28) : ``False`` s'il est déjà détenu par une autre
    session (synchronisation, purge ou droit de suppression en cours). Même exigence de
    transaction ; le verrou obtenu est libéré à la fin de la transaction en cours."""
    if not connection.in_atomic_block:
        raise transaction.TransactionManagementError(
            "Le verrou synchronisation / suppression exige une transaction."
        )
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [VERROU_SYNC_SUPPRESSION])
        return bool(cursor.fetchone()[0])


def verrou_detenu() -> bool:
    """Vrai si la session courante détient le verrou (tests et diagnostics)."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_locks
                WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted
                  AND ((classid::bigint << 32) | objid::bigint) = %s
            )
            """,
            [VERROU_SYNC_SUPPRESSION],
        )
        return cursor.fetchone()[0]

"""Lève les limitations de tentatives de connexion et de double authentification (KAN-19).

Ne supprime **que** les compteurs d'allauth (clés ``allauth:rl:…``), jamais le reste du
cache : par défaut le cache partage la base Redis de Celery, et ``cache.clear()`` (un
``FLUSHDB``) effacerait la file des tâches en attente.
"""

from django.core.cache import cache
from django.core.management.base import BaseCommand

from apps.accounts.management.operateur import (
    AIDE_ACTEUR,
    compte_admin_actif,
    contexte_execution,
)
from apps.audit.models import AuditAction
from apps.audit.services import log

MOTIF_COMPTEURS = "allauth:rl:*"


def supprimer_compteurs() -> int:
    """Supprime les compteurs de limitation ; renvoie le nombre de clés supprimées."""
    client_factory = getattr(cache, "_cache", None)
    if client_factory is not None and hasattr(client_factory, "get_client"):
        # RedisCache : SCAN sur le préfixe complet (KEY_PREFIX:version:clé), sans FLUSHDB.
        client = client_factory.get_client(write=True)
        motif = cache.make_key(MOTIF_COMPTEURS)
        cles = list(client.scan_iter(match=motif, count=500))
        if cles:
            client.delete(*cles)
        return len(cles)
    # LocMemCache (tests, développement sans Redis) : parcours des clés en mémoire.
    prefixe = cache.make_key("allauth:rl:")
    cles = [k for k in list(getattr(cache, "_cache", {})) if k.startswith(prefixe)]
    for cle in cles:
        cache._cache.pop(cle, None)
        cache._expire_info.pop(cle, None)
    return len(cles)


class Command(BaseCommand):
    help = "Lève les limitations de tentatives de connexion (compteurs allauth uniquement)."

    def add_arguments(self, parser):
        parser.add_argument("--acteur", required=True, help=AIDE_ACTEUR)
        parser.add_argument("--motif", required=True, help="Motif du déblocage.")

    def handle(self, *args, acteur, motif, **options):
        # Contrôlé avant toute suppression (KAN-18) : acteur = compte admin actif.
        compte = compte_admin_actif(acteur)
        nombre = supprimer_compteurs()
        log(
            AuditAction.UPDATE,
            actor=compte,
            actor_repr=f"commande debloquer_connexions ({compte.email})"[:255],
            object_repr="Limitation des tentatives de connexion",
            metadata={
                "operation": "debloquer_connexions",
                "compteurs": nombre,
                "motif": motif,
                **contexte_execution(),
            },
        )
        self.stdout.write(f"{nombre} compteur(s) de limitation supprimé(s).")

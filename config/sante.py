"""Endpoint de santé (KAN-23) : ``/sante/``, non authentifié.

Servi par un middleware placé en tête de ``MIDDLEWARE`` : la réponse est produite avant toute
validation de l'en-tête Host, toute redirection HTTPS, toute session, tout contrôle de
connexion et tout journal (connexions, consultations). Les sondes Docker (``127.0.0.1``) et
le reverse proxy l'interrogent donc sans connaître le nom de domaine.

Contenu volontairement minimal : « ok » (200) ou « indisponible » (503), sans détail sur la
dépendance en panne, sans version, sans nom d'hôte ni message d'erreur. La cause est écrite
dans les journaux du serveur (type d'exception seulement, jamais l'URL qui contient le mot de
passe).

Exposition : l'endpoint reste joignable depuis Internet (sonde de disponibilité externe, dont
les adresses ne sont pas connues à l'avance). Pour qu'il ne serve pas à charger la base ou
Redis, le résultat est **mis en cache 5 secondes par processus** (mémoire locale, jamais
Redis, qui fait partie de ce qui est contrôlé) : au plus un contrôle par processus gunicorn
toutes les 5 secondes, quel que soit le nombre de requêtes.
"""

import logging
import threading
import time

import redis
from django.conf import settings
from django.db import connections
from django.http import HttpResponse

logger = logging.getLogger("mafoa.sante")

CHEMIN = "/sante/"
DELAI_REDIS = 2  # secondes
DUREE_CACHE = 5.0  # secondes

_verrou = threading.Lock()
_cache: dict[str, float | bool] = {}  # {"instant": monotonic, "ok": bool}


def verifier_base() -> bool:
    try:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone() == (1,)
    except Exception as exc:  # toute panne vaut « indisponible »
        logger.error("Santé : base indisponible (%s)", type(exc).__name__)
        return False


def _urls_redis() -> list[str]:
    urls = [settings.CELERY_BROKER_URL, settings.REDIS_CACHE_URL]
    return list(dict.fromkeys(u for u in urls if u and u.startswith(("redis://", "rediss://"))))


def verifier_redis() -> bool:
    for url in _urls_redis():
        client = redis.Redis.from_url(
            url, socket_connect_timeout=DELAI_REDIS, socket_timeout=DELAI_REDIS
        )
        try:
            if not client.ping():
                return False
        except Exception as exc:
            logger.error("Santé : Redis indisponible (%s)", type(exc).__name__)
            return False
        finally:
            client.close()
    return True


def etat_sante() -> bool:
    """Base et Redis disponibles ; résultat réutilisé pendant DUREE_CACHE secondes."""
    with _verrou:
        maintenant = time.monotonic()
        if _cache and maintenant - _cache["instant"] < DUREE_CACHE:
            return bool(_cache["ok"])
        ok = verifier_base() and verifier_redis()
        _cache.update(instant=time.monotonic(), ok=ok)
        return ok


def vider_cache() -> None:
    with _verrou:
        _cache.clear()


def reponse_sante(method: str) -> HttpResponse:
    if method not in ("GET", "HEAD"):
        response = HttpResponse(status=405, content_type="text/plain; charset=utf-8")
        response["Allow"] = "GET, HEAD"
    elif etat_sante():
        response = HttpResponse("ok", content_type="text/plain; charset=utf-8")
    else:
        response = HttpResponse(
            "indisponible", status=503, content_type="text/plain; charset=utf-8"
        )
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class SanteMiddleware:
    """Répond à ``/sante/`` avant tout autre middleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info == CHEMIN:
            return reponse_sante(request.method)
        return self.get_response(request)

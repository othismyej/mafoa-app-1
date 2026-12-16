"""KAN-19 — Limitation des tentatives de connexion stockée dans le cache (Redis en dev/prod).

En test, le cache est un ``LocMemCache`` : on vérifie que les compteurs d'allauth y sont
écrits et qu'ils persistent d'une requête (et d'un client) à l'autre.
"""

import importlib

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.audit.models import AuditAction, JournalAudit

pytestmark = pytest.mark.django_db
PASSWORD = "Mot-de-passe-solide-42"
LIMITES = {
    "login_failed": "5/5m/ip,5/15m/key",
    "login": "20/m/ip",
    "reset_password": "5/h/ip,3/h/key",
}


@pytest.fixture
def limites(settings):
    settings.ACCOUNT_RATE_LIMITS = LIMITES
    cache.clear()
    yield
    cache.clear()


def _connexion(client, email, password):
    return client.post(reverse("account_login"), {"login": email, "password": password})


def _bloquee(response) -> bool:
    return response.status_code == 429 or (
        response.status_code == 200 and "Trop de tentatives" in response.content.decode()
    )


def test_ca1_cache_redis_en_dev_et_prod_locmem_en_test(settings):
    base = importlib.import_module("config.settings.base")
    assert base.CACHES["default"]["BACKEND"] == "django.core.cache.backends.redis.RedisCache"
    assert base.CACHES["default"]["LOCATION"].startswith("redis://")
    prod = importlib.import_module("config.settings.prod")
    assert prod.CACHES == base.CACHES
    assert settings.CACHES["default"]["BACKEND"] == (
        "django.core.cache.backends.locmem.LocMemCache"
    )


@pytest.mark.parametrize("valeur", ["", "  "])
def test_ca1_redis_cache_url_vide_retombe_sur_redis_url(monkeypatch, valeur):
    """``REDIS_CACHE_URL=`` (présent mais vide, comme dans .env.example) vaut REDIS_URL."""
    monkeypatch.setenv("REDIS_URL", "redis://redis-test:6379/3")
    monkeypatch.setenv("REDIS_CACHE_URL", valeur)
    base = importlib.reload(importlib.import_module("config.settings.base"))
    try:
        assert base.CACHES["default"]["LOCATION"] == "redis://redis-test:6379/3"
    finally:
        monkeypatch.undo()
        importlib.reload(base)


def test_ca2_limite_persiste_entre_requetes_et_clients(limites, direction_user):
    for _ in range(5):
        response = _connexion(Client(), direction_user.email, "faux")
        assert response.status_code == 200 and not _bloquee(response)
    # Les compteurs sont bien dans le cache par défaut (et non dans la session).
    assert any("login_failed" in str(k) for k in cache._cache), list(cache._cache)
    # Nouveau client (nouvelle session), bon mot de passe : toujours refusé.
    response = _connexion(Client(), direction_user.email, PASSWORD)
    assert _bloquee(response)
    # Les échecs restent journalisés (sans le mot de passe saisi).
    assert JournalAudit.objects.filter(action=AuditAction.LOGIN_FAILED).count() >= 5


def test_ca2_cache_vide_limite_levee(limites, direction_user):
    """Le compteur ne vit que dans le cache : le vider (redémarrage de Redis) lève la limite —
    preuve qu'aucun autre stockage n'est utilisé."""
    for _ in range(5):
        _connexion(Client(), direction_user.email, "faux")
    assert _bloquee(_connexion(Client(), direction_user.email, PASSWORD))
    cache.clear()
    response = _connexion(Client(), direction_user.email, PASSWORD)
    assert response.status_code == 302 and response.url == reverse("mfa_authenticate")


def test_ca3_codes_totp_errones_limites(limites, direction_user):
    from allauth.mfa.models import Authenticator
    from allauth.mfa.totp.internal.auth import (
        format_hotp_value,
        hotp_value,
        yield_hotp_counters_from_time,
    )
    from allauth.mfa.utils import decrypt

    client = Client()
    response = _connexion(client, direction_user.email, PASSWORD)
    assert response.url == reverse("mfa_authenticate")
    for _ in range(5):
        response = client.post(reverse("mfa_authenticate"), {"code": "000000"})
        assert response.status_code == 200
    secret = decrypt(Authenticator.objects.get(user=direction_user, type="totp").data["secret"])
    code = format_hotp_value(hotp_value(secret, next(yield_hotp_counters_from_time())))
    # Code valide, mais 6e essai : refusé.
    response = client.post(reverse("mfa_authenticate"), {"code": code})
    assert response.status_code == 200
    assert "_auth_user_id" not in client.session
    # Limite levée (cache vidé) : le même code valide est accepté — le refus venait bien du
    # compteur stocké dans le cache.
    cache.clear()
    response = client.post(reverse("mfa_authenticate"), {"code": code})
    assert response.status_code == 302
    assert "_auth_user_id" in client.session


def test_ca2_debloquer_connexions_ne_supprime_que_les_compteurs(
    limites, direction_user, admin_user
):
    """Le déblocage ne vide pas le cache entier (qui partage la base Redis de Celery)."""
    from django.core.management import call_command

    cache.set("autre:cle", "conservee")
    for _ in range(6):
        _connexion(Client(), direction_user.email, "mauvais")
    assert _bloquee(_connexion(Client(), direction_user.email, "mauvais"))
    call_command("debloquer_connexions", acteur="admin@example.com", motif="Test de déblocage")
    assert cache.get("autre:cle") == "conservee"
    assert not _bloquee(_connexion(Client(), direction_user.email, "mauvais"))
    entree = JournalAudit.objects.filter(metadata__operation="debloquer_connexions").get()
    assert entree.metadata["motif"] == "Test de déblocage"
    assert entree.metadata["compteurs"] > 0
    # KAN-18 : acteur = compte admin actif, contexte d'exécution tracé.
    assert entree.actor == admin_user
    assert entree.metadata["utilisateur_systeme"] and entree.metadata["machine"]


@pytest.mark.parametrize("acteur", ["direction@example.com", "inconnu@example.com", ""])
def test_debloquer_connexions_exige_un_admin_actif(limites, direction_user, acteur):
    """KAN-18 : --acteur doit être un compte administrateur actif ; rien n'est supprimé sinon."""
    from django.core.management import CommandError, call_command

    for _ in range(6):
        _connexion(Client(), direction_user.email, "mauvais")
    with pytest.raises(CommandError, match="administrateur actif"):
        call_command("debloquer_connexions", acteur=acteur, motif="Test")
    assert _bloquee(_connexion(Client(), direction_user.email, "mauvais"))
    assert not JournalAudit.objects.filter(metadata__operation="debloquer_connexions").exists()


def test_ca1_cache_redis_delais_courts():
    base = importlib.import_module("config.settings.base")
    assert base.CACHES["default"]["OPTIONS"]["socket_connect_timeout"] <= 5
    assert base.CACHES["default"]["OPTIONS"]["socket_timeout"] <= 5

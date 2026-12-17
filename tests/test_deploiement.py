"""KAN-23 — Déploiement : endpoint de santé, réglages de production, journaux JSON."""

import importlib
import json
import logging
import os
import subprocess
import sys

import pytest
import redis
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import Client

from apps.audit.models import JournalAudit
from config import sante
from config.journalisation import FiltreDonneesPersonnelles, JsonFormatter

MOT_DE_PASSE_REDIS = "mot-de-passe-redis-factice"


class _RedisOk:
    def ping(self):
        return True

    def close(self):
        pass


class _RedisEnPanne(_RedisOk):
    def ping(self):
        raise redis.ConnectionError(f"Error connecting to redis://:{MOT_DE_PASSE_REDIS}@redis:6379")


@pytest.fixture(autouse=True)
def _cache_sante_vide():
    sante.vider_cache()
    yield
    sante.vider_cache()


@pytest.fixture
def redis_ok(monkeypatch):
    monkeypatch.setattr(sante.redis.Redis, "from_url", lambda *a, **k: _RedisOk())


@pytest.fixture
def redis_en_panne(monkeypatch):
    monkeypatch.setattr(sante.redis.Redis, "from_url", lambda *a, **k: _RedisEnPanne())


# --- Endpoint de santé -------------------------------------------------------


@pytest.mark.django_db
def test_sante_ok_sans_authentification(client, redis_ok):
    response = client.get("/sante/")
    assert response.status_code == 200
    assert response.content == b"ok"
    assert response["Content-Type"].startswith("text/plain")
    assert response["Cache-Control"] == "no-store"
    # Ni session, ni redirection vers la connexion, ni cookie CSRF.
    assert not response.cookies
    assert "Location" not in response


@pytest.mark.django_db
def test_sante_head(client, redis_ok):
    response = client.head("/sante/")
    assert response.status_code == 200


@pytest.mark.django_db
def test_sante_controle_reellement_la_base(redis_ok):
    assert sante.verifier_base() is True


@pytest.mark.django_db
def test_sante_503_si_base_indisponible(client, redis_ok, monkeypatch, caplog):
    class _Curseur:
        def __enter__(self):
            raise RuntimeError("connexion à postgres://mafoa:secret@db refusée")

        def __exit__(self, *exc):
            return False

    class _Connexion:
        def cursor(self):
            return _Curseur()

    monkeypatch.setattr(sante, "connections", {"default": _Connexion()})
    with caplog.at_level(logging.ERROR, logger="mafoa.sante"):
        response = client.get("/sante/")
    assert response.status_code == 503
    assert response.content == b"indisponible"
    # Le journal donne le type d'erreur, jamais le message (qui peut contenir l'URL).
    assert "RuntimeError" in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.django_db
def test_sante_503_si_redis_indisponible_sans_fuite(client, redis_en_panne, caplog):
    with caplog.at_level(logging.ERROR, logger="mafoa.sante"):
        response = client.get("/sante/")
    assert response.status_code == 503
    assert response.content == b"indisponible"
    assert MOT_DE_PASSE_REDIS not in response.content.decode()
    assert MOT_DE_PASSE_REDIS not in caplog.text
    assert "ConnectionError" in caplog.text


@pytest.mark.django_db
def test_sante_controle_broker_et_cache_distincts(monkeypatch, settings):
    settings.CELERY_BROKER_URL = "redis://:a@redis:6379/0"
    settings.REDIS_CACHE_URL = "redis://:a@redis:6379/1"
    vues = []

    def from_url(url, **kwargs):
        vues.append(url)
        return _RedisOk()

    monkeypatch.setattr(sante.redis.Redis, "from_url", from_url)
    assert sante.verifier_redis() is True
    assert vues == ["redis://:a@redis:6379/0", "redis://:a@redis:6379/1"]


@pytest.mark.django_db
def test_sante_refuse_les_autres_methodes(client, redis_ok):
    response = client.post("/sante/")
    assert response.status_code == 405
    assert response["Allow"] == "GET, HEAD"


@pytest.mark.django_db
def test_sante_repond_sans_nom_de_domaine_ni_https(redis_ok, settings):
    """Sonde Docker : Host 127.0.0.1 (hors ALLOWED_HOSTS), HTTP simple, SSL_REDIRECT actif."""
    settings.SECURE_SSL_REDIRECT = True
    settings.ALLOWED_HOSTS = ["mafoa-ai.example.com"]
    response = Client().get("/sante/", HTTP_HOST="127.0.0.1:8000")
    assert response.status_code == 200
    assert response.content == b"ok"


@pytest.mark.django_db
def test_sante_hors_journal(client, redis_ok, direction_user):
    client.force_login(direction_user)
    avant = JournalAudit.objects.count()
    client.get("/sante/")
    client.get("/sante/")
    assert JournalAudit.objects.count() == avant


@pytest.mark.django_db
def test_sante_resultat_en_cache_5_secondes(client, monkeypatch):
    """Rafale de requêtes : un seul contrôle base + Redis par fenêtre de 5 s et par processus."""
    appels = []
    monkeypatch.setattr(sante, "verifier_base", lambda: appels.append("base") or True)
    monkeypatch.setattr(sante, "verifier_redis", lambda: appels.append("redis") or True)
    horloge = [1000.0]
    monkeypatch.setattr(sante.time, "monotonic", lambda: horloge[0])
    for _ in range(20):
        assert client.get("/sante/").status_code == 200
    assert appels == ["base", "redis"]
    horloge[0] += sante.DUREE_CACHE + 0.1
    client.get("/sante/")
    assert appels == ["base", "redis", "base", "redis"]


@pytest.mark.django_db
def test_sante_panne_aussi_mise_en_cache(client, monkeypatch):
    monkeypatch.setattr(sante, "verifier_base", lambda: False)
    assert client.get("/sante/").status_code == 503
    monkeypatch.setattr(sante, "verifier_base", lambda: True)
    monkeypatch.setattr(sante, "verifier_redis", lambda: True)
    assert client.get("/sante/").status_code == 503  # encore dans la fenêtre de 5 s
    sante.vider_cache()
    assert client.get("/sante/").status_code == 200


def test_sante_middleware_en_tete():
    assert settings.MIDDLEWARE[0] == "config.sante.SanteMiddleware"


# --- Réglages de production --------------------------------------------------

ENV_PROD_FACTICE = {
    "DJANGO_SETTINGS_MODULE": "config.settings.prod",
    "DJANGO_SECRET_KEY": "factice-" + "x" * 60,
    "DJANGO_ALLOWED_HOSTS": "mafoa-ai.example.com",
    "DJANGO_CSRF_TRUSTED_ORIGINS": "https://mafoa-ai.example.com",
    "DATABASE_URL": "postgres://mafoa:factice@db:5432/mafoa",
    "REDIS_URL": "redis://:factice@redis:6379/0",
    "MFA_ENCRYPTION_KEY": "ZmFjdGljZS1mYWN0aWNlLWZhY3RpY2UtZmFjdGljZTA=",
    # KAN-22 : clé HMAC des exclusions (factice, 32 octets et plus).
    "CONSERVATION_EXCLUSION_CLE": "factice-exclusion-" + "y" * 40,
}


def test_check_deploy_sans_avertissement():
    """``manage.py check --deploy`` en production : aucun avertissement (variables factices)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "REDIS_"))}
    env.update(ENV_PROD_FACTICE)
    resultat = subprocess.run(  # noqa: S603
        [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert resultat.returncode == 0, resultat.stdout + resultat.stderr
    assert "no issues" in resultat.stdout


def test_check_deploy_refuse_une_base_nommee_test():
    """KAN-22 : une base de production nommée ``test_*`` est refusée (conformite.E011)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "REDIS_"))}
    env.update(ENV_PROD_FACTICE)
    env["DATABASE_URL"] = "postgres://mafoa:factice@db:5432/test_mafoa"
    resultat = subprocess.run(  # noqa: S603
        [sys.executable, "manage.py", "check", "--deploy"],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert resultat.returncode != 0
    assert "conformite.E011" in resultat.stdout + resultat.stderr


@pytest.fixture
def recharger_prod(monkeypatch):
    base = importlib.import_module("config.settings.base")
    prod = importlib.import_module("config.settings.prod")

    def recharger(**variables):
        for nom, valeur in variables.items():
            monkeypatch.setenv(nom, valeur)
        importlib.reload(base)
        return importlib.reload(prod)

    yield recharger
    monkeypatch.undo()
    importlib.reload(base)
    importlib.reload(prod)


def test_prod_reglages_https_et_cookies(recharger_prod):
    prod = recharger_prod()
    assert prod.DEBUG is False
    assert prod.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
    assert prod.SECURE_SSL_REDIRECT is True
    assert prod.SECURE_HSTS_SECONDS >= 31536000
    assert prod.SESSION_COOKIE_SECURE and prod.CSRF_COOKIE_SECURE and prod.LANGUAGE_COOKIE_SECURE
    assert prod.SESSION_COOKIE_NAME.startswith("__Host-")
    assert prod.CSRF_COOKIE_NAME.startswith("__Host-")
    assert prod.SESSION_COOKIE_HTTPONLY and prod.CSRF_COOKIE_HTTPONLY
    assert prod.MFA_REQUIRED is True
    assert prod.CELERY_WORKER_HIJACK_ROOT_LOGGER is False


def test_prod_ne_modifie_pas_databases_de_base(recharger_prod):
    prod = recharger_prod()
    base = importlib.import_module("config.settings.base")
    assert prod.DATABASES["default"]["CONN_HEALTH_CHECKS"] is True
    assert "CONN_HEALTH_CHECKS" not in base.DATABASES["default"]


@pytest.mark.parametrize("hotes", ["", "*", "mafoa-ai.example.com,*"])
def test_prod_exige_allowed_hosts_explicites(recharger_prod, hotes):
    with pytest.raises(ImproperlyConfigured, match="DJANGO_ALLOWED_HOSTS"):
        recharger_prod(DJANGO_ALLOWED_HOSTS=hotes)


def test_prod_refuse_origine_csrf_en_http(recharger_prod):
    with pytest.raises(ImproperlyConfigured, match="https://"):
        recharger_prod(DJANGO_CSRF_TRUSTED_ORIGINS="http://mafoa-ai.example.com")


@pytest.mark.parametrize(
    "variables",
    [
        {"REDIS_URL": "redis://redis:6379/0"},
        {"REDIS_URL": "redis://:ok@redis:6379/0", "REDIS_CACHE_URL": "redis://redis:6379/1"},
    ],
)
def test_prod_exige_un_mot_de_passe_redis(recharger_prod, variables):
    with pytest.raises(ImproperlyConfigured, match="mot de passe obligatoire"):
        recharger_prod(**variables)


def test_prod_journaux_json(recharger_prod):
    prod = recharger_prod()
    handler = prod.LOGGING["handlers"]["console"]
    assert handler["formatter"] == "json"
    assert handler["filters"] == ["donnees_personnelles"]
    assert prod.LOGGING["filters"]["donnees_personnelles"]["()"] == (
        "config.journalisation.FiltreDonneesPersonnelles"
    )
    assert prod.LOGGING["loggers"]["celery.app.trace"]["level"] == "WARNING"
    assert prod.LOGGING["loggers"]["django.db.backends"]["level"] == "INFO"
    assert prod.CELERY_RESULT_EXPIRES == 3600


# --- Journaux JSON -----------------------------------------------------------


def test_formatter_json_sans_message_d_exception():
    try:
        raise ValueError("candidat@example.com déjà présent")
    except ValueError:
        record = logging.LogRecord(
            "apps.test",
            logging.ERROR,
            __file__,
            1,
            "Candidature #%s : erreur",
            (42,),
            sys.exc_info(),
        )
    ligne = JsonFormatter().format(record)
    donnees = json.loads(ligne)
    assert donnees["message"] == "Candidature #42 : erreur"
    assert donnees["level"] == "ERROR"
    assert donnees["exc_type"] == "builtins.ValueError"
    assert donnees["stack"] and "test_deploiement.py" in donnees["stack"][0]
    assert "candidat@example.com" not in ligne
    assert "\n" not in ligne


EMAIL_CANDIDAT = "candidat.fictif@example.com"


@pytest.fixture
def sortie_journal():
    """Handler de production (filtre + JSON) branché sur les journaux celery et django.db."""
    import io

    flux = io.StringIO()
    handler = logging.StreamHandler(flux)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(FiltreDonneesPersonnelles())
    loggers = [logging.getLogger(n) for n in ("celery.app.trace", "django.db.backends")]
    niveaux = [lg.level for lg in loggers]
    for lg in loggers:
        lg.addHandler(handler)
        lg.setLevel(logging.DEBUG)
    yield flux
    for lg, niveau in zip(loggers, niveaux, strict=True):
        lg.removeHandler(handler)
        lg.setLevel(niveau)


def test_echec_de_tache_celery_sans_texte_de_l_exception(sortie_journal):
    """Une tâche qui échoue avec un e-mail dans son exception : seul le type est journalisé."""
    from celery import shared_task

    @shared_task(name="tests.kan23_tache_en_echec")
    def tache_en_echec(adresse):
        raise ValueError(f"Adresse déjà utilisée : {adresse}")

    resultat = tache_en_echec.apply(args=(EMAIL_CANDIDAT,))
    assert resultat.failed()
    sortie = sortie_journal.getvalue()
    lignes = [json.loads(ligne) for ligne in sortie.splitlines()]
    echecs = [ligne for ligne in lignes if "raised unexpected" in ligne["message"]]
    assert echecs, sortie
    assert echecs[0]["message"].endswith(": ValueError")
    assert echecs[0]["exc_type"] == "builtins.ValueError"
    assert EMAIL_CANDIDAT not in sortie
    assert "candidat.fictif" not in sortie


def test_filtre_celery_exception_sans_exc_info_et_arguments(sortie_journal):
    logger = logging.getLogger("celery.app.trace")
    logger.error(
        "Task %(name)s[%(id)s] retry: %(exc)s args=%(args)s",
        {"name": "t", "id": "1", "exc": f"KeyError('{EMAIL_CANDIDAT}')", "args": EMAIL_CANDIDAT},
    )
    logger.error("Erreur %s", ValueError(EMAIL_CANDIDAT))
    sortie = sortie_journal.getvalue()
    assert EMAIL_CANDIDAT not in sortie
    assert "retry: KeyError args=<masqué>" in sortie
    assert "Erreur ValueError" in sortie


def test_filtre_django_db_sans_sql_ni_parametres(sortie_journal):
    logging.getLogger("django.db.backends").debug(
        "(%.3f) %s; args=%s; alias=%s",
        0.001,
        "SELECT * FROM recruitment_candidat WHERE email = %s",
        (EMAIL_CANDIDAT,),
        "default",
        extra={"sql": "SELECT …", "params": (EMAIL_CANDIDAT,), "duration": 0.001},
    )
    sortie = sortie_journal.getvalue()
    assert EMAIL_CANDIDAT not in sortie
    assert "recruitment_candidat" not in sortie
    assert "<masqué>" in sortie

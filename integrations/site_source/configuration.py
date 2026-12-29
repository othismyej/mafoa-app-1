"""Configuration de l'alias ``site`` (KAN-26) : base du site, en lecture seule.

Code pur, sans import de Django : appelé depuis ``config/settings/base.py`` (``DATABASES["site"]``
n'est déclaré que si ``SITE_DATABASE_URL`` est défini) et par les tests (base simulée).
"""

from __future__ import annotations

import environ

#: Options de session imposées par l'application, en plus des droits du rôle (seconde
#: barrière) : transactions en lecture seule par défaut, délai maximal d'une requête.
OPTIONS_SESSION = "-c default_transaction_read_only=on -c statement_timeout=60s"


def configuration_base_site(url: str) -> dict:
    """Réglages Django de l'alias ``site`` depuis une URL ``postgres://…``.

    - ``OPTIONS["options"]`` : ``default_transaction_read_only=on`` (et ``statement_timeout``),
      ajoutés à d'éventuelles options de l'URL ;
    - ``ATOMIC_REQUESTS = False`` : jamais de transaction de requête sur la base du site (la garde
      ``router.refuser_hors_lecture`` refuse ``SAVEPOINT``) ;
    - ``CONN_MAX_AGE = 0`` : une connexion par tâche, jamais conservée ;
    - ``TEST["MIGRATE"] = False`` : jamais de migration, même en test.
    """
    config = environ.Env.db_url_config(url)
    if config.get("ENGINE") != "django.db.backends.postgresql":
        raise ValueError("SITE_DATABASE_URL : seule une base PostgreSQL est prise en charge.")
    options = dict(config.get("OPTIONS") or {})
    existantes = str(options.get("options") or "").strip()
    options["options"] = f"{existantes} {OPTIONS_SESSION}".strip()
    options.setdefault("connect_timeout", 5)
    config.update(
        {
            "OPTIONS": options,
            "ATOMIC_REQUESTS": False,
            "AUTOCOMMIT": True,
            "CONN_MAX_AGE": 0,
            "CONN_HEALTH_CHECKS": False,
            "TEST": {"MIGRATE": False},
        }
    )
    return config


def lecture_seule_imposee(config: dict) -> bool:
    """Vrai si les réglages d'un alias imposent la lecture seule à la session et excluent les
    transactions de requête (contrôle système ``site_source.E006``)."""
    options = str((config.get("OPTIONS") or {}).get("options") or "")
    return "default_transaction_read_only=on" in options.replace(" ", "") and not config.get(
        "ATOMIC_REQUESTS", False
    )

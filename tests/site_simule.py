"""Base du site simulée pour les tests (KAN-26) : bases PostgreSQL jetables, rôle en lecture seule.

- ``base_site_modele`` (session) : base ``test_site_simule_<pid>_modele`` créée par les trois
  scripts de ``integrations/site_source/simulation`` et rôle ``mafoa_lecture_t<pid>`` (mot de
  passe aléatoire) ; supprimés en fin de session ;
- ``base_site`` (session) : copie en lecture pour les tests qui ne modifient rien ;
- ``base_site_modifiable`` (test) : copie fraîche, modifiable en administrateur
  (``simulation.executer``), supprimée après le test ;
- ``alias_site(base)`` : déclare l'alias ``site`` (``configuration_base_site``) le temps d'un
  bloc, comme le ferait ``SITE_DATABASE_URL``, puis le retire.

L'utilisateur de la base de test (``DATABASES["default"]``) doit avoir ``CREATEDB`` et
``CREATEROLE`` (superutilisateur en local ; rôle de la CI : voir ``.github/workflows/ci.yml``).
"""

from __future__ import annotations

import os
from contextlib import contextmanager

import pytest

from integrations.site_source import simulation
from integrations.site_source.configuration import configuration_base_site
from integrations.site_source.router import SITE_ALIAS

SUFFIXE = str(os.getpid())


def admin() -> dict:
    from django.conf import settings

    return dict(settings.DATABASES["default"])


@contextmanager
def alias_site(
    base: simulation.BaseSimulee | None = None, *, url: str | None = None, alias=SITE_ALIAS
):
    from django.conf import settings
    from django.db import connections

    config = configuration_base_site(url or base.url())
    complet = connections.configure_settings({"default": admin(), alias: config})[alias]
    settings.DATABASES[alias] = complet
    if connections.settings is not settings.DATABASES:
        connections.settings[alias] = complet
    try:
        yield complet
    finally:
        try:
            connections[alias].close()
            del connections[alias]
        except AttributeError:
            pass
        settings.DATABASES.pop(alias, None)
        connections.settings.pop(alias, None)


@pytest.fixture(scope="session")
def base_site_modele():
    nom = f"test_site_simule_{SUFFIXE}_modele"
    role = f"mafoa_lecture_t{SUFFIXE}"
    base = simulation.creer(admin(), nom, role=role)
    yield base
    simulation.supprimer(admin(), nom, role=role)


@pytest.fixture(scope="session")
def base_site(base_site_modele):
    base = simulation.copier(admin(), base_site_modele, f"test_site_simule_{SUFFIXE}")
    yield base
    simulation.supprimer(admin(), base.nom)


@pytest.fixture
def base_site_modifiable(base_site_modele):
    base = simulation.copier(admin(), base_site_modele, f"test_site_simule_{SUFFIXE}_m")
    yield base
    simulation.supprimer(admin(), base.nom)


class LecteurFictif:
    """Lecteur de pièces en mémoire (contenu déterministe par clé), sans réseau."""

    def __init__(self):
        self.lectures: list[str] = []

    def lire(self, cle, *, max_bytes=None, timeout=None, sha256_attendu=None):
        self.lectures.append(cle)
        return b"%PDF-1.4\n% piece fictive\n" + cle.encode()


@contextmanager
def connexion_site(base: simulation.BaseSimulee | None = None, *, url: str | None = None):
    """Connexion Django ``site`` construite hors de ``DATABASES`` (mêmes réglages que
    ``SITE_DATABASE_URL`` : ``configuration_base_site``). Utilisable dans un test ``db`` :
    Django n'autorise une seconde base dans un ``TestCase`` que si elle n'est pas déclarée
    (sinon il l'envelopperait dans une transaction et un ``SAVEPOINT``, refusés par la garde).
    La garde ``refuser_hors_lecture`` est installée par le signal ``connection_created``."""
    from django.db import connections
    from django.db.utils import load_backend

    config = configuration_base_site(url or base.url())
    complet = connections.configure_settings({"default": admin(), SITE_ALIAS: config})[SITE_ALIAS]
    connexion = load_backend(complet["ENGINE"]).DatabaseWrapper(complet, SITE_ALIAS)
    try:
        yield connexion
    finally:
        connexion.close()


@pytest.fixture
def source_base_simulee(db, base_site):
    """``DatabaseSource`` branchée sur la base simulée, lue par le rôle en lecture seule."""
    from integrations.site_source.database_source import DatabaseSource

    with connexion_site(base_site) as connexion:
        yield DatabaseSource(connexion=connexion, lecteur=LecteurFictif())

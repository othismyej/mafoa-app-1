"""Contrôles système de la conformité (KAN-22 / KAN-31)."""

from __future__ import annotations

from django.conf import settings
from django.core import checks

#: Paramètres de durée, en jours, et leur minimum.
DUREES = {
    "CONSERVATION_CANDIDATS_JOURS": 1,
    "CONSERVATION_AUDIT_PII_JOURS": 1,
    "DELAI_RECOURS_JOURS": 0,
}


@checks.register(checks.Tags.compatibility)
def check_durees_conservation(app_configs=None, **kwargs) -> list[checks.CheckMessage]:
    """Une durée nulle ou négative purgerait tout dès la réception : refus au démarrage."""
    erreurs = []
    for i, (nom, minimum) in enumerate(DUREES.items(), start=1):
        valeur = getattr(settings, nom, None)
        if isinstance(valeur, bool) or not isinstance(valeur, int) or valeur < minimum:
            erreurs.append(
                checks.Error(
                    f"{nom} doit être un nombre entier de jours supérieur ou égal à {minimum} "
                    f"(valeur : {valeur!r}).",
                    hint=f"Corriger la variable d'environnement {nom}.",
                    id=f"conformite.E00{i}",
                )
            )
    return erreurs


MESSAGE_VARIABLE = (
    "La variable PostgreSQL mafoa.audit_anonymisation est imposée hors de la procédure "
    "d'anonymisation ({sources}) : elle ne doit être posée que localement, dans la transaction "
    "de apps.audit.anonymisation."
)


@checks.register(checks.Tags.database)
def check_variable_anonymisation(app_configs=None, databases=None, **kwargs):
    """KAN-31 : refuse ``mafoa.audit_anonymisation`` posée au niveau session, rôle ou base
    (``manage.py check --database default``, ``migrate``)."""
    from django.db import connections

    from apps.audit.anonymisation import sources_variable_active

    erreurs = []
    for alias in databases or []:
        connexion = connections[alias]
        if connexion.vendor != "postgresql" or alias != "default":
            continue
        with connexion.cursor() as cursor:
            sources = sources_variable_active(cursor)
        if sources:
            erreurs.append(
                checks.Error(
                    MESSAGE_VARIABLE.format(sources=", ".join(sources)),
                    hint="ALTER ROLE / ALTER DATABASE ... RESET mafoa.audit_anonymisation ; "
                    "retirer la variable de postgresql.conf et de PGOPTIONS.",
                    id="conformite.E010",
                )
            )
    return erreurs


def refuser_variable_a_la_connexion(sender, connection, **kwargs) -> None:
    """KAN-31 : à chaque nouvelle connexion, refus si la variable arrive déjà à ``on`` (rôle,
    base, ``postgresql.conf``, ``PGOPTIONS``) : l'application ne démarre pas ainsi."""
    if getattr(connection, "vendor", None) != "postgresql" or connection.alias != "default":
        return
    from django.core.exceptions import ImproperlyConfigured

    from apps.audit.anonymisation import VARIABLE_SESSION

    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting(%s, true)", [VARIABLE_SESSION])
        valeur = (cursor.fetchone()[0] or "").strip().lower()
    if valeur == "on":
        raise ImproperlyConfigured(MESSAGE_VARIABLE.format(sources="session à la connexion"))


@checks.register(checks.Tags.compatibility)
def check_base_de_production(app_configs=None, **kwargs):
    """En production, refuse une base dont le nom commence par ``test_`` : le trigger du
    journal d'audit y autorise ``TRUNCATE`` (vidage des bases de test Django). Lit la
    configuration seulement : exécuté à chaque démarrage, sans connexion."""
    if not getattr(settings, "MAFOA_PRODUCTION", False):
        return []
    return erreurs_bases_de_test(settings.DATABASES)


def erreurs_bases_de_test(bases: dict) -> list[checks.CheckMessage]:
    erreurs = []
    for alias, config in bases.items():
        nom = str(config.get("NAME") or "")
        if nom.startswith("test_"):
            erreurs.append(
                checks.Error(
                    f"Base « {alias} » ({nom}) : un nom commençant par test_ est interdit en "
                    "production (le journal d'audit y accepterait TRUNCATE).",
                    hint="Renommer la base de production.",
                    id="conformite.E011",
                )
            )
    return erreurs

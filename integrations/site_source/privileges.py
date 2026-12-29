"""Vérification des privilèges de l'accès à la base du site (KAN-26, contrat §4).

À exécuter à l'ouverture de l'accès, puis après toute évolution du schéma du site
(``manage.py verifier_acces_site``). Tout écart bloque : la commande échoue et la
synchronisation ne doit pas être activée.

Contrôles : session et rôle en lecture seule, attributs du rôle, droits sur la base et les
schémas, appartenance à d'autres rôles, objets lisibles hors de ``mafoa_ro``, **tentatives
d'écriture refusées par les droits eux-mêmes** (y compris après ``SET TRANSACTION READ WRITE`` :
la lecture seule par défaut se contourne, pas les droits), vues et colonnes attendues présentes,
aucune colonne interdite exposée, configuration de l'alias.

Les tentatives d'écriture sont faites sur la connexion brute (la garde
``router.refuser_hors_lecture`` les refuserait avant la base, ce qui ne prouverait rien), dans
une transaction **toujours annulée** : même si une tentative réussissait, rien ne resterait.
"""

from __future__ import annotations

from dataclasses import dataclass

from .configuration import lecture_seule_imposee
from .database_source import COLONNES_INTERDITES, COLONNES_LUES
from .router import SITE_ALIAS


@dataclass(frozen=True)
class Controle:
    code: str
    libelle: str
    ok: bool
    detail: str = ""


def _lignes(cursor, sql: str) -> list[tuple]:
    cursor.execute(sql)
    return list(cursor.fetchall())


#: Tentatives d'écriture, chacune dans une transaction annulée ; toutes doivent échouer.
TENTATIVES_ECRITURE = (
    ("ecriture_temporaire", "CREATE TEMP TABLE mafoa_verif (x int)", False),
    ("ecriture_temporaire_rw", "CREATE TEMP TABLE mafoa_verif (x int)", True),
    ("ecriture_mafoa_ro_rw", "CREATE TABLE mafoa_ro.mafoa_verif (x int)", True),
    ("ecriture_public_rw", "CREATE TABLE public.mafoa_verif (x int)", True),
)


def _tentative(raw, sql: str, lecture_ecriture: bool) -> tuple[bool, str]:
    """``(refusée, motif)`` : vrai si PostgreSQL a refusé l'écriture."""
    import psycopg

    try:
        with raw.transaction(force_rollback=True), raw.cursor() as cursor:
            if lecture_ecriture:
                cursor.execute("SET TRANSACTION READ WRITE")
            cursor.execute(sql)
    except psycopg.Error as exc:
        return True, type(exc).__name__
    return False, "écriture acceptée (annulée)"


def verifier_privileges(alias: str = SITE_ALIAS) -> list[Controle]:
    """Liste des contrôles, dans l'ordre ; ``ok`` faux = écart bloquant."""
    from django.conf import settings
    from django.db import connections

    controles: list[Controle] = []

    def ajouter(code: str, libelle: str, ok: bool, detail: str = "") -> None:
        controles.append(Controle(code, libelle, bool(ok), detail))

    config = settings.DATABASES.get(alias)
    if config is None:
        ajouter("configuration", "Alias de la base du site déclaré", False, "SITE_DATABASE_URL")
        return controles
    ajouter(
        "configuration",
        "Alias : session en lecture seule imposée, pas de transaction de requête",
        lecture_seule_imposee(config),
    )
    connexion = connections[alias]
    with connexion.cursor() as cursor:
        (session,) = _lignes(cursor, "SELECT current_setting('transaction_read_only')")[0]
        ajouter("session_lecture_seule", "Transaction en lecture seule", session == "on", session)
        attributs = _lignes(
            cursor,
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, "
            "COALESCE(array_to_string(rolconfig, ','), '') "
            "FROM pg_catalog.pg_roles WHERE rolname = current_user",
        )
        if not attributs:
            ajouter("role", "Rôle de connexion trouvé", False)
            return controles
        *drapeaux, reglages = attributs[0]
        ajouter(
            "role_lecture_seule",
            "Rôle configuré en lecture seule (ALTER ROLE … SET default_transaction_read_only)",
            "default_transaction_read_only=on" in reglages,
            reglages,
        )
        noms = ("superuser", "createdb", "createrole", "replication", "bypassrls")
        actifs = [n for n, v in zip(noms, drapeaux, strict=True) if v]
        ajouter(
            "attributs_role",
            "Rôle sans attribut d'administration",
            not actifs,
            ", ".join(actifs),
        )
        droits = _lignes(
            cursor,
            "SELECT has_database_privilege(current_database(), 'CREATE'), "
            "has_database_privilege(current_database(), 'TEMPORARY'), "
            "has_schema_privilege('public', 'CREATE'), "
            "has_schema_privilege('mafoa_ro', 'CREATE'), "
            "has_schema_privilege('mafoa_ro', 'USAGE')",
        )[0]
        noms = ("CREATE sur la base", "TEMPORARY", "CREATE sur public", "CREATE sur mafoa_ro")
        accordes = [n for n, v in zip(noms, droits[:4], strict=True) if v]
        ajouter("droits_creation", "Aucun droit de création", not accordes, ", ".join(accordes))
        ajouter("usage_mafoa_ro", "USAGE sur le schéma mafoa_ro", droits[4])
        membres = _lignes(
            cursor,
            "SELECT r.rolname FROM pg_catalog.pg_auth_members m "
            "JOIN pg_catalog.pg_roles r ON r.oid = m.roleid "
            "WHERE m.member = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user)",
        )
        ajouter(
            "appartenance",
            "Aucune appartenance à un autre rôle",
            not membres,
            ", ".join(m[0] for m in membres),
        )
        hors = _lignes(
            cursor,
            "SELECT n.nspname, c.relname, p.privilege "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), "
            "('REFERENCES'), ('TRIGGER')) AS p(privilege) "
            "WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f') "
            "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
            "AND has_table_privilege(current_user, c.oid, p.privilege) "
            "AND NOT (n.nspname = 'mafoa_ro' AND p.privilege = 'SELECT') "
            "ORDER BY 1, 2, 3",
        )
        ajouter(
            "objets_hors_mafoa_ro",
            "Aucun droit hors de SELECT sur mafoa_ro",
            not hors,
            ", ".join(f"{s}.{t} ({d})" for s, t, d in hors[:20]),
        )
        colonnes: dict[str, set[str]] = {}
        for vue, colonne in _lignes(
            cursor,
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'mafoa_ro'",
        ):
            colonnes.setdefault(vue, set()).add(colonne)
    manquantes = []
    for vue, attendues in COLONNES_LUES.items():
        if vue not in colonnes:
            manquantes.append(f"{vue} (vue absente)")
            continue
        absentes = sorted(set(attendues) - colonnes[vue])
        if absentes:
            manquantes.append(f"{vue} : {', '.join(absentes)}")
    ajouter(
        "vues_attendues", "Vues et colonnes lues présentes", not manquantes, "; ".join(manquantes)
    )
    exposees = sorted(
        f"{vue}.{c}" for vue, cols in colonnes.items() for c in cols & COLONNES_INTERDITES
    )
    ajouter(
        "colonnes_interdites",
        "Aucune colonne sensible exposée (civilité, adresse, région, photo…)",
        not exposees,
        ", ".join(exposees),
    )
    connexion.ensure_connection()
    raw = connexion.connection
    for code, sql, rw in TENTATIVES_ECRITURE:
        refusee, motif = _tentative(raw, sql, rw)
        libelle = "Écriture refusée par la base" + (
            " (après SET TRANSACTION READ WRITE)" if rw else ""
        )
        ajouter(code, libelle, refusee, motif)
    return controles

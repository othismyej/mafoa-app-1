"""Vérification des privilèges de l'accès à la base du site (KAN-26, contrat §4).

À exécuter à l'ouverture de l'accès, puis après toute évolution du schéma du site
(``manage.py verifier_acces_site``). Tout écart bloque : la commande échoue et la
synchronisation ne doit pas être activée.

Contrôles : configuration de l'alias, schéma ``mafoa_ro`` présent, session et rôle en lecture
seule, attributs du rôle, droits sur la base et les schémas, appartenance à d'autres rôles,
droits hors de ``SELECT`` sur ``mafoa_ro`` (sur les tables **et sur les colonnes**, droits par
colonne compris), séquences utilisables, fonctions ``SECURITY DEFINER`` exécutables hors des
schémas système, vues et colonnes exactement celles lues, aucune colonne interdite, clés des
snapshots dans la liste blanche (échantillon), et **tentatives d'écriture refusées par les droits
eux-mêmes** (y compris après ``SET TRANSACTION READ WRITE`` : la lecture seule par défaut se
contourne, pas les droits).

Les tentatives d'écriture sont faites sur la connexion brute (la garde
``router.refuser_hors_lecture`` les refuserait avant la base, ce qui ne prouverait rien), dans
une transaction **toujours annulée** : même si une tentative réussissait, rien ne resterait.
"""

from __future__ import annotations

from dataclasses import dataclass

from .configuration import lecture_seule_imposee
from .database_source import (
    COLONNES_INTERDITES,
    COLONNES_LUES,
    VUES_SECURITY_BARRIER,
    cles_hors_liste_blanche,
)
from .router import SITE_ALIAS


@dataclass(frozen=True)
class Controle:
    code: str
    libelle: str
    ok: bool
    detail: str = ""


def _lignes(cursor, sql: str, params=None) -> list[tuple]:
    cursor.execute(sql, params)
    return list(cursor.fetchall())


#: Taille de l'échantillon de snapshots lu par vue (les plus récents).
ECHANTILLON_SNAPSHOTS = 500
#: Vues dont le ``profile_snapshot`` est contrôlé (liste blanche ``CLES_SNAPSHOT``).
VUES_SNAPSHOT = (
    ("candidatures_concours", "updated_at"),
    ("candidatures_offres", "applied_at"),
)
#: Nombre maximal d'éléments cités dans le détail d'un écart (jamais de valeur, que des noms).
MAX_DETAIL = 20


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


def verifier_privileges(alias: str = SITE_ALIAS, *, connexion=None) -> list[Controle]:
    """Liste des contrôles, dans l'ordre ; ``ok`` faux = écart bloquant. ``connexion`` :
    connexion Django déjà construite (tests : base simulée hors ``DATABASES``), sinon celle de
    l'alias déclaré."""
    from django.conf import settings
    from django.db import connections

    controles: list[Controle] = []

    def ajouter(code: str, libelle: str, ok: bool, detail: str = "") -> None:
        controles.append(Controle(code, libelle, bool(ok), detail))

    config = connexion.settings_dict if connexion is not None else settings.DATABASES.get(alias)
    if config is None:
        ajouter("configuration", "Alias de la base du site déclaré", False, "SITE_DATABASE_URL")
        return controles
    ajouter(
        "configuration",
        "Alias : session en lecture seule imposée, pas de transaction de requête",
        lecture_seule_imposee(config),
    )
    if connexion is None:
        connexion = connections[alias]
    with connexion.cursor() as cursor:
        (schema_present,) = _lignes(
            cursor,
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'mafoa_ro')",
        )[0]
        ajouter(
            "schema_mafoa_ro",
            "Schéma mafoa_ro présent (script du §4 exécuté sur cette base)",
            schema_present,
            "" if schema_present else "schéma mafoa_ro absent",
        )
        if not schema_present:
            return controles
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
            "" if "default_transaction_read_only=on" in reglages else "réglage absent",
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
            ", ".join(f"{s}.{t} ({d})" for s, t, d in hors[:MAX_DETAIL]),
        )
        # Droits par colonne (GRANT UPDATE (col) ON …) : invisibles pour has_table_privilege.
        par_colonne = _lignes(
            cursor,
            "SELECT n.nspname, c.relname, p.privilege "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) "
            "AS p(privilege) "
            "WHERE c.relkind IN ('r', 'v', 'm', 'p', 'f') "
            "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
            "AND has_any_column_privilege(current_user, c.oid, p.privilege) "
            "AND NOT (n.nspname = 'mafoa_ro' AND p.privilege = 'SELECT') "
            "ORDER BY 1, 2, 3",
        )
        ajouter(
            "colonnes_hors_mafoa_ro",
            "Aucun droit par colonne hors de SELECT sur mafoa_ro",
            not par_colonne,
            ", ".join(f"{s}.{t} ({d})" for s, t, d in par_colonne[:MAX_DETAIL]),
        )
        sequences = _lignes(
            cursor,
            "SELECT n.nspname, c.relname, p.privilege "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN (VALUES ('USAGE'), ('UPDATE')) AS p(privilege) "
            "WHERE c.relkind = 'S' AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
            "AND has_sequence_privilege(current_user, c.oid, p.privilege) ORDER BY 1, 2, 3",
        )
        ajouter(
            "sequences",
            "Aucune séquence utilisable (USAGE, UPDATE)",
            not sequences,
            ", ".join(f"{s}.{t} ({d})" for s, t, d in sequences[:MAX_DETAIL]),
        )
        fonctions = _lignes(
            cursor,
            "SELECT n.nspname, p.proname FROM pg_catalog.pg_proc p "
            "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
            "WHERE p.prosecdef "
            "AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
            "AND has_function_privilege(current_user, p.oid, 'EXECUTE') ORDER BY 1, 2",
        )
        ajouter(
            "fonctions_security_definer",
            "Aucune fonction SECURITY DEFINER exécutable hors des schémas système",
            not fonctions,
            ", ".join(f"{s}.{f}" for s, f in fonctions[:MAX_DETAIL]),
        )
        colonnes: dict[str, set[str]] = {}
        for vue, colonne in _lignes(
            cursor,
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'mafoa_ro'",
        ):
            colonnes.setdefault(vue, set()).add(colonne)
        # Tous les objets du schéma (vues, tables, vues matérialisées…) et options des vues.
        objets_mafoa_ro = {
            nom: (genre, options or [])
            for nom, genre, options in _lignes(
                cursor,
                "SELECT c.relname, c.relkind, c.reloptions FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'mafoa_ro' AND c.relkind IN ('r', 'v', 'm', 'p', 'f')",
            )
        }
        hors_liste: set[str] = set()
        for vue, ordre in VUES_SNAPSHOT:
            if "profile_snapshot" not in colonnes.get(vue, set()):
                continue
            for (snapshot,) in _lignes(
                cursor,
                f"SELECT profile_snapshot FROM mafoa_ro.{vue} "  # noqa: S608 — noms constants
                f"ORDER BY {ordre} DESC NULLS LAST LIMIT %s",
                [ECHANTILLON_SNAPSHOTS],
            ):
                hors_liste |= {f"{vue}: {cle}" for cle in cles_hors_liste_blanche(snapshot)}
    ecarts = []
    for vue, attendues in COLONNES_LUES.items():
        if vue not in colonnes:
            ecarts.append(f"{vue} (vue absente)")
            continue
        absentes = sorted(set(attendues) - colonnes[vue])
        en_trop = sorted(colonnes[vue] - set(attendues))
        if absentes:
            ecarts.append(f"{vue} : manquantes {', '.join(absentes)}")
        if en_trop:
            ecarts.append(f"{vue} : non lues {', '.join(en_trop)}")
    ecarts += [f"{nom} (vue non lue)" for nom in sorted(set(objets_mafoa_ro) - set(COLONNES_LUES))]
    ajouter(
        "vues_attendues",
        "Vues et colonnes exactement celles lues (COLONNES_LUES), aucune vue non lue",
        not ecarts,
        "; ".join(ecarts),
    )
    sans_barriere = sorted(
        vue
        for vue in VUES_SECURITY_BARRIER
        if vue in objets_mafoa_ro
        and not (
            objets_mafoa_ro[vue][0] == "v" and "security_barrier=true" in objets_mafoa_ro[vue][1]
        )
    )
    ajouter(
        "security_barrier",
        "Vues filtrées sur des données personnelles en security_barrier",
        not sans_barriere,
        ", ".join(sans_barriere),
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
    ajouter(
        "cles_snapshot",
        f"Clés des snapshots dans la liste blanche (échantillon de {ECHANTILLON_SNAPSHOTS})",
        not hors_liste,
        ", ".join(sorted(hors_liste)[:MAX_DETAIL]),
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

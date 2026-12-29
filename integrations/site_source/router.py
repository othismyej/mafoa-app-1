"""Router de la base du site (KAN-46, règles 75 à 78) : lecture seule sur l'alias ``site``.

L'alias n'est déclaré que si ``SITE_DATABASE_URL`` est défini (KAN-26) ; le router garantit que
l'application ne puisse **jamais** écrire ni migrer sur la base du site (CLAUDE.md §4).
``DatabaseSource`` lit par requêtes SQL brutes (aucun modèle) ; le label ``site_db`` reste
réservé à d'éventuels modèles non gérés, dont les lectures seraient routées vers ``site``.
"""

from __future__ import annotations

import re

SITE_ALIAS = "site"
SITE_APP_LABEL = "site_db"

# Mots qui modifient des données ou le schéma, ou posent des verrous : interdits partout dans
# la requête (y compris dans un ``WITH``), après retrait des chaînes et des commentaires.
_MOTS_INTERDITS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|CREATE|ALTER|DROP|GRANT|REVOKE|COPY|INTO|"
    r"CALL|DO|LOCK|VACUUM|REINDEX|CLUSTER|COMMENT|SECURITY|NOTIFY|LISTEN|SET|RESET|"
    r"REFRESH|IMPORT|LOAD|PREPARE|EXECUTE|DEALLOCATE|DISCARD)\b"
)
# Fonctions qui modifient l'état de la session ou du serveur, ou sortent de la base, même
# appelées dans un ``SELECT`` : réglages, arrêt de sessions, grands objets, connexions distantes.
_FONCTIONS_INTERDITES = re.compile(
    r"\b(SET_CONFIG|PG_TERMINATE_BACKEND|PG_CANCEL_BACKEND|PG_RELOAD_CONF|PG_ROTATE_LOGFILE|"
    r"LO_\w+|DBLINK\w*|PG_ADVISORY\w*|PG_READ_\w*FILE|PG_LS_DIR|NEXTVAL|SETVAL|"
    # query_to_xml, table_to_xml, cursor_to_xml… : exécutent une requête passée en texte.
    r"\w*_TO_XML\w*)\b"
)
_CHAINES = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
_COMMENTAIRES = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def requete_en_lecture(sql: str) -> bool:
    """Vrai pour une seule requête ``SELECT`` ou ``WITH … SELECT`` sans clause modifiante
    (``FOR UPDATE``, ``SELECT … INTO``, CTE ``INSERT``…). Prudente : en cas de doute, refus."""
    if not isinstance(sql, str):
        return False
    texte = _COMMENTAIRES.sub(" ", _CHAINES.sub("''", sql)).strip().rstrip(";").strip()
    if not texte or ";" in texte:
        return False  # vide, ou plusieurs instructions
    majuscules = texte.upper()
    if not re.match(r"\(*\s*(SELECT|WITH)\b", majuscules):
        return False
    if re.search(r"\bFOR\s+(NO\s+KEY\s+)?(UPDATE|SHARE|KEY\s+SHARE)\b", majuscules):
        return False
    return not (_MOTS_INTERDITS.search(majuscules) or _FONCTIONS_INTERDITES.search(majuscules))


def refuser_hors_lecture(execute, sql, params, many, context):
    """``execute_wrapper`` de l'alias ``site`` : toute requête autre qu'une lecture est refusée
    avant d'atteindre la base (seconde barrière après le rôle en lecture seule)."""
    if not requete_en_lecture(sql):
        raise PermissionError("Requête refusée sur la base du site : lecture seule (SELECT).")
    return execute(sql, params, many, context)


def installer_garde_lecture_seule(sender=None, connection=None, **kwargs) -> None:
    """Récepteur de ``connection_created`` : installe ``refuser_hors_lecture`` sur chaque
    connexion de l'alias ``site`` (seulement quand l'alias est déclaré et utilisé)."""
    if connection is None or connection.alias != SITE_ALIAS:
        return
    if refuser_hors_lecture not in connection.execute_wrappers:
        connection.execute_wrappers.append(refuser_hors_lecture)


class SiteRouter:
    def db_for_read(self, model, **hints):
        if model._meta.app_label == SITE_APP_LABEL:
            return SITE_ALIAS
        return None

    def db_for_write(self, model, **hints):
        """Aucune écriture vers la base du site : les modèles du site n'ont aucune base
        d'écriture, et l'alias ``site`` n'est jamais proposé."""
        if model._meta.app_label == SITE_APP_LABEL:
            raise PermissionError("Écriture interdite sur la base du site (lecture seule).")
        return None

    def allow_relation(self, obj1, obj2, **hints):
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db == SITE_ALIAS or app_label == SITE_APP_LABEL:
            return False
        return None

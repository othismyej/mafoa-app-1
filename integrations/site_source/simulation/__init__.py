"""Base du site **simulée** (KAN-26) : schéma, données fictives et vues ``mafoa_ro``.

Trois scripts versionnés, exécutés dans cet ordre dans une base PostgreSQL jetable :

1. ``schema_site.sql`` : tables du site utiles à l'application (d'après
   ``docs/site/modeles-code.md``) ;
2. ``donnees_fictives.sql`` : données 100 % fictives (``Fictif``, ``@exemple.test``) ;
3. ``vues_lecture.sql`` : rôle en lecture seule et vues ``mafoa_ro`` — **le même texte** que le bloc
   SQL du §4 de ``docs/site/database-source.md`` (égalité contrôlée par un test : le script remis
   au développeur du site est celui que les tests exécutent).

Usage : tests de ``DatabaseSource`` et développement local (commande ``simuler_base_site``).
Jamais en production. Aucun secret : le mot de passe du rôle est tiré au hasard à chaque
création et ne quitte pas la machine.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path

DOSSIER = Path(__file__).resolve().parent
SCHEMA = DOSSIER / "schema_site.sql"
DONNEES = DOSSIER / "donnees_fictives.sql"
VUES = DOSSIER / "vues_lecture.sql"

#: Nom du rôle et marqueurs du script des vues (§4 du contrat), remplacés à l'exécution.
ROLE_LECTURE = "mafoa_lecture"
MARQUE_MOT_DE_PASSE = "<à définir hors du dépôt>"
MARQUE_BASE = "<base_du_site>"

_IDENTIFIANT = re.compile(r"[a-z_][a-z0-9_]{0,62}")


#: Seuls noms acceptés pour une base simulée et pour son rôle : une commande mal paramétrée ne
#: peut ni supprimer ni recréer une base ou un rôle réels (``DROP DATABASE``, ``DROP ROLE``).
PREFIXES_BASE = ("mafoa_site_simule", "test_site_simule")
PREFIXES_ROLE = ("mafoa_lecture_simule", "mafoa_lecture_t")


def _identifiant(valeur: str) -> str:
    if not _IDENTIFIANT.fullmatch(valeur or ""):
        raise ValueError(f"Identifiant PostgreSQL refusé : {valeur!r}")
    return valeur


def _nom_base(nom: str) -> str:
    nom = _identifiant(nom)
    if not nom.startswith(PREFIXES_BASE):
        raise ValueError(
            f"Base simulée : le nom doit commencer par {' ou '.join(PREFIXES_BASE)} ({nom!r})."
        )
    return nom


def _nom_role(role: str) -> str:
    role = _identifiant(role)
    if not role.startswith(PREFIXES_ROLE):
        raise ValueError(
            f"Rôle simulé : le nom doit commencer par {' ou '.join(PREFIXES_ROLE)} ({role!r})."
        )
    return role


def controler_cibles(
    nom: str, role: str | None, *, bases_declarees: set[str], role_courant: str
) -> None:
    """Refuse (``ValueError``) une base ou un rôle simulés hors des préfixes, une base déclarée
    dans ``DATABASES`` (base de l'application, de test ou du site) et le rôle de connexion
    courant (commande ``simuler_base_site``)."""
    _nom_base(nom)
    if nom in bases_declarees:
        raise ValueError(f"Base simulée : {nom!r} est une base déclarée dans DATABASES.")
    if role is not None:
        _nom_role(role)
        if role == role_courant:
            raise ValueError("Rôle simulé : le rôle de connexion courant est refusé.")


def script_vues(*, role: str, mot_de_passe: str, base: str) -> str:
    """Script ``vues_lecture.sql`` prêt à exécuter (marqueurs remplacés). ``role`` et ``base`` :
    identifiants simples ; ``mot_de_passe`` : alphanumérique (jamais de guillemet)."""
    if not re.fullmatch(r"[A-Za-z0-9]{16,128}", mot_de_passe or ""):
        raise ValueError("Mot de passe du rôle simulé : 16 à 128 caractères alphanumériques.")
    texte = VUES.read_text(encoding="utf-8")
    texte = texte.replace(MARQUE_MOT_DE_PASSE, mot_de_passe)
    texte = texte.replace(MARQUE_BASE, _identifiant(base))
    return re.sub(rf"\b{ROLE_LECTURE}\b", _identifiant(role), texte)


@dataclass(frozen=True)
class BaseSimulee:
    """Base simulée créée : nom, rôle en lecture seule et son mot de passe (aléatoire)."""

    nom: str
    role: str
    mot_de_passe: str = field(repr=False)
    hote: str
    port: int

    def url(self) -> str:
        """URL au format de ``SITE_DATABASE_URL`` (rôle en lecture seule)."""
        return (
            f"postgres://{self.role}:{self.mot_de_passe}@{self.hote}:{self.port}/{self.nom}"
            "?connect_timeout=5"
        )


def _connexion(admin: dict, base: str):
    import psycopg

    return psycopg.connect(
        dbname=base,
        user=admin["USER"],
        password=admin["PASSWORD"],
        host=admin.get("HOST") or "localhost",
        port=int(admin.get("PORT") or 5432),
        autocommit=True,
    )


def supprimer(admin: dict, nom: str, *, role: str | None = None) -> None:
    """Supprime la base simulée (et le rôle si donné). Sans effet si absents. Noms hors des
    préfixes simulés : ``ValueError``."""
    nom = _nom_base(nom)
    with _connexion(admin, admin.get("MAINTENANCE_DB", "postgres")) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{nom}" WITH (FORCE)')
        if role:
            conn.execute(f'DROP ROLE IF EXISTS "{_nom_role(role)}"')


def creer(admin: dict, nom: str, *, role: str) -> BaseSimulee:
    """Crée la base ``nom`` et y charge les trois scripts ; (re)crée le rôle ``role`` avec un
    mot de passe aléatoire. Base ou rôle existants : supprimés d'abord.

    ``admin`` : réglages Django d'un utilisateur ayant ``CREATEDB`` et ``CREATEROLE``
    (``USER``, ``PASSWORD``, ``HOST``, ``PORT``).
    """
    nom = _nom_base(nom)
    role = _nom_role(role)
    mot_de_passe = secrets.token_hex(16)
    supprimer(admin, nom)
    with _connexion(admin, admin.get("MAINTENANCE_DB", "postgres")) as conn:
        conn.execute(f'CREATE DATABASE "{nom}"')
        conn.execute(f'DROP ROLE IF EXISTS "{role}"')
    with _connexion(admin, nom) as conn:
        conn.execute(SCHEMA.read_text(encoding="utf-8"))
        conn.execute(DONNEES.read_text(encoding="utf-8"))
        conn.execute(script_vues(role=role, mot_de_passe=mot_de_passe, base=nom))
    return BaseSimulee(
        nom=nom,
        role=role,
        mot_de_passe=mot_de_passe,
        hote=admin.get("HOST") or "localhost",
        port=int(admin.get("PORT") or 5432),
    )


def copier(admin: dict, modele: BaseSimulee, nom: str) -> BaseSimulee:
    """Copie rapide d'une base simulée (``CREATE DATABASE … TEMPLATE``) : mêmes données, mêmes
    vues et droits, même rôle. Le modèle ne doit avoir aucune connexion ouverte."""
    nom = _nom_base(nom)
    supprimer(admin, nom)
    with _connexion(admin, admin.get("MAINTENANCE_DB", "postgres")) as conn:
        conn.execute(f'CREATE DATABASE "{nom}" TEMPLATE "{_identifiant(modele.nom)}"')
        # Les droits sur la base elle-même ne sont pas copiés du modèle (pg_database) : le
        # REVOKE TEMPORARY du script est rejoué (sinon PUBLIC garde TEMPORARY, et
        # verifier_acces_site le signale).
        conn.execute(f'REVOKE TEMPORARY ON DATABASE "{nom}" FROM PUBLIC')
    return BaseSimulee(nom, modele.role, modele.mot_de_passe, modele.hote, modele.port)


def executer(admin: dict, base: BaseSimulee, sql: str, params=None) -> None:
    """Exécute ``sql`` dans la base simulée en administrateur (tests : modifier les données
    « du site » entre deux synchronisations). Jamais utilisé par l'application."""
    with _connexion(admin, base.nom) as conn:
        conn.execute(sql, params)


def executer_maintenance(admin: dict, sql: str) -> None:
    """Exécute ``sql`` sur la base de maintenance (rôles de test). Jamais utilisé par l'app."""
    with _connexion(admin, admin.get("MAINTENANCE_DB", "postgres")) as conn:
        conn.execute(sql)

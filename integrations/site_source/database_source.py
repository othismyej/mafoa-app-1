"""Lecture directe de la base du site, en lecture seule (KAN-26) ; pièces dans Spaces (KAN-27).

Contrat : ``docs/site/database-source.md`` (vues ``mafoa_ro``, filtres incrémentaux, conversions).
Spécification : ``docs/specs/KAN-26-27-database-source-spaces.md``.

- **Requêtes SQL brutes paramétrées** sur les seules vues ``mafoa_ro`` de l'alias ``site``
  (et non des modèles ``inspectdb``) : unions, sous-listes et jsonb s'y expriment directement,
  chaque requête est un ``SELECT`` / ``WITH … SELECT`` vérifiable par la garde
  ``router.refuser_hors_lecture``, et le jour de l'accès il n'y a aucun modèle à régénérer :
  la commande ``verifier_acces_site`` compare les colonnes réelles des vues à
  :data:`COLONNES_LUES`.
- **Conversions partagées avec** ``FixtureSource`` : ``correspondance`` (données déclarées,
  identité, profil CVthèque, empreintes, versions de CV), ``identifiants``, ``referentiels``.
- **Jamais d'écriture** : rôle ``SELECT`` seul, session ``default_transaction_read_only``,
  garde ``execute_wrapper``, router ; contrôle de la session avant la première requête de
  chaque connexion (``AccesSiteNonSur`` si elle n'est pas en lecture seule ou si le rôle a un
  attribut d'administration).
- **Aucune transaction** sur ``site`` (autocommit, jamais ``transaction.atomic(using="site")``).
"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property

from django.core.exceptions import ImproperlyConfigured

from apps.evaluation.eligibility import referentiels

from . import correspondance, identifiants
from .base import SiteSource
from .dto import (
    CandidatDTO,
    CandidatureDTO,
    ConcoursDTO,
    EtapeDTO,
    IdentifiantsSource,
    OffreEmploiDTO,
    OrganisationDTO,
    PieceDTO,
    PosteConcoursDTO,
    PublicationDTO,
    ReferentielDTO,
)
from .router import SITE_ALIAS

#: Nom d'organisation d'un concours sans établissement au site (``etablissement_id`` nul).
ETABLISSEMENT_NON_RENSEIGNE = "Établissement non renseigné"
#: Nom d'organisation d'une offre sans nom d'entreprise.
ENTREPRISE_NON_RENSEIGNEE = "Entreprise non renseignée"
#: Fuseau fixe du site (UTC+1, ``TIME_ZONE = "Etc/GMT-1"``) : dates limites des offres.
FUSEAU_SITE = timedelta(hours=1)
#: Taille des lots lus par ``fetchmany``.
LOT = 1000

#: Colonnes lues par vue ``mafoa_ro`` (contrôlées par ``verifier_acces_site`` sur la base réelle).
COLONNES_LUES: dict[str, tuple[str, ...]] = {
    "secteurs": ("id", "name"),
    "fonctions": ("id", "name"),
    "domaines_education": ("id", "name"),
    "types_diplome": ("id", "diplome"),
    "etablissements": ("id", "etablissement_name", "updated_at"),
    "concours": (
        "id", "title", "slug", "etablissement_id", "description", "number_of_positions",
        "active", "archived", "simplified_form", "allow_multipe_applications_in_multiple_posts",
        "created_at", "updated_at",
    ),
    "postes": (
        "id", "bundle_id", "title", "adress", "description", "missions", "conditions", "slug",
        "remote_work", "number_of_positions", "sector_id", "function_id",
        "required_education_level", "publication_date", "application_deadline",
        "application_deadline_time", "allow_documents", "is_active",
        *(f"step_{i}" for i in range(1, 8)), *(f"step_{i}_date" for i in range(1, 8)),
        "updated_at",
    ),
    "postes_types_diplome": ("concour_id", "diplometype_id"),
    "publications": ("nature", "id", "concour_id", "title", "published", "publish_date",
                     "updated_at"),
    "offres": (
        "id", "title", "description", "short_description", "company_name", "anonymous_company",
        "city", "remote_work", "slug", "job_type", "sector_id", "function_id",
        "number_of_positions", "publication_date", "application_deadline", "experience_level",
        "libre_experience_level", "required_education_level", "is_active", "updated_at",
    ),
    "candidatures_concours": (
        "id", "candidate_id", "concour_id", "current_diplome", "diplome_name", "diplome_date",
        "sector_id", "other_diplomes", "mention", "etablissement", "city", "country",
        "profile_snapshot", "documents", "created_at", "updated_at",
    ),
    "candidatures_offres": ("id", "user_id", "job_offer_id", "applied_at", "profile_snapshot"),
    "comptes": ("id", "is_active"),
    "profils": (
        "id", "user_id", "full_name", "email", "phone_number", "cin", "birth_date", "city",
        "education_level", "experience_level", "current_job_title", "current_function_id",
        "current_sector_id", "job_search_country", "resume", "bio", "created_at", "updated_at",
        "a_postule",
    ),
    "experiences": ("candidate_profile_id", "job_title", "company", "function_id", "sector_id",
                    "start_date", "end_date"),
    "formations": ("candidate_profile_id", "institution", "degree", "field_of_study",
                   "start_date", "end_date"),
    "langues": ("candidate_profile_id", "language", "proficiency"),
    "certificats": ("candidate_profile_id", "certificate_name", "institution", "issue_date"),
    "identifiants_candidatures": ("source_id",),
    "identifiants_profils": ("source_id", "a_un_cv", "a_postule"),
    "identifiants_comptes": ("source_id", "is_active"),
    "identifiants_pieces": ("source_id",),
}  # fmt: skip


def colonnes(vue: str, alias: str = "") -> str:
    """Liste SQL des colonnes lues de ``vue`` (jamais ``SELECT *`` : une colonne ajoutée à une
    vue n'est pas lue sans revue), préfixées par ``alias`` si donné."""
    prefixe = f"{alias}." if alias else ""
    return ", ".join(prefixe + c for c in COLONNES_LUES[vue])


#: Clés admises dans ``profile_snapshot`` (vues ``candidatures_concours`` et
#: ``candidatures_offres``) : celles que filtre ``mafoa_ro.snapshot_minimal`` (§4 du contrat),
#: lues par ``correspondance``. Toute autre clé effectivement présente est un écart
#: (``verifier_acces_site``) ; ``None`` = clés de premier niveau.
CLES_SNAPSHOT: dict[str | None, frozenset[str]] = {
    None: frozenset(
        {
            "education_level",
            "experience_level",
            "current_job_title",
            "current_function",
            "current_sector",
            "educations",
            "work_experiences",
            "languages",
            "certificates",
        }
    ),
    "educations": frozenset({"institution", "degree", "field_of_study", "start_date", "end_date"}),
    "work_experiences": frozenset(
        {"job_title", "company", "function", "sector", "start_date", "end_date"}
    ),
    "languages": frozenset({"language", "proficiency"}),
    "certificates": frozenset({"certificate_name", "institution", "issue_date"}),
}


def cles_hors_liste_blanche(snapshot) -> set[str]:
    """Clés d'un snapshot (décodé) absentes de :data:`CLES_SNAPSHOT`, sous-listes comprises
    (``"educations.cin"``). Un snapshot qui n'est pas un objet n'apporte aucune clé."""
    snapshot = _json(snapshot)
    if not isinstance(snapshot, dict):
        return set()
    hors = {c for c in snapshot if c not in CLES_SNAPSHOT[None]}
    for liste, admises in CLES_SNAPSHOT.items():
        if liste is None:
            continue
        elements = snapshot.get(liste)
        if not isinstance(elements, list):
            if elements is not None:
                hors.add(f"{liste} (non liste)")
            continue
        for element in elements:
            if isinstance(element, dict):
                hors |= {f"{liste}.{c}" for c in element if c not in admises}
            else:
                hors.add(f"{liste} (élément non objet)")
    return hors


#: Vues filtrées sur des données personnelles : ``WITH (security_barrier)`` exigé (le filtre de
#: périmètre est appliqué avant toute fonction de la requête appelante).
VUES_SECURITY_BARRIER = (
    "profils",
    "experiences",
    "formations",
    "langues",
    "certificats",
    "identifiants_profils",
    "identifiants_pieces",
)

#: Colonnes qui ne doivent figurer dans **aucune** vue ``mafoa_ro`` (règle 44).
COLONNES_INTERDITES = frozenset(
    {
        "gender",
        "address",
        "region",
        "linkedin_url",
        "current_salary",
        "salary_range",
        "profile_picture",
        "password",
        "signed_url",
        "avis",
        "media_file",
        "content",
    }
)


class AccesSiteNonSur(ImproperlyConfigured):
    """La connexion à la base du site n'est pas en lecture seule (ou le rôle est trop puissant) :
    aucune lecture n'est faite."""


# --------------------------------------------------------------------------------------
# Conversions locales (sans requête)
# --------------------------------------------------------------------------------------

_FIN_BLOC = re.compile(r"(?i)<\s*(?:br\s*/?|/p|/div|/li|/h[1-6]|/tr)\s*>")
_PUCE = re.compile(r"(?i)<\s*li\b[^>]*>")
_BALISE = re.compile(r"<[^>]*>")


def texte_depuis_html(valeur) -> str:
    """Texte brut d'un champ HTML du site (CKEditor) : balises retirées, entités décodées, une
    ligne par bloc ; jamais de HTML du site rendu tel quel dans l'application."""
    if not isinstance(valeur, str) or not valeur.strip():
        return ""
    texte = _PUCE.sub("- ", _FIN_BLOC.sub("\n", valeur))
    texte = html.unescape(_BALISE.sub("", texte)).replace("\xa0", " ")
    lignes = (re.sub(r"[ \t]+", " ", ligne).strip() for ligne in texte.splitlines())
    return "\n".join(ligne for ligne in lignes if ligne)


def _json(valeur):
    """Valeur ``jsonb`` : Django (psycopg 3) la rend en texte ; décodée ici. Un texte illisible
    est rendu tel quel (ignoré par le parseur tolérant, règle 45)."""
    if isinstance(valeur, str | bytes | bytearray):
        try:
            return json.loads(valeur)
        except ValueError:
            return valeur
    return valeur


def _uuid(valeur) -> str:
    return str(valeur).lower()


def _entier(valeur, defaut: int = 0) -> int:
    return valeur if isinstance(valeur, int) and not isinstance(valeur, bool) else defaut


def _texte(valeur) -> str:
    return valeur.strip() if isinstance(valeur, str) else ""


def _datetime(valeur) -> datetime | None:
    if isinstance(valeur, datetime):
        return valeur if valeur.tzinfo else valeur.replace(tzinfo=UTC)
    if isinstance(valeur, date):
        # Date sans heure : minuit à l'heure du site (UTC+1).
        return datetime.combine(valeur, time.min, tzinfo=UTC) - FUSEAU_SITE
    return None


def _content_type(nom_fichier: str) -> str:
    _base, point, ext = (nom_fichier or "").rpartition(".")
    inconnu = "application/octet-stream"
    return correspondance.CONTENT_TYPES_CV.get(ext.lower(), inconnu) if point else inconnu


def cle_stockage(nom_en_base: str) -> str:
    """Clé d'objet Spaces d'un ``FileField`` du site : ``media/`` + nom en base."""
    return "media/" + (nom_en_base or "").lstrip()


def statut_offre(actif: bool, date_limite: date | None, maintenant: datetime) -> str:
    """Offre « ouverte » si active et date limite (jour compris, UTC+1) non passée, sinon
    « fermée » ; « pourvue » n'existe pas au site."""
    if not actif:
        return "fermee"
    if date_limite is not None and date_limite < (maintenant + FUSEAU_SITE).date():
        return "fermee"
    return "ouverte"


def _profil_brut(ligne: dict, sous_listes: dict) -> dict:
    """Profil CVthèque au format attendu par ``correspondance`` (ids de référentiel sous les clés
    du snapshot, sous-listes sous les clés ``work_experiences``, ``educations``…)."""
    return {
        "full_name": ligne.get("full_name"),
        "resume": ligne.get("resume"),
        "bio": ligne.get("bio"),
        "job_search_country": ligne.get("job_search_country"),
        "education_level": ligne.get("education_level"),
        "experience_level": ligne.get("experience_level"),
        "current_job_title": ligne.get("current_job_title"),
        "current_function": ligne.get("current_function_id"),
        "current_sector": ligne.get("current_sector_id"),
        "work_experiences": [
            {
                "job_title": e["job_title"],
                "company": e["company"],
                "function": e["function_id"],
                "sector": e["sector_id"],
                "start_date": e["start_date"],
                "end_date": e["end_date"],
            }
            for e in sous_listes.get("experiences", [])
        ],
        "educations": [
            {k: e[k] for k in ("institution", "degree", "field_of_study", "start_date", "end_date")}
            for e in sous_listes.get("formations", [])
        ],
        "languages": [
            {"language": e["language"], "proficiency": e["proficiency"]}
            for e in sous_listes.get("langues", [])
        ],
        "certificates": [
            {k: e[k] for k in ("certificate_name", "institution", "issue_date")}
            for e in sous_listes.get("certificats", [])
        ],
    }


# --------------------------------------------------------------------------------------
# Requêtes (lecture seule, vues mafoa_ro uniquement)
# --------------------------------------------------------------------------------------

_SPONTANEES = (
    f"SELECT {colonnes('profils')} FROM mafoa_ro.profils "  # noqa: S608 — colonnes constantes
    "WHERE NOT a_postule AND COALESCE(full_name, '') <> '' AND COALESCE(resume, '') <> '' "
    "ORDER BY id"
)


class DatabaseSource(SiteSource):
    name = "database"

    def __init__(
        self,
        alias: str = SITE_ALIAS,
        lecteur=None,
        maintenant: datetime | None = None,
        connexion=None,
    ):
        """``alias`` : alias Django de la base du site (``DATABASES["site"]``) ; ``connexion`` :
        connexion Django déjà construite (tests : base simulée hors ``DATABASES``) ;
        ``lecteur`` : lecteur des pièces (défaut : ``spaces.lecteur_par_defaut()``) ;
        ``maintenant`` : horloge (tests)."""
        from django.conf import settings

        if connexion is None and alias not in settings.DATABASES:
            raise ImproperlyConfigured(
                "Base du site non configurée : définir SITE_DATABASE_URL (utilisateur en lecture "
                "seule sur le schéma mafoa_ro, voir docs/site/database-source.md)."
            )
        self.alias = alias
        self._connexion_fournie = connexion
        self._lecteur = lecteur
        self._maintenant = maintenant
        # Connexion brute dont la session a été contrôlée : une nouvelle connexion (fermée puis
        # rouverte, CONN_MAX_AGE=0) est contrôlée à nouveau avant toute lecture.
        self._connexion_controlee = None

    # --- Accès à la base ---------------------------------------------------------------
    def _connexion(self):
        if self._connexion_fournie is not None:
            return self._connexion_fournie
        from django.db import connections

        return connections[self.alias]

    def _lignes(self, sql: str, params=None) -> list[dict]:
        connexion = self._connexion()
        connexion.ensure_connection()
        if self._connexion_controlee is None or self._connexion_controlee is not (
            connexion.connection
        ):
            self.controler_session()
        return self._executer(sql, params)

    def _executer(self, sql: str, params=None) -> list[dict]:
        with self._connexion().cursor() as cursor:
            cursor.execute(sql, params)
            colonnes = [c[0] for c in cursor.description]
            lignes = []
            while lot := cursor.fetchmany(LOT):
                lignes.extend(dict(zip(colonnes, ligne, strict=True)) for ligne in lot)
            return lignes

    def controler_session(self) -> None:
        """Refuse toute lecture si la session n'est pas en lecture seule ou si le rôle a des
        attributs d'administration (contrôle léger ; le contrôle complet est la commande
        ``verifier_acces_site``)."""
        ligne = self._executer(
            "SELECT current_setting('transaction_read_only') AS lecture_seule, "
            "r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolreplication, r.rolbypassrls "
            "FROM pg_catalog.pg_roles r WHERE r.rolname = current_user"
        )
        if not ligne:
            raise AccesSiteNonSur("Base du site : rôle de connexion introuvable.")
        etat = ligne[0]
        if etat["lecture_seule"] != "on":
            raise AccesSiteNonSur("Base du site : la session n'est pas en lecture seule.")
        if any(etat[k] for k in ("rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication",
                                 "rolbypassrls")):  # fmt: skip
            raise AccesSiteNonSur("Base du site : le rôle de connexion a trop de droits.")
        self._connexion_controlee = self._connexion().connection

    @property
    def maintenant(self) -> datetime:
        from django.utils import timezone

        return self._maintenant or timezone.now()

    # --- Référentiels ------------------------------------------------------------------
    _VUES_REFERENTIELS = (
        ("secteur", "SELECT id, name AS libelle FROM mafoa_ro.secteurs ORDER BY id"),
        ("fonction", "SELECT id, name AS libelle FROM mafoa_ro.fonctions ORDER BY id"),
        ("type_diplome", "SELECT id, diplome AS libelle FROM mafoa_ro.types_diplome ORDER BY id"),
        (
            "domaine_education",
            "SELECT id, name AS libelle FROM mafoa_ro.domaines_education ORDER BY id",
        ),
    )

    def list_referentiels(self) -> list[ReferentielDTO]:
        return [
            ReferentielDTO(type_, ligne["id"], _texte(ligne["libelle"]))
            for type_, sql in self._VUES_REFERENTIELS
            for ligne in self._lignes(sql)
        ]

    @cached_property
    def _refs(self) -> dict:
        """``{(type, id): libellé}`` des secteurs et fonctions (une lecture par instance)."""
        return {
            (r.type, r.id_site): r.libelle
            for r in self.list_referentiels()
            if r.type in ("secteur", "fonction")
        }

    # --- Organisations, concours, postes, publications, offres --------------------------
    def list_organisations(self) -> list[OrganisationDTO]:
        result = [
            OrganisationDTO(
                f"ET-{_uuid(e['id'])}", _texte(e["etablissement_name"]) or "—", "public", ""
            )
            for e in self._lignes(
                "SELECT id, etablissement_name FROM mafoa_ro.etablissements ORDER BY id"
            )
        ]
        if self._lignes("SELECT 1 AS x FROM mafoa_ro.concours WHERE etablissement_id IS NULL"):
            result.append(
                OrganisationDTO(
                    identifiants.identifiant_organisation_privee(ETABLISSEMENT_NON_RENSEIGNE),
                    ETABLISSEMENT_NON_RENSEIGNE,
                    "public",
                )
            )
        vues = set()
        for o in self._lignes("SELECT company_name FROM mafoa_ro.offres ORDER BY id"):
            nom = _texte(o["company_name"]) or ENTREPRISE_NON_RENSEIGNEE
            source_id = identifiants.identifiant_organisation_privee(nom)
            if source_id not in vues:
                vues.add(source_id)
                result.append(OrganisationDTO(source_id, nom, "prive", ""))
        return result

    def list_concours(self) -> list[ConcoursDTO]:
        result = []
        for c in self._lignes(
            f"SELECT {colonnes('concours')} FROM mafoa_ro.concours "  # noqa: S608
            "ORDER BY created_at, id"
        ):
            organisation = (
                f"ET-{_uuid(c['etablissement_id'])}"
                if c["etablissement_id"]
                else identifiants.identifiant_organisation_privee(ETABLISSEMENT_NON_RENSEIGNE)
            )
            result.append(
                ConcoursDTO(
                    source_id=f"CB-{_uuid(c['id'])}",
                    organisation_source_id=organisation,
                    intitule=_texte(c["title"]),
                    slug=_texte(c["slug"]),
                    description=texte_depuis_html(c["description"]),
                    plusieurs_postes_autorises=bool(
                        c["allow_multipe_applications_in_multiple_posts"]
                    ),
                    formulaire_simplifie=bool(c["simplified_form"]),
                    nombre_postes_annonce=c["number_of_positions"],
                    actif=bool(c["active"]),
                    archive=bool(c["archived"]),
                )
            )
        return result

    def _libelles(self, secteur_id, fonction_id) -> tuple[str, str]:
        refs = self._refs
        secteur = refs.get(("secteur", secteur_id), "") if secteur_id is not None else ""
        fonction = refs.get(("fonction", fonction_id), "") if fonction_id is not None else ""
        return secteur, fonction

    def list_postes(self) -> list[PosteConcoursDTO]:
        types: dict[str, list[str]] = {}
        # M2M sans horodatage : relu en entier à chaque passage (règle 81 du contrat).
        for t in self._lignes(
            "SELECT pt.concour_id, d.diplome FROM mafoa_ro.postes_types_diplome pt "
            "JOIN mafoa_ro.types_diplome d ON d.id = pt.diplometype_id "
            "ORDER BY pt.concour_id, d.diplome"
        ):
            types.setdefault(_uuid(t["concour_id"]), []).append(_texte(t["diplome"]))
        result = []
        for p in self._lignes(
            f"SELECT {colonnes('postes')} FROM mafoa_ro.postes "  # noqa: S608
            "ORDER BY bundle_id, publication_date, title, id"
        ):
            secteur, fonction = self._libelles(p["sector_id"], p["function_id"])
            etapes = [
                EtapeDTO(i, _texte(p[f"step_{i}"]), p[f"step_{i}_date"])
                for i in range(1, 8)
                if _texte(p[f"step_{i}"])
            ]
            result.append(
                PosteConcoursDTO(
                    source_id=f"PC-{_uuid(p['id'])}",
                    concours_source_id=f"CB-{_uuid(p['bundle_id'])}",
                    reference="",
                    intitule=_texte(p["title"]),
                    slug=_texte(p["slug"]),
                    secteur=secteur,
                    fonction=referentiels.fonction_depuis_libelle(fonction),
                    nombre_postes=_entier(p["number_of_positions"], 1),
                    mode_travail=_texte(p["remote_work"]),
                    ville=_texte(p["adress"]),
                    description=texte_depuis_html(p["description"]),
                    missions=texte_depuis_html(p["missions"]),
                    date_publication=p["publication_date"],
                    date_limite=p["application_deadline"],
                    niveau_etudes_min=None,
                    autres_criteres=texte_depuis_html(p["conditions"]),
                    heure_limite=p["application_deadline_time"],
                    niveau_etudes_code_site=_texte(p["required_education_level"]),
                    secteur_id_site=p["sector_id"],
                    fonction_id_site=p["function_id"],
                    fonction_libelle_site=fonction,
                    etapes=etapes,
                    types_diplome_acceptes=types.get(_uuid(p["id"]), []),
                    documents_demandes=bool(p["allow_documents"]),
                )
            )
        return result

    def list_publications(self) -> list[PublicationDTO]:
        return [
            PublicationDTO(
                source_id=f"{p['nature']}-{_uuid(p['id'])}",
                poste_source_id=f"PC-{_uuid(p['concour_id'])}",
                nature="resultats" if p["nature"] == "RR" else "actualite",
                titre=_texte(p["title"]),
                date_publication=_datetime(p["publish_date"]),
                publiee=bool(p["published"]),
            )
            for p in self._lignes(
                "SELECT nature, id, concour_id, title, published, publish_date "
                "FROM mafoa_ro.publications ORDER BY concour_id, nature, id"
            )
        ]

    def list_offres(self) -> list[OffreEmploiDTO]:
        result = []
        for o in self._lignes(
            f"SELECT {colonnes('offres')} FROM mafoa_ro.offres ORDER BY id"  # noqa: S608
        ):
            secteur, fonction = self._libelles(o["sector_id"], o["function_id"])
            nom = _texte(o["company_name"]) or ENTREPRISE_NON_RENSEIGNEE
            fiche = "\n\n".join(
                t
                for t in (
                    texte_depuis_html(o["short_description"]),
                    texte_depuis_html(o["description"]),
                )
                if t
            )
            result.append(
                OffreEmploiDTO(
                    source_id=f"JO-{o['id']}",
                    organisation_source_id=identifiants.identifiant_organisation_privee(nom),
                    intitule=_texte(o["title"]),
                    slug=_texte(o["slug"]),
                    entreprise_confidentielle=bool(o["anonymous_company"]),
                    ville=_texte(o["city"]),
                    type_contrat=_texte(o["job_type"]),
                    mode_travail=_texte(o["remote_work"]),
                    secteur=secteur,
                    fonction=referentiels.fonction_depuis_libelle(fonction),
                    nombre_postes=_entier(o["number_of_positions"], 1),
                    salaire="",  # jamais lu (règle du contrat : salaire non exposé)
                    fiche_de_poste=fiche,
                    competences=[],
                    date_publication=o["publication_date"],
                    date_limite=o["application_deadline"],
                    statut=statut_offre(
                        bool(o["is_active"]), o["application_deadline"], self.maintenant
                    ),
                    niveau_etudes_min=None,
                    niveau_etudes_code_site=_texte(o["required_education_level"]),
                    secteur_id_site=o["sector_id"],
                    fonction_id_site=o["function_id"],
                    fonction_libelle_site=fonction,
                    experience_tranche=_texte(o["experience_level"]),
                    experience_libre=_texte(o["libre_experience_level"]),
                )
            )
        return result

    # --- Candidats -----------------------------------------------------------------------
    def list_candidats(self, since: datetime | None = None) -> list[CandidatDTO]:
        """Comptes ayant une candidature importable (concours, offre ou spontanée).
        Incrémental : profil modifié, candidature déposée ou modifiée depuis ``since``, et tous
        les comptes des spontanées (relues en entier, sous-listes sans horodatage)."""
        if since is None:
            ids = (
                "SELECT candidate_id AS user_id FROM mafoa_ro.candidatures_concours "
                "UNION SELECT user_id FROM mafoa_ro.candidatures_offres "
                "UNION SELECT user_id FROM mafoa_ro.profils"
            )
            params = None
        else:
            ids = (
                "SELECT candidate_id AS user_id FROM mafoa_ro.candidatures_concours "
                "WHERE updated_at > %(since)s "
                "UNION SELECT user_id FROM mafoa_ro.candidatures_offres "
                "WHERE applied_at > %(since)s "
                "UNION SELECT user_id FROM mafoa_ro.profils WHERE updated_at > %(since)s "
                "UNION SELECT user_id FROM mafoa_ro.profils WHERE NOT a_postule "
                "AND COALESCE(resume, '') <> ''"
            )
            params = {"since": since}
        lignes = self._lignes(
            f"WITH ids AS ({ids}) "  # noqa: S608 — fragments constants, valeurs paramétrées
            "SELECT ids.user_id, p.full_name, p.email, p.phone_number, p.cin, p.birth_date, "
            "p.city FROM ids JOIN mafoa_ro.comptes c ON c.id = ids.user_id "
            "LEFT JOIN mafoa_ro.profils p ON p.user_id = ids.user_id ORDER BY ids.user_id",
            params,
        )
        return [
            CandidatDTO(
                source_id=f"U-{ligne['user_id']}",
                **correspondance.identite_candidat({}, ligne),
            )
            for ligne in lignes
        ]

    # --- Candidatures --------------------------------------------------------------------
    def _offres_sql(self, since: datetime | None) -> tuple[str, dict | None]:
        if since is None:
            return (
                f"SELECT {colonnes('candidatures_offres', 'o')} "  # noqa: S608
                "FROM mafoa_ro.candidatures_offres o ORDER BY o.id",
                None,
            )
        return (
            f"SELECT {colonnes('candidatures_offres', 'o')} "  # noqa: S608
            "FROM mafoa_ro.candidatures_offres o WHERE o.applied_at > %(since)s "
            "OR EXISTS (SELECT 1 FROM mafoa_ro.profils p WHERE p.user_id = o.user_id "
            "AND p.updated_at > %(since)s) ORDER BY o.id",
            {"since": since},
        )

    def _concours_sql(self, since: datetime | None) -> tuple[str, dict | None]:
        if since is None:
            return (
                f"SELECT {colonnes('candidatures_concours')} "  # noqa: S608
                "FROM mafoa_ro.candidatures_concours ORDER BY created_at, id",
                None,
            )
        return (
            f"SELECT {colonnes('candidatures_concours')} "  # noqa: S608
            "FROM mafoa_ro.candidatures_concours WHERE updated_at > %(since)s "
            "ORDER BY created_at, id",
            {"since": since},
        )

    def _spontanees(self) -> list[tuple[dict, dict]]:
        """Profils du périmètre des spontanées (règle 54) avec leurs sous-listes : toujours
        relus en entier (les sous-listes n'ont pas d'horodatage, règle 63)."""
        profils = [
            p
            for p in self._lignes(_SPONTANEES)
            if correspondance.profil_dans_le_perimetre(p, bool(p["a_postule"]))
        ]
        if not profils:
            return []
        ids = [p["id"] for p in profils]
        sous_listes: dict[int, dict[str, list[dict]]] = {i: {} for i in ids}
        for vue, ordre in (
            ("experiences", "start_date, end_date, job_title, company"),
            ("formations", "start_date, end_date, degree, institution"),
            ("langues", "language, proficiency"),
            ("certificats", "issue_date, certificate_name, institution"),
        ):
            for ligne in self._lignes(
                f"SELECT {colonnes(vue)} FROM mafoa_ro.{vue} "  # noqa: S608 — noms constants
                "WHERE candidate_profile_id = ANY(%(ids)s) "
                f"ORDER BY candidate_profile_id, {ordre}",
                {"ids": ids},
            ):
                sous_listes[ligne["candidate_profile_id"]].setdefault(vue, []).append(ligne)
        return [(p, sous_listes[p["id"]]) for p in profils]

    def list_candidatures(self, since: datetime | None = None) -> list[CandidatureDTO]:
        refs = self._refs
        result: dict[str, CandidatureDTO] = {}
        for a in self._lignes(*self._concours_sql(since)):
            champs = {k: a[k] for k in correspondance.CHAMPS_CANDIDATURE}
            donnees, empreinte, refus = correspondance.preparer_candidature(
                champs, _json(a["profile_snapshot"]), refs, _texte(a["documents"])
            )
            source_id = f"CA-{_uuid(a['id'])}"
            result[source_id] = CandidatureDTO(
                source_id=source_id,
                candidat_source_id=f"U-{a['candidate_id']}",
                date_candidature=_datetime(a["created_at"]),
                donnees_declarees=donnees,
                poste_source_id=f"PC-{_uuid(a['concour_id'])}",
                type="concours",
                date_mise_a_jour=_datetime(a["updated_at"]),
                empreinte_source=empreinte,
                refus=refus,
            )
        for a in self._lignes(*self._offres_sql(since)):
            donnees, empreinte, refus = correspondance.preparer_candidature(
                None, _json(a["profile_snapshot"]), refs
            )
            source_id = f"JA-{a['id']}"
            result[source_id] = CandidatureDTO(
                source_id=source_id,
                candidat_source_id=f"U-{a['user_id']}",
                date_candidature=_datetime(a["applied_at"]),
                donnees_declarees=donnees,
                offre_source_id=f"JO-{a['job_offer_id']}",
                type="offre",
                empreinte_source=empreinte,
                refus=refus,
            )
        for p, sous_listes in self._spontanees():
            brut = _profil_brut(p, sous_listes)
            donnees, empreinte, refus = correspondance.preparer_candidature(None, brut, refs)
            source_id = f"CP-{p['id']}"
            result[source_id] = CandidatureDTO(
                source_id=source_id,
                candidat_source_id=f"U-{p['user_id']}",
                date_candidature=_datetime(p["created_at"]),
                donnees_declarees=donnees,
                type="spontanee",
                profil=correspondance.profil_cvtheque(brut, refs),
                date_mise_a_jour=_datetime(p["updated_at"]),
                empreinte_source=empreinte,
                refus=refus,
            )
        return list(result.values())

    # --- Pièces --------------------------------------------------------------------------
    @staticmethod
    def _piece_cv(candidature_source_id: str, resume: str, recue_le) -> PieceDTO:
        version = correspondance.version_fichier(resume)
        return PieceDTO(
            source_id=f"{candidature_source_id}-cv-{version}",
            candidature_source_id=candidature_source_id,
            type="cv",
            nom_fichier=resume,
            storage_key=cle_stockage(resume),
            content_type=_content_type(resume),
            recue_le=_datetime(recue_le),
            version=version,
        )

    def list_pieces(self, since: datetime | None = None) -> list[PieceDTO]:
        """Pièces courantes : dossier unique d'une candidature à un concours (règle 47), CV
        courant du profil pour une offre ou une spontanée (règle 48). Même incrémental que
        ``list_candidatures``."""
        result: dict[str, PieceDTO] = {}
        for a in self._lignes(*self._concours_sql(since)):
            documents = _texte(a["documents"])
            if not documents:
                continue
            candidature = f"CA-{_uuid(a['id'])}"
            result[f"{candidature}-doc"] = PieceDTO(
                source_id=f"{candidature}-doc",
                candidature_source_id=candidature,
                type="dossier",
                nom_fichier=documents,
                storage_key=cle_stockage(documents),
                content_type="application/pdf",
                recue_le=_datetime(a["created_at"]),
            )
        sql = (
            "SELECT o.id, p.resume, p.updated_at FROM mafoa_ro.candidatures_offres o "
            "JOIN mafoa_ro.profils p ON p.user_id = o.user_id"
        )
        params = None
        if since is not None:
            sql += " WHERE o.applied_at > %(since)s OR p.updated_at > %(since)s"
            params = {"since": since}
        for a in self._lignes(sql + " ORDER BY o.id", params):
            resume = _texte(a["resume"])
            if resume:
                piece = self._piece_cv(f"JA-{a['id']}", resume, a["updated_at"])
                result[piece.source_id] = piece
        for p, _sous_listes in self._spontanees():
            piece = self._piece_cv(f"CP-{p['id']}", _texte(p["resume"]), p["updated_at"])
            result[piece.source_id] = piece
        return list(result.values())

    # --- Identifiants (synchronisation complète) ---------------------------------------
    def list_identifiants(self) -> IdentifiantsSource:
        candidatures = {
            ligne["source_id"]
            for ligne in self._lignes("SELECT source_id FROM mafoa_ro.identifiants_candidatures")
        }
        profils = self._lignes(
            "SELECT source_id, a_un_cv, a_postule FROM mafoa_ro.identifiants_profils"
        )
        candidatures |= {p["source_id"] for p in profils if p["a_un_cv"] and not p["a_postule"]}
        comptes = self._lignes("SELECT source_id, is_active FROM mafoa_ro.identifiants_comptes")
        pieces = self._lignes("SELECT source_id FROM mafoa_ro.identifiants_pieces")
        return IdentifiantsSource(
            candidatures=frozenset(candidatures),
            profils=frozenset(p["source_id"] for p in profils),
            comptes=frozenset(c["source_id"] for c in comptes),
            comptes_desactives=frozenset(c["source_id"] for c in comptes if not c["is_active"]),
            pieces=frozenset(p["source_id"] for p in pieces),
        )

    # --- Lecture d'une pièce (Spaces) ----------------------------------------------------
    @property
    def lecteur(self):
        if self._lecteur is None:
            from .spaces import lecteur_par_defaut

            self._lecteur = lecteur_par_defaut()
        return self._lecteur

    def read_piece(
        self,
        storage_key: str,
        *,
        max_bytes: int | None = None,
        timeout: float | None = None,
        sha256_attendu: str | None = None,
    ) -> bytes:
        """Lecture à la demande dans Spaces (``GetObject`` seulement), jamais de copie.
        ``sha256_attendu`` (facultatif) : ``spaces.EmpreinteDivergente`` si le contenu diffère.
        """
        return self.lecteur.lire(
            storage_key, max_bytes=max_bytes, timeout=timeout, sha256_attendu=sha256_attendu
        )

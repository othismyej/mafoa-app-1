"""Correspondance entre les enregistrements bruts du site et les données de l'application.

KAN-46, section F (règles 42 à 46) et identité (règle 38). Code pur, sans accès à la base,
partagé par toutes les sources (``FixtureSource`` aujourd'hui, ``DatabaseSource`` demain).

**Liste d'autorisation, jamais de liste d'exclusion (règle 44).** Seules les clés listées dans
``construire_donnees_declarees`` sont copiées, sous des noms propres à l'application ; toute autre
clé du snapshot (présente ou future) est ignorée. :data:`CLES_INTERDITES` n'est **pas** un
filtre : c'est la liste, vérifiée par les tests, des clés du site qui ne doivent jamais figurer
dans les données déclarées.

**Parseur tolérant (règle 45).** Valeurs ``null``, chaînes vides, listes absentes ou d'un type
inattendu : ignorées sans erreur. Dates acceptées : ``JJ/MM/AAAA``, ``AAAA-MM-JJ`` et datetime
ISO (partie date) ; toute autre forme est conservée brute (``<champ>_brut``) et la date est
absente.

Enregistrement brut d'une candidature de concours (``champs``) : ``current_diplome``,
``diplome_name``, ``diplome_date``, ``sector_id``, ``other_diplomes``, ``mention``,
``etablissement``, ``city``, ``country``. Snapshot (``profile_snapshot``) : voir
``docs/site/modeles-code.md`` §2.5.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime

from apps.evaluation.eligibility import referentiels
from apps.evaluation.eligibility.levels import NIVEAU_LABELS, lire_niveau

#: Clés du site qui ne figurent **jamais** dans les données déclarées, à aucun niveau
#: d'imbrication (règle 44). L'identité va dans ``Candidat`` (règle 38) ; ``bio`` et
#: ``job_search_country`` seulement dans les détails d'une spontanée (lot 3).
CLES_INTERDITES = frozenset(
    {
        "gender",
        "profile_picture",
        "address",
        "current_salary",
        "linkedin_url",
        "region",
        "birth_date",
        "cin",
        "email",
        "phone_number",
        "full_name",
        "city",
        "country",
        "bio",
        "job_search_country",
    }
)

#: Champs d'une candidature de concours lus par l'application (liste d'autorisation).
CHAMPS_CANDIDATURE = (
    "current_diplome",
    "diplome_name",
    "diplome_date",
    "sector_id",
    "other_diplomes",
    "mention",
    "etablissement",
    "city",
    "country",
)

#: Motif de refus d'une candidature dont la construction a échoué de façon inattendue.
DONNEES_ILLISIBLES = "donnees_illisibles"

TEXTE_MAX = 255

_JJ_MM_AAAA = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_AAAA_MM_JJ = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")


# --------------------------------------------------------------------------------------
# Lecture tolérante des valeurs
# --------------------------------------------------------------------------------------


def lire_date(valeur) -> tuple[date | None, str | None]:
    """``(date, None)`` pour une date reconnue, ``(None, brut)`` pour une forme non reconnue,
    ``(None, None)`` pour une valeur vide. Ne lève jamais d'erreur."""
    if valeur is None or isinstance(valeur, bool):
        return None, None
    if isinstance(valeur, datetime):
        return valeur.date(), None
    if isinstance(valeur, date):
        return valeur, None
    if not isinstance(valeur, str):
        return None, str(valeur)[:100]
    texte = valeur.strip()
    if not texte:
        return None, None
    try:
        if m := _JJ_MM_AAAA.match(texte):
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))), None
        if m := _AAAA_MM_JJ.match(texte):
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), None
    except ValueError:
        pass  # 31/02/2020 : forme reconnue, date impossible → brute
    return None, texte[:100]


def _texte(valeur, maximum: int = TEXTE_MAX) -> str:
    if isinstance(valeur, str):
        return valeur.strip()[:maximum]
    if isinstance(valeur, int | float) and not isinstance(valeur, bool):
        return str(valeur)[:maximum]
    return ""


def _entier(valeur) -> int | None:
    if isinstance(valeur, bool):
        return None
    if isinstance(valeur, int):
        return valeur
    if isinstance(valeur, str) and valeur.strip().isdigit():
        return int(valeur.strip())
    return None


def _dict(valeur) -> dict:
    return valeur if isinstance(valeur, dict) else {}


def _liste(valeur) -> list[dict]:
    return [e for e in valeur if isinstance(e, dict)] if isinstance(valeur, list) else []


def _poser(cible: dict, cle: str, valeur) -> None:
    """Ajoute ``cle`` seulement si la valeur est renseignée."""
    if valeur not in (None, "", [], {}):
        cible[cle] = valeur


def _poser_date(cible: dict, cle: str, valeur) -> date | None:
    lue, brut = lire_date(valeur)
    if lue is not None:
        cible[cle] = lue.isoformat()
    elif brut is not None:
        cible[f"{cle}_brut"] = brut
    return lue


def _libelle_ref(refs: dict | None, type_: str, valeur) -> str:
    """Libellé d'un référentiel : un libellé (snapshot) est gardé tel quel ; un id est
    rapproché de la table importée."""
    ident = _entier(valeur)
    if ident is not None and refs:
        return _texte(refs.get((type_, ident), ""))
    return _texte(valeur) if ident is None else ""


# --------------------------------------------------------------------------------------
# Niveaux et tranches déclarés (règles 8, 9 et 12)
# --------------------------------------------------------------------------------------


def niveau_formation(texte: str) -> str | None:
    """Niveau lu dans un intitulé libre (règle 9), sous une forme relue à l'identique par le
    moteur : libellé canonique (« Bac+5 »), ou le texte d'origine pour un niveau partiel
    (« Niveau Bac+2 » n'est jamais réécrit « Bac »). ``None`` si non reconnu."""
    lu = lire_niveau(texte)
    if lu.niveau is None:
        return None
    canonique = NIVEAU_LABELS[lu.niveau]
    if lu.partiel or lire_niveau(canonique) != lu:
        return texte.strip()[:TEXTE_MAX]
    return canonique


def _niveau_declare(donnees: dict, valeur) -> None:
    texte = _texte(valeur)
    if not texte:
        return
    code = texte if referentiels.code_niveau_connu(texte) else None
    code = code or referentiels.code_niveau_depuis_libelle(texte)
    if code:
        donnees["niveau_declare"] = code
    else:
        donnees["niveau_declare_brut"] = texte


def _experience_declaree(donnees: dict, valeur) -> None:
    texte = _texte(valeur)
    if not texte:
        return
    code = referentiels.code_tranche_depuis_libelle(texte)
    if code:
        donnees["experience_declaree"] = code
    else:
        donnees["experience_declaree_brut"] = texte


# --------------------------------------------------------------------------------------
# Construction des données déclarées (règles 42 et 43)
# --------------------------------------------------------------------------------------


def formation_candidature(champs: dict, refs: dict | None = None) -> dict:
    """``formation[0]`` : diplôme de la candidature à un concours (``source = candidature``)."""
    f: dict = {"source": "candidature"}
    intitule = _texte(champs.get("current_diplome"))
    _poser(f, "intitule", intitule)
    if intitule:
        _poser(f, "niveau", niveau_formation(intitule))
    _poser(f, "specialite", _texte(champs.get("diplome_name")))
    secteur_id = _entier(champs.get("sector_id"))
    if secteur_id is not None:
        _poser(f, "domaine", _libelle_ref(refs, "secteur", secteur_id))
        f["domaine_id_site"] = secteur_id
    obtenu = _poser_date(f, "date_obtention", champs.get("diplome_date"))
    if obtenu is not None:
        f["annee_obtention"] = obtenu.year
    _poser(f, "mention", _texte(champs.get("mention"), 20))
    _poser(f, "etablissement", _texte(champs.get("etablissement")))
    _poser(f, "ville", _texte(champs.get("city")))
    _poser(f, "pays", _texte(champs.get("country")))
    _poser(f, "autres_diplomes", _texte(champs.get("other_diplomes")))
    return f


def formations_profil(snapshot) -> list[dict]:
    """``snapshot.educations[]`` → formations du profil (``source = profil``)."""
    result = []
    for e in _liste(_dict(snapshot).get("educations")):
        f: dict = {"source": "profil"}
        _poser(f, "intitule", _texte(e.get("degree")))
        _poser(f, "specialite", _texte(e.get("field_of_study")))
        _poser(f, "etablissement", _texte(e.get("institution")))
        _poser_date(f, "debut", e.get("start_date"))
        fin = _poser_date(f, "fin", e.get("end_date"))
        if fin is not None:
            f["annee_obtention"] = fin.year
        if len(f) > 1:
            result.append(f)
    return result


def experiences_declarees(snapshot, refs: dict | None = None) -> list[dict] | None:
    """``snapshot.work_experiences`` → expériences déclarées, ou ``None`` (« non renseignée »).

    Une liste vide ou absente (formulaire simplifié, champ facultatif non rempli) n'est
    **jamais** « aucune expérience » (règle 15) : la clé ``experiences`` doit alors être absente
    des données déclarées, pour que le moteur ne conclue jamais « 0 an donc non éligible ». Ni
    ville ni pays d'une expérience (règle 44).
    """
    experiences = []
    for e in _liste(_dict(snapshot).get("work_experiences")):
        x: dict = {
            "employeur": _texte(e.get("company")),
            "poste": _texte(e.get("job_title")),
            "debut": None,
            "fin": None,
        }
        debut, brut = lire_date(e.get("start_date"))
        x["debut"] = debut.isoformat() if debut else None
        if brut is not None:
            x["debut_brut"] = brut
        fin, brut = lire_date(e.get("end_date"))
        x["fin"] = fin.isoformat() if fin else None
        if brut is not None:
            x["fin_brut"] = brut
        _poser(x, "fonction", _libelle_ref(refs, "fonction", e.get("function")))
        _poser(x, "secteur", _libelle_ref(refs, "secteur", e.get("sector")))
        experiences.append(x)
    return experiences or None


def donnees_experiences(snapshot) -> dict:
    """Fragment des données déclarées : ``{"experiences": [...]}`` ou ``{}`` (clé absente)."""
    experiences = experiences_declarees(snapshot)
    return {} if experiences is None else {"experiences": experiences}


def _langues(snapshot) -> list[dict]:
    result = []
    for e in _liste(_dict(snapshot).get("languages")):
        x: dict = {}
        _poser(x, "langue", _texte(e.get("language"), 30))
        _poser(x, "maitrise", _texte(e.get("proficiency"), 50))
        if x:
            result.append(x)
    return result


def _certificats(snapshot) -> list[dict]:
    result = []
    for e in _liste(_dict(snapshot).get("certificates")):
        x: dict = {}
        _poser(x, "intitule", _texte(e.get("certificate_name")))
        _poser(x, "organisme", _texte(e.get("institution")))
        _poser_date(x, "date", e.get("issue_date"))
        if x:
            result.append(x)
    return result


def _situation_actuelle(snapshot, refs: dict | None) -> dict:
    s = _dict(snapshot)
    x: dict = {}
    _poser(x, "poste", _texte(s.get("current_job_title")))
    _poser(x, "fonction", _libelle_ref(refs, "fonction", s.get("current_function")))
    _poser(x, "secteur", _libelle_ref(refs, "secteur", s.get("current_sector")))
    return x


def construire_donnees_declarees(champs, snapshot, referentiels_site: dict | None = None) -> dict:
    """Données déclarées d'une candidature, au format de l'application (règle 43).

    ``champs`` : champs du diplôme d'une candidature à un concours (``None`` pour une offre ou
    une spontanée, sans ``formation[0]`` de candidature) ; ``snapshot`` : snapshot du profil
    (offre, concours) ou profil courant (spontanée), n'importe quel type (un non-dictionnaire
    est ignoré) ; ``referentiels_site`` : ``{(type, id): libellé}`` pour les ids de secteur et
    de fonction. Fonction pure : aucune requête, aucun effet de bord.
    """
    donnees: dict = {}
    formation = []
    if isinstance(champs, dict):
        f0 = formation_candidature(champs, referentiels_site)
        if len(f0) > 1:
            formation.append(f0)
    formation.extend(formations_profil(snapshot))
    if formation:
        donnees["formation"] = formation
    s = _dict(snapshot)
    _niveau_declare(donnees, s.get("education_level"))
    _experience_declaree(donnees, s.get("experience_level"))
    experiences = experiences_declarees(snapshot, referentiels_site)
    if experiences is not None:
        donnees["experiences"] = experiences
    _poser(donnees, "langues", _langues(snapshot))
    _poser(donnees, "certificats", _certificats(snapshot))
    _poser(donnees, "situation_actuelle", _situation_actuelle(snapshot, referentiels_site))
    return donnees


def champs_filtres(champs) -> dict:
    """Champs d'une candidature de concours limités à la liste d'autorisation."""
    if not isinstance(champs, dict):
        return {}
    return {k: champs.get(k) for k in CHAMPS_CANDIDATURE if champs.get(k) not in (None, "")}


class _IdsBruts(dict):
    """« Référentiel » de l'empreinte : un id de secteur ou de fonction est rendu tel quel
    (``#7``). L'empreinte dépend ainsi des ids saisis par le candidat (un changement de secteur
    est une modification), pas des libellés du référentiel (un libellé renommé au site n'est pas
    une modification du dossier)."""

    def __bool__(self) -> bool:
        return True

    def get(self, cle, defaut=None):
        return f"#{cle[1]}"


_IDS_BRUTS = _IdsBruts()


def empreinte_source(champs, snapshot, nom_fichier_documents: str = "") -> str:
    """Empreinte SHA-256 des champs sources (règle 46) : champs du diplôme, snapshot **filtré**
    (une clé hors liste d'autorisation ne change pas l'empreinte) et nom du fichier
    « Documents » (le nom n'est jamais conservé, seule l'empreinte l'est)."""
    contenu = {
        "champs": champs_filtres(champs),
        "snapshot": construire_donnees_declarees(None, snapshot, _IDS_BRUTS),
        "documents": nom_fichier_documents or "",
    }
    brut = json.dumps(contenu, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(brut.encode()).hexdigest()


def empreinte_donnees(donnees: dict) -> str:
    """Empreinte de repli quand la source n'en fournit pas : données déclarées seules."""
    brut = json.dumps(donnees or {}, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(brut.encode()).hexdigest()


def preparer_candidature(
    champs, snapshot, referentiels_site: dict | None = None, nom_fichier_documents: str = ""
) -> tuple[dict | None, str, str]:
    """``(données déclarées, empreinte, motif de refus)``. Aucune exception ne remonte : une
    erreur inattendue donne ``(None, "", "donnees_illisibles")`` (règle 45)."""
    try:
        donnees = construire_donnees_declarees(champs, snapshot, referentiels_site)
        return donnees, empreinte_source(champs, snapshot, nom_fichier_documents), ""
    except Exception:  # noqa: BLE001 — une candidature illisible ne bloque pas la synchronisation
        return None, "", DONNEES_ILLISIBLES


# --------------------------------------------------------------------------------------
# Profil CVthèque d'une candidature spontanée (lot 3, règles 54 et 60)
# --------------------------------------------------------------------------------------

#: Taille maximale de « À propos de moi » conservée (règle 60, Q7).
A_PROPOS_MAX = 5000


def profil_dans_le_perimetre(profil, a_postule: bool) -> bool:
    """Règle 54 (décision PO) : nom complet non vide, CV présent, compte n'ayant jamais
    postulé. ``a_postule`` : le compte a une candidature (concours ou offre) au site."""
    p = _dict(profil)
    return bool(_texte(p.get("full_name"))) and bool(_texte(p.get("resume"))) and not a_postule


def profil_cvtheque(profil, refs: dict | None = None):
    """Situation actuelle, pays de recherche, niveau et tranche déclarés, « À propos » d'un
    profil CVthèque (liste d'autorisation, règles 44 et 60). Fonction pure."""
    from .dto import ProfilCVthequeDTO

    p = _dict(profil)
    niveau: dict = {}
    _niveau_declare(niveau, p.get("education_level"))
    tranche: dict = {}
    _experience_declaree(tranche, p.get("experience_level"))
    bio = p.get("bio")
    return ProfilCVthequeDTO(
        poste_actuel=_texte(p.get("current_job_title"), 150),
        fonction_actuelle=_libelle_ref(refs, "fonction", p.get("current_function")),
        secteur_actuel=_libelle_ref(refs, "secteur", p.get("current_sector")),
        pays_recherche=_texte(p.get("job_search_country"), 100),
        experience_declaree=tranche.get("experience_declaree", ""),
        niveau_declare=niveau.get("niveau_declare", ""),
        a_propos=bio.strip()[: A_PROPOS_MAX + 1] if isinstance(bio, str) else "",
    )


# --------------------------------------------------------------------------------------
# Identité d'un compte (règle 38) et pièces (règles 47 et 48)
# --------------------------------------------------------------------------------------


def identite_candidat(compte, profil, snapshot=None) -> dict:
    """Identité d'un compte : profil **courant**, à défaut le snapshot le plus récent.

    Seuls ``nom_complet``, e-mail de contact (``profile.email``, à défaut l'e-mail du compte),
    téléphone, CIN, date de naissance et ville sont lus. Jamais : civilité / sexe, photo,
    adresse, région, LinkedIn, salaire (règle 44).
    """
    compte, p, s = _dict(compte), _dict(profil), _dict(snapshot)
    profil_vide = not _texte(p.get("full_name"))
    source = s if profil_vide else p

    def valeur(cle: str, maximum: int = TEXTE_MAX) -> str:
        return _texte(source.get(cle), maximum)

    naissance, _brut = lire_date(source.get("birth_date"))
    return {
        "nom_complet": valeur("full_name"),
        "email": valeur("email") or _texte(compte.get("email")),
        "telephone": valeur("phone_number", 30),
        "cin": valeur("cin", 20),
        "date_naissance": naissance,
        "ville": valeur("city", 100),
    }


def version_fichier(nom_fichier_site: str) -> str:
    """Version d'un fichier du site (règle 48) : 12 premiers hex du SHA-256 de son nom en base
    (opaque ; le nom lui-même n'est jamais conservé)."""
    return hashlib.sha256((nom_fichier_site or "").encode()).hexdigest()[:12]


#: Extensions de CV acceptées par le site (règle 48).
EXTENSIONS_CV = ("pdf", "doc", "docx")
CONTENT_TYPES_CV = {
    "pdf": "application/pdf",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
NOM_DOSSIER = "Dossier de candidature.pdf"


def nom_affiche_piece(type_piece: str, nom_fichier_site: str) -> str:
    """Nom générique d'une pièce (le nom du site peut contenir la CIN) : « Dossier de
    candidature.pdf », « CV.<ext> », « <Type>.<ext> »."""
    if type_piece == "dossier":
        return NOM_DOSSIER
    _base, point, ext = (nom_fichier_site or "").rpartition(".")
    ext = ext.lower() if point and re.fullmatch(r"[a-z0-9]{1,5}", ext.lower()) else ""
    libelle = {
        "cv": "CV",
        "diplome": "Diplôme",
        "attestation_travail": "Attestation de travail",
        "lettre": "Lettre de motivation",
    }.get(type_piece, "Pièce")
    return f"{libelle}.{ext}" if ext else libelle

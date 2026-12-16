"""Candidatures spontanées (KAN-39, révisée par KAN-46 lot 3) : correspondance entre le contrat
``SiteSource`` et le modèle.

Définition (décision PO du 2026-12-15, KAN-46 règle 54) : un **profil CVthèque** (``CP-<id du
profil>``) au nom complet non vide, avec CV, dont le compte n'a **jamais** postulé (ni au site, ni
connu de l'application). Le site ne porte ni souhait structuré ni consentement : seuls la
situation actuelle, le pays de recherche et « À propos » sont importés (règles 59 et 60).

Isolé ici : résolution du type, contrôle de cohérence d'un DTO, correspondance des fonctions,
valeurs des détails d'une spontanée.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from apps.evaluation.eligibility import referentiels
from apps.evaluation.eligibility.levels import normalize_text
from apps.recruitment.models import Candidature, DetailsSpontanee, Fonction

from .dto import CandidatureDTO, ProfilCVthequeDTO, SouhaitsDTO

TYPES = tuple(Candidature.Type.values)  # concours, offre, spontanee
CONCOURS = Candidature.Type.CONCOURS
OFFRE = Candidature.Type.OFFRE
SPONTANEE = Candidature.Type.SPONTANEE

# Motifs de refus d'un DTO (règle 12), journalisés avec le seul ``source_id``.
REFUS_TYPE_INCONNU = "type_inconnu"
REFUS_SANS_TYPE_NI_CIBLE = "sans_type_ni_cible"
REFUS_SPONTANEE_AVEC_CIBLE = "spontanee_avec_cible"
REFUS_CONCOURS_SANS_POSTE = "concours_sans_poste"
REFUS_OFFRE_SANS_OFFRE = "offre_sans_offre"
REFUS_CIBLES_MULTIPLES = "cibles_multiples"
#: KAN-46, règle 54 : profil dont le compte a déjà une candidature (concours ou offre) connue de
#: l'application, même supprimée depuis au site : jamais importé comme spontanée.
REFUS_A_DEJA_POSTULE = "a_deja_postule"


@dataclass(frozen=True)
class TypeResolu:
    type: str | None
    refus: str = ""


def resoudre_type(dto: CandidatureDTO) -> TypeResolu:
    """Type explicite du DTO, ou déduit d'une cible (compatibilité), jamais « spontanée » par
    défaut (règles 3 et 11). Un DTO incohérent est refusé (règle 12)."""
    poste, offre = bool(dto.poste_source_id), bool(dto.offre_source_id)
    type_ = dto.type
    if type_ is None or type_ == "":
        if poste and offre:
            return TypeResolu(None, REFUS_CIBLES_MULTIPLES)
        if poste:
            return TypeResolu(CONCOURS)
        if offre:
            return TypeResolu(OFFRE)
        return TypeResolu(None, REFUS_SANS_TYPE_NI_CIBLE)
    if type_ not in TYPES:
        return TypeResolu(None, REFUS_TYPE_INCONNU)
    if type_ == SPONTANEE and (poste or offre):
        return TypeResolu(None, REFUS_SPONTANEE_AVEC_CIBLE)
    if type_ == CONCOURS and not poste:
        return TypeResolu(None, REFUS_CONCOURS_SANS_POSTE)
    if type_ == OFFRE and not offre:
        return TypeResolu(None, REFUS_OFFRE_SANS_OFFRE)
    if poste and offre:
        return TypeResolu(None, REFUS_CIBLES_MULTIPLES)
    return TypeResolu(str(type_))


def _cle(texte: str) -> str:
    return normalize_text(texte or "").replace(" ", "").replace("/", "").replace("_", "")


#: Code ou libellé du site (normalisé) → valeur de ``Fonction``. À compléter avec les libellés
#: réels du site (QS2).
_FONCTIONS = {}
for _valeur, _libelle in Fonction.choices:
    _FONCTIONS[_cle(_valeur)] = _valeur
    _FONCTIONS[_cle(str(_libelle))] = _valeur


def fonction_depuis_site(libelle: str) -> tuple[str, str]:
    """``(valeur de Fonction, libellé brut)`` : valeur vide et libellé conservé si inconnue
    (règle 15)."""
    libelle = (libelle or "").strip()
    if not libelle:
        return "", ""
    valeur = _FONCTIONS.get(_cle(libelle))
    if valeur:
        return valeur, ""
    return "", libelle[:150]


def valeurs_souhaits(souhaits: SouhaitsDTO | None, date_mise_a_jour=None) -> dict:
    """Champs « souhaits » de ``DetailsSpontanee`` à partir du DTO ; absent = tous vides
    (règle 15). Le site n'a ni souhait ni consentement : vides pour toute spontanée du site
    (KAN-46, règle 59)."""
    s = souhaits or SouhaitsDTO()
    fonction, brute = fonction_depuis_site(s.fonction_souhaitee)
    message = s.message or ""
    tronque = len(message) > DetailsSpontanee.MESSAGE_MAX
    return {
        "fonction_souhaitee": fonction,
        "fonction_souhaitee_brute": brute,
        "secteur_souhaite": (s.secteur_souhaite or "").strip()[:150],
        "lieu_souhaite": (s.lieu_souhaite or "").strip()[:100],
        "disponibilite": (s.disponibilite or "").strip()[:100],
        "message": message[: DetailsSpontanee.MESSAGE_MAX],
        "message_tronque": tronque,
        "consentement_vivier": s.consentement_vivier,
        "consentement_le": s.consentement_le,
        "mise_a_jour_source_le": date_mise_a_jour,
    }


def valeurs_profil(profil: ProfilCVthequeDTO | None) -> dict:
    """Situation actuelle et pays de recherche d'un profil CVthèque (KAN-46, règle 60).

    La fonction actuelle est rapprochée par libellé des 13 valeurs de ``Fonction`` ; une famille
    de métiers (ou tout libellé inconnu) laisse ``fonction_actuelle`` vide et garde le libellé.
    « À propos » (``bio``) devient le message, tronqué à 5 000 caractères (échappé à
    l'affichage). Absent : tous vides.
    """
    p = profil or ProfilCVthequeDTO()
    libelle = (p.fonction_actuelle or "").strip()
    fonction = referentiels.fonction_depuis_libelle(libelle) if libelle else ""
    valeurs = {
        "poste_actuel": (p.poste_actuel or "").strip()[:150],
        "fonction_actuelle": fonction,
        "fonction_actuelle_brute": "" if fonction else libelle[:150],
        "secteur_actuel": (p.secteur_actuel or "").strip()[:150],
        "pays_recherche": (p.pays_recherche or "").strip()[:100],
        "experience_declaree": (p.experience_declaree or "").strip()[:10],
        "niveau_declare": (p.niveau_declare or "").strip()[:30],
    }
    if profil is not None:
        message = p.a_propos or ""
        valeurs["message"] = message[: DetailsSpontanee.MESSAGE_MAX]
        valeurs["message_tronque"] = len(message) > DetailsSpontanee.MESSAGE_MAX
    return valeurs


def valeurs_details(dto: CandidatureDTO) -> dict:
    """Champs de ``DetailsSpontanee`` (sans la date de mise à jour, calculée par la
    synchronisation, règle 63) : souhaits du DTO (vides pour le site) et profil CVthèque."""
    valeurs = valeurs_souhaits(dto.souhaits)
    valeurs.pop("mise_a_jour_source_le")
    valeurs.update(valeurs_profil(dto.profil))
    return valeurs


def empreinte_profil(empreinte_donnees: str, details: dict) -> str:
    """Empreinte d'une spontanée : données déclarées (profil et sous-listes) et détails du profil
    (situation, pays, « À propos »). Le site ne date pas les changements des sous-listes : un
    changement d'empreinte date la mise à jour du profil (règle 63)."""
    brut = json.dumps(
        {"donnees": empreinte_donnees, "details": details},
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )
    return hashlib.sha256(brut.encode()).hexdigest()

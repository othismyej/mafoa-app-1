"""Identifiants stables du site (``SourceRef``), KAN-46 règles 1 à 6.

``source_id`` = clé primaire du site **préfixée** ; un slug n'est jamais une clé. Un identifiant ne
contient jamais de donnée personnelle ni de clé d'objet Spaces. Code pur, sans accès à la base.
"""

from __future__ import annotations

import hashlib
import re
import uuid

from apps.evaluation.eligibility.levels import normalize_text

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_ENTIER = r"[1-9][0-9]*"
_CANDIDATURE = rf"(?:CA-{_UUID}|JA-{_ENTIER}|CP-{_ENTIER})"
_TYPES_PIECE_ANCIENS = r"(?:cv|diplome|attestation_travail|lettre|dossier|autre)"

ORGANISATION = "organisation"
CONCOURS = "concours"
POSTE = "poste"
OFFRE = "offre"
CANDIDAT = "candidat"
CANDIDATURE = "candidature"
PIECE = "piece"
PUBLICATION = "publication"

FORMATS: dict[str, re.Pattern[str]] = {
    ORGANISATION: re.compile(rf"ET-{_UUID}|OP-[0-9a-f]{{16}}"),
    CONCOURS: re.compile(rf"CB-{_UUID}"),
    POSTE: re.compile(rf"PC-{_UUID}"),
    OFFRE: re.compile(rf"JO-{_ENTIER}"),
    CANDIDAT: re.compile(rf"U-{_ENTIER}"),
    CANDIDATURE: re.compile(_CANDIDATURE),
    # Dossier de concours, CV versionné (règle 48) et anciennes pièces séparées (règle 4).
    PIECE: re.compile(
        rf"CA-{_UUID}-doc|(?:JA-{_ENTIER}|CP-{_ENTIER})-cv-[0-9a-f]{{12}}"
        rf"|{_CANDIDATURE}-ancien-{_TYPES_PIECE_ANCIENS}"
    ),
    PUBLICATION: re.compile(rf"(?:RR|RN)-{_UUID}"),
}

#: Motif de refus d'un DTO dont l'identifiant ne respecte pas le format de son type (règle 2).
IDENTIFIANT_INVALIDE = "identifiant_invalide"

_SEL_EMPREINTE = "integrations.site_source.identifiants.empreinte"


def valider_source_id(type_objet: str, valeur: str | None) -> bool:
    """Vrai si ``valeur`` respecte le format du type d'objet (règle 1). Type inconnu : erreur."""
    motif = FORMATS[type_objet]
    return isinstance(valeur, str) and motif.fullmatch(valeur) is not None


def empreinte_identifiant(valeur) -> str:
    """Référence non nominative d'un identifiant refusé (il peut contenir n'importe quoi).

    HMAC-SHA256 à clé dérivée de ``SECRET_KEY`` (``salted_hmac``) : une valeur courte ou
    prévisible (CIN, téléphone) ne peut pas être retrouvée par dictionnaire depuis le journal.
    """
    from django.utils.crypto import salted_hmac

    code = salted_hmac(_SEL_EMPREINTE, str(valeur), algorithm="sha256").hexdigest()
    return "invalide:" + code[:12]


def identifiant_organisation_privee(nom: str) -> str:
    """``OP-`` + 16 premiers hex du SHA-256 du nom normalisé (règle 6)."""
    cle = normalize_text(nom or "")
    return "OP-" + hashlib.sha256(cle.encode()).hexdigest()[:16]


# --------------------------------------------------------------------------------------
# Identifiants fictifs déterministes (règle 3)
# --------------------------------------------------------------------------------------

#: Espace de noms **fictif** des uuid5 de la fixture (aucun lien avec le site réel).
ESPACE_FIXTURE = uuid.UUID("6f1c2b4e-8d3a-5f70-9a1e-46a2b0c0f1d5")
#: Décalage des profils CVthèque fictifs (``SP-0003`` → ``CP-900003``).
DECALAGE_PROFIL = 900000


def _uuid_fixture(ancien: str) -> str:
    return str(uuid.uuid5(ESPACE_FIXTURE, ancien))


def identifiant_fixture(ancien: str, *, type_candidature: str | None = None) -> str:
    """Ancien identifiant de la fixture → identifiant au format du site (fonction pure).

    ``ORG-…`` → ``ET-<uuid>`` (organisation publique ; une organisation privée prend
    ``identifiant_organisation_privee``), ``C-…`` → ``CB-``, ``P-…`` → ``PC-``, ``J-1001`` →
    ``JO-1001``, ``U-0007`` → ``U-7``, ``A-0012`` → ``CA-<uuid>`` (concours) ou ``JA-12``
    (``type_candidature="offre"``), ``SP-0003`` → ``CP-900003``. Format non reconnu :
    ``ValueError``.
    """
    if m := re.fullmatch(r"A-(\d+)", ancien):
        if type_candidature == "offre":
            return f"JA-{int(m.group(1))}"
        return f"CA-{_uuid_fixture(ancien)}"
    if m := re.fullmatch(r"SP-(\d+)", ancien):
        return f"CP-{DECALAGE_PROFIL + int(m.group(1))}"
    if m := re.fullmatch(r"U-(\d+)", ancien):
        return f"U-{int(m.group(1))}"
    if m := re.fullmatch(r"J-(\d+)", ancien):
        return f"JO-{int(m.group(1))}"
    if ancien.startswith("ORG-"):
        return f"ET-{_uuid_fixture(ancien)}"
    if ancien.startswith("C-"):
        return f"CB-{_uuid_fixture(ancien)}"
    if ancien.startswith("P-"):
        return f"PC-{_uuid_fixture(ancien)}"
    raise ValueError(f"Identifiant de fixture non reconnu : {ancien!r}")


def identifiant_piece_ancienne(candidature_source_id: str, type_piece: str) -> str:
    """Ancienne pièce séparée d'une candidature (règle 4) : ``<candidature>-ancien-<type>``."""
    return f"{candidature_source_id}-ancien-{type_piece}"


def identifiant_publication(nature: str, ancien: str) -> str:
    """Publication fictive : ``RR-<uuid>`` (résultats) ou ``RN-<uuid>`` (actualité)."""
    prefixe = "RR" if nature == "resultats" else "RN"
    return f"{prefixe}-{_uuid_fixture(f'{prefixe}:{ancien}')}"

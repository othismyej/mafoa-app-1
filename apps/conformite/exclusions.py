"""Liste d'exclusion de la synchronisation (KAN-22, règles 17 à 20).

Un candidat ou une candidature purgés ou supprimés ne doivent jamais être réimportés depuis le
site (``integrations.site_source.sync``), quelle que soit la source (fixture, base, API). La
liste ne contient qu'un HMAC-SHA256 de l'identifiant côté site ; la clé (``CONSERVATION_EXCLUSION_CLE``
ou, à défaut, une clé dérivée de ``SECRET_KEY``) n'est jamais en base.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable

from django.conf import settings
from django.utils import timezone

from .models import ExclusionSynchronisation, VersionCleExclusion

TypeObjet = ExclusionSynchronisation.TypeObjet
#: Domaine de séparation de la clé dérivée (jamais réutilisée ailleurs).
_DOMAINE = b"mafoa/conformite/exclusion-synchronisation/v1"
#: Constante dont le HMAC identifie la clé en service (jamais la clé elle-même).
_DOMAINE_VERSION = b"mafoa/conformite/exclusion-synchronisation/version-cle/v1"


class CleExclusionIncoherente(RuntimeError):
    """La clé HMAC en service ne correspond plus à la liste d'exclusion enregistrée."""


MESSAGE_CLE_INCOHERENTE = (
    "La clé de la liste d'exclusion (CONSERVATION_EXCLUSION_CLE, ou SECRET_KEY si elle est "
    "vide) ne correspond plus à la clé qui a servi à enregistrer les exclusions existantes : "
    "des dossiers purgés ou supprimés pourraient être réimportés. Rétablir la clé d'origine "
    "avant toute synchronisation (voir docs/specs/KAN-22-31-conservation-purge.md, rotation)."
)


def _cle() -> bytes:
    dediee = (getattr(settings, "CONSERVATION_EXCLUSION_CLE", "") or "").strip()
    if dediee:
        return dediee.encode()
    return hmac.new(settings.SECRET_KEY.encode(), _DOMAINE, hashlib.sha256).digest()


def version_cle() -> str:
    """HMAC-SHA256 d'une constante par la clé en service : identifie la clé sans la révéler."""
    return hmac.new(_cle(), _DOMAINE_VERSION, hashlib.sha256).hexdigest()


def verifier_cle(*, enregistrer: bool = False) -> None:
    """Refuse (:class:`CleExclusionIncoherente`) une clé qui ne correspond plus à la liste.

    ``enregistrer`` : enregistre la version de la clé en service si aucune ne l'est encore et
    que la liste est vide (première exclusion)."""
    enregistree = (
        VersionCleExclusion.objects.filter(pk=1).values_list("empreinte_version", flat=True).first()
    )
    actuelle = version_cle()
    if enregistree is None:
        if ExclusionSynchronisation.objects.exists():
            # Liste sans version (ligne supprimée à la main) : impossible de vérifier la clé.
            raise CleExclusionIncoherente(MESSAGE_CLE_INCOHERENTE)
        if enregistrer:
            VersionCleExclusion.objects.get_or_create(
                pk=1, defaults={"empreinte_version": actuelle}
            )
        return
    if not hmac.compare_digest(enregistree, actuelle):
        raise CleExclusionIncoherente(MESSAGE_CLE_INCOHERENTE)


def empreinte(type_objet: str, source_id: str) -> str:
    """HMAC-SHA256 (hexadécimal) de ``type_objet:source_id`` : jamais l'identifiant en clair."""
    message = f"{type_objet}:{source_id}".encode()
    return hmac.new(_cle(), message, hashlib.sha256).hexdigest()


def exclure(type_objet: str, source_ids: Iterable[str], motif: str) -> int:
    """Ajoute les identifiants (non vides) à la liste ; renvoie le nombre d'ajouts."""
    empreintes = {empreinte(type_objet, s) for s in source_ids if s}
    if not empreintes:
        return 0
    verifier_cle(enregistrer=True)
    existantes = set(
        ExclusionSynchronisation.objects.filter(
            type_objet=type_objet, empreinte__in=empreintes
        ).values_list("empreinte", flat=True)
    )
    nouvelles = [
        ExclusionSynchronisation(type_objet=type_objet, empreinte=e, motif=motif)
        for e in sorted(empreintes - existantes)
    ]
    ExclusionSynchronisation.objects.bulk_create(nouvelles, ignore_conflicts=True)
    return len(nouvelles)


class Exclusions:
    """Index des exclusions d'un type, chargé une fois par synchronisation."""

    def __init__(self, type_objet: str):
        self.type_objet = type_objet
        self._dates = dict(
            ExclusionSynchronisation.objects.filter(type_objet=type_objet).values_list(
                "empreinte", "created_at"
            )
        )

    def en_base(self, source_id: str | None) -> bool:
        """Revérification en base, juste avant un import (KAN-22, relecture : point 3)."""
        if not source_id:
            return False
        e = empreinte(self.type_objet, source_id)
        if ExclusionSynchronisation.objects.filter(
            type_objet=self.type_objet, empreinte=e
        ).exists():
            self._dates.setdefault(e, timezone.now())
            return True
        return False

    def date(self, source_id: str | None):
        """Date d'exclusion de l'identifiant, ou ``None`` s'il n'est pas exclu."""
        if not source_id or not self._dates:
            return None
        return self._dates.get(empreinte(self.type_objet, source_id))

    def contient(self, source_id: str | None) -> bool:
        return self.date(source_id) is not None

    def lever(self, source_id: str) -> None:
        """Lève l'exclusion (nouvelle candidature déposée après l’exclusion, règle 20)."""
        e = empreinte(self.type_objet, source_id)
        ExclusionSynchronisation.objects.filter(type_objet=self.type_objet, empreinte=e).delete()
        self._dates.pop(e, None)

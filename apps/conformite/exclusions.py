"""Liste d'exclusion de la synchronisation (KAN-22, règles 17 à 20).

Un candidat ou une candidature purgés ou supprimés ne doivent jamais être réimportés depuis le
site (``integrations.site_source.sync``), quelle que soit la source (fixture, base, API). La
liste ne contient qu'un HMAC-SHA256 de l'identifiant côté site ; la clé
(``CONSERVATION_EXCLUSION_CLE``, obligatoire en production ; en développement et en test,
clé dérivée de ``SECRET_KEY`` si elle est vide) n'est jamais en base.

**Rotation de clé** : changer la clé (ou ``SECRET_KEY`` quand la clé dédiée est vide) rend
toutes les empreintes existantes inopérantes, et les dossiers purgés seraient réimportés. Une
empreinte de version de la clé (``VersionCleExclusion``) est donc enregistrée avec la première
exclusion ; la synchronisation refuse de tourner si la clé en service ne lui correspond plus.
Après une fuite, la clé se change par **ré-enrobage** (:func:`reenrober`, commande
``reenrober_cle_exclusion``) : l'ancienne clé reste nécessaire (enrobée), mais ne suffit plus
seule à tester un identifiant contre la liste.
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


def _chaine_de_cles() -> list[bytes]:
    """Clés appliquées successivement : clés enrobées (de la plus ancienne à la plus
    récente, ``CONSERVATION_EXCLUSION_CLES_ENROBEES``) puis clé en service."""
    anciennes = getattr(settings, "CONSERVATION_EXCLUSION_CLES_ENROBEES", None) or []
    return [c.strip().encode() for c in anciennes if c.strip()] + [_cle()]


def _hmac_en_chaine(message: bytes, cles: list[bytes]) -> str:
    """``HMAC(kn, … HMAC(k2, HMAC(k1, message)))`` en hexadécimal : l'empreinte d'une clé
    enrobée par les suivantes (rotation sans connaître les identifiants en clair)."""
    resultat = hmac.new(cles[0], message, hashlib.sha256).hexdigest()
    for cle in cles[1:]:
        resultat = hmac.new(cle, resultat.encode(), hashlib.sha256).hexdigest()
    return resultat


def version_cle() -> str:
    """HMAC-SHA256 d'une constante par la clé en service : identifie la clé sans la révéler."""
    return _hmac_en_chaine(_DOMAINE_VERSION, _chaine_de_cles())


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
    return _hmac_en_chaine(message, _chaine_de_cles())


class ReenrobageImpossible(RuntimeError):
    """Configuration de rotation incohérente avec la liste enregistrée."""


def reenrober() -> int:
    """Rotation de la clé après une fuite (procédure dans la spécification, règle 18) :
    chaque empreinte ``e`` devient ``HMAC(nouvelle_clé, e)``, sans jamais connaître les
    identifiants en clair. Préalable : l'ancienne clé en service est ajoutée **à la fin** de
    ``CONSERVATION_EXCLUSION_CLES_ENROBEES`` et ``CONSERVATION_EXCLUSION_CLE`` reçoit la
    nouvelle. Refusé si la liste ne correspond pas à la chaîne sans la nouvelle clé.
    Transaction unique, sous le verrou commun avec la synchronisation. Renvoie le nombre
    d'empreintes ré-enrobées."""
    from django.db import transaction

    from .verrous import verrouiller_sync_suppression

    cles = _chaine_de_cles()
    if len(cles) < 2:
        raise ReenrobageImpossible(
            "Aucune clé enrobée : ajouter l'ancienne clé à CONSERVATION_EXCLUSION_CLES_ENROBEES."
        )
    with transaction.atomic():
        verrouiller_sync_suppression()
        enregistree = (
            VersionCleExclusion.objects.select_for_update()
            .filter(pk=1)
            .values_list("empreinte_version", flat=True)
            .first()
        )
        if enregistree is None:
            raise ReenrobageImpossible("Aucune version de clé enregistrée : rien à ré-enrober.")
        if hmac.compare_digest(enregistree, _hmac_en_chaine(_DOMAINE_VERSION, cles)):
            raise ReenrobageImpossible("La liste est déjà enrobée par la clé en service.")
        if not hmac.compare_digest(enregistree, _hmac_en_chaine(_DOMAINE_VERSION, cles[:-1])):
            raise ReenrobageImpossible(
                "La liste ne correspond pas aux clés enrobées configurées (ordre ou valeur)."
            )
        nouvelle = cles[-1]
        nombre = 0
        for exclusion in ExclusionSynchronisation.objects.select_for_update().order_by("pk"):
            exclusion.empreinte = hmac.new(
                nouvelle, exclusion.empreinte.encode(), hashlib.sha256
            ).hexdigest()
            exclusion.save(update_fields=["empreinte"])
            nombre += 1
        VersionCleExclusion.objects.filter(pk=1).update(empreinte_version=version_cle())
    return nombre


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

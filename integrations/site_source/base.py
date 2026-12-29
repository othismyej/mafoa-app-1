"""Interface commune de lecture du site Mafoa (lecture seule)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from datetime import datetime

from .dto import (
    CandidatDTO,
    CandidatureDTO,
    ConcoursDTO,
    IdentifiantsSource,
    OffreEmploiDTO,
    OrganisationDTO,
    PieceDTO,
    PosteConcoursDTO,
    PublicationDTO,
    ReferentielDTO,
)


class CleNonAutorisee(PermissionError):
    """Clé d'objet hors de la liste blanche de lecture (KAN-46, règle 78)."""


class PieceTooLarge(ValueError):
    """Pièce plus grande que le ``max_bytes`` demandé à ``read_piece`` (KAN-36).

    ``size`` : taille en octets si la source la connaît (taille annoncée par le stockage ou
    octets lus), ``None`` si elle sait seulement que la borne est dépassée. Jamais la clé
    d'objet dans le message : un chemin du site peut contenir la CIN."""

    def __init__(self, size: int | None = None):
        self.size = size
        super().__init__(
            "Pièce trop volumineuse."
            if size is None
            else f"Pièce trop volumineuse ({size} octets)."
        )


class SiteSource(ABC):
    """Source de données du site. Toutes les implémentations sont en lecture seule."""

    name: str = "abstract"

    def cle_autorisee(self, storage_key: str | None) -> bool:
        """Vrai si la clé désigne un fichier que l'application peut lire (règle 78) : par
        défaut, liste blanche des préfixes Spaces (dossiers de candidature et CV)."""
        from .stockage import cle_objet_autorisee

        return cle_objet_autorisee(storage_key)

    @abstractmethod
    def list_organisations(self) -> Iterable[OrganisationDTO]: ...

    @abstractmethod
    def list_concours(self) -> Iterable[ConcoursDTO]: ...

    @abstractmethod
    def list_postes(self) -> Iterable[PosteConcoursDTO]: ...

    @abstractmethod
    def list_offres(self) -> Iterable[OffreEmploiDTO]: ...

    @abstractmethod
    def list_candidats(self, since: datetime | None = None) -> Iterable[CandidatDTO]: ...

    @abstractmethod
    def list_candidatures(self, since: datetime | None = None) -> Iterable[CandidatureDTO]: ...

    @abstractmethod
    def list_pieces(self, since: datetime | None = None) -> Iterable[PieceDTO]: ...

    def list_referentiels(self) -> Iterable[ReferentielDTO]:
        """Référentiels complets du site (KAN-46, règle 18). Défaut : aucun (compatibilité)."""
        return []

    def list_publications(self) -> Iterable[PublicationDTO]:
        """Publications des postes, publiées ou non (règle 28). Défaut : aucune."""
        return []

    def list_identifiants(self) -> IdentifiantsSource | None:
        """Identifiants présents sur le site, lus en entier (KAN-46, règle 65), pour détecter les
        retraits à chaque synchronisation complète. ``None`` (défaut) : la source ne sait pas
        les lister ; aucune marque d'absence n'est alors posée ni levée."""
        return None

    @abstractmethod
    def read_piece(
        self, storage_key: str, *, max_bytes: int | None = None, timeout: float | None = None
    ) -> bytes:
        """Lit le contenu d'une pièce à la demande (aucune copie permanente).

        ``max_bytes`` (KAN-36) : la source ne charge jamais plus de ``max_bytes + 1`` octets et
        lève ``PieceTooLarge(size)`` si la pièce dépasse (taille annoncée par le stockage
        vérifiée avant toute lecture quand elle est connue). ``timeout`` (secondes) : délai de
        lecture ; un dépassement lève ``TimeoutError``. ``FileNotFoundError`` si la clé est
        inconnue de la source.
        """


class UnavailableSource(SiteSource):
    """Base des sources pas encore disponibles : chaque méthode lève NotImplementedError."""

    reason = "source non disponible"

    def _unavailable(self, *args, **kwargs):
        raise NotImplementedError(f"{type(self).__name__} : {self.reason}")

    list_organisations = list_concours = list_postes = list_offres = _unavailable
    list_candidats = list_candidatures = list_pieces = read_piece = _unavailable
    list_referentiels = list_publications = list_identifiants = _unavailable


def lire_piece(
    source: SiteSource,
    storage_key: str,
    *,
    max_bytes: int | None = None,
    timeout: float | None = None,
) -> bytes:
    """Chemin commun de lecture d'une pièce (synchronisation, visionneuse, lecture IA) : la clé
    est contrôlée par ``source.cle_autorisee`` avant toute lecture (règle 78). Jamais la clé
    dans le message : un chemin du site peut contenir la CIN."""
    if not source.cle_autorisee(storage_key):
        raise CleNonAutorisee("Clé d'objet non autorisée à la lecture.")
    return source.read_piece(storage_key, max_bytes=max_bytes, timeout=timeout)


def get_source(name: str | None = None) -> SiteSource:
    from django.conf import settings

    name = name or settings.SITE_SOURCE
    if name == "fixture":
        from .fixture_source import FixtureSource

        return FixtureSource(seed=settings.SITE_SOURCE_FIXTURE_SEED)
    if name == "database":
        # KAN-26 : base du site en lecture seule (alias ``site``, déclaré seulement si
        # SITE_DATABASE_URL est défini ; sinon ImproperlyConfigured) ; pièces dans Spaces.
        from .database_source import DatabaseSource

        return DatabaseSource()
    if name == "api":
        from .api_source import ApiSource

        return ApiSource()
    raise ValueError(f"Source inconnue : {name!r}")

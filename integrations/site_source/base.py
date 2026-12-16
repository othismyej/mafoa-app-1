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


class SiteSource(ABC):
    """Source de données du site. Toutes les implémentations sont en lecture seule."""

    name: str = "abstract"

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

        ``max_bytes`` : les implémentations réseau (Spaces, API) ne doivent pas charger plus que
        cette taille (lever une erreur ou renvoyer plus de ``max_bytes`` octets pour signaler le
        dépassement). ``timeout`` (secondes) : délai de lecture ; un dépassement lève
        ``TimeoutError``. ``FileNotFoundError`` si la clé est inconnue de la source.
        """


class UnavailableSource(SiteSource):
    """Base des sources pas encore disponibles : chaque méthode lève NotImplementedError."""

    reason = "source non disponible"

    def _unavailable(self, *args, **kwargs):
        raise NotImplementedError(f"{type(self).__name__} : {self.reason}")

    list_organisations = list_concours = list_postes = list_offres = _unavailable
    list_candidats = list_candidatures = list_pieces = read_piece = _unavailable
    list_referentiels = list_publications = list_identifiants = _unavailable


def get_source(name: str | None = None) -> SiteSource:
    from django.conf import settings

    name = name or settings.SITE_SOURCE
    if name == "fixture":
        from .fixture_source import FixtureSource

        return FixtureSource(seed=settings.SITE_SOURCE_FIXTURE_SEED)
    if name == "database":
        # KAN-46, règle 75 : préparée, non branchée tant que l'accès n'est pas obtenu.
        from .database_source import DatabaseSource

        raise NotImplementedError(f"DatabaseSource : {DatabaseSource.reason}")
    if name == "api":
        from .api_source import ApiSource

        return ApiSource()
    raise ValueError(f"Source inconnue : {name!r}")

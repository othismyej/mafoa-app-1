"""Suite de tests de contrat de ``SiteSource`` (KAN-46, règle 80, CA68).

Paramétrée par source : toute implémentation (``FixtureSource``, ``DatabaseSource`` sur la base
du site simulée — KAN-26 —, puis ``ApiSource``) doit la passer à l'identique. Pour ajouter une
source, l'inscrire dans ``SOURCES`` (une chaîne : nom d'une fixture pytest qui la fournit).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

import pytest

from integrations.site_source import identifiants as ids
from integrations.site_source.base import SiteSource
from integrations.site_source.correspondance import CLES_INTERDITES
from integrations.site_source.dto import (
    CandidatDTO,
    CandidatureDTO,
    ConcoursDTO,
    IdentifiantsSource,
    OffreEmploiDTO,
    OrganisationDTO,
    PieceDTO,
    PosteConcoursDTO,
    ProfilCVthequeDTO,
    PublicationDTO,
    ReferentielDTO,
)
from integrations.site_source.fixture_source import FixtureSource
from integrations.site_source.stockage import cle_objet_autorisee
from integrations.site_source.sync import sync_from_source

SOURCES: dict[str, Callable[[], SiteSource] | str] = {
    "fixture": FixtureSource,
    "fixture-cycle-de-vie": lambda: FixtureSource(cycle_de_vie=True),
    # Base du site simulée, lue par le rôle en lecture seule (tests/site_simule.py).
    "database": "source_base_simulee",
}

#: Clés qui ne doivent figurer dans **aucun** DTO, à aucun niveau (règle 44) : données sensibles
#: jamais importées.
CLES_JAMAIS_IMPORTEES = frozenset(
    {
        "gender",
        "sexe",
        "civilite",
        "region",
        "address",
        "adresse",
        "linkedin_url",
        "current_salary",
        "profile_picture",
        "photo",
    }
)


@pytest.fixture(params=sorted(SOURCES))
def source(request) -> SiteSource:
    fabrique = SOURCES[request.param]
    if isinstance(fabrique, str):
        return request.getfixturevalue(fabrique)
    return fabrique()


def _cles(valeur) -> set[str]:
    """Clés de dictionnaire et noms de champs de dataclass, récursivement."""
    if dataclasses.is_dataclass(valeur) and not isinstance(valeur, type):
        valeur = {f.name: getattr(valeur, f.name) for f in dataclasses.fields(valeur)}
    if isinstance(valeur, dict):
        trouvees = set(valeur)
        for v in valeur.values():
            trouvees |= _cles(v)
        return trouvees
    if isinstance(valeur, list | tuple | set | frozenset):
        trouvees = set()
        for v in valeur:
            trouvees |= _cles(v)
        return trouvees
    return set()


def _listes(source):
    return {
        OrganisationDTO: source.list_organisations(),
        ConcoursDTO: source.list_concours(),
        PosteConcoursDTO: source.list_postes(),
        OffreEmploiDTO: source.list_offres(),
        CandidatDTO: source.list_candidats(),
        CandidatureDTO: source.list_candidatures(),
        PieceDTO: source.list_pieces(),
        ReferentielDTO: source.list_referentiels(),
        PublicationDTO: source.list_publications(),
    }


def test_types_des_dto(source):
    for classe, objets in _listes(source).items():
        objets = list(objets)
        assert objets, classe.__name__
        for obj in objets:
            assert type(obj) is classe
            assert classe.__dataclass_params__.frozen
    for a in source.list_candidatures():
        assert a.type in ("concours", "offre", "spontanee")
        assert a.profil is None or isinstance(a.profil, ProfilCVthequeDTO)
        assert isinstance(a.donnees_declarees, dict)
    identifiants = source.list_identifiants()
    assert identifiants is None or isinstance(identifiants, IdentifiantsSource)


def test_formats_des_identifiants(source):
    formats = {
        OrganisationDTO: ids.ORGANISATION,
        ConcoursDTO: ids.CONCOURS,
        PosteConcoursDTO: ids.POSTE,
        OffreEmploiDTO: ids.OFFRE,
        CandidatDTO: ids.CANDIDAT,
        CandidatureDTO: ids.CANDIDATURE,
        PieceDTO: ids.PIECE,
        PublicationDTO: ids.PUBLICATION,
    }
    listes = _listes(source)
    for classe, type_objet in formats.items():
        for obj in listes[classe]:
            assert ids.valider_source_id(type_objet, obj.source_id), obj.source_id
    for a in listes[CandidatureDTO]:
        prefixe = {"concours": "CA-", "offre": "JA-", "spontanee": "CP-"}[a.type]
        assert a.source_id.startswith(prefixe)
        assert ids.valider_source_id(ids.CANDIDAT, a.candidat_source_id)
    identifiants = source.list_identifiants()
    if identifiants is not None:
        for sid in identifiants.candidatures | identifiants.profils:
            assert ids.valider_source_id(ids.CANDIDATURE, sid), sid
        for sid in identifiants.comptes | identifiants.comptes_desactives:
            assert ids.valider_source_id(ids.CANDIDAT, sid), sid
        for sid in identifiants.pieces:
            assert ids.valider_source_id(ids.PIECE, sid), sid
        assert identifiants.comptes_desactives <= identifiants.comptes
        assert {a.source_id for a in listes[CandidatureDTO]} <= identifiants.candidatures


def test_absence_recursive_des_cles_interdites(source):
    for objets in _listes(source).values():
        for obj in objets:
            assert not _cles(obj) & CLES_JAMAIS_IMPORTEES, obj
    for a in source.list_candidatures():
        assert not _cles(a.donnees_declarees) & CLES_INTERDITES, a.source_id


def test_cles_d_objet_lisibles(source):
    """Une source réelle ne renvoie que des clés Spaces de la liste blanche (règle 78) ; la
    source fictive a ses propres clés (``fixture://``), lisibles par elle seule."""
    for p in source.list_pieces():
        if source.name == "fixture":
            assert p.storage_key.startswith("fixture://")
        else:
            assert cle_objet_autorisee(p.storage_key), p.source_id


def test_perimetre_des_spontanees(source):
    """Règle 54 : une spontanée a un CV et son compte n'a jamais postulé."""
    candidatures = list(source.list_candidatures())
    ont_postule = {a.candidat_source_id for a in candidatures if a.type != "spontanee"}
    cv = {p.candidature_source_id for p in source.list_pieces() if p.type == "cv"}
    for a in candidatures:
        if a.type == "spontanee":
            assert a.candidat_source_id not in ont_postule
            assert a.source_id in cv
            assert a.souhaits is None  # le site ne recueille ni souhait ni consentement


@pytest.mark.django_db
def test_idempotence_deux_synchronisations(source):
    sync_from_source(source, compute_hashes=False)
    report = sync_from_source(source, compute_hashes=False)
    assert report.created == {}
    assert report.refus_par_motif == {}
    assert report.absences_detail == []
    for detail in report.disparitions_detail.values():
        assert (detail["marques"], detail["levees"]) == (0, 0), detail
    assert report.spontanees == {
        "sorties_a_postule": 0,
        "sorties_cv_retire": 0,
        "reintegrees": 0,
        "figees_ignorees": 0,
    }

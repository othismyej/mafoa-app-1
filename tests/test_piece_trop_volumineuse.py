"""KAN-36 — ``PieceTooLarge`` : contrat de lecture bornée (FixtureSource) et synchronisation."""

import pytest

from apps.audit.models import AuditAction, JournalAudit
from apps.evaluation.models import Anomalie
from apps.recruitment.models import Piece
from integrations.site_source.base import PieceTooLarge
from integrations.site_source.fixture_source import FixtureSource
from integrations.site_source.sync import sync_from_source


@pytest.fixture(scope="module")
def fixture():
    return FixtureSource(seed=4243, nb_candidats=12)


def _cles(source):
    return [p.storage_key for p in source.list_pieces() if source.cle_autorisee(p.storage_key)]


def test_ca1_fixture_lecture_bornee(fixture):
    cle = _cles(fixture)[0]
    contenu = fixture.read_piece(cle)
    assert fixture.read_piece(cle, max_bytes=len(contenu)) == contenu
    with pytest.raises(PieceTooLarge) as err:
        fixture.read_piece(cle, max_bytes=len(contenu) - 1)
    assert err.value.size == len(contenu)
    assert cle not in str(err.value)


def test_ca1_fixture_piece_identique_bornee(fixture):
    """Une pièce « identique à une autre » (``same_as``) respecte aussi la borne."""
    specs = fixture._pdf_specs
    cle = next((k for k, v in specs.items() if v.get("same_as")), None)
    if cle is None:
        pytest.skip("aucune pièce identique dans ce jeu fictif")
    contenu = fixture.read_piece(cle)
    with pytest.raises(PieceTooLarge):
        fixture.read_piece(cle, max_bytes=len(contenu) - 1)


def test_piece_too_large_sans_taille():
    exc = PieceTooLarge()
    assert exc.size is None and isinstance(exc, ValueError)
    assert str(exc) == "Pièce trop volumineuse."


@pytest.mark.django_db
def test_ca4_synchronisation_continue_sans_empreinte(fixture, settings):
    tailles = {cle: len(fixture.read_piece(cle)) for cle in _cles(fixture)}
    settings.PIECE_SYNC_MAX_BYTES = sorted(tailles.values())[len(tailles) // 2]
    trop = {cle for cle, n in tailles.items() if n > settings.PIECE_SYNC_MAX_BYTES}
    assert trop
    report = sync_from_source(fixture)
    assert len(report.pieces_trop_volumineuses) == len(Piece.objects.filter(storage_key__in=trop))
    for p in Piece.objects.filter(storage_key__in=trop):
        assert p.sha256 == "" and p.taille == tailles[p.storage_key]
    for p in Piece.objects.exclude(storage_key__in=trop):
        assert p.sha256
    sync = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert sync.metadata["pieces_trop_volumineuses"] == len(report.pieces_trop_volumineuses)
    # Deuxième passage : ni erreur ni anomalie d'empreinte (empreinte vide, rien à comparer).
    report = sync_from_source(fixture)
    assert report.empreintes_differentes == []
    assert not Anomalie.objects.filter(type=Anomalie.Type.EMPREINTE_DIFFERENTE).exists()

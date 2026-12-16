"""KAN-35 — Changement d'empreinte d'une pièce constaté à la synchronisation."""

import json
from unittest import mock

import pytest

from apps.audit.models import AuditAction, JournalAudit
from apps.evaluation.models import Anomalie
from apps.recruitment.models import Piece
from integrations.site_source.fixture_source import FixtureSource
from integrations.site_source.sync import sync_from_source

pytestmark = pytest.mark.django_db
INITIALE = "a" * 64


@pytest.fixture
def source():
    src = FixtureSource(seed=4243, nb_candidats=12)
    sync_from_source(src)
    return src


def _modifier(piece) -> tuple[str, int]:
    """Simule une empreinte initiale différente du contenu actuel à la source."""
    constatee, taille = piece.sha256, piece.taille
    Piece.objects.filter(pk=piece.pk).update(sha256=INITIALE, taille=1)
    return constatee, taille


def _anomalies(piece):
    return Anomalie.objects.filter(piece=piece, type=Anomalie.Type.EMPREINTE_DIFFERENTE)


def _audits(piece):
    return JournalAudit.objects.filter(
        action=AuditAction.UPDATE,
        object_id=str(piece.pk),
        metadata__operation="empreinte_differente",
    )


def test_ca1_empreinte_initiale_conservee_anomalie_et_audit(source):
    piece = Piece.objects.filter(type=Piece.Type.CV).first()
    constatee, _taille = _modifier(piece)
    with mock.patch("apps.documents.lecture.mettre_en_file") as file:
        report = sync_from_source(source)
    piece.refresh_from_db()
    assert (piece.sha256, piece.taille) == (INITIALE, 1)
    assert piece.pk not in report.pieces_nouvelles_ou_modifiees
    assert report.empreintes_differentes == [piece.pk]
    for appel in file.call_args_list:
        assert piece.pk not in [p.pk for p in appel.args[0]]
    (anomalie,) = _anomalies(piece)
    assert anomalie.candidature_id == piece.candidature_id
    assert anomalie.gravite == Anomalie.Gravite.HAUTE and not anomalie.resolue
    assert INITIALE in anomalie.description and constatee in anomalie.description
    (audit,) = _audits(piece)
    assert audit.before == {"sha256": INITIALE} and audit.after == {"sha256": constatee}
    assert audit.actor is None and audit.actor_repr == "synchronisation (fixture)"
    texte = json.dumps([audit.before, audit.after, audit.metadata]) + audit.object_repr
    assert piece.storage_key not in texte and piece.nom_fichier not in texte
    sync = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert sync.metadata["empreintes_differentes"] == 1
    assert sync.metadata["empreintes_differentes_detail"] == [piece.pk]
    # Aucun effet sur le statut de la candidature.
    statut = piece.candidature.statut
    piece.candidature.refresh_from_db()
    assert piece.candidature.statut == statut


def test_ca2_synchronisation_suivante_sans_doublon(source):
    piece = Piece.objects.filter(type=Piece.Type.DIPLOME).first() or Piece.objects.first()
    _modifier(piece)
    sync_from_source(source)
    report = sync_from_source(source)
    assert report.empreintes_differentes == [piece.pk]  # toujours constaté…
    assert _anomalies(piece).count() == 1  # …mais signalé une seule fois
    assert _audits(piece).count() == 1
    piece.refresh_from_db()
    assert piece.sha256 == INITIALE


def test_ca3_empreinte_vide_renseignee_sans_anomalie(source):
    piece = Piece.objects.first()
    attendue = piece.sha256
    Piece.objects.filter(pk=piece.pk).update(sha256="", taille=None)
    report = sync_from_source(source)
    piece.refresh_from_db()
    assert piece.sha256 == attendue and piece.taille
    assert piece.pk in report.pieces_nouvelles_ou_modifiees
    assert not report.empreintes_differentes and not _anomalies(piece).exists()


def test_ca3_casse_ignoree(source):
    piece = Piece.objects.first()
    Piece.objects.filter(pk=piece.pk).update(sha256=piece.sha256.upper())
    report = sync_from_source(source)
    assert not report.empreintes_differentes and not _anomalies(piece).exists()
    # Un simple changement de casse ne vaut pas modification : pas de relecture IA.
    assert piece.pk not in report.pieces_nouvelles_ou_modifiees


def test_ca4_cv_remplace_n_est_pas_une_empreinte_differente():
    sync_from_source(FixtureSource(), compute_hashes=True)
    report = sync_from_source(FixtureSource(seconde_synchronisation=True), compute_hashes=True)
    assert report.cv_remplaces > 0
    assert report.empreintes_differentes == []
    assert not Anomalie.objects.filter(type=Anomalie.Type.EMPREINTE_DIFFERENTE).exists()


def test_ca5_sans_calcul_d_empreintes_rien_n_est_compare(source):
    piece = Piece.objects.first()
    _modifier(piece)
    report = sync_from_source(source, compute_hashes=False)
    piece.refresh_from_db()
    assert piece.sha256 == INITIALE
    assert not report.empreintes_differentes and not _anomalies(piece).exists()


def test_ca6_piece_devenue_trop_volumineuse_signalee_taille_conservee(source, settings):
    """Contenu remplacé à la source par un fichier au-delà de PIECE_SYNC_MAX_BYTES : empreinte
    et taille initiales conservées, écart signalé (anomalie + audit) sans lire le fichier."""
    piece = Piece.objects.filter(type=Piece.Type.CV).first()
    _modifier(piece)  # empreinte INITIALE, taille 1 : différente de la taille à la source
    settings.PIECE_SYNC_MAX_BYTES = 10
    report = sync_from_source(source)
    piece.refresh_from_db()
    assert (piece.sha256, piece.taille) == (INITIALE, 1)
    assert piece.source_id in report.pieces_trop_volumineuses
    assert piece.pk not in report.pieces_nouvelles_ou_modifiees
    (anomalie,) = _anomalies(piece)
    assert "non calculée" in anomalie.description
    (audit,) = _audits(piece)
    assert audit.before == {"sha256": INITIALE}
    # Synchronisation suivante : pas de doublon.
    sync_from_source(source)
    assert _anomalies(piece).count() == 1 and _audits(piece).count() == 1


def test_ca6_piece_trop_volumineuse_taille_inchangee_sans_anomalie(source, settings):
    piece = Piece.objects.filter(type=Piece.Type.CV).first()
    Piece.objects.filter(pk=piece.pk).update(sha256=INITIALE)  # taille réelle conservée
    settings.PIECE_SYNC_MAX_BYTES = 10
    report = sync_from_source(source)
    piece.refresh_from_db()
    assert piece.sha256 == INITIALE
    assert piece.source_id in report.pieces_trop_volumineuses
    assert not _anomalies(piece).exists()

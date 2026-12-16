"""Tests d'acceptation de KAN-48 — Accepter une nouvelle empreinte de pièce.

Fondés sur ``docs/specs/KAN-48-accepter-empreinte.md``. Données fictives uniquement
(example.org) ; la source des pièces est simulée et la mise en file de la lecture IA est
simulée (aucun appel IA réel).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from unittest import mock

import pytest
from django.test import Client
from django.test.utils import override_settings
from django.urls import reverse

from apps.accounts.models import Role
from apps.audit.models import AuditAction, JournalAudit
from apps.documents.lecture import RapportMiseEnFile
from apps.documents.models import Extraction
from apps.evaluation.models import Anomalie, Decision
from apps.recruitment import pieces as pieces_service
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    Organisation,
    Piece,
    PosteConcours,
)
from integrations.site_source.base import PieceTooLarge

from .conftest import make_user

pytestmark = pytest.mark.django_db

HX = {"HTTP_HX_REQUEST": "true"}
MOTIF = "Nouvelle attestation vérifiée avec le client, contenu conforme."
INITIAL = b"%PDF-1.4\n% version initiale fictive\n%%EOF\n"
NOUVEAU = b"%PDF-1.4\n% nouvelle version fictive, plus longue\n%%EOF\n"
AUTRE = b"%PDF-1.4\n% encore une autre version fictive\n%%EOF\n"
SHA_INITIAL = hashlib.sha256(INITIAL).hexdigest()
SHA_NOUVEAU = hashlib.sha256(NOUVEAU).hexdigest()
DATE = datetime(2026, 10, 15, 10, 0, tzinfo=UTC)
NOM_FICHIER = "CV_FICTIF_ZZ999999.pdf"
CLE = "fixture://candidatures/K48-0001/ZZ999999-cv.pdf"


class FakeSource:
    """Source simulée : renvoie des octets fictifs ou lève l'exception voulue."""

    name = "fake"

    def __init__(self, content=NOUVEAU, exc=None):
        self.content = content
        self.exc = exc
        self.calls = []

    def cle_autorisee(self, storage_key):
        return True

    def read_piece(self, storage_key, *, max_bytes=None, timeout=None):
        self.calls.append({"key": storage_key, "max_bytes": max_bytes, "timeout": timeout})
        if self.exc is not None:
            raise self.exc
        return self.content


@pytest.fixture
def source():
    src = FakeSource()
    with mock.patch("apps.recruitment.acceptation_empreinte.get_source", return_value=src):
        yield src


@pytest.fixture
def file_ia():
    """Mise en file de la lecture IA simulée (aucune tâche, aucun appel IA)."""

    def fake(pieces, **kwargs):
        return RapportMiseEnFile(en_file=[p.pk for p in pieces])

    with mock.patch("apps.documents.lecture.mettre_en_file", side_effect=fake) as m:
        yield m


def _dossier(statut_concours="en_evaluation", spontanee=False):
    org = Organisation.objects.create(nom="Société régionale fictive", type="public")
    candidat = Candidat.objects.create(
        nom="FICTIF", prenom="Amina", email="amina.fictif@example.org", cin="ZZ999999"
    )
    if spontanee:
        candidature = Candidature.objects.create(
            candidat=candidat, type=Candidature.Type.SPONTANEE, date_candidature=DATE
        )
    else:
        concours = Concours.objects.create(
            organisation=org, intitule="Concours fictif K48", statut=statut_concours
        )
        poste = PosteConcours.objects.create(concours=concours, intitule="Ingénieur fictif")
        candidature = Candidature.objects.create(
            candidat=candidat, poste_concours=poste, date_candidature=DATE
        )
    piece = Piece.objects.create(
        candidature=candidature,
        type=Piece.Type.CV,
        nom_fichier=NOM_FICHIER,
        storage_key=CLE,
        content_type="application/pdf",
        sha256=SHA_INITIAL,
        taille=len(INITIAL),
    )
    return candidature, piece


def _anomalie(piece, constatee=SHA_NOUVEAU) -> Anomalie:
    controle = pieces_service.ControleEmpreinte("differente", SHA_INITIAL, constatee)
    return pieces_service.signaler_empreinte_differente(piece, controle, None)


@pytest.fixture
def dossier(db):
    candidature, piece = _dossier()
    return candidature, piece, _anomalie(piece)


def url(candidature, anomalie) -> str:
    return reverse("recruitment:anomalie_accepter_empreinte", args=[candidature.pk, anomalie.pk])


_DU_FORMULAIRE = object()


def envoyer(
    client, candidature, anomalie, motif=MOTIF, confirmation="1", empreinte=_DU_FORMULAIRE, **extra
):
    """Envoi du formulaire ; l'empreinte cachée est, par défaut, celle que la fiche affiche."""
    if empreinte is _DU_FORMULAIRE:
        empreinte = pieces_service.empreinte_constatee(anomalie) or ""
    data = {"motif": motif}
    if empreinte is not None:
        data["empreinte"] = empreinte
    if confirmation is not None:
        data["confirmation"] = confirmation
    return client.post(url(candidature, anomalie), data, **extra)


def _etat(piece, anomalie):
    piece.refresh_from_db()
    anomalie.refresh_from_db()
    return (piece.sha256, piece.taille, anomalie.resolue, anomalie.motif_resolution)


def _acceptations():
    return JournalAudit.objects.filter(
        action=AuditAction.UPDATE, metadata__operation="acceptation_empreinte"
    )


def _refus(code):
    return _acceptations().filter(metadata__refus=code)


# --------------------------------------------------------------------------------------
# CA1 à CA3 — Acceptation, journal, relecture IA
# --------------------------------------------------------------------------------------


def test_ca1_ca2_ca3_acceptation_direction_htmx(client, direction_user, dossier, source, file_ia):
    candidature, piece, anomalie = dossier
    statut = candidature.statut
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Nouvelle version de la pièce acceptée" in html
    assert "Relecture IA de la pièce mise en file" in html
    # CA1 — empreinte et taille du contenu relu, anomalie résolue (champs existants).
    piece.refresh_from_db()
    anomalie.refresh_from_db()
    assert (piece.sha256, piece.taille) == (SHA_NOUVEAU, len(NOUVEAU))
    assert anomalie.resolue and anomalie.resolue_par == direction_user
    assert anomalie.resolue_le is not None
    assert anomalie.issue_resolution == Anomalie.Issue.CONFIRMEE
    assert anomalie.motif_resolution == MOTIF
    # Lecture bornée à la source (règle 4).
    (appel,) = source.calls
    assert appel["key"] == CLE
    assert appel["max_bytes"] == 50 * 1024 * 1024 and appel["timeout"]
    # CA2 — entrée sur la pièce : avant / après limités à sha256 et taille.
    entree = _acceptations().get(object_id=str(piece.pk), content_type__model="piece")
    assert entree.actor == direction_user
    assert entree.before == {"sha256": SHA_INITIAL, "taille": len(INITIAL)}
    assert entree.after == {"sha256": SHA_NOUVEAU, "taille": len(NOUVEAU)}
    assert entree.metadata["motif"] == MOTIF
    assert entree.metadata["anomalie_id"] == anomalie.pk
    assert entree.metadata["piece_id"] == piece.pk
    assert entree.metadata["candidature_id"] == candidature.pk
    assert entree.metadata["decision_existante"] is False
    assert entree.metadata["relecture_ia"] == "en_file"
    # Entrée sur l'anomalie (historique, comme une résolution KAN-42).
    sur_anomalie = _acceptations().get(object_id=str(anomalie.pk), content_type__model="anomalie")
    assert sur_anomalie.before == {"resolue": False, "issue_resolution": ""}
    assert sur_anomalie.after == {"resolue": True, "issue_resolution": "confirmee"}
    # Aucune donnée personnelle ni nom de fichier ni clé de stockage dans le journal.
    for e in (entree, sur_anomalie):
        texte = json.dumps([e.before, e.after, e.metadata], ensure_ascii=False) + e.object_repr
        for interdit in (NOM_FICHIER, CLE, "ZZ999999", "FICTIF", "Amina", "example.org"):
            assert interdit not in texte
    # CA3 — relecture IA mise en file pour la pièce, par l'utilisateur.
    file_ia.assert_called_once()
    (pieces,) = file_ia.call_args.args
    assert [p.pk for p in pieces] == [piece.pk]
    assert file_ia.call_args.kwargs["user"] == direction_user
    # CA8 — statut inchangé.
    candidature.refresh_from_db()
    assert candidature.statut == statut


def test_ca1_admin_sans_javascript_redirige_avec_message(
    client, admin_user, dossier, source, file_ia
):
    candidature, piece, anomalie = dossier
    client.force_login(admin_user)
    response = envoyer(client, candidature, anomalie)
    assert response.status_code == 302
    assert response["Location"] == reverse("recruitment:candidature_detail", args=[candidature.pk])
    page = client.get(response["Location"]).content.decode()
    assert "Nouvelle version de la pièce acceptée" in page
    piece.refresh_from_db()
    assert piece.sha256 == SHA_NOUVEAU


def test_ca1_comparaison_insensible_a_la_casse(client, direction_user, db, source, file_ia):
    candidature, piece = _dossier()
    anomalie = _anomalie(piece, constatee=SHA_NOUVEAU.upper())
    client.force_login(direction_user)
    assert envoyer(client, candidature, anomalie, **HX).status_code == 200
    piece.refresh_from_db()
    assert piece.sha256 == SHA_NOUVEAU


def test_ca3_ia_non_configuree_acceptation_enregistree(client, direction_user, dossier, source):
    candidature, piece, anomalie = dossier
    client.force_login(direction_user)
    with mock.patch("apps.documents.lecture.ia_configuree", return_value=False):
        response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 200
    assert "Relecture IA non lancée : IA non configurée." in response.content.decode()
    piece.refresh_from_db()
    assert piece.sha256 == SHA_NOUVEAU
    entree = _acceptations().get(content_type__model="piece")
    assert entree.metadata["relecture_ia"] == "ia_indisponible"


def test_ca3_extraction_creee_par_le_mecanisme_existant(
    client, direction_user, dossier, source, django_capture_on_commit_callbacks
):
    """Sans simuler ``mettre_en_file`` : une extraction « en attente » est créée pour la
    nouvelle version (l'envoi de la tâche, après validation, est simulé)."""
    candidature, piece, anomalie = dossier
    client.force_login(direction_user)
    with (
        mock.patch("apps.documents.lecture.ia_configuree", return_value=True),
        mock.patch("apps.documents.lecture._envoyer") as envoi,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert envoyer(client, candidature, anomalie, **HX).status_code == 200
    (extraction,) = Extraction.objects.filter(piece=piece)
    assert extraction.statut == Extraction.Statut.EN_ATTENTE
    assert extraction.origine == Extraction.Origine.FICHE
    assert extraction.declenchee_par == direction_user
    envoi.assert_called_once_with([extraction.pk])  # tâche envoyée après validation


def test_spontanee_acceptee_sans_relecture_ia(client, direction_user, db, source, file_ia):
    candidature, piece = _dossier(spontanee=True)
    anomalie = _anomalie(piece)
    client.force_login(direction_user)
    assert envoyer(client, candidature, anomalie, **HX).status_code == 200
    piece.refresh_from_db()
    assert piece.sha256 == SHA_NOUVEAU
    file_ia.assert_not_called()
    assert _acceptations().get(content_type__model="piece").metadata["relecture_ia"] == (
        "non_concernee"
    )


# --------------------------------------------------------------------------------------
# CA4 — Motif et confirmation
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "motif, confirmation, code",
    [
        ("", "1", "motif_court"),
        ("   court  ", "1", "motif_court"),
        ("x" * 2001, "1", "motif_long"),
        (MOTIF, None, "confirmation_absente"),
        (MOTIF, "0", "confirmation_absente"),
    ],
)
def test_ca4_motif_ou_confirmation_invalide(
    client, direction_user, dossier, source, file_ia, motif, confirmation, code
):
    candidature, piece, anomalie = dossier
    avant = _etat(piece, anomalie)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, motif, confirmation, **HX)
    assert response.status_code == 400
    html = response.content.decode()
    assert "data-anomalie-erreur" in html
    if motif.strip() and code == "confirmation_absente":
        assert MOTIF in html  # saisie conservée
        assert f' open data-accepter-empreinte="{anomalie.pk}"' in html  # formulaire rouvert
    assert _etat(piece, anomalie) == avant
    assert not source.calls  # aucune lecture inutile
    file_ia.assert_not_called()
    assert _refus(code).filter(metadata__anomalie_id=anomalie.pk).count() == 1
    assert not _acceptations().filter(content_type__model="piece").exists()


# --------------------------------------------------------------------------------------
# CA5 à CA7 — Contenu re-modifié, lecture impossible, déjà résolue
# --------------------------------------------------------------------------------------


def test_ca5_contenu_re_modifie_409(client, direction_user, dossier, source, file_ia):
    candidature, piece, anomalie = dossier
    source.content = AUTRE
    avant = _etat(piece, anomalie)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 409
    assert "a encore changé à la source" in response.content.decode()
    assert _etat(piece, anomalie) == avant
    file_ia.assert_not_called()
    assert _refus("contenu_change").count() == 1
    assert not _acceptations().filter(content_type__model="piece").exists()


def test_ca5_contenu_revenu_a_l_empreinte_enregistree(
    client, direction_user, dossier, source, file_ia
):
    candidature, piece, anomalie = dossier
    source.content = INITIAL
    avant = _etat(piece, anomalie)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 409
    assert "correspond de nouveau à l’empreinte enregistrée" in response.content.decode()
    assert _etat(piece, anomalie) == avant


@pytest.mark.parametrize("taille", [123_456_789, None])
def test_ca6_piece_trop_volumineuse_refus_explicite(
    client, direction_user, dossier, source, file_ia, taille
):
    candidature, piece, anomalie = dossier
    source.exc = PieceTooLarge(taille)
    avant = _etat(piece, anomalie)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 422
    assert "trop volumineuse" in response.content.decode()
    assert _etat(piece, anomalie) == avant
    file_ia.assert_not_called()
    assert _refus("trop_volumineuse").count() == 1


@override_settings(PIECE_SYNC_MAX_BYTES=10)
def test_ca6_borne_de_lecture_et_source_qui_deborde(
    client, direction_user, dossier, source, file_ia
):
    """La borne passée à la source est ``PIECE_SYNC_MAX_BYTES`` ; une source qui renvoie
    davantage est refusée de la même façon."""
    candidature, piece, anomalie = dossier
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 422
    assert source.calls[0]["max_bytes"] == 10
    piece.refresh_from_db()
    assert piece.sha256 == SHA_INITIAL


def test_ca6_anomalie_non_calculee(client, direction_user, db, source, file_ia):
    """Anomalie « non calculée » (pièce trop volumineuse à la synchronisation) : le contenu
    lu maintenant n'a pas été constaté, rien n'est accepté."""
    candidature, piece = _dossier()
    anomalie = _anomalie(
        piece, constatee="non calculée (pièce de 99999999 octets, au-delà de la limite)"
    )
    assert pieces_service.empreinte_constatee(anomalie) is None
    avant = _etat(piece, anomalie)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 409
    assert "n’avait pas pu être calculée" in response.content.decode()
    assert _etat(piece, anomalie) == avant


@pytest.mark.parametrize(
    "exc, status, code",
    [
        (ConnectionError("hôte injoignable"), 503, "source_indisponible"),
        (FileNotFoundError(CLE), 422, "introuvable"),
    ],
)
def test_ca6_source_en_erreur(client, direction_user, dossier, source, file_ia, exc, status, code):
    candidature, piece, anomalie = dossier
    source.exc = exc
    avant = _etat(piece, anomalie)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == status
    assert CLE not in response.content.decode()
    assert _etat(piece, anomalie) == avant
    assert _refus(code).count() == 1


def test_ca6_fichier_vide(client, direction_user, dossier, source, file_ia):
    candidature, piece, anomalie = dossier
    source.content = b""
    client.force_login(direction_user)
    assert envoyer(client, candidature, anomalie, **HX).status_code == 422
    assert _refus("vide").count() == 1


def test_ca7_anomalie_deja_resolue_et_double_envoi(
    client, direction_user, dossier, source, file_ia
):
    candidature, piece, anomalie = dossier
    client.force_login(direction_user)
    assert envoyer(client, candidature, anomalie, **HX).status_code == 200
    apres = _etat(piece, anomalie)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 409
    assert "déjà été résolue" in response.content.decode()
    assert _etat(piece, anomalie) == apres
    assert file_ia.call_count == 1
    assert _acceptations().filter(content_type__model="piece").count() == 1
    assert _refus("deja_resolue").count() == 1


def test_ca7_anomalie_rouverte_apres_acceptation(client, direction_user, dossier, source, file_ia):
    candidature, piece, anomalie = dossier
    client.force_login(direction_user)
    assert envoyer(client, candidature, anomalie, **HX).status_code == 200
    Anomalie.objects.filter(pk=anomalie.pk).update(resolue=False)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 409
    assert "déjà été acceptée" in response.content.decode()
    assert _acceptations().filter(content_type__model="piece").count() == 1


# --------------------------------------------------------------------------------------
# CA8, CA9 — Humain dans la boucle, concours terminé
# --------------------------------------------------------------------------------------


def test_ca8_decision_existante_avertissement_et_inchangee(
    client, direction_user, admin_user, dossier, source, file_ia
):
    candidature, piece, anomalie = dossier
    Decision.objects.create(
        candidature=candidature,
        auteur=admin_user,
        decision=Candidature.Statut.ELIGIBLE,
        motif="Décision fictive antérieure.",
    )
    Candidature.objects.filter(pk=candidature.pk).update(statut=Candidature.Statut.ELIGIBLE)
    decisions_avant = list(Decision.objects.values())
    client.force_login(direction_user)
    fiche = client.get(reverse("recruitment:candidature_detail", args=[candidature.pk]))
    assert "data-decision-existante" in fiche.content.decode()
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 200
    assert "Une décision existe déjà : elle n’est pas modifiée." in response.content.decode()
    assert list(Decision.objects.values()) == decisions_avant
    candidature.refresh_from_db()
    assert candidature.statut == Candidature.Statut.ELIGIBLE
    entree = _acceptations().get(content_type__model="piece")
    assert entree.metadata["decision_existante"] is True


def test_ca8_sans_decision_pas_d_avertissement(client, direction_user, dossier):
    candidature, _piece, _anomalie = dossier
    client.force_login(direction_user)
    fiche = client.get(reverse("recruitment:candidature_detail", args=[candidature.pk]))
    assert "data-decision-existante" not in fiche.content.decode()


def test_ca9_concours_termine_action_autorisee(client, direction_user, db, source, file_ia):
    candidature, piece = _dossier(statut_concours=Concours.Statut.TERMINE)
    anomalie = _anomalie(piece)
    client.force_login(direction_user)
    assert envoyer(client, candidature, anomalie, **HX).status_code == 200
    piece.refresh_from_db()
    assert piece.sha256 == SHA_NOUVEAU


# --------------------------------------------------------------------------------------
# CA10, CA11 — Permissions et envois forgés
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.CONSULTANT, Role.CLIENT])
@pytest.mark.parametrize("htmx", [False, True])
def test_ca10_roles_refuses_journalises(client, dossier, source, file_ia, role, htmx):
    candidature, piece, anomalie = dossier
    avant = _etat(piece, anomalie)
    client.force_login(make_user(f"{role}-{int(htmx)}@example.org", role))
    response = envoyer(client, candidature, anomalie, **(HX if htmx else {}))
    assert response.status_code == 403
    entree = JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED).latest("id")
    assert entree.metadata["candidature_id"] == candidature.pk
    assert entree.metadata["anomalie_id"] == anomalie.pk
    assert entree.metadata["chemin"] == url(candidature, anomalie)
    assert _etat(piece, anomalie) == avant
    assert not source.calls
    file_ia.assert_not_called()


def test_ca10_non_connecte_get_csrf(client, direction_user, user_without_mfa, dossier, source):
    candidature, piece, anomalie = dossier
    avant = _etat(piece, anomalie)
    response = envoyer(client, candidature, anomalie)
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]
    client.force_login(user_without_mfa)
    response = envoyer(client, candidature, anomalie)
    assert response.status_code == 302 and reverse("mfa_activate_totp") in response["Location"]
    client.force_login(direction_user)
    assert client.get(url(candidature, anomalie)).status_code == 405
    csrf = Client(enforce_csrf_checks=True)
    csrf.force_login(direction_user)
    assert envoyer(csrf, candidature, anomalie).status_code == 403
    assert _etat(piece, anomalie) == avant
    assert not source.calls


def test_ca11_anomalie_d_une_autre_candidature(client, direction_user, dossier, source, file_ia):
    candidature, piece, anomalie = dossier
    autre, _autre_piece = _dossier()
    client.force_login(direction_user)
    response = envoyer(client, autre, anomalie, **HX)
    assert response.status_code == 404
    trace = JournalAudit.objects.filter(metadata__refus="anomalie_hors_candidature").get()
    assert trace.metadata["candidature_id"] == autre.pk
    piece.refresh_from_db()
    assert piece.sha256 == SHA_INITIAL
    inconnue = reverse("recruitment:anomalie_accepter_empreinte", args=[candidature.pk, 999999])
    assert client.post(inconnue, {"motif": MOTIF, "confirmation": "1"}).status_code == 404


def test_ca11_anomalie_d_un_autre_type(client, direction_user, dossier, source, file_ia):
    candidature, piece, _anomalie = dossier
    autre = Anomalie.objects.create(
        candidature=candidature,
        piece=piece,
        type=Anomalie.Type.DOUBLON_PIECE,
        gravite=Anomalie.Gravite.MOYENNE,
        description="Pièce en double (fictif).",
    )
    client.force_login(direction_user)
    response = envoyer(client, candidature, autre, **HX)
    assert response.status_code == 400
    autre.refresh_from_db()
    piece.refresh_from_db()
    assert not autre.resolue and piece.sha256 == SHA_INITIAL
    assert not source.calls
    assert _refus("type_incompatible").count() == 1


# --------------------------------------------------------------------------------------
# CA12 — Affichage sur la fiche
# --------------------------------------------------------------------------------------


def test_ca12_formulaire_affiche_seulement_pour_l_anomalie_d_empreinte(
    client, direction_user, dossier, source, file_ia
):
    candidature, piece, anomalie = dossier
    autre = Anomalie.objects.create(
        candidature=candidature,
        type=Anomalie.Type.PIECE_MANQUANTE,
        gravite=Anomalie.Gravite.HAUTE,
        description="Diplôme manquant (fictif).",
    )
    client.force_login(direction_user)
    fiche_url = reverse("recruitment:candidature_detail", args=[candidature.pk])
    html = client.get(fiche_url).content.decode()
    assert f'data-accepter-empreinte="{anomalie.pk}"' in html
    assert f'data-accepter-empreinte="{autre.pk}"' not in html
    assert url(candidature, anomalie) in html
    assert 'name="confirmation"' in html and "Accepter la nouvelle version" in html
    # Lien de vérification : téléchargement de la version actuelle (visionneuse KAN-12).
    telechargement = reverse("recruitment:piece_contenu", args=[candidature.pk, piece.pk])
    assert f"{telechargement}?telechargement=1" in html
    envoyer(client, candidature, anomalie, **HX)
    html = client.get(fiche_url).content.decode()
    assert "data-accepter-empreinte=" not in html


def test_bout_en_bout_synchronisation_puis_visionneuse(client, direction_user, file_ia):
    """KAN-35 puis KAN-48 : contenu changé à la source → anomalie ; acceptation → la
    visionneuse sert de nouveau la pièce en aperçu ; une nouvelle synchronisation ne crée plus
    d'anomalie."""
    from integrations.site_source.fixture_source import FixtureSource
    from integrations.site_source.sync import sync_from_source

    src = FixtureSource(seed=4243, nb_candidats=12)
    sync_from_source(src)
    piece = (
        Piece.objects.filter(
            candidature__type=Candidature.Type.CONCOURS,
            remplacee_le__isnull=True,
            content_type="application/pdf",
        )
        .exclude(sha256="")
        .order_by("pk")[0]
    )
    actuelle, taille = piece.sha256, piece.taille
    Piece.objects.filter(pk=piece.pk).update(sha256="a" * 64, taille=1)
    with mock.patch("apps.documents.lecture.mettre_en_file"):
        sync_from_source(src)
    anomalie = Anomalie.objects.get(piece=piece, type=Anomalie.Type.EMPREINTE_DIFFERENTE)
    client.force_login(direction_user)
    contenu = reverse("recruitment:piece_contenu", args=[piece.candidature_id, piece.pk])
    with (
        mock.patch("apps.recruitment.views.get_source", return_value=src),
        mock.patch("apps.recruitment.acceptation_empreinte.get_source", return_value=src),
    ):
        assert client.get(contenu).status_code == 409  # aperçu refusé (KAN-12)
        response = envoyer(client, piece.candidature, anomalie, **HX)
        assert response.status_code == 200
        piece.refresh_from_db()
        assert (piece.sha256, piece.taille) == (actuelle, taille)
        assert client.get(contenu).status_code == 200
    with mock.patch("apps.documents.lecture.mettre_en_file"):
        report = sync_from_source(src)
    assert piece.pk not in report.empreintes_differentes
    assert Anomalie.objects.filter(piece=piece, resolue=False).count() == 0


def test_libelles_dans_le_catalogue_arabe():
    from pathlib import Path

    catalogue = (
        Path(__file__).resolve().parent.parent / "locale" / "ar" / "LC_MESSAGES" / "django.po"
    ).read_text(encoding="utf-8")
    for msgid in (
        "Accepter la nouvelle version",
        "Télécharger la version actuelle à la source",
        "Je confirme avoir vérifié la nouvelle version de la pièce",
        "Une décision existe déjà : elle n’est pas modifiée.",
    ):
        assert f'msgid "{msgid}"' in catalogue, msgid


# --------------------------------------------------------------------------------------
# Relecture conformité : dédoublonnage, constat périmé, empreinte du formulaire, badge
# --------------------------------------------------------------------------------------

V_A = b"%PDF-1.4\n% version A fictive\n%%EOF\n"
V_B = b"%PDF-1.4\n% version B fictive\n%%EOF\n"
SHA_A = hashlib.sha256(V_A).hexdigest()
SHA_B = hashlib.sha256(V_B).hexdigest()


def _constater(piece, content) -> Anomalie | None:
    """Constat tel que la visionneuse ou la lecture IA le font."""
    piece.refresh_from_db()
    controle = pieces_service.controler_empreinte(piece, content)
    assert controle.statut == "differente"
    return pieces_service.signaler_empreinte_differente(piece, controle, None)


def _ouvertes(piece):
    return Anomalie.objects.filter(
        piece=piece, type=Anomalie.Type.EMPREINTE_DIFFERENTE, resolue=False
    )


def test_sequence_a_b_a_b_cree_toujours_une_anomalie_ouverte(
    client, direction_user, db, source, file_ia
):
    candidature, piece = _dossier()
    Piece.objects.filter(pk=piece.pk).update(sha256=SHA_A, taille=len(V_A))
    client.force_login(direction_user)
    for contenu, sha in ((V_B, SHA_B), (V_A, SHA_A), (V_B, SHA_B)):
        anomalie = _constater(piece, contenu)
        assert anomalie is not None  # jamais masquée par une anomalie résolue antérieure
        assert _constater(piece, contenu) is None  # même constat : dédoublonné
        assert list(_ouvertes(piece)) == [anomalie]
        source.content = contenu
        assert envoyer(client, candidature, anomalie, **HX).status_code == 200
        piece.refresh_from_db()
        assert piece.sha256 == sha
    # Après la dernière acceptation, revenir à A crée de nouveau une anomalie ouverte.
    assert _constater(piece, V_A) is not None
    assert _ouvertes(piece).count() == 1


def test_acceptation_rouverte_garde_la_borne_de_dedoublonnage(
    client, direction_user, db, source, file_ia
):
    """Remarque Codex : une acceptation rouverte (KAN-42, ``resolue_le`` effacé) borne toujours
    le dédoublonnage ; un retour à un couple déjà résolu avant elle crée une anomalie."""
    from apps.evaluation.anomalies.resolution import rouvrir

    candidature, piece = _dossier()
    Piece.objects.filter(pk=piece.pk).update(sha256=SHA_A, taille=len(V_A))
    client.force_login(direction_user)
    # A → B accepté, puis B → A accepté : le couple (B, A) est résolu par la 2e acceptation.
    for contenu in (V_B, V_A):
        anomalie = _constater(piece, contenu)
        source.content = contenu
        assert envoyer(client, candidature, anomalie, **HX).status_code == 200
    premiere = Anomalie.objects.filter(piece=piece).order_by("pk").first()
    seconde = Anomalie.objects.filter(piece=piece).order_by("pk").last()
    # Réouverture de la dernière acceptation, puis résolution administrative sans acceptation.
    rouvrir(seconde.pk, direction_user, "Réouverture pour contrôle complémentaire")
    seconde.refresh_from_db()
    assert seconde.resolue_le is None
    Anomalie.objects.filter(pk=seconde.pk).update(resolue=True)
    # La pièce enregistrée vaut A ; le contenu repasse à B : le couple (A, B) de la première
    # anomalie (avant la dernière acceptation) ne doit pas masquer le nouveau constat.
    assert premiere.pk != seconde.pk
    assert _constater(piece, V_B) is not None


def test_resolution_kan42_sans_acceptation_reste_dedoublonnee(db):
    """Une anomalie résolue sans acceptation (KAN-42) continue de dédoublonner le constat."""
    _candidature, piece = _dossier()
    anomalie = _anomalie(piece)
    Anomalie.objects.filter(pk=anomalie.pk).update(resolue=True)
    controle = pieces_service.ControleEmpreinte("differente", SHA_INITIAL, SHA_NOUVEAU)
    assert pieces_service.signaler_empreinte_differente(piece, controle, None) is None


def test_meme_constatee_autre_attendue_nouvelle_anomalie(db):
    _candidature, piece = _dossier()
    _anomalie(piece)
    autre = pieces_service.ControleEmpreinte("differente", "c" * 64, SHA_NOUVEAU)
    assert pieces_service.signaler_empreinte_differente(piece, autre, None) is not None


def test_synchronisation_kan35_et_non_calculee_restent_dedoublonnees():
    from integrations.site_source.fixture_source import FixtureSource
    from integrations.site_source.sync import sync_from_source

    src = FixtureSource(seed=4243, nb_candidats=12)
    sync_from_source(src)
    piece, autre = Piece.objects.exclude(sha256="").order_by("pk")[:2]
    Piece.objects.filter(pk=piece.pk).update(sha256="a" * 64)
    with mock.patch("apps.documents.lecture.mettre_en_file"):
        sync_from_source(src)
        sync_from_source(src)
    assert Anomalie.objects.filter(piece=piece).count() == 1
    # Pièce devenue trop volumineuse : anomalie « non calculée », une seule entre synchros.
    Anomalie.objects.all().delete()
    Piece.objects.filter(pk=autre.pk).update(taille=1)
    with (
        override_settings(PIECE_SYNC_MAX_BYTES=10),
        mock.patch("apps.documents.lecture.mettre_en_file"),
    ):
        sync_from_source(src)
        sync_from_source(src)
    (anomalie,) = Anomalie.objects.filter(piece=autre)
    assert "non calculée" in anomalie.description


def test_constat_perime_409(client, direction_user, db, source, file_ia):
    """L'empreinte enregistrée a changé depuis le constat (autre acceptation) : 409."""
    candidature, piece = _dossier()
    anomalie = _anomalie(piece)
    Piece.objects.filter(pk=piece.pk).update(sha256="d" * 64)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 409
    assert "constat est périmé" in response.content.decode()
    assert not source.calls
    anomalie.refresh_from_db()
    piece.refresh_from_db()
    assert not anomalie.resolue and piece.sha256 == "d" * 64
    assert _refus("constat_perime").count() == 1


def test_constat_perime_detecte_sous_verrou(client, direction_user, dossier, file_ia):
    """Empreinte enregistrée modifiée entre la relecture et l'écriture : 409, rien n'est
    écrit."""
    candidature, piece, anomalie = dossier

    class SourceConcurrente(FakeSource):
        def read_piece(self, storage_key, **kwargs):
            Piece.objects.filter(pk=piece.pk).update(sha256="e" * 64)
            return super().read_piece(storage_key, **kwargs)

    client.force_login(direction_user)
    with mock.patch(
        "apps.recruitment.acceptation_empreinte.get_source", return_value=SourceConcurrente()
    ):
        response = envoyer(client, candidature, anomalie, **HX)
    assert response.status_code == 409
    anomalie.refresh_from_db()
    assert not anomalie.resolue
    file_ia.assert_not_called()


@pytest.mark.parametrize("empreinte", [None, "", "f" * 64, SHA_NOUVEAU[:8]])
def test_empreinte_du_formulaire_differente_409(
    client, direction_user, dossier, source, file_ia, empreinte
):
    candidature, piece, anomalie = dossier
    avant = _etat(piece, anomalie)
    client.force_login(direction_user)
    response = envoyer(client, candidature, anomalie, empreinte=empreinte, **HX)
    assert response.status_code == 409
    assert "ne correspond pas à celle de l’anomalie" in response.content.decode()
    assert _etat(piece, anomalie) == avant
    assert not source.calls
    assert _refus("empreinte_formulaire").count() == 1


def test_formulaire_affiche_le_debut_de_l_empreinte_et_le_champ_cache(
    client, direction_user, dossier
):
    candidature, _piece, anomalie = dossier
    client.force_login(direction_user)
    html = client.get(reverse("recruitment:candidature_detail", args=[candidature.pk])).content
    html = html.decode()
    assert f"empreinte {SHA_NOUVEAU[:8]}…" in html
    assert f'<input type="hidden" name="empreinte" value="{SHA_NOUVEAU}">' in html
    assert 'rel="noopener" data-telecharger-version' not in html


def test_badge_anomalie_des_pieces_rafraichi_hors_bande(
    client, direction_user, dossier, source, file_ia
):
    candidature, piece, anomalie = dossier
    client.force_login(direction_user)
    fiche = client.get(reverse("recruitment:candidature_detail", args=[candidature.pk]))
    assert f'id="piece-anomalie-{piece.pk}"' in fiche.content.decode()
    assert "data-piece-anomalie" in fiche.content.decode()
    html = envoyer(client, candidature, anomalie, **HX).content.decode()
    badge = re.search(rf'<span id="piece-anomalie-{piece.pk}"[^>]*>(.*?)</span>', html)
    assert badge and 'hx-swap-oob="true"' in badge.group(0)
    assert badge.group(1) == ""  # plus d'anomalie ouverte sur la pièce

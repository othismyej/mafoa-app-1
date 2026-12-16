"""Tests de KAN-40 — Durcissements issus de la relecture KAN-39.

Fondés sur ``docs/specs/KAN-40-durcissements.md`` (CA1 à CA11). Données fictives uniquement
(domaine example.com, CIN ZZ…). L'IA est toujours simulée (transport factice) ; le garde-fou
de ``conftest.py`` fait échouer tout appel réel.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.contrib import admin
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from ai.client import AIClient
from ai.models import AppelIA
from apps.adequation import services as adequation
from apps.adequation.models import AnalyseAdequation
from apps.audit.models import AuditAction, JournalAudit
from apps.documents import lecture
from apps.documents.models import Extraction
from apps.evaluation.eligibility.levels import NiveauEtudes
from apps.evaluation.models import VerificationEligibilite
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    DetailsSpontanee,
    OffreEmploi,
    Organisation,
    Piece,
    PosteConcours,
)

from .test_adequation import FakeTransport as TransportAdequation
from .test_adequation import extraction as extraction_cv
from .test_adequation import piece_cv
from .test_lecture_pieces import CV_PDF, FakeSource, FakeTransport, add_piece
from .test_poste_candidatures import po_msgids

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parent.parent
T = Candidature.Type
#: Marqueur placé dans le message libre : il ne doit apparaître dans aucun envoi à l'IA.
MARQUEUR = "MARQUEUR-KAN40-message-libre-ne-doit-jamais-partir"
MESSAGE = f"Suivi médical en cours, deux enfants à charge. {MARQUEUR}"


def at(*args) -> datetime:
    return timezone.make_aware(datetime(*args))


# --------------------------------------------------------------------------------------
# Jeu de données
# --------------------------------------------------------------------------------------


@pytest.fixture
def ref(db):
    org = Organisation.objects.create(nom="Agence Fictive Atlas", type=Organisation.Type.PUBLIC)
    concours = Concours.objects.create(
        organisation=org, intitule="Concours fictif Atlas 2026", date_limite=date(2026, 6, 30)
    )
    poste = PosteConcours.objects.create(
        concours=concours,
        intitule="Ingénieur fictif",
        niveau_etudes_min=NiveauEtudes.BAC_5,
        specialites_acceptees=["Informatique"],
        experience_min_annees=Decimal("3"),
    )
    prive = Organisation.objects.create(nom="Société fictive Sud", type=Organisation.Type.PRIVE)
    offre = OffreEmploi.objects.create(
        organisation=prive,
        intitule="Responsable RH fictif",
        fiche_de_poste="Gestion de la paie et du recrutement.",
        competences=["Gestion de la paie", "Recrutement"],
        niveau_etudes_min=NiveauEtudes.BAC_5,
        experience_min_annees=Decimal("2"),
        date_limite=date(2026, 12, 15),
    )
    candidat = Candidat.objects.create(
        nom="ALAOUI",
        prenom="Salma",
        cin="ZZ100037",
        email="salma.alaoui@example.com",
        telephone="06 11 22 33 44",
        date_naissance=date(1990, 3, 14),
    )
    s1 = Candidature.objects.create(
        candidat=candidat, type=T.SPONTANEE, date_candidature=at(2026, 3, 1, 9)
    )
    DetailsSpontanee.objects.create(
        candidature=s1, message=MESSAGE, lieu_souhaite="Agadir", pays_recherche="Maroc"
    )
    p1 = Candidature.objects.create(
        candidat=candidat, poste_concours=poste, date_candidature=at(2026, 3, 15, 10)
    )
    o1 = Candidature.objects.create(
        candidat=candidat,
        offre=offre,
        date_candidature=at(2026, 11, 1, 10),
        statut=Candidature.Statut.A_VERIFIER,
    )
    return type("Ref", (), {"poste": poste, "offre": offre, "s1": s1, "p1": p1, "o1": o1})


def _sans_marqueur(*objets) -> None:
    """Aucun envoi capturé ni aucune trace ``AppelIA`` ne contient le message libre."""
    textes = [json.dumps(o, default=str, ensure_ascii=False) for o in objets]
    textes += [
        json.dumps([a.entree, a.sortie], default=str, ensure_ascii=False)
        for a in AppelIA.objects.all()
    ]
    for texte in textes:
        assert MARQUEUR not in texte
        assert "Suivi médical" not in texte


# --------------------------------------------------------------------------------------
# CA1 à CA4 — Administration Django
# --------------------------------------------------------------------------------------


def _requete(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


class _Formulaire(HTMLParser):
    """Valeurs courantes d'un formulaire d'administration (comme un navigateur les enverrait)."""

    def __init__(self):
        super().__init__()
        self.data: dict[str, str] = {}
        self._textarea: str | None = None
        self._select: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get("name")
        if tag == "input" and name and a.get("type") not in ("submit", "button", "file"):
            if a.get("type") in ("checkbox", "radio") and "checked" not in a:
                return
            self.data[name] = a.get("value") or ""
        elif tag == "textarea" and name:
            self._textarea, self.data[name] = name, ""
        elif tag == "select" and name:
            self._select, self.data[name] = name, ""
        elif tag == "option" and self._select and "selected" in a:
            self.data[self._select] = a.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._textarea = None
        elif tag == "select":
            self._select = None

    def handle_data(self, data):
        if self._textarea:
            self.data[self._textarea] += data


def formulaire_admin(client, url) -> dict[str, str]:
    response = client.get(url)
    assert response.status_code == 200
    parser = _Formulaire()
    parser.feed(response.content.decode())
    parser.data.pop("csrfmiddlewaretoken", None)  # client de test : CSRF non vérifié
    return parser.data


def test_ca1_statut_et_rattachement_en_lecture_seule_dans_l_admin(client, admin_user, ref):
    model_admin = admin.site._registry[Candidature]
    request = _requete(admin_user)
    ro = model_admin.get_readonly_fields(request, ref.p1)
    for champ in ("statut", "type", "candidat", "poste_concours", "offre"):
        assert champ in ro
        assert champ not in model_admin.get_form(request, ref.p1).base_fields
    assert model_admin.has_add_permission(request) is False

    client.force_login(admin_user)
    url = reverse("admin:recruitment_candidature_change", args=[ref.p1.pk])
    data = formulaire_admin(client, url)
    html = client.get(url).content.decode()
    for champ in ("statut", "type", "candidat", "poste_concours", "offre"):
        assert f'name="{champ}"' not in html
    assert "Reçue" in html  # affiché en lecture seule
    autre_poste = PosteConcours.objects.create(
        concours=ref.poste.concours, intitule="Autre poste fictif"
    )
    autre_candidat = Candidat.objects.create(nom="AUTRE", prenom="Fictif", cin="ZZ999999")
    data.update(
        {
            "statut": Candidature.Statut.RETENUE,
            "poste_concours": str(autre_poste.pk),
            "candidat": str(autre_candidat.pk),
            "offre": str(ref.offre.pk),
            "type": T.OFFRE,
            "_save": "Enregistrer",
        }
    )
    response = client.post(url, data)
    assert response.status_code == 302  # formulaire complet et valide : enregistré
    c = Candidature.objects.get(pk=ref.p1.pk)
    assert (c.statut, c.type, c.poste_concours_id, c.offre_id, c.candidat_id) == (
        Candidature.Statut.RECUE,
        T.CONCOURS,
        ref.poste.pk,
        None,
        ref.p1.candidat_id,
    )
    # Rien n'a été modifié : aucune entrée « update » (KAN-40, règle 3).
    assert not JournalAudit.objects.filter(action=AuditAction.UPDATE).exists()


def test_ca1_modification_restante_journalisee(client, admin_user, ref):
    """Les seuls champs encore modifiables (date, données déclarées) sont journalisés avec
    leur valeur avant et après (règle 3)."""
    client.force_login(admin_user)
    url = reverse("admin:recruitment_candidature_change", args=[ref.p1.pk])
    data = formulaire_admin(client, url)
    data.update({"donnees_declarees": '{"formation": []}', "_save": "Enregistrer"})
    assert client.post(url, data).status_code == 302
    ref.p1.refresh_from_db()
    assert ref.p1.donnees_declarees == {"formation": []}
    e = JournalAudit.objects.get(action=AuditAction.UPDATE)
    assert e.actor == admin_user and e.object_id == str(ref.p1.pk)
    assert e.before == {"donnees_declarees": {}}
    assert e.after == {"donnees_declarees": {"formation": []}}
    assert e.metadata == {"operation": "administration", "champs": ["donnees_declarees"]}


def test_ca2_verification_eligibilite_ni_modifiee_ni_supprimee(client, admin_user, ref):
    v = VerificationEligibilite.objects.create(
        candidature=ref.p1, resultat="a_verifier", moteur_version="test"
    )
    model_admin = admin.site._registry[VerificationEligibilite]
    request = _requete(admin_user)
    assert model_admin.has_add_permission(request) is False
    assert model_admin.has_change_permission(request, v) is False
    assert model_admin.has_delete_permission(request, v) is False

    client.force_login(admin_user)
    url_delete = reverse("admin:evaluation_verificationeligibilite_delete", args=[v.pk])
    assert client.get(url_delete).status_code == 403
    assert client.post(url_delete, {"post": "yes"}).status_code == 403
    assert client.get(reverse("admin:evaluation_verificationeligibilite_add")).status_code == 403
    assert VerificationEligibilite.objects.filter(pk=v.pk, resultat="a_verifier").exists()


def test_ca3_extraction_en_consultation_seule(client, admin_user, ref):
    piece = add_piece(FakeSource(), ref.p1, Piece.Type.CV, None)
    e = Extraction.objects.create(
        piece=piece,
        type_piece=piece.type,
        statut=Extraction.Statut.TERMINEE,
        donnees={"confiance": 0.9},
        confiance=0.9,
    )
    model_admin = admin.site._registry[Extraction]
    request = _requete(admin_user)
    assert model_admin.has_add_permission(request) is False
    assert model_admin.has_change_permission(request, e) is False
    assert model_admin.has_delete_permission(request, e) is False

    client.force_login(admin_user)
    assert client.get(reverse("admin:documents_extraction_add")).status_code == 403
    url_change = reverse("admin:documents_extraction_change", args=[e.pk])
    assert client.get(url_change).status_code == 200  # consultation
    client.post(url_change, {"piece": piece.pk, "donnees": '{"confiance": 1}', "statut": "echec"})
    url_delete = reverse("admin:documents_extraction_delete", args=[e.pk])
    assert client.post(url_delete, {"post": "yes"}).status_code == 403
    e.refresh_from_db()
    assert (e.donnees, e.statut) == ({"confiance": 0.9}, Extraction.Statut.TERMINEE)


def test_ca4_piece_rattachement_et_empreinte_en_lecture_seule(client, admin_user, ref):
    piece = add_piece(FakeSource(), ref.p1, Piece.Type.CV, None, sha256="a" * 64)
    model_admin = admin.site._registry[Piece]
    request = _requete(admin_user)
    champs = ("candidature", "type", "nom_fichier", "sha256")
    for champ in champs:
        assert champ in model_admin.get_readonly_fields(request, piece)
        assert champ not in model_admin.get_form(request, piece).base_fields
    assert model_admin.has_add_permission(request) is False
    client.force_login(admin_user)
    url = reverse("admin:recruitment_piece_change", args=[piece.pk])
    data = formulaire_admin(client, url)
    for champ in champs:
        assert champ not in data
    data.update(
        {
            "candidature": str(ref.o1.pk),
            "type": Piece.Type.DIPLOME,
            "nom_fichier": "autre.pdf",
            "sha256": "b" * 64,
            "taille": "1234",
            "_save": "Enregistrer",
        }
    )
    assert client.post(url, data).status_code == 302
    piece.refresh_from_db()
    assert (piece.candidature_id, piece.type, piece.nom_fichier, piece.sha256) == (
        ref.p1.pk,
        Piece.Type.CV,
        "cv_alaoui.pdf",
        "a" * 64,
    )
    # Champ restant modifiable : journalisé avant / après (règle 3).
    assert piece.taille == 1234
    e = JournalAudit.objects.get(action=AuditAction.UPDATE)
    assert (e.before, e.after) == ({"taille": None}, {"taille": 1234})


def test_ca4_pieces_en_consultation_seule_dans_la_candidature(admin_user, ref):
    inline = next(
        i
        for i in admin.site._registry[Candidature].get_inline_instances(_requete(admin_user))
        if i.model is Piece
    )
    request = _requete(admin_user)
    assert inline.has_add_permission(request, ref.p1) is False
    assert inline.has_change_permission(request, ref.p1) is False
    assert inline.has_delete_permission(request, ref.p1) is False


# --------------------------------------------------------------------------------------
# CA5 à CA7 — Déclencheurs PostgreSQL
# --------------------------------------------------------------------------------------


def test_ca5_type_immuable_par_update(ref):
    with pytest.raises(IntegrityError, match="fixé à sa création"), transaction.atomic():
        Candidature.objects.filter(pk=ref.p1.pk).update(
            type=T.OFFRE, poste_concours=None, concours=None, offre=ref.offre
        )
    with pytest.raises(IntegrityError, match="fixé à sa création"), transaction.atomic():
        Candidature.objects.filter(pk=ref.o1.pk).update(type=T.SPONTANEE, offre=None)
    assert Candidature.objects.get(pk=ref.p1.pk).type == T.CONCOURS
    assert Candidature.objects.get(pk=ref.o1.pk).type == T.OFFRE


def test_ca5_type_immuable_en_sql_brut(ref):
    with (
        pytest.raises(IntegrityError, match="fixé à sa création"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "UPDATE recruitment_candidature SET type = 'offre', poste_concours_id = NULL, "
            "concours_id = NULL, offre_id = %s WHERE id = %s",
            [ref.offre.pk, ref.p1.pk],
        )
    assert Candidature.objects.get(pk=ref.p1.pk).type == T.CONCOURS


def test_ca5_enregistrement_sans_changement_de_type(ref):
    ref.p1.statut = Candidature.Statut.A_VERIFIER
    ref.p1.save()
    Candidature.objects.filter(pk=ref.s1.pk).update(type=T.SPONTANEE, statut="en_analyse")
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE recruitment_candidature SET type = type, statut = 'vivier' WHERE id = %s",
            [ref.s1.pk],
        )
    assert Candidature.objects.get(pk=ref.s1.pk).statut == Candidature.Statut.VIVIER


def test_ca6_souhaits_hors_spontanee_refuses(ref):
    # Contrôle applicatif conservé (règle 8).
    with pytest.raises(ValueError):
        DetailsSpontanee(candidature=ref.p1, message="x").save()
    # En base : bulk_create (contourne save()), changement de rattachement, SQL brut.
    with pytest.raises(IntegrityError, match="candidatures spontanées"), transaction.atomic():
        DetailsSpontanee.objects.bulk_create([DetailsSpontanee(candidature=ref.o1)])
    with pytest.raises(IntegrityError, match="candidatures spontanées"), transaction.atomic():
        DetailsSpontanee.objects.filter(candidature=ref.s1).update(candidature=ref.p1)
    with (
        pytest.raises(IntegrityError, match="candidatures spontanées"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO recruitment_detailsspontanee (candidature_id, fonction_souhaitee, "
            "fonction_souhaitee_brute, secteur_souhaite, lieu_souhaite, disponibilite, message, "
            "message_tronque, poste_actuel, fonction_actuelle, fonction_actuelle_brute, "
            "secteur_actuel, pays_recherche, experience_declaree, niveau_declare, created_at, "
            "updated_at) VALUES (%s, '', '', '', '', '', '', false, '', '', '', '', '', '', '', "
            "now(), now())",
            [ref.p1.pk],
        )
    assert DetailsSpontanee.objects.filter(candidature=ref.s1).count() == 1
    assert not DetailsSpontanee.objects.exclude(candidature=ref.s1).exists()


def test_ca6_souhaits_d_une_spontanee_acceptes(ref):
    s2 = Candidature.objects.create(
        candidat=ref.p1.candidat, type=T.SPONTANEE, date_candidature=at(2026, 4, 1, 9)
    )
    DetailsSpontanee.objects.bulk_create([DetailsSpontanee(candidature=s2, lieu_souhaite="Fès")])
    DetailsSpontanee.objects.filter(candidature=s2).update(lieu_souhaite="Rabat")
    assert DetailsSpontanee.objects.get(candidature=s2).lieu_souhaite == "Rabat"


def _declencheurs() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE 'recruitment_%'"
        )
        return {row[0] for row in cursor.fetchall()}


ATTENDUS = {
    "recruitment_candidature_type_immuable",
    "recruitment_detailsspontanee_type_spontanee",
}


def test_ca7_fonctions_a_search_path_fixe(db):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT proname, proconfig FROM pg_proc WHERE proname = ANY(%s)", [sorted(ATTENDUS)]
        )
        config = dict(cursor.fetchall())
    assert set(config) == ATTENDUS
    assert all(c == ["search_path=public"] for c in config.values()), config


def test_ca7_migration_reversible(db):
    assert _declencheurs() >= ATTENDUS
    MigrationExecutor(connection).migrate([("recruitment", "0010_kan46_presence_verifiee")])
    assert not _declencheurs() & ATTENDUS
    MigrationExecutor(connection).migrate([("recruitment", "0011_kan40_triggers_type_spontanee")])
    assert _declencheurs() >= ATTENDUS


# --------------------------------------------------------------------------------------
# CA8 et CA9 — Le message libre d'une spontanée n'est jamais envoyé à l'IA
# --------------------------------------------------------------------------------------


@pytest.fixture
def source(monkeypatch):
    src = FakeSource()
    monkeypatch.setattr("integrations.site_source.base.get_source", lambda *a, **k: src)
    return src


@pytest.fixture
def ia_lecture(settings, monkeypatch):
    settings.ANTHROPIC_API_KEY = "cle-factice-pour-tests"
    settings.AI_PSEUDONYMIZE = True
    settings.AI_VISION_NON_PSEUDONYMISEE = False
    transport = FakeTransport()
    monkeypatch.setattr(
        lecture, "get_client", lambda: AIClient(transport=transport, model="modele-test")
    )
    return transport


@pytest.fixture
def ia_adequation(settings, monkeypatch):
    settings.ANTHROPIC_API_KEY = "cle-factice-pour-tests"
    settings.AI_PSEUDONYMIZE = True
    transport = TransportAdequation()
    monkeypatch.setattr(
        adequation, "get_client", lambda: AIClient(transport=transport, model="modele-test")
    )
    return transport


def test_ca8_lecture_depuis_la_fiche(ia_lecture, source, ref, admin_user):
    add_piece(source, ref.s1, Piece.Type.CV, CV_PDF)
    with pytest.raises(lecture.LectureIndisponible) as exc:
        lecture.lancer_pour_candidature(ref.s1, force=True, user=admin_user)
    assert exc.value.code == "spontanee"
    assert ia_lecture.calls == [] and not Extraction.objects.exists()
    _sans_marqueur(ia_lecture.calls)


def test_ca8_lecture_apres_synchronisation(ia_lecture, source, ref, settings):
    settings.AI_LECTURE_APRES_SYNC = True
    piece = add_piece(source, ref.s1, Piece.Type.CV, CV_PDF)
    rapport = lecture.lancer_apres_synchronisation([piece.pk])
    assert rapport is not None and rapport.en_file == []
    assert ia_lecture.calls == [] and not Extraction.objects.exists()
    _sans_marqueur(ia_lecture.calls)


def test_ca8_lecture_mise_en_file_directement(
    ia_lecture, source, ref, admin_user, django_capture_on_commit_callbacks
):
    """Défense en profondeur (Q1) : la lecture d'une pièce de spontanée est ignorée à
    l'exécution, sans appel IA, même mise en file par un autre chemin."""
    piece = add_piece(source, ref.s1, Piece.Type.CV, CV_PDF)
    with django_capture_on_commit_callbacks(execute=True):
        lecture.mettre_en_file([piece], force=True, user=admin_user)
    e = Extraction.objects.get(piece=piece)
    assert (e.statut, e.code) == (Extraction.Statut.IGNOREE, "spontanee")
    assert ia_lecture.calls == [] and not AppelIA.objects.exists()
    assert source.reads == []  # la pièce n'est même pas lue
    _sans_marqueur(ia_lecture.calls)


def test_ca8_lecture_d_un_autre_dossier_du_candidat(
    ia_lecture, source, ref, admin_user, django_capture_on_commit_callbacks
):
    """Témoin : la lecture d'une pièce de concours du même candidat appelle bien l'IA, et
    l'envoi (prompt, texte, pièces jointes, trace) ne contient pas le message de sa spontanée."""
    piece = add_piece(source, ref.p1, Piece.Type.CV, CV_PDF)
    with django_capture_on_commit_callbacks(execute=True):
        lecture.mettre_en_file([piece], force=True, user=admin_user)
    assert len(ia_lecture.calls) == 1 and AppelIA.objects.count() == 1
    _sans_marqueur(ia_lecture.calls)


def test_ca9_adequation_refusee_pour_une_spontanee(ia_adequation, ref, admin_user):
    extraction_cv(piece_cv(ref.s1))
    with pytest.raises(adequation.AdequationIndisponible) as exc:
        adequation.lancer_analyse(ref.s1, admin_user)
    assert exc.value.code == "hors_offre"
    assert ia_adequation.calls == [] and not AnalyseAdequation.objects.exists()
    _sans_marqueur(ia_adequation.calls)


@pytest.mark.parametrize("cible", ["s1", "p1"])
def test_ca9_adequation_reverifiee_a_l_execution(
    ia_adequation, ref, admin_user, cible, django_capture_on_commit_callbacks
):
    """Défense en profondeur : une analyse créée hors du service (sans ``_creer``) pour une
    spontanée ou un concours échoue à l'exécution (``hors_offre``), sans appel IA."""
    c = getattr(ref, cible)
    extraction_cv(piece_cv(c))
    a = AnalyseAdequation.objects.create(candidature=c, offre=ref.offre, lance_par=admin_user)
    adequation.executer_analyse(a.pk)
    a.refresh_from_db()
    assert (a.statut, a.motif_echec) == (AnalyseAdequation.Statut.ECHEC, "hors_offre")
    assert str(adequation.MOTIFS["hors_offre"])
    assert ia_adequation.calls == [] and not AppelIA.objects.exists()
    _sans_marqueur(ia_adequation.calls)


def test_ca9_adequation_lancement_sur_l_offre(ia_adequation, ref, admin_user):
    extraction_cv(piece_cv(ref.s1))
    extraction_cv(piece_cv(ref.o1))
    assert adequation.preparer_lot(ref.offre).ids == [ref.o1.pk]


def test_ca9_adequation_d_un_autre_dossier_du_candidat(
    ia_adequation, ref, admin_user, django_capture_on_commit_callbacks
):
    """Témoin : l'analyse de la candidature à l'offre du même candidat appelle bien l'IA, sans
    le message de sa candidature spontanée."""
    extraction_cv(piece_cv(ref.o1))
    with django_capture_on_commit_callbacks(execute=True):
        adequation.lancer_analyse(ref.o1, admin_user)
    assert len(ia_adequation.calls) == 1 and AppelIA.objects.count() == 1
    _sans_marqueur(ia_adequation.calls)


# --------------------------------------------------------------------------------------
# CA10 — Garde : tout nouveau chemin d'envoi à l'IA doit être vérifié
# --------------------------------------------------------------------------------------

#: Modules qui appellent l'IA, vérifiés par les tests CA8 et CA9. Un nouveau module (notation
#: sur grille KAN-47 lot 2, vivier…) doit être ajouté ici avec un test qui prouve que le
#: message libre d'une spontanée n'est pas envoyé.
CHEMINS_IA_VERIFIES = {
    "apps/adequation/services.py",
    "apps/documents/lecture.py",
    # KAN-47 lot 2 : réservé aux candidatures concours (refus ``hors_concours`` au lancement ;
    # le type étant immuable, une notation ne peut viser une spontanée).
    "apps/evaluation/notation.py",
}
#: Modules qui construisent l'entrée envoyée à l'IA.
MODULES_ENTREE_IA = CHEMINS_IA_VERIFIES | {
    "ai/client.py",
    "ai/pseudonymize.py",
    "apps/adequation/analyse.py",
    "apps/adequation/confidentialite.py",
    "apps/adequation/entree.py",
}
APPEL_IA = re.compile(r"\bAIClient\(|\.structured\(")
#: SDK appelé directement : seul ``ai/client.py`` (pseudonymisation, traces) le fait.
SDK_ANTHROPIC = re.compile(r"^\s*(?:import anthropic\b|from anthropic\b)", re.M)
#: Lecture d'un attribut ``message`` (le message libre d'une spontanée) ; seules les
#: exceptions du module (``self.message = message``) sont admises.
ATTRIBUT_MESSAGE = re.compile(r"(?<!self)\.message\b")


@pytest.mark.parametrize("fonction", ["lancer_notation", "noter_manuellement"])
def test_ca9_notation_sur_grille_refusee_pour_une_spontanee(ref, admin_user, fonction):
    from apps.evaluation import notation
    from apps.evaluation.models import Score

    with pytest.raises(notation.NotationIndisponible) as exc:
        getattr(notation, fonction)(ref.s1, admin_user)
    assert exc.value.code == "hors_concours"
    assert not Score.objects.exists() and not AppelIA.objects.exists()


def test_ca10_chemins_ia_connus():
    appelants = set()
    for dossier in ("apps", "ai", "integrations"):
        for path in (ROOT / dossier).rglob("*.py"):
            rel = path.relative_to(ROOT).as_posix()
            if "/migrations/" in rel or rel == "ai/client.py":
                continue
            if APPEL_IA.search(path.read_text(encoding="utf-8")):
                appelants.add(rel)
    assert appelants == CHEMINS_IA_VERIFIES, (
        "Nouveau chemin d'envoi à l'IA : vérifier que le message libre des candidatures "
        "spontanées en est exclu (KAN-40, règle 10) puis l'ajouter à CHEMINS_IA_VERIFIES."
    )


def test_ca10_sdk_anthropic_seulement_dans_le_client():
    importateurs = {
        path.relative_to(ROOT).as_posix()
        for dossier in ("apps", "ai", "integrations", "config")
        for path in (ROOT / dossier).rglob("*.py")
        if SDK_ANTHROPIC.search(path.read_text(encoding="utf-8"))
    }
    assert importateurs <= {"ai/client.py"}, (
        "Le SDK anthropic n'est appelé que par ai/client.py (KAN-40, règle 10)."
    )


@pytest.mark.parametrize("module", sorted(MODULES_ENTREE_IA))
def test_ca10_aucun_module_ia_ne_lit_les_souhaits(module):
    source = (ROOT / module).read_text(encoding="utf-8")
    assert not re.search(r"details_spontanee|DetailsSpontanee", source)
    assert not ATTRIBUT_MESSAGE.search(source), ATTRIBUT_MESSAGE.findall(source)


def test_ca10_garde_detecte_les_motifs():
    """Les motifs de garde reconnaissent bien ce qu'ils doivent refuser."""
    assert SDK_ANTHROPIC.search("x = 1\nimport anthropic\n")
    assert SDK_ANTHROPIC.search("    from anthropic import Anthropic\n")
    assert ATTRIBUT_MESSAGE.search("texte = details.message")
    assert not ATTRIBUT_MESSAGE.search("self.message = message")
    assert not ATTRIBUT_MESSAGE.search("messages.parse(")


# --------------------------------------------------------------------------------------
# CA11 — Lieu souhaité et pays de recherche : préférence de mobilité
# --------------------------------------------------------------------------------------

AIDE_FILTRE = "Préférence de mobilité déclarée par le candidat : jamais un motif d’écartement."
AIDE_FICHE = (
    "Pays de recherche et lieu souhaité : préférence de mobilité déclarée par le candidat, "
    "jamais un motif d’écartement."
)


def test_ca11_aide_mobilite_liste_et_fiche(client, direction_user, ref):
    client.force_login(direction_user)
    liste = client.get(reverse("recruitment:spontanees_liste")).content.decode()
    assert "data-aide-mobilite" in liste and AIDE_FILTRE in liste
    fiche = client.get(reverse("recruitment:candidature_detail", args=[ref.s1.pk]))
    assert fiche.status_code == 200
    html = fiche.content.decode()
    assert "data-aide-mobilite" in html and AIDE_FICHE in html
    msgids = po_msgids()
    assert AIDE_FILTRE in msgids and AIDE_FICHE in msgids

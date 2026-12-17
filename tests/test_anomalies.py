"""Tests d'acceptation de KAN-42 — Détection des doublons, pièces manquantes et incohérences.

Fondés sur ``docs/specs/KAN-42-anomalies.md`` (jeu de données de référence des critères
d'acceptation). Données fictives uniquement (example.org, 0600…). Aucun appel IA : l'interface
d'extraction (KAN-41) est simulée.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.audit.models import AuditAction, JournalAudit
from apps.evaluation import decisions
from apps.evaluation.anomalies import extractions as ext
from apps.evaluation.anomalies import resolution
from apps.evaluation.anomalies import service as detection
from apps.evaluation.anomalies.extractions import (
    ChampExtrait,
    DiplomeExtrait,
    PieceExtraite,
)
from apps.evaluation.models import Anomalie, Decision, Score, VerificationEligibilite
from apps.evaluation.services import record_decision
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    OffreEmploi,
    Organisation,
    Piece,
    PosteConcours,
)

from .conftest import make_user, sans_isolants

pytestmark = pytest.mark.django_db

HX = {"HTTP_HX_REQUEST": "true"}
DATE_CAND = datetime(2026, 10, 15, 10, 0, tzinfo=UTC)
SHA_AA = "a" * 64
SHA_BB = "b" * 64
MOTIF = "Deux comptes vérifiés, même personne : signalé au client."
_sha = {"n": 0}


def sha() -> str:
    _sha["n"] += 1
    return f"{_sha['n']:064x}"


FORMATION_OK = [
    {
        "intitule": "Master génie civil",
        "niveau": "Bac+5",
        "specialite": "Génie civil",
        "etablissement": "École fictive",
        "annee_obtention": 2010,
    }
]
EXPERIENCES_OK = [{"debut": "2011-01-01", "fin": "2020-12-31", "employeur": "Régie fictive"}]


def declare(formation=None, experiences=None) -> dict:
    return {
        "formation": FORMATION_OK if formation is None else formation,
        "experiences": EXPERIENCES_OK if experiences is None else experiences,
    }


def candidature(candidat, cible=None, pieces=(), donnees=None, **kw) -> Candidature:
    data = {"candidat": candidat, "date_candidature": DATE_CAND, "donnees_declarees": donnees}
    if data["donnees_declarees"] is None:
        data["donnees_declarees"] = declare()
    if isinstance(cible, PosteConcours):
        data["poste_concours"] = cible
    elif isinstance(cible, OffreEmploi):
        data["offre"] = cible
    else:
        data["type"] = Candidature.Type.SPONTANEE
    data.update(kw)
    c = Candidature.objects.create(**data)
    for spec in pieces:
        type_, *rest = spec if isinstance(spec, tuple) else (spec,)
        empreinte = rest[0] if rest else sha()
        taille = rest[1] if len(rest) > 1 else 1000
        Piece.objects.create(
            candidature=c,
            type=type_,
            nom_fichier=f"{type_}_{c.pk}.pdf",
            storage_key=f"fixture://test/{c.pk}/{type_}",
            content_type="application/pdf",
            sha256=empreinte,
            taille=taille,
        )
    return c


@pytest.fixture
def ref(db):
    """Jeu de données de référence des critères d'acceptation."""
    org = Organisation.objects.create(nom="Société régionale fictive", type="public")
    c1 = Concours.objects.create(organisation=org, intitule="Concours C1", statut="en_evaluation")
    c2 = Concours.objects.create(organisation=org, intitule="Concours C2")
    c3 = Concours.objects.create(organisation=org, intitule="Concours C3", statut="termine")
    p1 = PosteConcours.objects.create(
        concours=c1,
        intitule="Ingénieur génie civil P1",
        niveau_etudes_min=5,
        specialites_acceptees=["Génie civil"],
        experience_min_annees=Decimal("3"),
        date_limite=date(2026, 10, 31),
    )
    p2 = PosteConcours.objects.create(concours=c1, intitule="Technicien P2")
    p3 = PosteConcours.objects.create(concours=c2, intitule="Cadre P3")
    p4 = PosteConcours.objects.create(concours=c3, intitule="Agent P4")
    o1 = OffreEmploi.objects.create(
        organisation=org,
        intitule="Chargé d'études O1",
        experience_min_annees=Decimal("2"),
        date_limite=date(2026, 12, 31),
    )

    def cdt(nom, prenom, email="", tel="", naissance=None, cin=""):
        return Candidat.objects.create(
            nom=nom, prenom=prenom, email=email, telephone=tel, date_naissance=naissance, cin=cin
        )

    k = SimpleNamespace()
    k.k1 = cdt("EL AMRANI", "Sara", "sara.elamrani@example.org", "0600000101", date(1990, 4, 12))
    k.k2 = cdt(
        "El Amrani",
        "Sara",
        "s.elamrani.pro@example.org",
        "+212 600000101",
        date(1990, 4, 12),
        cin="ZZ000202",
    )
    k.k3 = cdt("BENNANI", "Youssef", "Youssef.Bennani@Example.org", "0600000301", date(1985, 2, 2))
    k.k4 = cdt("BENNANI", "Youssef", "youssef.bennani@example.org", "0600000401", date(1987, 7, 7))
    k.k5 = cdt("TAZI", "Leila", "leila.tazi@example.org", "0600000505")
    k.k6 = cdt("ALAOUI", "Karim", "", "06 00 00 05 05")
    k.k7 = cdt("ZIANI", "Nora", "nora.ziani@example.org", "0600000701", date(1993, 3, 3))
    k.k8 = cdt("Nora", "ZIANI", "n.ziani.autre@example.org", "0600000801", date(1993, 3, 3))
    k.k9 = cdt("IDRISSI", "Hamza", "hamza.i1@example.org", "0600000901", date(1988, 1, 1))
    k.k10 = cdt("IDRISSI", "Hamza", "hamza.i2@example.org", "0600001001", date(1992, 5, 5))

    a = SimpleNamespace(org=org, c1=c1, c2=c2, c3=c3, p1=p1, p2=p2, p3=p3, p4=p4, o1=o1, k=k)
    a.a1 = candidature(
        k.k1,
        p1,
        [("cv", SHA_AA), "diplome"],
        declare(
            [{"intitule": "Master", "niveau": "Bac+5", "specialite": "Génie civil",
              "annee_obtention": 2018}],
            [
                {"debut": "2015-01-01", "fin": "2017-12-31", "employeur": "Bureau fictif"},
                {"debut": "2024-01-01", "fin": None, "employeur": "Régie fictive"},
            ],
        ),
        statut="eligible",
    )  # fmt: skip
    a.a2 = candidature(k.k2, p2, [("cv", SHA_AA), "diplome"])
    a.a3 = candidature(
        k.k3,
        p1,
        ["cv", ("diplome", sha(), 0)],
        declare(experiences=[{"debut": "2022-06-01", "fin": "2021-03-01", "employeur": "X"}]),
    )
    a.a4 = candidature(k.k4, p3, ["cv", "diplome"])
    a.a5 = candidature(
        k.k5, p1, ["cv", "diplome"], declare(experiences=[{"debut": "2027-01-01", "fin": None}])
    )
    a.a6 = candidature(k.k6, o1, [])
    a.a7 = candidature(
        k.k7,
        p1,
        ["cv", "diplome"],
        declare(
            [{"intitule": "Master", "niveau": "Bac+5", "specialite": "Génie civil",
              "annee_obtention": 2015}],
            [
                {"debut": "2020-01-01", "fin": "2022-12-31", "employeur": "A"},
                {"debut": "2022-01-01", "fin": "2023-06-30", "employeur": "B"},
            ],
        ),
    )  # fmt: skip
    a.s2 = candidature(k.k8, None, ["cv"])
    a.a9 = candidature(
        k.k9,
        p1,
        ["cv", ("diplome", SHA_BB)],
        declare(
            experiences=[
                {"debut": "2019-01-01", "fin": "2020-12-31", "employeur": "A"},
                {"debut": "2020-11-01", "fin": "2022-12-31", "employeur": "B"},
            ]
        ),
    )
    a.a10 = candidature(k.k10, p1, ["cv", ("diplome", SHA_BB)])
    return a


def detecter_tout():
    call_command("detecter_anomalies", "--tout", stdout=open("/dev/null", "w"))  # noqa: SIM115


def detecter(*cands, **kw):
    kw.setdefault("declencheur", "commande")
    return detection.detecter_anomalies([c.pk for c in cands], **kw)


def anomalies(c, **filtre):
    return list(Anomalie.objects.filter(candidature=c, **filtre).order_by("id"))


def une(c, **filtre) -> Anomalie:
    found = anomalies(c, **filtre)
    assert len(found) == 1, f"{len(found)} anomalie(s) {filtre} sur #{c.pk} : {found}"
    return found[0]


def doublons(c):
    return anomalies(c, type__in=["doublon_candidat", "plusieurs_postes_concours"])


IDENTIFIANTS = re.compile(r"@|0600|212600|1990|1985|1987|1993|1988|1992|ZZ0", re.I)


def assert_sans_identification(texte: str, ref) -> None:
    """Aucun email, téléphone, date de naissance, CIN, nom ou prénom du jeu de référence."""
    noms = set()
    for cand in vars(ref.k).values():
        noms |= {cand.nom.lower(), cand.prenom.lower(), *cand.nom.lower().split()}
    bas = texte.lower()
    for mot in noms:
        assert not re.search(rf"\b{re.escape(mot)}\b", bas), mot
    assert not IDENTIFIANTS.search(texte), IDENTIFIANTS.search(texte)
    for cand in vars(ref.k).values():
        if cand.date_naissance:
            assert cand.date_naissance.strftime("%d/%m/%Y") not in texte


# --------------------------------------------------------------------------------------
# Doublons (CA1 à CA12)
# --------------------------------------------------------------------------------------


def test_ca1_plusieurs_postes_meme_concours(ref):
    detecter_tout()
    x = une(ref.a1, type="plusieurs_postes_concours")
    y = une(ref.a2, type="plusieurs_postes_concours")
    assert (x.gravite, x.code, x.candidature_liee_id) == ("haute", "autre_compte", ref.a2.pk)
    assert (y.gravite, y.candidature_liee_id) == ("haute", ref.a1.pk)
    for a in (x, y):
        assert a.details["criteres"] == ["telephone", "identite"]
        assert a.detecteur_version == detection.DETECTEUR_VERSION
        assert a.details["source"] == "compte_rapproche"
    assert "autre poste" in x.description and "un seul poste par concours" in x.description


def test_ca2_email_a_la_casse_pres(ref):
    detecter_tout()
    for c, autre in ((ref.a3, ref.a4), (ref.a4, ref.a3)):
        a = une(c, type="doublon_candidat")
        assert (a.code, a.gravite, a.candidature_liee_id) == ("autre_compte", "moyenne", autre.pk)
        assert a.details["criteres"] == ["email"]


def test_ca3_telephone_seul(ref):
    detecter_tout()
    for c, autre in ((ref.a5, ref.a6), (ref.a6, ref.a5)):
        a = une(c, type="doublon_candidat")
        assert (a.code, a.gravite, a.candidature_liee_id) == ("telephone_seul", "info", autre.pk)


def test_ca4_nom_inverse_meme_naissance_spontanee(ref):
    detecter_tout()
    for c, autre in ((ref.a7, ref.s2), (ref.s2, ref.a7)):
        a = une(c, type="doublon_candidat")
        assert (a.gravite, a.candidature_liee_id) == ("moyenne", autre.pk)
        assert a.details["criteres"] == ["identite"]


def test_ca5_homonymes_sans_doublon(ref):
    detecter_tout()
    assert doublons(ref.a9) == [] and doublons(ref.a10) == []


def test_ca6_meme_compte_deux_candidatures(ref):
    k11 = Candidat.objects.create(nom="Fictif", prenom="Onze", email="onze@example.org")
    c1 = candidature(k11, ref.p3, ["cv", "diplome"])
    c2 = candidature(k11, ref.o1, ["cv"])
    detecter_tout()
    assert doublons(c1) == [] and doublons(c2) == []


def test_ca7_meme_offre(ref):
    k12 = Candidat.objects.create(nom="Fictif", prenom="Douze", email="douze@example.org")
    k13 = Candidat.objects.create(nom="Autre", prenom="Treize", email="Douze@example.org")
    c12, c13 = candidature(k12, ref.o1, ["cv"]), candidature(k13, ref.o1, ["cv"])
    detecter_tout()
    for c, autre in ((c12, c13), (c13, c12)):
        a = une(c, type="doublon_candidat")
        assert (a.code, a.gravite, a.candidature_liee_id) == ("meme_offre", "haute", autre.pk)


@pytest.mark.parametrize("nb_comptes", [5, 6])
def test_ca8_valeur_partagee(ref, nb_comptes):
    cands = [
        candidature(
            Candidat.objects.create(
                nom=f"Partage{i}", prenom="Test", email=f"p{i}@example.org", telephone="0600009999"
            ),
            ref.o1,
            ["cv"],
        )
        for i in range(nb_comptes)
    ]
    with override_settings(DOUBLONS_SEUIL_GROUPE=5):
        detecter_tout()
    for c in cands:
        if nb_comptes == 6:
            a = une(c, type="doublon_candidat")
            assert (a.code, a.gravite, a.candidature_liee_id) == ("valeur_partagee", "info", None)
            assert a.details["valeurs_partagees"] == [{"critere": "telephone", "nb_comptes": 6}]
        else:
            liees = anomalies(c, type="doublon_candidat", code="meme_offre")
            assert len(liees) == 4


def test_ca9_pieces_identiques(ref):
    vide1 = candidature(
        Candidat.objects.create(nom="Vide", prenom="Un"), ref.o1, [("cv", "e" * 64, 0)]
    )
    vide2 = candidature(
        Candidat.objects.create(nom="Vide", prenom="Deux"), ref.o1, [("cv", "e" * 64, 0)]
    )
    detecter_tout()
    for c, autre in ((ref.a1, ref.a2), (ref.a2, ref.a1)):
        a = une(c, type="doublon_piece")
        cv = c.pieces.get(type="cv")
        assert (a.code, a.gravite, a.piece_id, a.candidature_liee_id) == (
            "autre_candidat",
            "moyenne",
            cv.pk,
            autre.pk,
        )
    for c in (ref.a9, ref.a10):
        a = une(c, type="doublon_piece")
        assert a.gravite == "haute" and a.piece.type == "diplome"
    assert anomalies(vide1, type="doublon_piece") == anomalies(vide2, type="doublon_piece") == []


def test_ca10_meme_dossier_et_meme_compte(ref):
    k = Candidat.objects.create(nom="Fictif", prenom="Dix", email="dix@example.org")
    c = candidature(k, ref.p3, [("cv", "c" * 64), ("lettre", "c" * 64), "diplome"])
    autre = candidature(k, ref.o1, [("cv", "c" * 64)])
    detecter_tout()
    a = une(c, type="doublon_piece")
    assert (a.code, a.gravite) == ("meme_dossier", "info")
    assert a.piece_id == max(c.pieces.filter(sha256="c" * 64).values_list("id", flat=True))
    assert anomalies(autre, type="doublon_piece") == []


def test_ca11_aucune_valeur_d_identification(ref):
    detecter_tout()
    toutes = Anomalie.objects.all()
    assert toutes.count() > 10
    for a in toutes:
        assert_sans_identification(
            a.description + json.dumps(a.details, ensure_ascii=False) + a.cle, ref
        )


def test_ca12_fiche_candidature_liee(client, direction_user, ref):
    Decision.objects.create(
        candidature=ref.a2, auteur=direction_user, decision="eligible", motif="Motif-de-A2-secret"
    )
    detecter_tout()
    client.force_login(direction_user)
    html = client.get(reverse("recruitment:candidature_detail", args=[ref.a1.pk])).content.decode()
    anomalie = une(ref.a1, type="plusieurs_postes_concours")
    bloc = html.split(f'data-anomalie="{anomalie.pk}"')[1].split("</li>")[0]
    assert reverse("recruitment:candidature_detail", args=[ref.a2.pk]) in bloc
    assert "EL AMRANI Sara" in bloc and "Technicien P2" in bloc
    # K1 (affiché, c'est le dossier consulté) partage la date de naissance de K2 par construction.
    for interdit in ("s.elamrani.pro@example.org", "+212 600000101", "ZZ000202"):
        assert interdit not in html
    assert "Motif-de-A2-secret" not in html
    for p in ref.a2.pieces.all():
        assert p.nom_fichier not in html


def test_cin_cle_de_rapprochement(ref):
    """Q3 bis révisée : même CIN (forme différente) → doublon de gravité haute, sans valeur."""
    x = Candidat.objects.create(nom="Fictif", prenom="Cin", cin="zz 123456")
    y = Candidat.objects.create(nom="Autre", prenom="Nom", cin="ZZ123456")
    cx, cy = candidature(x, ref.p3, ["cv", "diplome"]), candidature(y, ref.o1, ["cv"])
    detecter_tout()
    a = une(cx, type="doublon_candidat")
    assert (a.code, a.gravite, a.candidature_liee_id) == ("meme_cin", "haute", cy.pk)
    assert a.details["criteres"] == ["cin"]
    entrees = json.dumps(list(JournalAudit.objects.values("metadata", "after", "object_repr")))
    for texte in (a.description, json.dumps(a.details), a.cle, entrees):
        assert "123456" not in texte


# --------------------------------------------------------------------------------------
# Pièces obligatoires (CA13 à CA17)
# --------------------------------------------------------------------------------------


def test_ca13_pieces_obligatoires_concours(ref):
    sans = candidature(Candidat.objects.create(nom="Sans", prenom="Diplome"), ref.p2, ["cv"])
    detecter_tout()
    assert anomalies(ref.a5, type="piece_manquante") == []
    a = une(ref.a3, type="piece_manquante")
    assert (a.code, a.gravite) == ("diplome", "haute")
    assert a.description == "Pièce obligatoire reçue vide : Diplôme."
    assert a.piece == ref.a3.pieces.get(type="diplome")
    m = une(sans, type="piece_manquante")
    assert m.description == "Pièce obligatoire manquante : Diplôme." and m.piece_id is None


def test_ca14_offre_et_spontanee(ref):
    detecter_tout()
    assert une(ref.a6, type="piece_manquante").code == "cv"
    assert anomalies(ref.s2, type="piece_manquante") == []


def test_ca15_configuration_poste_et_concours(ref):
    ref.p1.pieces_obligatoires = ["cv", "diplome", "attestation_travail"]
    ref.p1.save()
    detecter_tout()
    for c in (ref.a1, ref.a3, ref.a5, ref.a7, ref.a9, ref.a10):
        assert une(c, type="piece_manquante", code="attestation_travail")
    assert anomalies(ref.a2, type="piece_manquante") == []

    Anomalie.objects.all().delete()
    ref.p1.pieces_obligatoires = None
    ref.p1.save()
    ref.c1.pieces_obligatoires = []
    ref.c1.save()
    detecter_tout()
    assert not Anomalie.objects.filter(candidature__concours=ref.c1, type="piece_manquante")


def test_ca16_piece_autre_ne_remplace_rien(ref):
    c = candidature(Candidat.objects.create(nom="Autre", prenom="Seule"), ref.p2, ["autre"])
    detecter_tout()
    # KAN-46, règle 50 : sans dossier ni pièce exigée, une seule anomalie « dossier ».
    assert sorted(a.code for a in anomalies(c, type="piece_manquante")) == ["dossier"]


def test_ca17_validation_et_admin(client, admin_user, ref):
    for valeur in (["photo"], ["autre"], "cv", ["cv", "cv"]):
        ref.p1.pieces_obligatoires = valeur
        with pytest.raises(ValidationError):
            ref.p1.full_clean()
    ref.p1.refresh_from_db()
    client.force_login(admin_user)
    url = reverse("admin:recruitment_concours_change", args=[ref.c1.pk])
    data = {
        "organisation": ref.org.pk,
        "intitule": ref.c1.intitule,
        "slug": "",
        "description": "",
        "statut": ref.c1.statut,
        "pieces_obligatoires": '["cv", "diplome", "lettre"]',
        "postes-TOTAL_FORMS": "0",
        "postes-INITIAL_FORMS": "0",
        "postes-MIN_NUM_FORMS": "0",
        "postes-MAX_NUM_FORMS": "1000",
    }
    response = client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:3000]
    ref.c1.refresh_from_db()
    assert ref.c1.pieces_obligatoires == ["cv", "diplome", "lettre"]
    entree = JournalAudit.objects.get(
        action=AuditAction.UPDATE, metadata__operation="pieces_obligatoires"
    )
    assert entree.before == {"pieces_obligatoires": None}
    assert entree.after == {"pieces_obligatoires": ["cv", "diplome", "lettre"]}
    data["pieces_obligatoires"] = '["photo"]'
    assert client.post(url, data).status_code == 200  # formulaire réaffiché avec l'erreur
    ref.c1.refresh_from_db()
    assert ref.c1.pieces_obligatoires == ["cv", "diplome", "lettre"]


# --------------------------------------------------------------------------------------
# Incohérences de dates (CA18 à CA23)
# --------------------------------------------------------------------------------------


def test_ca18_fin_avant_debut_et_debut_apres_candidature(ref):
    detecter_tout()
    a = une(ref.a3, type="incoherence_dates", code="fin_avant_debut")
    assert a.gravite == "moyenne" and "01/06/2022 → 01/03/2021" in a.description
    assert une(ref.a5, code="debut_apres_candidature").gravite == "moyenne"


def test_ca19_en_cours_ou_fin_posterieure(ref):
    c = candidature(
        Candidat.objects.create(nom="Cours", prenom="En"),
        ref.p2,
        ["cv", "diplome"],
        declare(
            experiences=[
                {"debut": "2020-01-01", "fin": None},
                {"debut": "2012-01-01", "fin": "2027-06-30"},
            ]
        ),
    )
    with override_settings(CHEVAUCHEMENT_SEUIL_JOURS=100000):
        detecter_tout()
    assert anomalies(c, type="incoherence_dates") == []


def test_ca20_diplome_apres_et_dates_illisibles(ref):
    c = candidature(
        Candidat.objects.create(nom="Dates", prenom="Illisibles"),
        ref.p2,
        ["cv", "diplome"],
        declare(
            [{"niveau": "Bac+5", "annee_obtention": 2027}],
            [{"debut": None, "fin": None}, {"debut": "2020-13-45", "fin": None}],
        ),
    )
    detecter_tout()
    assert une(c, code="diplome_apres_candidature").gravite == "moyenne"
    illisibles = anomalies(c, code="date_illisible")
    assert len(illisibles) == 2 and {a.gravite for a in illisibles} == {"info"}


def test_ca21_chevauchement(ref):
    detecter_tout()
    a = une(ref.a7, code="chevauchement")
    assert a.gravite == "info" and a.details["jours"] == 365
    assert anomalies(ref.a9, code="chevauchement") == []


def test_ca22_experience_avant_diplome(ref):
    detecter_tout()
    a = une(ref.a1, code="experience_avant_diplome")
    assert a.gravite == "moyenne"
    assert a.details["total_declare"] == "5.83"
    assert a.details["total_apres_diplome"] == "2.83"
    assert Decimal(a.details["minimum"]) == 3
    assert a.details["date_reference"] == "2026-10-31"
    assert "31/10/2026" in a.description
    assert anomalies(ref.s2, code="experience_avant_diplome") == []
    Anomalie.objects.all().delete()
    ref.p1.experience_min_annees = Decimal("2")
    ref.p1.save()
    detecter_tout()
    assert anomalies(ref.a1, code="experience_avant_diplome") == []


@pytest.mark.parametrize(
    "donnees", [{}, {"experiences": []}, {"formation": "x", "experiences": [1, None]}]
)
def test_ca23_donnees_vides_ou_mal_formees(ref, donnees):
    c = candidature(
        Candidat.objects.create(nom="Vide", prenom="Rien"), ref.p1, ["cv", "diplome"], donnees
    )
    detecter_tout()
    assert anomalies(c, type="incoherence_dates") == []


# --------------------------------------------------------------------------------------
# Pièce ↔ candidat et déclaré ↔ extrait (CA24 à CA30) — interface simulée
# --------------------------------------------------------------------------------------


def extraction(piece, *, titulaire=None, confiance=0.95, diplome=None, periodes=()):
    return PieceExtraite(
        piece_id=piece.pk,
        type_piece=piece.type,
        extraction_id=9000 + piece.pk,
        modele="modele-fictif",
        prompt_version="extraction_diplome.v1",
        extrait_le=datetime(2026, 11, 2, 9, 0, tzinfo=UTC),
        titulaire=ChampExtrait(titulaire, confiance, f"Décerné à {titulaire}")
        if titulaire
        else None,
        diplome=diplome,
        periodes=tuple(periodes),
    )


def simuler(*extraites):
    par_cand: dict[int, list] = {}
    for px in extraites:
        cid = Piece.objects.get(pk=px.piece_id).candidature_id
        par_cand.setdefault(cid, []).append(px)
    return mock.patch.object(
        ext,
        "extractions_par_candidature",
        lambda ids: {i: par_cand[i] for i in ids if i in par_cand},
    )


def piece(c, type_):
    return c.pieces.get(type=type_)


def test_ca24_titulaire_conforme(ref):
    with simuler(
        extraction(piece(ref.a1, "diplome"), titulaire="Sara EL AMRANI"),
        extraction(piece(ref.a5, "cv"), titulaire="Leïla Tazi-Berrada"),
    ):
        detecter_tout()
    assert not Anomalie.objects.filter(type="incoherence_nom")


@pytest.mark.parametrize(
    ("type_piece", "titulaire", "gravite"),
    [("diplome", "Hamza IDRISSI", "haute"), ("diplome", "Youssef ALAMI", "moyenne"),
     ("cv", "Hamza IDRISSI", "moyenne")],
)  # fmt: skip
def test_ca25_titulaire_different(ref, type_piece, titulaire, gravite):
    p = ref.a3.pieces.get(type=type_piece)
    with simuler(extraction(p, titulaire=titulaire, confiance=0.9)):
        detecter_tout()
    a = une(ref.a3, type="incoherence_nom")
    assert (a.gravite, a.piece_id) == (gravite, p.pk)
    assert a.details["extraction_id"] == 9000 + p.pk
    assert a.details["modele"] == "modele-fictif"
    assert a.details["prompt_version"] == "extraction_diplome.v1"
    texte = a.description + json.dumps(a.details) + a.cle
    for mot in ("Hamza", "IDRISSI", "ALAMI", "Youssef"):
        assert mot.lower() not in texte.lower()


def test_ca26_confiance_insuffisante(ref):
    with simuler(extraction(piece(ref.a3, "diplome"), titulaire="Hamza IDRISSI", confiance=0.6)):
        detecter_tout()
    assert not Anomalie.objects.filter(type="incoherence_nom")


def dip(**champs):
    return DiplomeExtrait(**{k: ChampExtrait(v, 0.95, f"{k} : {v}") for k, v in champs.items()})


def test_ca27_niveau_lu_inferieur(ref):
    with simuler(extraction(piece(ref.a7, "diplome"), diplome=dip(niveau="Bac+3"))):
        detecter_tout()
    a = une(ref.a7, type="ecart_declaration")
    assert (a.code, a.gravite) == ("niveau", "haute")
    assert a.details["valeur_lue"] == "Bac+3" and a.details["champ"] == "diplome.niveau"
    assert "extrait" not in a.details  # relu à l'affichage, jamais stocké

    p5 = PosteConcours.objects.create(concours=ref.c2, intitule="P5", niveau_etudes_min=3)
    c = candidature(Candidat.objects.create(nom="Niveau", prenom="Quatre"), p5, ["cv", "diplome"])
    with simuler(extraction(piece(c, "diplome"), diplome=dip(niveau="Bac+4"))):
        detecter(c)
    assert une(c, type="ecart_declaration").gravite == "moyenne"


@pytest.mark.parametrize(
    ("champs", "attendu"),
    [({"specialite": "Génie mécanique"}, ("specialite", "moyenne")),
     ({"specialite": "génie civil"}, None),
     ({"annee_obtention": 2019}, ("annee_obtention", "info"))],
)  # fmt: skip
def test_ca28_specialite_et_annee(ref, champs, attendu):
    with simuler(extraction(piece(ref.a1, "diplome"), diplome=dip(**champs))):
        detecter_tout()
    found = anomalies(ref.a1, type="ecart_declaration")
    assert [(a.code, a.gravite) for a in found] == ([attendu] if attendu else [])


@pytest.mark.parametrize(
    ("debut_atteste", "employeur", "attendu"),
    [("2021-01-01", "SOCIETE FICTIVE EAU", "haute"),
     ("2019-01-21", "SOCIETE FICTIVE EAU", None),
     ("2021-01-01", "Autre employeur fictif", None)],
)  # fmt: skip
def test_ca29_periode_attestee(ref, debut_atteste, employeur, attendu):
    p6 = PosteConcours.objects.create(
        concours=ref.c2,
        intitule="P6",
        experience_min_annees=Decimal("4"),
        date_limite=date(2026, 10, 31),
    )
    c = candidature(
        Candidat.objects.create(nom="Periode", prenom="Test"),
        p6,
        ["cv", "diplome", "attestation_travail"],
        declare(
            experiences=[
                {"debut": "2019-01-01", "fin": "2023-12-31", "employeur": "Société Fictive Eau"}
            ]
        ),
    )
    periode = ChampExtrait(
        {"employeur": employeur, "debut": debut_atteste, "fin": "2023-12-31"}, 0.9, "atteste que"
    )
    with simuler(extraction(piece(c, "attestation_travail"), periodes=[periode])):
        detecter(c)
    found = anomalies(c, type="ecart_declaration")
    assert [a.gravite for a in found] == ([attendu] if attendu else [])
    if attendu:
        assert found[0].code == "periode"


def test_ca30_pieces_non_lues(ref):
    """KAN-41 branchée, aucune pièce lue : contrôles d'extraction « non exécutés »."""
    assert ext.KAN41_DISPONIBLE is True
    assert ext.extractions_candidature(ref.a1) == []
    rapport = detection.detecter_anomalies(
        Candidature.objects.values_list("pk", flat=True), declencheur="commande"
    )
    assert not rapport.erreurs
    assert not Anomalie.objects.filter(type__in=["incoherence_nom", "ecart_declaration"])
    assert rapport.non_executes["incoherence_nom"] == rapport.examinees == 10
    assert rapport.non_executes["ecart_declaration"] == 10


# --------------------------------------------------------------------------------------
# Idempotence et cycle de vie (CA31 à CA37)
# --------------------------------------------------------------------------------------


def _ecritures_anomalies():
    return JournalAudit.objects.filter(
        action__in=[AuditAction.CREATE, AuditAction.UPDATE], object_repr__startswith="Anomalie #"
    ).count()


def test_ca31_relance_sans_changement(ref):
    detecter_tout()
    avant = list(Anomalie.objects.order_by("id").values())
    ecritures = _ecritures_anomalies()
    executions = JournalAudit.objects.filter(action=AuditAction.DETECTION).count()
    detecter_tout()
    assert list(Anomalie.objects.order_by("id").values()) == avant
    assert _ecritures_anomalies() == ecritures
    assert JournalAudit.objects.filter(action=AuditAction.DETECTION).count() == executions + 1


@pytest.mark.django_db(transaction=True)
def test_ca32_executions_simultanees():
    org = Organisation.objects.create(nom="Org", type="public")
    concours = Concours.objects.create(organisation=org, intitule="C")
    p1 = PosteConcours.objects.create(concours=concours, intitule="P1")
    p2 = PosteConcours.objects.create(concours=concours, intitule="P2")
    k1 = Candidat.objects.create(nom="Un", prenom="Test", email="meme@example.org")
    k2 = Candidat.objects.create(nom="Deux", prenom="Test", email="meme@example.org")
    a1 = candidature(k1, p1, [])
    candidature(k2, p2, [])
    barriere = threading.Barrier(2)
    erreurs = []

    def run():
        try:
            barriere.wait()
            detection.detecter_anomalies([a1.pk], declencheur="manuel")
        except Exception as exc:  # noqa: BLE001
            erreurs.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not erreurs
    cles = list(Anomalie.objects.filter(candidature=a1).values_list("cle", flat=True))
    assert cles and len(cles) == len(set(cles))
    rapports = JournalAudit.objects.filter(action=AuditAction.DETECTION)
    assert rapports.count() == 2 and not any(r.metadata["erreurs"] for r in rapports)


def test_ca33_cause_disparue_puis_marque_retiree(client, direction_user, ref):
    c = candidature(Candidat.objects.create(nom="Sans", prenom="Diplome"), ref.p2, ["cv"])
    detecter(c)
    a = une(c, type="piece_manquante")
    Piece.objects.create(
        candidature=c, type="diplome", nom_fichier="d.pdf", storage_key="k", taille=10
    )
    detecter(c)
    a.refresh_from_db()
    assert a.resolue is False and a.cause_disparue_le is not None
    maj = JournalAudit.objects.get(action=AuditAction.UPDATE, metadata__operation="cause_disparue")
    assert maj.metadata["candidature_id"] == c.pk and maj.before == {"cause_disparue_le": None}
    client.force_login(direction_user)
    html = sans_isolants(
        client.get(reverse("recruitment:candidature_detail", args=[c.pk])).content.decode()
    )
    assert f"Cause disparue le {timezone.localdate():%d/%m/%Y} — à confirmer" in html
    c.pieces.filter(type="diplome").delete()
    detecter(c)
    a.refresh_from_db()
    assert a.cause_disparue_le is None and len(anomalies(c, type="piece_manquante")) == 1
    assert JournalAudit.objects.filter(metadata__operation="marque_retiree").count() == 1


def test_ca34_resolue_faux_positif_respectee(ref, direction_user):
    detecter_tout()
    a = une(ref.a3, type="doublon_candidat")
    resolution.resoudre(
        a.pk, direction_user, "faux_positif", "Deux personnes distinctes vérifiées."
    )
    a.refresh_from_db()
    avant = Anomalie.objects.filter(pk=a.pk).values().get()
    detecter_tout()
    assert Anomalie.objects.filter(pk=a.pk).values().get() == avant
    assert len(anomalies(ref.a3, type="doublon_candidat")) == 1


def test_ca35_anomalies_sans_cle_intactes(ref):
    fixture = Anomalie.objects.create(
        candidature=ref.a1, type="piece_manquante", gravite="haute", description="Fictive"
    )
    empreinte = Anomalie.objects.create(
        candidature=ref.a1,
        piece=piece(ref.a1, "cv"),
        type="empreinte_differente",
        gravite="haute",
        description="Empreinte",
    )
    avant = list(Anomalie.objects.filter(pk__in=[fixture.pk, empreinte.pk]).values())
    detecter_tout()
    detecter_tout()
    assert list(Anomalie.objects.filter(pk__in=[fixture.pk, empreinte.pk]).values()) == avant


def test_ca36_extraction_peu_fiable_puis_piece_supprimee(ref):
    p = piece(ref.a7, "diplome")
    with simuler(extraction(p, diplome=dip(niveau="Bac+3"))):
        detecter(ref.a7)
    a = une(ref.a7, type="ecart_declaration")
    peu_fiable = DiplomeExtrait(niveau=ChampExtrait("Bac+5", 0.5, ""))
    with simuler(extraction(p, diplome=peu_fiable)):
        detecter(ref.a7)
    a.refresh_from_db()
    assert a.cause_disparue_le is None
    detecter(ref.a7)  # aucune extraction : contrôle non exécuté
    a.refresh_from_db()
    assert a.cause_disparue_le is None
    p.delete()
    detecter(ref.a7)
    a.refresh_from_db()
    assert a.cause_disparue_le is not None and a.resolue is False


def test_ca37_cause_disparue_compte_dans_l_avertissement(ref, direction_user):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    Anomalie.objects.filter(candidature=ref.a1).exclude(pk=a.pk).delete()
    Anomalie.objects.filter(pk=a.pk).update(cause_disparue_le=timezone.now())
    with pytest.raises(decisions.ConfirmationRequise) as exc:
        record_decision(ref.a1, direction_user, "convoquee", "Convocation à l'oral fictive.")
    assert decisions.AVERTISSEMENT_ANOMALIE in exc.value.avertissements


# --------------------------------------------------------------------------------------
# Absence d'effet sur les décisions (CA38, CA39)
# --------------------------------------------------------------------------------------


def test_ca38_aucun_effet_sur_statut_decision_verdict_score(ref, direction_user):
    Decision.objects.create(
        candidature=ref.a3, auteur=direction_user, decision="rejetee", motif="Motif fictif"
    )
    Candidature.objects.filter(pk=ref.a3.pk).update(statut="rejetee")
    VerificationEligibilite.objects.create(
        candidature=ref.a1, resultat="eligible", moteur_version="t"
    )

    def etat():
        return (
            list(Candidature.objects.order_by("pk").values_list("pk", "statut", "updated_at")),
            list(Decision.objects.values()),
            list(VerificationEligibilite.objects.values()),
            Score.objects.count(),
        )

    avant = etat()
    detecter_tout()
    assert Anomalie.objects.exists()
    assert etat() == avant


def test_ca39_concours_termine(ref):
    c = candidature(
        Candidat.objects.create(nom="Termine", prenom="Test"), ref.p4, ["cv"], statut="retenue"
    )
    detecter_tout()
    assert une(c, type="piece_manquante").code == "diplome"
    c.refresh_from_db()
    assert c.statut == "retenue"


# --------------------------------------------------------------------------------------
# Déclenchement (CA40 à CA43)
# --------------------------------------------------------------------------------------


def test_ca40_apres_synchronisation(django_capture_on_commit_callbacks):
    from integrations.site_source.fixture_source import FixtureSource
    from integrations.site_source.sync import sync_from_source

    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        report = sync_from_source(FixtureSource(seed=1234), compute_hashes=False)
    assert len(callbacks) == 1
    assert report.detection["detection"] == "lancee"
    assert report.detection["rapport"]["creees_total"] > 0
    assert (
        Anomalie.objects.filter(type__in=["plusieurs_postes_concours", "doublon_candidat"]).count()
        >= 4
    )
    # KAN-46, règle 50 : un dossier unique, non encore lu par l'IA → contrôle non exécuté,
    # aucune piece_manquante sur les candidatures de concours.
    concours = Candidature.objects.filter(type="concours", pieces__type="dossier")
    assert concours.exists()
    assert not Anomalie.objects.filter(candidature__in=concours, type="piece_manquante")
    assert report.detection["rapport"]["non_executes"]["pieces_obligatoires"] > 0
    sync = JournalAudit.objects.get(action=AuditAction.SYNC)
    assert sync.metadata["detection"] == "programmee"
    entree = JournalAudit.objects.get(action=AuditAction.DETECTION)
    assert entree.metadata["declencheur"] == "sync"
    assert entree.metadata["run_id"] == sync.metadata["detection_run_id"]


def test_ca40_broker_indisponible(django_capture_on_commit_callbacks):
    from kombu.exceptions import OperationalError

    from apps.evaluation.tasks import detecter_anomalies_task
    from integrations.site_source.fixture_source import FixtureSource
    from integrations.site_source.sync import sync_from_source

    with (
        mock.patch.object(
            detecter_anomalies_task, "apply_async", side_effect=OperationalError("x")
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        report = sync_from_source(FixtureSource(seed=1234), compute_hashes=False)
    assert report.created["Candidature"] > 0
    assert report.detection["detection"] == "non_lancee"
    assert not Anomalie.objects.exists()
    assert JournalAudit.objects.filter(
        action=AuditAction.SYNC, metadata__detection="non_lancee"
    ).exists()


def test_ca41_synchronisation_annulee(django_capture_on_commit_callbacks):
    from integrations.site_source.fixture_source import FixtureSource
    from integrations.site_source.sync import SyncError, sync_from_source

    class Cassee(FixtureSource):
        def list_pieces(self, since=None):
            raise SyncError("source fictive inutilisable")

    with (
        mock.patch("apps.evaluation.anomalies.declencheurs.mettre_en_file") as mise_en_file,
        django_capture_on_commit_callbacks(execute=True) as callbacks,
        pytest.raises(SyncError),
    ):
        sync_from_source(Cassee(seed=1234), compute_hashes=False)
    assert callbacks == [] and not mise_en_file.called


def relancer(client, user, c, **extra):
    client.force_login(user)
    return client.post(reverse("recruitment:anomalies_detecter", args=[c.pk]), **extra)


def test_ca42_relance_manuelle(client, direction_user, ref):
    response = relancer(client, direction_user, ref.a1, **HX)
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="anomalies"' in html and "<html" not in html
    assert "plusieurs" not in html or "Plusieurs candidatures dans un même concours" in html
    ref.a1.refresh_from_db()
    assert ref.a1.anomalies_verifiees_le is not None
    assert une(ref.a2, type="plusieurs_postes_concours").candidature_liee_id == ref.a1.pk
    entree = JournalAudit.objects.get(action=AuditAction.DETECTION)
    assert entree.actor == direction_user
    assert entree.object_id == str(ref.a1.pk) and entree.content_type.model == "candidature"
    assert entree.metadata["declencheur"] == "manuel"
    complet = relancer(client, direction_user, ref.a1)
    assert complet.status_code == 200 and "<html" in complet.content.decode()


def test_ca43_apres_extraction(ref, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        ext.signaler_extraction_terminee(piece(ref.a3, "diplome"))
    entree = JournalAudit.objects.get(action=AuditAction.DETECTION)
    assert entree.metadata["declencheur"] == "extraction" and entree.metadata["examinees"] == 1
    ref.a3.refresh_from_db()
    assert ref.a3.anomalies_verifiees_le is not None


# --------------------------------------------------------------------------------------
# Résolution humaine (CA44 à CA49)
# --------------------------------------------------------------------------------------


def url_op(c, a, op="resoudre"):
    return reverse(f"recruitment:anomalie_{op}", args=[c.pk, a.pk])


def test_ca44_resolution(client, direction_user, ref):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    client.force_login(direction_user)
    response = client.post(url_op(ref.a1, a), {"issue": "confirmee", "motif": MOTIF}, **HX)
    assert response.status_code == 200
    a.refresh_from_db()
    assert a.resolue and a.resolue_par == direction_user and a.resolue_le
    assert (a.issue_resolution, a.motif_resolution) == ("confirmee", MOTIF)
    entree = JournalAudit.objects.get(metadata__operation="resolution")
    assert entree.action == AuditAction.UPDATE and entree.metadata["motif"] == MOTIF
    assert entree.before == {"resolue": False, "issue_resolution": ""}
    assert entree.after == {"resolue": True, "issue_resolution": "confirmee"}
    assert entree.metadata["candidature_id"] == ref.a1.pk
    assert une(ref.a2, type="plusieurs_postes_concours").resolue is False
    html = client.get(reverse("recruitment:candidature_detail", args=[ref.a1.pk])).content.decode()
    assert "Anomalie correspondante sur la candidature liée : non résolue" in html


@pytest.mark.parametrize(
    "data",
    [{"issue": "confirmee", "motif": "  court   "}, {"issue": "confirmee", "motif": "x" * 2001},
     {"issue": "", "motif": MOTIF}],
)  # fmt: skip
def test_ca45_saisie_invalide(client, direction_user, ref, data):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    client.force_login(direction_user)
    ecritures = JournalAudit.objects.exclude(action=AuditAction.VIEW).count()
    response = client.post(url_op(ref.a1, a), data, **HX)
    assert response.status_code == 400
    html = response.content.decode()
    assert "data-anomalie-erreur" in html
    if data["motif"].strip() and len(data["motif"]) < 100:
        assert data["motif"] in html
    a.refresh_from_db()
    assert not a.resolue
    assert JournalAudit.objects.exclude(action=AuditAction.VIEW).count() == ecritures


def test_ca45_issue_cause_disparue_non_marquee(client, direction_user, ref):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    client.force_login(direction_user)
    response = client.post(url_op(ref.a1, a), {"issue": "cause_disparue", "motif": MOTIF})
    assert response.status_code == 400
    a.refresh_from_db()
    assert not a.resolue
    Anomalie.objects.filter(pk=a.pk).update(cause_disparue_le=timezone.now())
    assert (
        client.post(url_op(ref.a1, a), {"issue": "cause_disparue", "motif": MOTIF}).status_code
        == 302
    )


def test_ca46_deja_resolue(client, direction_user, admin_user, ref):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    resolution.resoudre(a.pk, admin_user, "faux_positif", "Première résolution fictive.")
    client.force_login(direction_user)
    response = client.post(url_op(ref.a1, a), {"issue": "confirmee", "motif": MOTIF}, **HX)
    assert response.status_code == 409
    assert (
        "Cette anomalie a déjà été résolue. La fiche a été actualisée." in response.content.decode()
    )
    a.refresh_from_db()
    assert (a.resolue_par, a.issue_resolution) == (admin_user, "faux_positif")


def test_ca47_reouverture(client, admin_user, ref):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    resolution.resoudre(a.pk, admin_user, "faux_positif", "Résolution fictive initiale.")
    client.force_login(admin_user)
    response = client.post(
        url_op(ref.a1, a, "rouvrir"), {"motif": "Nouvel élément reçu du client."}
    )
    assert response.status_code == 302
    a.refresh_from_db()
    assert not a.resolue and a.resolue_par is None and a.resolue_le is None
    assert a.issue_resolution == "" and a.motif_resolution == ""
    entree = JournalAudit.objects.get(metadata__operation="reouverture")
    assert entree.before["issue_resolution"] == "faux_positif" and entree.after["resolue"] is False


def test_ca48_resolution_sans_effet_puis_plus_d_avertissement(ref, direction_user):
    detecter_tout()
    Anomalie.objects.filter(candidature=ref.a1).exclude(type="plusieurs_postes_concours").delete()
    a = une(ref.a1, type="plusieurs_postes_concours")
    statut = Candidature.objects.get(pk=ref.a1.pk).statut
    resolution.resoudre(a.pk, direction_user, "confirmee", MOTIF)
    assert Candidature.objects.get(pk=ref.a1.pk).statut == statut
    assert not Decision.objects.filter(candidature=ref.a1).exists()
    record_decision(ref.a1, direction_user, "convoquee", "Convocation à l'oral fictive.")
    assert Candidature.objects.get(pk=ref.a1.pk).statut == "convoquee"


def test_ca49_anomalie_hors_candidature(client, direction_user, ref):
    detecter_tout()
    a2 = une(ref.a2, type="plusieurs_postes_concours")
    client.force_login(direction_user)
    response = client.post(url_op(ref.a1, a2), {"issue": "confirmee", "motif": MOTIF})
    assert response.status_code == 404
    a2.refresh_from_db()
    assert not a2.resolue
    entree = JournalAudit.objects.get(metadata__refus="anomalie_hors_candidature")
    assert entree.action == AuditAction.UPDATE and entree.metadata["candidature_id"] == ref.a1.pk


# --------------------------------------------------------------------------------------
# Accès et sécurité (CA50 à CA52)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.CONSULTANT, Role.CLIENT])
@pytest.mark.parametrize("htmx", [False, True])
def test_ca50_roles_refuses(client, ref, role, htmx):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    resolue = une(ref.a2, type="plusieurs_postes_concours")
    Anomalie.objects.filter(pk=resolue.pk).update(resolue=True)
    user = make_user(f"{role}-{int(htmx)}@example.org", role)
    client.force_login(user)
    extra = HX if htmx else {}
    avant = list(Anomalie.objects.order_by("id").values())
    for url, c in (
        (reverse("recruitment:anomalies_detecter", args=[ref.a1.pk]), ref.a1),
        (url_op(ref.a1, a), ref.a1),
        (url_op(ref.a2, resolue, "rouvrir"), ref.a2),
    ):
        response = client.post(url, {"issue": "confirmee", "motif": MOTIF}, **extra)
        assert response.status_code == 403
        entree = JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED).latest("id")
        assert entree.metadata["candidature_id"] == c.pk and entree.metadata["chemin"] == url
    assert list(Anomalie.objects.order_by("id").values()) == avant
    assert JournalAudit.objects.filter(action=AuditAction.DETECTION).count() == 1


def test_ca51_connexion_totp_csrf_methode(client, ref, direction_user, user_without_mfa):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    urls = [
        reverse("recruitment:anomalies_detecter", args=[ref.a1.pk]),
        url_op(ref.a1, a),
        url_op(ref.a1, a, "rouvrir"),
    ]
    for url in urls:
        response = client.post(url, {"issue": "confirmee", "motif": MOTIF})
        assert response.status_code == 302 and "/accounts/login/" in response["Location"]
    client.force_login(user_without_mfa)
    for url in urls:
        response = client.post(url, {"issue": "confirmee", "motif": MOTIF})
        assert response.status_code == 302 and reverse("mfa_activate_totp") in response["Location"]
    csrf = Client(enforce_csrf_checks=True)
    csrf.force_login(direction_user)
    for url in urls:
        assert csrf.post(url, {"issue": "confirmee", "motif": MOTIF}).status_code == 403
    client.force_login(direction_user)
    for url in urls:
        assert client.get(url).status_code == 405
    a.refresh_from_db()
    assert not a.resolue


def test_ca52_admin_lecture_seule(client, admin_user, ref):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    client.force_login(admin_user)
    url = reverse("admin:evaluation_anomalie_change", args=[a.pk])
    html = client.get(url).content.decode()
    assert 'name="resolue"' not in html and 'name="description"' not in html
    assert "deletelink" not in html
    assert client.get(reverse("admin:evaluation_anomalie_add")).status_code == 403
    assert client.post(url, {"resolue": "on", "description": "x"}).status_code == 403
    assert (
        client.post(
            reverse("admin:evaluation_anomalie_delete", args=[a.pk]), {"post": "yes"}
        ).status_code
        == 403
    )
    a.refresh_from_db()
    assert not a.resolue


# --------------------------------------------------------------------------------------
# Audit et données personnelles (CA53, CA54)
# --------------------------------------------------------------------------------------


def test_ca53_journal_sans_donnee_personnelle(ref):
    detecter_tout()
    for a in Anomalie.objects.all():
        entrees = JournalAudit.objects.filter(action=AuditAction.CREATE, object_id=str(a.pk))
        assert entrees.count() == 1
        e = entrees.get()
        assert e.actor_repr == "système (détection d'anomalies)" and e.actor is None
        assert e.object_repr == f"Anomalie #{a.pk} (Candidature #{a.candidature_id})"
        assert e.after == {"type": a.type, "code": a.code, "gravite": a.gravite}
        for cle in (
            "candidature_id",
            "candidature_liee_id",
            "run_id",
            "declencheur",
            "detecteur_version",
        ):
            assert cle in e.metadata
        assert e.metadata["candidature_liee_id"] == a.candidature_liee_id
    run = JournalAudit.objects.get(action=AuditAction.DETECTION)
    assert run.metadata["creees"]["plusieurs_postes_concours"] == {"haute": 2}
    assert run.metadata["creees_total"] == Anomalie.objects.count()
    serialise = json.dumps(
        list(
            JournalAudit.objects.values("actor_repr", "object_repr", "before", "after", "metadata")
        ),
        ensure_ascii=False,
        default=str,
    )
    assert_sans_identification(serialise, ref)


def test_ca54_historique_du_dossier(ref, direction_user):
    c = candidature(Candidat.objects.create(nom="Hist", prenom="Test"), ref.p2, ["cv"])
    detecter(c)
    a = une(c, type="piece_manquante")
    Piece.objects.create(candidature=c, type="diplome", nom_fichier="d.pdf", storage_key="k")
    detecter(c)
    resolution.resoudre(a.pk, direction_user, "cause_disparue", "Diplôme reçu et vérifié.")
    ops = set(
        JournalAudit.objects.filter(metadata__candidature_id=c.pk).values_list(
            "action", "metadata__operation"
        )
    )
    assert {("create", None), ("update", "cause_disparue"), ("update", "resolution")} <= ops


# --------------------------------------------------------------------------------------
# Interface (CA55 à CA57)
# --------------------------------------------------------------------------------------


def fiche(client, user, c, **extra):
    client.force_login(user)
    response = client.get(reverse("recruitment:candidature_detail", args=[c.pk]), **extra)
    assert response.status_code == 200
    return response.content.decode()


def test_ca55_libelles_sources_et_date(client, direction_user, ref):
    assert "Détection non encore effectuée" in fiche(client, direction_user, ref.a1)
    detecter_tout()
    html = fiche(client, direction_user, ref.a1)
    assert "Détection effectuée le" in html
    assert "Autre compte candidat dans le même concours" in html
    assert "Compte rapproché par : téléphone, identité" in html
    assert "Expérience antérieure au diplôme" in html and "Données déclarées" in html
    html3 = fiche(client, direction_user, ref.a3)
    assert "Pièce obligatoire manquante — Diplôme" in html3
    assert f"Pièce : Diplôme (diplome_{ref.a3.pk}.pdf)" in html3


def test_ca55_source_extraction(client, direction_user, ref):
    with simuler(extraction(piece(ref.a7, "diplome"), diplome=dip(niveau="Bac+3"))):
        detecter(ref.a7)
        html = fiche(client, direction_user, ref.a7)
    assert "Extraction du 02/11/2026, modèle modele-fictif, prompt extraction_diplome.v1" in html
    assert "niveau : Bac+3" in html
    # Extraction remplacée ou indisponible : l'extrait n'est plus affiché (jamais stocké).
    assert "niveau : Bac+3" not in fiche(client, direction_user, ref.a7)


FORM = re.compile(r"<form[^>]*data-anomalie-form.*?</form>", re.S)


def test_ca56_accessibilite_charte_rtl(client, direction_user, ref):
    detecter_tout()
    a = une(ref.a2, type="plusieurs_postes_concours")
    resolution.resoudre(a.pk, direction_user, "confirmee", MOTIF)
    for c in (ref.a1, ref.a2):
        html = fiche(client, direction_user, c)
        bloc = html.split('id="anomalies"')[1].split("</section>")[0]
        formulaires = FORM.findall(bloc)
        assert formulaires
        for f in formulaires:
            assert f.count("btn-primary") == 1
            assert "data-compteur-cible" in f
            if 'data-anomalie-form="resolution"' in f:
                assert "<fieldset" in f and "<legend" in f
        assert (
            "style=" not in bloc
            and "<script" not in bloc
            and " on" not in re.sub(r'"[^"]*"', "", bloc)
        )
        assert not re.search(
            r'class="[^"]*\b(ml-|mr-|pl-|pr-|left-|right-|text-left|text-right)', bloc
        )
    client.cookies.load({"django_language": "ar"})
    html = fiche(client, direction_user, ref.a1, HTTP_ACCEPT_LANGUAGE="ar")
    assert re.search(r'<html[^>]*dir="rtl"', html)


def test_ca57_motif_echappe(client, direction_user, ref):
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    resolution.resoudre(a.pk, direction_user, "confirmee", "<script>alert(1)</script> motif fictif")
    html = fiche(client, direction_user, ref.a1)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


# --------------------------------------------------------------------------------------
# Performance (CA58, CA60)
# --------------------------------------------------------------------------------------


def _volume(n: int, debut: int) -> list[int]:
    org = Organisation.objects.create(nom=f"Org {debut}", type="public")
    concours = Concours.objects.create(organisation=org, intitule=f"Volume {debut}")
    postes = [PosteConcours.objects.create(concours=concours, intitule=f"P{i}") for i in range(3)]
    candidats = Candidat.objects.bulk_create(
        [
            Candidat(
                nom=f"Vol{debut + i}",
                prenom="Test",
                email_normalise=f"v{(debut + i) // 2}@example.org",  # doublons par paires
                telephone_normalise=f"2126{debut + i:08d}",
            )
            for i in range(n)
        ]
    )
    cands = Candidature.objects.bulk_create(
        [
            Candidature(
                candidat=k,
                poste_concours=postes[i % 3],
                concours=concours,
                date_candidature=DATE_CAND,
                donnees_declarees=declare(
                    experiences=[{"debut": "2020-05-01", "fin": "2019-01-01"}]
                ),
            )
            for i, k in enumerate(candidats)
        ]
    )
    Piece.objects.bulk_create(
        [
            Piece(
                candidature=c,
                type="cv",
                nom_fichier="cv.pdf",
                storage_key="k",
                sha256=f"{(debut + i) // 2:064x}",
                taille=10,
            )
            for i, c in enumerate(cands)
        ]
    )
    return [c.pk for c in cands]


@override_settings(DETECTION_LOT_TAILLE=500)
def test_ca58_requetes_par_lot_constantes(db):
    def requetes(ids):
        with CaptureQueriesContext(connection) as ctx:
            rapport = detection.detecter_anomalies(ids, declencheur="commande", etendre=False)
        assert not rapport.erreurs and rapport.total_creees > 0
        return len(ctx.captured_queries)

    petit = requetes(_volume(100, 0))
    grand = requetes(_volume(2000, 100000))
    lots = 4
    # Une entrée d'audit d'exécution par appel (constante), le reste par lot.
    assert abs((grand - 1) / lots - (petit - 1)) <= 3, (petit, grand)


def test_ca60_erreur_sur_un_lot(ref):
    original = detection._traiter_lot
    cible = ref.a3.pk

    def traiter(ids, ctx):
        if cible in ids:
            raise RuntimeError("panne simulée")
        return original(ids, ctx)

    ids = sorted(Candidature.objects.values_list("pk", flat=True))
    with (
        override_settings(DETECTION_LOT_TAILLE=2),
        mock.patch.object(detection, "_traiter_lot", traiter),
    ):
        rapport = detection.detecter_anomalies(ids, declencheur="commande", etendre=False)
    en_erreur = next(ids[i : i + 2] for i in range(0, len(ids), 2) if cible in ids[i : i + 2])
    assert rapport.erreurs == en_erreur
    assert rapport.examinees == len(ids) - len(en_erreur)
    assert not Anomalie.objects.filter(candidature_id__in=en_erreur).exists()
    assert Anomalie.objects.filter(candidature=ref.a1).exists()
    entree = JournalAudit.objects.get(action=AuditAction.DETECTION)
    assert entree.metadata["erreurs_ids"] == en_erreur


# --------------------------------------------------------------------------------------
# Correctifs de revue (Codex, relecture conformité)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("annee", [10000, 0, -5, 1899, 2101, "10000", "0000"])
def test_annee_hors_bornes_illisible(ref, annee):
    """Une année d'obtention hors bornes est illisible : aucune ``date`` construite, aucune
    erreur ; le contrôle « expérience antérieure au diplôme » est « non exécuté »."""
    c = candidature(
        Candidat.objects.create(nom="Annee", prenom="Bornes"),
        ref.p1,
        ["cv", "diplome"],
        declare(
            [{"intitule": "Master", "niveau": "Bac+5", "annee_obtention": annee}],
            [{"debut": "2015-01-01", "fin": "2020-12-31", "employeur": "A"}],
        ),
    )
    rapport = detecter(c, ref.a1)
    assert rapport.erreurs == []
    assert rapport.examinees == 2
    assert rapport.non_executes["experience_avant_diplome"] == 1
    assert anomalies(c, type="incoherence_dates") == []
    assert Candidature.objects.get(pk=c.pk).anomalies_verifiees_le is not None


def test_candidature_malformee_isolee_dans_son_lot(ref, caplog):
    """Une candidature dont un contrôle lève une erreur est comptée en erreur seule : les
    autres candidatures du même lot sont traitées ; le journal applicatif ne contient que le
    type d'erreur et l'identifiant."""
    from apps.evaluation.anomalies import regles

    original = regles.controle_dates
    cible = ref.a3.pk

    def controle(c):
        if c.pk == cible:
            raise ValueError("donnée du dossier : EL AMRANI 1990-04-12")
        return original(c)

    with mock.patch.object(detection, "controle_dates", controle), caplog.at_level("ERROR"):
        rapport = detecter(ref.a1, ref.a3, ref.a9, etendre=False)
    assert rapport.erreurs == [cible]
    assert rapport.examinees == 2
    assert anomalies(ref.a1) and anomalies(ref.a9)
    assert anomalies(ref.a3) == []
    assert Candidature.objects.get(pk=cible).anomalies_verifiees_le is None
    messages = [r.getMessage() for r in caplog.records]
    assert any(f"candidature {cible} (ValueError)" in m for m in messages)
    assert all("AMRANI" not in m and "1990" not in m for m in messages)
    assert all(r.exc_info is None for r in caplog.records)


def test_echec_de_lot_journal_sans_message(ref, caplog):
    def traiter(ids, ctx):
        raise RuntimeError("secret EL AMRANI")

    with mock.patch.object(detection, "_traiter_lot", traiter), caplog.at_level("ERROR"):
        rapport = detecter(ref.a1)
    assert rapport.erreurs == [ref.a1.pk]
    (record,) = [r for r in caplog.records if r.name == detection.logger.name]
    assert "RuntimeError" in record.getMessage()
    assert "AMRANI" not in record.getMessage() and record.exc_info is None


def test_identite_nom_vide_ignoree(ref):
    """Une clé d'identité sans nom (« |AAAA-MM-JJ ») ne rapproche pas deux comptes."""
    x = Candidat.objects.create(nom="", prenom="", date_naissance=date(1979, 9, 9))
    y = Candidat.objects.create(nom=" ", prenom="-", date_naissance=date(1979, 9, 9))
    assert x.cle_identite.startswith("|") and y.cle_identite.startswith("|")
    cx = candidature(x, ref.p3, ["cv", "diplome"])
    cy = candidature(y, ref.p3, ["cv", "diplome"])
    detecter(cx, cy)
    assert doublons(cx) == [] and doublons(cy) == []


def test_extrait_cite_non_stocke_et_nom_masque(client, direction_user, ref):
    """L'extrait cité peut contenir le nom du candidat : il n'est jamais stocké dans
    ``details`` (seulement extraction_id, champ et référence) et, relu à l'affichage depuis
    l'extraction, le nom du candidat est masqué."""
    p = piece(ref.a7, "diplome")
    champ = ChampExtrait(
        "Bac+3", 0.95, "Nous attestons que Mme Nora ZIANI a obtenu la Licence (Bac+3)", "p1:s2"
    )
    with simuler(extraction(p, diplome=DiplomeExtrait(niveau=champ))):
        detecter(ref.a7)
        a = une(ref.a7, type="ecart_declaration")
        brut = json.dumps(a.details, ensure_ascii=False)
        assert "Nora" not in brut and "ZIANI" not in brut and "attestons" not in brut
        assert a.details["extraction_id"] == 9000 + p.pk
        assert (a.details["champ"], a.details["reference"]) == ("diplome.niveau", "p1:s2")
        html = fiche(client, direction_user, ref.a7)
    bloc = html.split('id="anomalies"')[1].split("</section>")[0]
    (citation,) = re.findall(r"<blockquote[^>]*data-extrait>(.*?)</blockquote>", bloc, re.S)
    assert citation == "Nous attestons que Mme ••• ••• a obtenu la Licence (Bac+3)"


def test_extrait_cite_periode_relu(ref):
    """Le chemin d'un champ de période désigne la période d'origine de l'extraction."""
    autre = ChampExtrait({"employeur": "Sans lien", "debut": "2010-01-01"}, 0.9, "autre")
    utile = ChampExtrait(
        {"employeur": "Société Fictive Eau", "debut": "2021-01-01", "fin": "2023-12-31"},
        0.9,
        "atteste que M. Periode Test",
    )
    p6 = PosteConcours.objects.create(concours=ref.c2, intitule="P6")
    c = candidature(
        Candidat.objects.create(nom="Periode", prenom="Test"),
        p6,
        ["cv", "diplome", "attestation_travail"],
        declare(experiences=[{"debut": "2019-01-01", "fin": "2023-12-31",
                              "employeur": "Société Fictive Eau"}]),
    )  # fmt: skip
    px = extraction(piece(c, "attestation_travail"), periodes=[autre, utile])
    with simuler(px):
        detecter(c)
    a = une(c, type="ecart_declaration")
    assert a.details["champ"] == "periodes.1" and "extrait" not in a.details
    assert ext.extrait_cite([px], a.details["extraction_id"], "periodes.1") == utile.extrait
    assert ext.extrait_cite([px], 1, "periodes.1") is None
    assert ext.extrait_cite([px], px.extraction_id, "periodes.9") is None
    assert ext.extrait_cite([px], px.extraction_id, "titulaire") is None


def test_verrou_avant_lecture_des_donnees(ref):
    """Le verrou consultatif est pris avant de lire les données du lot (pas de faux « cause
    disparue » d'une anomalie créée par une exécution concurrente)."""
    ordre = []
    verrou, charger = detection._verrouiller, detection._charger

    def v(ids):
        ordre.append(("verrou", tuple(ids)))
        return verrou(ids)

    def ch(ids):
        ordre.append(("lecture", tuple(ids)))
        return charger(ids)

    with (
        mock.patch.object(detection, "_verrouiller", v),
        mock.patch.object(detection, "_charger", ch),
    ):
        detecter(ref.a1)
    assert ordre[0] == ("verrou", (ref.a1.pk,))
    assert ordre[1] == ("lecture", (ref.a1.pk,))
    # Candidatures liées (symétrie) : verrouillées avant d'être relues.
    assert [o[0] for o in ordre[2:]] == ["verrou", "lecture"]
    assert ordre[2][1] == ordre[3][1] and ref.a2.pk in ordre[2][1]


@pytest.mark.parametrize("status", [400, 409, 503])
def test_entete_fragment_sur_les_blocs_de_l_application(client, direction_user, ref, status):
    """Les réponses des formulaires de décision et d'anomalie portent ``X-Mafoa-Fragment`` :
    decision.js ne remplace le bloc sur 400/409/503 qu'en sa présence."""
    client.force_login(direction_user)
    detecter_tout()
    a = une(ref.a1, type="plusieurs_postes_concours")
    if status == 503:
        with mock.patch.object(detection, "_traiter_lot", side_effect=RuntimeError("x")):
            r = relancer(client, direction_user, ref.a1, **HX)
    elif status == 400:
        r = client.post(url_op(ref.a1, a), {"issue": "confirmee", "motif": ""}, **HX)
    else:
        resolution.resoudre(a.pk, direction_user, "confirmee", MOTIF)
        r = client.post(url_op(ref.a1, a), {"issue": "confirmee", "motif": MOTIF}, **HX)
    assert r.status_code == status
    assert r["X-Mafoa-Fragment"] == "1"
    # Réponse sans refus (200) : en-tête également présent.
    assert relancer(client, direction_user, ref.a1, **HX)["X-Mafoa-Fragment"] == "1"


def test_entete_fragment_decision(client, direction_user, ref):
    client.force_login(direction_user)
    url = reverse("recruitment:decision_enregistrer", args=[ref.a1.pk])
    r = client.post(url, {"decision": "", "motif": ""}, **HX)
    assert r.status_code == 400 and r["X-Mafoa-Fragment"] == "1"
    refus = Client()
    refus.force_login(make_user("autre-role@example.org", role=Role.CONSULTANT))
    assert "X-Mafoa-Fragment" not in refus.post(url, {}, **HX)


def test_decision_js_verifie_l_entete():
    from pathlib import Path

    from django.conf import settings

    js = (Path(settings.BASE_DIR) / "static" / "js" / "decision.js").read_text()
    assert 'getResponseHeader("X-Mafoa-Fragment")' in js
    assert "requestConfig.elt" in js


def test_reconciliation_par_candidature_sans_melange(ref):
    """Index des anomalies existantes par candidature : une même clé sur deux candidatures du
    périmètre est réconciliée indépendamment (seule la cause disparue est marquée)."""
    detecter(ref.a3, ref.a6, etendre=False)
    a3 = une(ref.a3, cle="piece_manquante:diplome")
    autre = candidature(Candidat.objects.create(nom="Sans", prenom="Diplome"), ref.p1, ["cv"])
    detecter(autre, etendre=False)
    a_autre = une(autre, cle="piece_manquante:diplome")
    Piece.objects.filter(candidature=ref.a3, type="diplome").update(taille=1000)
    rapport = detecter(ref.a3, autre, etendre=False)
    a3.refresh_from_db()
    a_autre.refresh_from_db()
    assert a3.cause_disparue_le is not None and a_autre.cause_disparue_le is None
    assert rapport.cause_disparue == 1 and rapport.total_creees == 0


def test_migration_0004_sans_code_applicatif_vivant():
    import importlib
    import inspect

    from apps.recruitment.normalization import normalize_cin

    migration = importlib.import_module(
        "apps.recruitment.migrations.0005_kan42_pieces_obligatoires"
    )
    source = inspect.getsource(migration)
    assert "import apps.recruitment.normalization" not in source
    assert "from apps.recruitment.normalization" not in source
    for valeur in (None, "", "ab1", "zz 000-202", "AB.123.456", "x1y2z3"):
        assert migration.normalize_cin(valeur) == normalize_cin(valeur)


# --------------------------------------------------------------------------------------
# Branchement KAN-41 : extractions enregistrées (simulées, aucun appel IA)
# --------------------------------------------------------------------------------------


def lue(
    p, donnees, *, statut="terminee", code="", erreur="", type_piece=None,
    prompt_nom="lecture_diplome", **kw,
):  # fmt: skip
    """Extraction KAN-41 simulée d'une pièce (empreinte du contenu enregistré)."""
    from apps.documents.models import Extraction

    return Extraction.objects.create(
        piece=p,
        type_piece=type_piece or p.type,
        methode="pdf_texte",
        statut=statut,
        code=code,
        erreur=erreur,
        donnees=donnees,
        modele="modele-fictif",
        prompt_nom="lecture_diplome",
        prompt_version="1",
        empreinte=p.sha256,
        confiance=donnees.get("confiance") if isinstance(donnees, dict) else None,
        terminee_le=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
        **kw,
    )


def diplome_lu(niveau="Bac+5", titulaire="Nora ZIANI", extrait=None, **kw):
    return {
        "nom_titulaire": titulaire,
        "intitule": "Licence fictive",
        "niveau": niveau,
        "specialite": kw.pop("specialite", "Génie civil"),
        "annee_obtention": kw.pop("annee_obtention", 2015),
        "extrait": extrait if extrait is not None else f"Décerné à {titulaire} — {niveau}",
        "confiance": kw.pop("confiance", 0.95),
        **kw,
    }


def test_kan41_diplome_lu_titulaire_et_niveau(client, direction_user, ref):
    """Diplôme lu par KAN-41 : titulaire différent et niveau inférieur au déclaré ; ni le nom
    lu ni l'extrait cité ne sont stockés ; l'extrait est relu à l'affichage, nom masqué."""
    from apps.documents.services import profil_extrait

    p = piece(ref.a7, "diplome")
    e = lue(p, diplome_lu("Bac+3", titulaire="Hamza IDRISSI", extrait="Nora ZIANI, Bac+3"))
    assert (
        ext.extractions_candidature(ref.a7)[0].titulaire.valeur
        in (profil_extrait(ref.a7).noms_titulaires[p.pk])
    )
    detecter(ref.a7)
    nom = une(ref.a7, type="incoherence_nom")
    assert (nom.gravite, nom.piece_id, nom.cle) == (
        "haute",
        p.pk,
        f"incoherence_nom:titulaire_different:piece={p.pk}",
    )
    niveau = une(ref.a7, type="ecart_declaration")
    assert (niveau.code, niveau.gravite) == ("niveau", "haute")
    assert niveau.details["extraction_id"] == e.pk
    assert niveau.details["prompt_version"] == "lecture_diplome.v1"
    assert niveau.details["reference"] == f"n° {p.pk}"
    for a in (nom, niveau):
        brut = (a.description + json.dumps(a.details, ensure_ascii=False)).lower()
        assert all(m not in brut for m in ("hamza", "idrissi", "nora", "ziani"))
    bloc = fiche(client, direction_user, ref.a7).split('id="anomalies"')[1].split("</section>")[0]
    citations = re.findall(r"<blockquote[^>]*data-extrait>(.*?)</blockquote>", bloc, re.S)
    assert citations == ["••• •••, Bac+3"]


def test_kan41_dossier_combine_par_segment(ref):
    """Dossier combiné : chaque segment est contrôlé selon son type, clé propre au segment."""
    p6 = PosteConcours.objects.create(
        concours=ref.c2, intitule="P6", experience_min_annees=Decimal("4"),
        date_limite=date(2026, 10, 31),
    )  # fmt: skip
    c = candidature(
        Candidat.objects.create(nom="Dossier", prenom="Combine"),
        p6,
        ["cv", "diplome", "attestation_travail", "dossier"],
        declare(experiences=[{"debut": "2019-01-01", "fin": "2023-12-31",
                              "employeur": "Société Fictive Eau"}]),
    )  # fmt: skip
    dossier = piece(c, "dossier")
    lue(
        dossier,
        {
            "segments": [
                {"type_document": "diplome", "page_debut": 1, "page_fin": 1,
                 "diplome": diplome_lu("Bac+3", titulaire="Combine Dossier")},
                {"type_document": "attestation_travail", "page_debut": 2, "page_fin": 3,
                 "attestation": {"nom_titulaire": "Dossier Combine",
                                 "employeur": "SOCIETE FICTIVE EAU",
                                 "periodes": [{"debut": "2021-01-01", "fin": "2023-12-31",
                                               "extrait": "atteste que M. Dossier"}],
                                 "confiance": 0.9}},
                {"type_document": "autre", "page_debut": 4, "page_fin": 4},
            ],
            "confiance": 0.9,
        },
        prompt_nom="lecture_dossier",
    )  # fmt: skip
    rapport = detecter(c)
    assert rapport.non_executes["ecart_declaration"] == 0
    found = {a.code: a for a in anomalies(c, type="ecart_declaration")}
    assert found["niveau"].cle == f"ecart_declaration:niveau:piece={dossier.pk}:p=1-1"
    assert found["niveau"].details["segment"] == [1, 1]
    assert found["periode"].gravite == "haute"
    assert found["periode"].cle.startswith(f"ecart_declaration:periode:piece={dossier.pk}:p=2-3:")
    assert not anomalies(c, type="incoherence_nom")  # noms inversés : mêmes mots


def test_kan41_non_source_obsolete_ou_peu_fiable_ignores(ref):
    """Élément non sourcé (règle 9 ter de KAN-41), extraction obsolète (contenu modifié) ou
    confiance faible : rien n'est comparé."""
    p = piece(ref.a7, "diplome")
    lue(p, diplome_lu("Bac+3"), extraits_non_sources=["extrait"])
    detecter(ref.a7)
    assert not anomalies(ref.a7, type="ecart_declaration")

    p.extractions.all().delete()
    lue(p, diplome_lu("Bac+3", confiance=0.5))
    detecter(ref.a7)
    assert not anomalies(ref.a7, type="ecart_declaration")

    p.extractions.all().delete()
    e = lue(p, diplome_lu("Bac+3"))
    e.empreinte = "f" * 64
    e.save(update_fields=["empreinte"])
    rapport = detecter(ref.a7)
    assert not anomalies(ref.a7, type="ecart_declaration")
    assert rapport.non_executes["ecart_declaration"] == 1


@pytest.mark.parametrize(
    ("statut", "code", "erreur", "attendu"),
    [("ignoree", "format_non_lu", "archive ZIP", "archive ZIP"),
     ("ignoree", "trop_volumineuse", "", "trop volumineuse"),
     ("echec", "pdf_illisible", "PdfReadError", "PDF illisible"),
     ("echec", "ia_indisponible", "", None),
     ("echec", "source_indisponible", "", None)],
)  # fmt: skip
def test_kan41_piece_non_lue(ref, statut, code, erreur, attendu):
    """Lecture non aboutie : anomalie « pièce non lue automatiquement », moyenne ; un échec
    transitoire n'en produit pas. Une lecture terminée ensuite fait disparaître la cause."""
    p = piece(ref.a7, "diplome")
    lue(p, {}, statut=statut, code=code, erreur=erreur)
    detecter(ref.a7)
    found = anomalies(ref.a7, type="piece_non_lue")
    if attendu is None:
        assert found == []
        return
    (a,) = found
    assert (a.code, a.gravite, a.piece_id) == ("non_lue", "moyenne", p.pk)
    assert attendu in a.description and "PdfReadError" not in a.description
    lue(p, diplome_lu())
    rapport = detecter(ref.a7)
    a.refresh_from_db()
    assert a.cause_disparue_le is not None and rapport.cause_disparue == 1


def test_kan41_pages_non_lues(client, direction_user, ref):
    p = piece(ref.a7, "diplome")
    lue(p, diplome_lu(), pages_non_lues=[2, 3])
    detecter(ref.a7)
    a = une(ref.a7, type="piece_non_lue")
    assert (a.code, a.gravite, a.details["pages"]) == ("pages_non_lues", "moyenne", [2, 3])
    assert "page(s) 2, 3" in a.description
    html = fiche(client, direction_user, ref.a7)
    assert "Pages non lues automatiquement — à vérifier" in html
    assert "Lecture automatique des pièces" in html


def test_kan41_requetes_constantes_avec_extractions(db):
    """Le chargement des extractions reste en lot : deux requêtes quel que soit le volume."""
    ids = _volume(30, 500000)
    for p in Piece.objects.filter(candidature_id__in=ids):
        lue(p, {"nom_titulaire": "X", "confiance": 0.9}, type_piece="cv")
    with CaptureQueriesContext(connection) as ctx:
        par_cand = ext.extractions_par_candidature(ids)
    assert len(ctx.captured_queries) == 2
    assert len(par_cand) == 30


def test_lecture_signale_la_detection(ref, settings):
    """``executer_lecture`` met la détection en file après une lecture close (terminée ou non
    aboutie définitivement), jamais après un échec transitoire."""
    from apps.documents import lecture
    from apps.documents.models import Extraction

    settings.ANTHROPIC_API_KEY = ""
    lettre = Piece.objects.create(
        candidature=ref.a7, type="lettre", nom_fichier="l.pdf", storage_key="k", sha256=sha()
    )
    ignoree = Extraction.objects.create(piece=lettre, type_piece="lettre")
    transitoire = Extraction.objects.create(piece=piece(ref.a7, "cv"), type_piece="cv")
    with mock.patch.object(ext, "signaler_extraction_terminee") as signal:
        lecture.executer_lecture(transitoire.pk)  # IA non configurée : échec transitoire
        assert not signal.called
        lecture.executer_lecture(ignoree.pk)  # type non lu : lecture ignorée
        signal.assert_called_once()
        assert signal.call_args.args[0].pk == lettre.pk
        signal.reset_mock()
        e = lue(piece(ref.a7, "diplome"), diplome_lu())
        lecture._signaler_detection(e, e.piece)
        signal.assert_called_once()

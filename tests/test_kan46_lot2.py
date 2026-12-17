"""KAN-46, lot 2 : « un poste par concours » devenu anomalie, identité du candidat, données
déclarées, pièces (CA29 à CA51). Données entièrement fictives ; IA toujours simulée."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, date, datetime
from io import BytesIO
from unittest import mock

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from pypdf import PdfReader

from ai.pseudonymize import Pseudonymizer
from ai.schemas import LectureDossier, SegmentDossier
from apps.audit.models import AuditAction, JournalAudit
from apps.documents import lecture
from apps.documents.models import Extraction
from apps.evaluation.anomalies import service as detection
from apps.evaluation.models import Anomalie, Decision, VerificationEligibilite
from apps.evaluation.services import run_eligibility
from apps.exports.candidatures import colonnes
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    Organisation,
    Piece,
    PosteConcours,
)
from integrations.site_source import correspondance
from integrations.site_source.base import SiteSource
from integrations.site_source.dto import (
    CandidatDTO,
    CandidatureDTO,
    ConcoursDTO,
    OrganisationDTO,
    PosteConcoursDTO,
)
from integrations.site_source.fixture_source import FixtureSource
from integrations.site_source.identifiants import identifiant_fixture
from integrations.site_source.sync import sync_from_source

from .conftest import make_user, sans_isolants

DATE = datetime(2026, 11, 2, 10, tzinfo=UTC)
ORG = "ET-00000000-0000-4000-8000-0000000000a1"
CONC = "CB-00000000-0000-4000-8000-0000000000a2"
POSTE_A = "PC-00000000-0000-4000-8000-0000000000a3"
POSTE_B = "PC-00000000-0000-4000-8000-0000000000a4"
CA_1 = "CA-00000000-0000-4000-8000-0000000000b1"
CA_2 = "CA-00000000-0000-4000-8000-0000000000b2"
NORD = identifiant_fixture("C-NORD-2026")


def poste_dto(source_id, ref, **kw):
    return PosteConcoursDTO(
        source_id, CONC, ref, f"Poste fictif {ref}", ref.lower(), "", "ingenieur", 1,
        "presentiel", "", "", "", None, None, 5, **kw,
    )  # fmt: skip


class LotSource(SiteSource):
    """Source fictive minimale : un concours, deux postes, candidatures paramétrables."""

    name = "lot2"

    def __init__(self, candidatures, *, candidats=None, pieces=(), multi=False):
        self._candidatures = list(candidatures)
        self._candidats = candidats or [
            CandidatDTO("U-1", "Salma Hamdi", "salma.lot2@example.org", "0600000001")
        ]
        self._pieces = list(pieces)
        self.multi = multi

    def list_organisations(self):
        return [OrganisationDTO(ORG, "Organisation fictive lot 2", "public")]

    def list_concours(self):
        return [
            ConcoursDTO(
                CONC, ORG, "Concours fictif lot 2", "c-l2", "",
                plusieurs_postes_autorises=self.multi,
            )
        ]  # fmt: skip

    def list_postes(self):
        return [poste_dto(POSTE_A, "L2-A"), poste_dto(POSTE_B, "L2-B")]

    def list_offres(self):
        return []

    def list_candidats(self, since=None):
        return list(self._candidats)

    def list_candidatures(self, since=None):
        return list(self._candidatures)

    def list_pieces(self, since=None):
        return list(self._pieces)

    def read_piece(self, storage_key, *, max_bytes=None, timeout=None):
        return f"%PDF-fictif {storage_key}".encode()


def dto(source_id=CA_1, poste=POSTE_A, candidat="U-1", donnees=None, **kw):
    return CandidatureDTO(
        source_id,
        candidat,
        DATE,
        donnees if donnees is not None else {"formation": [{"specialite": "Génie civil"}]},
        poste_source_id=poste,
        type="concours",
        **kw,
    )


def detecter(*cands):
    return detection.detecter_anomalies([c.pk for c in cands], declencheur="commande")


def anomalies(c, **filtre):
    return list(Anomalie.objects.filter(candidature=c, **filtre).order_by("id"))


def cles(obj) -> set[str]:
    """Toutes les clés d'un objet JSON, à tout niveau d'imbrication."""
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in cles(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in cles(v)}
    return set()


@pytest.fixture
def concours_ref(db):
    org = Organisation.objects.create(nom="Organisation fictive", type="public")
    concours = Concours.objects.create(organisation=org, intitule="Concours fictif")
    p1 = PosteConcours.objects.create(concours=concours, intitule="Poste fictif 1")
    p2 = PosteConcours.objects.create(concours=concours, intitule="Poste fictif 2")
    return concours, p1, p2


def candidature(candidat, poste, **kw):
    return Candidature.objects.create(
        candidat=candidat, poste_concours=poste, date_candidature=DATE, **kw
    )


# --------------------------------------------------------------------------------------
# D. « Un poste par concours » (CA29 à CA32)
# --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ca29_meme_compte_deux_postes_importes_et_signales():
    source = LotSource([dto(CA_1, POSTE_A), dto(CA_2, POSTE_B)])
    report = sync_from_source(source, compute_hashes=False)
    assert report.refus_par_motif == {}
    c1, c2 = Candidature.objects.order_by("source_id")
    statuts = (c1.statut, c2.statut)
    detecter(c1, c2)
    for x, y in ((c1, c2), (c2, c1)):
        (a,) = anomalies(x, type="plusieurs_postes_concours")
        assert (a.code, a.gravite, a.candidature_liee_id) == ("meme_compte", "haute", y.pk)
        assert a.cle == f"plusieurs_postes_concours:meme_compte:cand={y.pk}"
        assert f"candidature #{y.pk}" in a.description
        assert "n'autorise qu'un poste" in a.description
    c1.refresh_from_db()
    c2.refresh_from_db()
    assert (c1.statut, c2.statut) == statuts


@pytest.mark.django_db
def test_ca29_fixture_compte_sur_deux_postes_du_concours_nord():
    sync_from_source(FixtureSource(), compute_hashes=False)
    par_compte = Counter(
        Candidature.objects.filter(concours__source_id=NORD).values_list("candidat_id", flat=True)
    )
    compte = next(k for k, n in par_compte.items() if n == 2)
    cands = list(Candidature.objects.filter(concours__source_id=NORD, candidat_id=compte))
    detecter(*cands)
    for c in cands:
        assert [a.code for a in anomalies(c, type="plusieurs_postes_concours")] == ["meme_compte"]


@pytest.mark.django_db
def test_ca30_concours_a_plusieurs_postes_aucune_anomalie_meme_compte():
    sync_from_source(LotSource([dto(CA_1, POSTE_A), dto(CA_2, POSTE_B)], multi=True))
    cands = list(Candidature.objects.all())
    assert len(cands) == 2
    detecter(*cands)
    assert not Anomalie.objects.filter(type="plusieurs_postes_concours")


@pytest.mark.django_db
def test_ca31_autre_compte_dans_un_concours_a_plusieurs_postes(concours_ref):
    concours, p1, p2 = concours_ref
    concours.plusieurs_postes_autorises = True
    concours.save()
    x = Candidat.objects.create(nom_complet="Karim Fictif", cin="ZZ900001")
    y = Candidat.objects.create(nom_complet="Karim Fictif-Autre", cin="ZZ900001")
    a, b = candidature(x, p1), candidature(y, p2)
    detecter(a, b)
    (d,) = anomalies(a, type__in=["doublon_candidat", "plusieurs_postes_concours"])
    assert (d.type, d.code) == ("doublon_candidat", "meme_cin")

    Anomalie.objects.all().delete()
    c = candidature(y, p1)  # même poste que ``a``
    detecter(a, c)
    types = {(n.type, n.code) for n in anomalies(a, candidature_liee=c)}
    assert types == {("plusieurs_postes_concours", "autre_compte")}


@pytest.mark.django_db
def test_ca32_meme_poste_refuse_doublon_poste_sans_echec():
    report = sync_from_source(LotSource([dto(CA_1, POSTE_A), dto(CA_2, POSTE_A)]))
    assert report.refus_par_motif == {"doublon_poste": 1}
    assert list(Candidature.objects.values_list("source_id", flat=True)) == [CA_1]


@pytest.mark.django_db
def test_ca32_contrainte_par_poste_en_base(concours_ref):
    _concours, p1, p2 = concours_ref
    cand = Candidat.objects.create(nom_complet="Nadia Fictive")
    candidature(cand, p1)
    candidature(cand, p2)  # deux postes du même concours : accepté
    with pytest.raises(IntegrityError), transaction.atomic():
        candidature(cand, p1)


# --------------------------------------------------------------------------------------
# E. Identité du candidat (CA33 à CA37)
# --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ca33_nom_complet_conserve_et_affiche(client):
    cands = [CandidatDTO("U-1", "  EL AMRANI Sara ", "sara.lot2@example.org")]
    sync_from_source(LotSource([dto()], candidats=cands), compute_hashes=False)
    candidat = Candidat.objects.get()
    assert (candidat.nom_complet, candidat.nom, candidat.prenom) == ("EL AMRANI Sara", "", "")
    assert str(candidat) == candidat.nom_affiche == "EL AMRANI Sara"
    assert candidat.initiales == "EA"
    c = Candidature.objects.get()
    client.force_login(make_user("dir-lot2@example.com", "direction"))
    fiche = client.get(reverse("recruitment:candidature_detail", args=[c.pk])).content.decode()
    assert '<h1 class="page-title">EL AMRANI Sara</h1>' in fiche
    assert "Nom et prénom" in fiche
    liste = client.get(
        reverse("recruitment:poste_candidatures", args=[c.concours_id, c.poste_concours_id])
    ).content.decode()
    assert "EL AMRANI Sara" in liste


@pytest.mark.django_db
def test_ca34_cle_identite_tolere_ordre_casse_et_tirets(concours_ref):
    _concours, p1, _p2 = concours_ref
    org = Organisation.objects.create(nom="Autre organisation fictive", type="public")
    autre = Concours.objects.create(organisation=org, intitule="Autre concours fictif")
    p3 = PosteConcours.objects.create(concours=autre, intitule="Poste fictif 3")
    naissance = date(1994, 3, 14)
    a = Candidat.objects.create(nom_complet="EL AMRANI Sara", date_naissance=naissance)
    b = Candidat.objects.create(nom_complet="Sara El-Amrani", date_naissance=naissance)
    c = Candidat.objects.create(nom_complet="Sara Amrani", date_naissance=naissance)
    assert a.cle_identite == b.cle_identite != c.cle_identite
    x, y, z = candidature(a, p1), candidature(b, p3), candidature(c, p3)
    detecter(x, y, z)
    (d,) = anomalies(x, type="doublon_candidat")
    assert d.code == "autre_compte" and d.candidature_liee_id == y.pk
    assert d.details["criteres"] == ["identite"]
    assert not anomalies(z, type="doublon_candidat", candidature_liee=x)


@pytest.mark.django_db
def test_ca35_nom_et_prenom_separes_affiches_nom_prenom():
    candidat = Candidat.objects.create(nom="Alaoui", prenom="Salma")
    assert candidat.nom_complet == "Salma Alaoui"
    assert candidat.nom_affiche == "ALAOUI Salma" == str(candidat)
    assert candidat.initiales == "SA"
    assert Candidat(pk=7).nom_affiche == "Candidat #7"


@pytest.mark.django_db
def test_ca36_pseudonymisation_par_nom_complet(concours_ref):
    _concours, p1, _p2 = concours_ref
    candidat = Candidat.objects.create(nom_complet="Yasmine Benkirane-Tazi", cin="ZZ445566")
    c = candidature(candidat, p1)
    piece = Piece.objects.create(candidature=c, type="dossier", storage_key="fixture://x")
    noms, _valeurs = lecture._noms_connus(piece)
    texte = (
        "CURRICULUM VITAE — Yasmine BENKIRANE-TAZI. Contact : Mme Benkirane. Signé : Tazi Yasmine."
    )
    envoye = Pseudonymizer().pseudonymize(texte, noms)
    for mot in ("Yasmine", "Benkirane", "Tazi"):
        assert mot.lower() not in envoye.lower()
    assert "[NOM_" in envoye


@pytest.mark.django_db
def test_ca36_pseudonymisation_insensible_aux_accents(concours_ref):
    _concours, p1, _p2 = concours_ref
    candidat = Candidat.objects.create(nom_complet="Hajar Saadi")
    piece = Piece.objects.create(
        candidature=candidature(candidat, p1), type="dossier", storage_key="fixture://y"
    )
    noms, _valeurs = lecture._noms_connus(piece)
    p = Pseudonymizer()
    envoye = p.pseudonymize("Attestation : Mme Hajar SAÂDI. Signé : Saâdi, Hajar.", noms)
    assert "SA" not in envoye.replace("[NOM_", "") and "Hajar" not in envoye
    assert p.restore(envoye) == "Attestation : Mme Hajar SAÂDI. Signé : Saâdi, Hajar."
    # Le nom complet (le plus long) est masqué en premier, en un seul jeton.
    assert envoye.startswith("Attestation : Mme [NOM_1]. Signé : [NOM_")
    assert p.mapping["[NOM_1]"] == "Hajar SAÂDI"
    # Numérotation inchangée par rapport à la recherche sensible aux accents.
    sans_accent = Pseudonymizer()
    assert sans_accent.pseudonymize("Salma ALAOUI ; Alaoui", ["ALAOUI", "Salma"]) == (
        "[NOM_3] [NOM_1] ; [NOM_2]"  # résultat identique à l'implémentation précédente
    )


def test_ca37_export_nom_et_prenom_et_presence():
    titres = [c.titre for c in colonnes()]
    assert "Nom et prénom" in titres and "Présence sur le site" in titres
    assert "Nom" not in titres and "Prénom" not in titres


# --------------------------------------------------------------------------------------
# F. Données déclarées (CA38 à CA43)
# --------------------------------------------------------------------------------------

REFS = {("secteur", 7): "Eau et assainissement", ("fonction", 3): "Ingénieur"}


def test_ca38_formation_de_la_candidature():
    champs = {
        "current_diplome": "Master",
        "diplome_name": "Génie de l'eau",
        "sector_id": 7,
        "diplome_date": "2019-07-01",
        "mention": "BIEN",
        "etablissement": "École fictive",
        "city": "Ville fictive",
        "country": "Maroc",
        "other_diplomes": "Licence fictive",
        "champ_inconnu": "ignoré",
    }
    donnees = correspondance.construire_donnees_declarees(champs, {}, REFS)
    assert donnees["formation"][0] == {
        "source": "candidature",
        "intitule": "Master",
        "niveau": "Bac+5",
        "specialite": "Génie de l'eau",
        "domaine": "Eau et assainissement",
        "domaine_id_site": 7,
        "date_obtention": "2019-07-01",
        "annee_obtention": 2019,
        "mention": "BIEN",
        "etablissement": "École fictive",
        "ville": "Ville fictive",
        "pays": "Maroc",
        "autres_diplomes": "Licence fictive",
    }


def test_ca39_dates_tolerees_et_brutes():
    identite = correspondance.identite_candidat(
        {}, {}, {"full_name": "X Y", "birth_date": "14/03/1994"}
    )
    assert identite["date_naissance"] == date(1994, 3, 14)
    snapshot = {
        "educations": [
            {"degree": "Licence", "start_date": "2015-09-01", "end_date": "01/07/2017"},
            {"degree": "Master", "start_date": "2017-09-01", "end_date": "juin 2017"},
        ],
        "work_experiences": [{"company": "Société fictive", "start_date": "mars 2018"}],
    }
    donnees = correspondance.construire_donnees_declarees(None, snapshot)
    licence, master = donnees["formation"]
    assert (licence["debut"], licence["fin"], licence["annee_obtention"]) == (
        "2015-09-01", "2017-07-01", 2017,
    )  # fmt: skip
    assert master["fin_brut"] == "juin 2017" and "fin" not in master
    (exp,) = donnees["experiences"]
    assert exp["debut"] is None and exp["debut_brut"] == "mars 2018"
    assert correspondance.lire_date("2017-07-01T10:00:00Z") == (date(2017, 7, 1), None)
    assert correspondance.lire_date("31/02/2020") == (None, "31/02/2020")
    assert correspondance.lire_date(None) == (None, None)


SNAPSHOT_SENSIBLE = {
    "gender": "MME",
    "address": "Adresse fictive",
    "current_salary": 1,
    "linkedin_url": "https://example.org/fictif",
    "region": "Région fictive",
    "cin": "ZZ000001",
    "birth_date": "14/03/1994",
    "email": "fictif@example.org",
    "phone_number": "0600000000",
    "full_name": "Nom Fictif",
    "bio": "Bio fictive",
    "job_search_country": "MA",
    "profile_picture": "photo.jpg",
    "nouvelle_cle": "valeur future",
    "work_experiences": [
        {"company": "Société fictive", "job_title": "Ingénieur", "city": "Ville", "country": "MA"}
    ],
}


def test_ca40_cles_interdites_absentes_a_tout_niveau():
    donnees = correspondance.construire_donnees_declarees(
        {"current_diplome": "Master", "city": "Ville"}, SNAPSHOT_SENSIBLE
    )
    interdites = correspondance.CLES_INTERDITES | {"nouvelle_cle", "profile_picture"}
    # ``ville`` / ``pays`` de formation[0] viennent du formulaire de candidature (règle 43).
    assert not (cles(donnees) & (interdites - {"city", "country"}))
    assert not (cles(donnees["experiences"]) & {"city", "country", "ville", "pays"})


@pytest.mark.django_db
def test_ca40_fixture_sans_donnee_sensible_ni_sexe_ni_region():
    Candidat.objects.create(nom_complet="Ancien Fictif", sexe="F", region="Région fictive")
    sync_from_source(FixtureSource(), compute_hashes=False)
    assert not Candidat.objects.exclude(source_id="").exclude(sexe="", region="").exists()
    interdites = (correspondance.CLES_INTERDITES - {"city", "country"}) | {"nouvelle_cle"}
    for donnees in Candidature.objects.values_list("donnees_declarees", flat=True):
        assert not (cles(donnees) & interdites)


def test_ca41_langues_certificats_experiences_situation():
    snapshot = {
        "languages": [
            {"language": "fr", "proficiency": "Courant"},
            {"language": "ar", "proficiency": "Langue maternelle"},
        ],
        "certificates": [
            {"certificate_name": "Certificat fictif", "institution": "Organisme", "issue_date": "2020-05-01"}
        ],
        "work_experiences": [
            {"company": "A fictive", "job_title": "Technicien", "start_date": "2016-01-01", "end_date": "2018-12-31"},
            {"company": "B fictive", "job_title": "Ingénieur", "start_date": "01/01/2019", "function": 3, "sector": 7},
        ],
        "current_job_title": "Ingénieur",
        "current_function": 3,
        "current_sector": 7,
    }  # fmt: skip
    d = correspondance.construire_donnees_declarees(None, snapshot, REFS)
    assert [x["langue"] for x in d["langues"]] == ["fr", "ar"]
    assert d["certificats"] == [
        {"intitule": "Certificat fictif", "organisme": "Organisme", "date": "2020-05-01"}
    ]
    a, b = d["experiences"]
    assert (a["employeur"], a["poste"], a["debut"], a["fin"]) == (
        "A fictive", "Technicien", "2016-01-01", "2018-12-31",
    )  # fmt: skip
    assert (b["debut"], b["fin"], b["fonction"], b["secteur"]) == (
        "2019-01-01", None, "Ingénieur", "Eau et assainissement",
    )  # fmt: skip
    assert d["situation_actuelle"] == {
        "poste": "Ingénieur",
        "fonction": "Ingénieur",
        "secteur": "Eau et assainissement",
    }
    assert "experiences" not in correspondance.construire_donnees_declarees(
        None, {"work_experiences": []}
    )


@pytest.mark.django_db
def test_ca42_snapshot_illisible_et_erreur_inattendue():
    donnees, empreinte, refus = correspondance.preparer_candidature(
        {"current_diplome": "Master", "diplome_name": "Génie civil"}, "pas un objet"
    )
    assert refus == "" and empreinte
    assert donnees == {
        "formation": [
            {"source": "candidature", "intitule": "Master", "niveau": "Bac+5", "specialite": "Génie civil"}
        ]
    }  # fmt: skip
    with mock.patch.object(
        correspondance, "construire_donnees_declarees", side_effect=RuntimeError("simulée")
    ):
        assert correspondance.preparer_candidature({}, {}) == (None, "", "donnees_illisibles")
    report = sync_from_source(
        LotSource([dto(CA_1, refus="donnees_illisibles"), dto(CA_2, POSTE_B)]),
        compute_hashes=False,
    )
    assert report.refus_par_motif == {"donnees_illisibles": 1}
    assert list(Candidature.objects.values_list("source_id", flat=True)) == [CA_2]


def test_ca43_empreinte_suit_les_ids_de_secteur_et_fonction():
    """Un changement d'id de secteur ou de fonction (snapshot) change l'empreinte source ; un
    libellé de référentiel renommé ne la change pas."""
    snapshot = {
        "current_sector": 7,
        "current_function": 3,
        "work_experiences": [{"company": "Société fictive", "sector": 7, "function": 3}],
    }
    base = correspondance.preparer_candidature({}, snapshot, REFS)[1]
    for cle in ("current_sector", "current_function"):
        assert correspondance.preparer_candidature({}, {**snapshot, cle: 8}, REFS)[1] != base
    exp = {**snapshot, "work_experiences": [{"company": "Société fictive", "sector": 8}]}
    assert correspondance.preparer_candidature({}, exp, REFS)[1] != base
    renomme = {("secteur", 7): "Eau potable", ("fonction", 3): "Ingénieur"}
    assert correspondance.preparer_candidature({}, snapshot, renomme)[1] == base


def _specialite(valeur):
    return {"formation": [{"intitule": "Master", "niveau": "Bac+5", "specialite": valeur}]}


@pytest.mark.django_db
def test_ca43_modification_a_la_source_sans_decision():
    sync_from_source(LotSource([dto(donnees=_specialite("Génie civil"))]), compute_hashes=False)
    c = Candidature.objects.get()
    run_eligibility(c)
    report = sync_from_source(
        LotSource([dto(donnees=_specialite("Hydraulique"))]), compute_hashes=False
    )
    c.refresh_from_db()
    assert c.donnees_declarees["formation"][0]["specialite"] == "Hydraulique"
    assert c.modifiee_source_le is not None and not c.modifiee_source_apres_decision
    assert report.dossiers_modifies_source == [c.pk] and report.eligibilite_relancee == [c.pk]
    assert VerificationEligibilite.objects.filter(candidature=c).count() == 2
    entree = JournalAudit.objects.get(
        action=AuditAction.UPDATE, metadata__operation="dossier_modifie_source"
    )
    assert entree.actor is None and entree.actor_repr == "synchronisation"
    assert entree.before["donnees_declarees"]["formation"][0]["specialite"] == "Génie civil"
    assert entree.after["donnees_declarees"]["formation"][0]["specialite"] == "Hydraulique"
    assert "Salma" not in json.dumps([entree.before, entree.after], ensure_ascii=False)
    detecter(c)
    (a,) = anomalies(c, type="dossier_modifie_source")
    assert a.gravite == "moyenne"
    # Synchronisation suivante sans changement : rien de nouveau.
    report = sync_from_source(
        LotSource([dto(donnees=_specialite("Hydraulique"))]), compute_hashes=False
    )
    assert report.dossiers_modifies_source == []


@pytest.mark.django_db
def test_ca43_modification_apres_decision_humaine():
    sync_from_source(LotSource([dto(donnees=_specialite("Génie civil"))]), compute_hashes=False)
    c = Candidature.objects.get()
    run_eligibility(c)
    auteur = make_user("dir-lot2b@example.com", "direction")
    Decision.objects.create(candidature=c, auteur=auteur, decision="preselectionnee", motif="M")
    c.statut = "preselectionnee"
    c.save(update_fields=["statut"])
    report = sync_from_source(
        LotSource([dto(donnees=_specialite("Hydraulique"))]), compute_hashes=False
    )
    c.refresh_from_db()
    assert c.statut == "preselectionnee" and c.modifiee_source_apres_decision
    assert report.eligibilite_relancee == []
    assert VerificationEligibilite.objects.filter(candidature=c).count() == 1
    assert Decision.objects.filter(candidature=c).count() == 1
    detecter(c)
    (a,) = anomalies(c, type="dossier_modifie_source")
    assert a.gravite == "haute" and "décision humaine" in a.description


# --------------------------------------------------------------------------------------
# G. Pièces (CA44 à CA51)
# --------------------------------------------------------------------------------------


def test_ca44_un_dossier_pdf_par_candidature_de_concours():
    s = FixtureSource()
    postes_sans_documents = {p.source_id for p in s.list_postes() if not p.documents_demandes}
    concours = [
        a
        for a in s.list_candidatures()
        if a.type == "concours" and a.poste_source_id not in postes_sans_documents
    ]
    pieces = Counter(p.candidature_source_id for p in s.list_pieces() if p.type == "dossier")
    for a in concours:
        assert pieces[a.source_id] == 1, a.source_id
    piece = next(p for p in s.list_pieces() if p.type == "dossier")
    assert piece.source_id == f"{piece.candidature_source_id}-doc"
    assert correspondance.nom_affiche_piece(piece.type, piece.nom_fichier) == (
        "Dossier de candidature.pdf"
    )
    contenu = s.read_piece(piece.storage_key)
    assert len(PdfReader(BytesIO(contenu)).pages) >= 2 and len(contenu) <= 4 * 1024 * 1024


@pytest.mark.django_db
def test_ca44_ca45_ca50_synchronisation_des_pieces():
    source = FixtureSource()
    sync_from_source(source, compute_hashes=False)
    dossiers = Piece.objects.filter(type="dossier")
    assert dossiers.exists()
    assert set(dossiers.values_list("nom_fichier", flat=True)) == {"Dossier de candidature.pdf"}
    assert set(dossiers.values_list("content_type", flat=True)) == {"application/pdf"}
    # CA45 : poste sans documents demandés → aucune pièce, aucune piece_manquante.
    sans_documents = list(
        Candidature.objects.filter(poste_concours__documents_demandes=False, type="concours")
    )
    assert sans_documents
    assert not Piece.objects.filter(candidature__in=sans_documents).exists()
    detecter(*sans_documents)
    assert not Anomalie.objects.filter(candidature__in=sans_documents, type="piece_manquante")
    # CA50 : le CIN d'un nom de fichier du site n'est jamais conservé ni journalisé.
    cins = [c.cin for c in source.list_candidats()]
    noms_site = [p.nom_fichier for p in source.list_pieces()]
    assert any(f"user_{cin}" in nom for nom in noms_site for cin in cins)
    texte = json.dumps(
        [
            list(Piece.objects.values_list("source_id", "nom_fichier")),
            list(JournalAudit.objects.values_list("metadata", "object_repr")),
        ],
        ensure_ascii=False,
    )
    assert not any(cin in texte for cin in cins)


@pytest.mark.django_db
def test_ca50_erreur_de_lecture_sans_cle_de_stockage():
    from integrations.site_source.sync import SyncError

    source = FixtureSource()
    cle = next(p.storage_key for p in source.list_pieces() if "user_" in p.storage_key)
    with pytest.raises(FileNotFoundError) as exc:
        source.read_piece(cle + "-inconnue")
    assert "user_" not in str(exc.value) and "ZZ" not in str(exc.value)
    with (
        mock.patch.object(FixtureSource, "read_piece", side_effect=OSError(cle)),
        pytest.raises(SyncError) as exc,
    ):
        sync_from_source(source, compute_hashes=True)
    message = str(exc.value)
    assert "user_" not in message and "ZZ" not in message
    assert message.startswith("Pièce ") and ("-doc" in message or "-cv-" in message)
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


@pytest.mark.django_db
def test_pieces_anciennes_retirees_a_la_synchronisation(client):
    """Base migrée du lot 1 (anciennes pièces séparées ``-ancien-``) puis synchronisée : les
    anciennes pièces sont marquées absentes (jamais supprimées) et ne sont plus courantes."""
    sync_from_source(FixtureSource(), compute_hashes=False)
    c = Candidature.objects.filter(type="concours", pieces__type="dossier").first()
    ancien = Piece.objects.create(
        candidature=c,
        source_id=f"{c.source_id}-ancien-diplome",
        type="diplome",
        nom_fichier="Diplôme.pdf",
        storage_key="fixture://ancien/diplome",
        content_type="application/pdf",
        sha256="b" * 64,
        taille=1000,
    )
    Extraction.objects.create(
        piece=ancien,
        type_piece="diplome",
        methode="pdf_texte",
        statut="terminee",
        donnees={
            "nom_titulaire": "Autre Personne Fictive",
            "intitule": "Licence fictive",
            "niveau": "Bac+3",
            "specialite": "Autre",
            "annee_obtention": 2000,
            "extrait": "Décerné à Autre Personne Fictive",
            "confiance": 0.95,
        },
        modele="modele-fictif",
        prompt_nom="lecture_diplome",
        prompt_version="1",
        empreinte=ancien.sha256,
        confiance=0.95,
        terminee_le=DATE,
    )
    report = sync_from_source(FixtureSource(), compute_hashes=False)
    assert report.pieces_anciennes_retirees == 1
    sync = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert sync.metadata["pieces_anciennes_retirees"] == 1
    ancien.refresh_from_db()
    assert ancien.absente_du_site_le is not None and ancien.remplacee_le is None
    assert not ancien.est_courante and Piece.objects.filter(pk=ancien.pk).exists()
    with mock.patch.object(lecture, "mettre_en_file") as file:
        lecture.lancer_pour_candidature(c, force=True, user=None)
    assert ancien not in file.call_args.args[0]
    detecter(c)
    assert not Anomalie.objects.filter(piece=ancien).exists()
    assert not anomalies(c, type__in=["incoherence_nom", "ecart_declaration"])
    client.force_login(make_user("dir-lot2c@example.com", "direction"))
    fiche = sans_isolants(
        client.get(reverse("recruitment:candidature_detail", args=[c.pk])).content.decode()
    )
    assert "Versions antérieures" in fiche
    assert f"Pièce retirée du site le {ancien.absente_du_site_le:%d/%m/%Y}" in fiche
    # Synchronisation suivante : rien de plus.
    assert sync_from_source(FixtureSource(), compute_hashes=False).pieces_anciennes_retirees == 0


def test_admin_piece_sans_cle_de_stockage():
    from django.contrib import admin as django_admin

    model_admin = django_admin.site._registry[Piece]
    assert "storage_key" in model_admin.exclude


@pytest.mark.django_db
def test_ca46_documents_demandes_sans_dossier(concours_ref):
    _concours, p1, _p2 = concours_ref
    c = candidature(Candidat.objects.create(nom_complet="Sans Dossier"), p1)
    detecter(c)
    (a,) = anomalies(c, type="piece_manquante")
    assert (a.code, a.gravite, a.description) == (
        "dossier",
        "haute",
        "Dossier de candidature absent.",
    )


def _dossier_lu(*types):
    segments = [
        SegmentDossier(type_document=t, page_debut=i, page_fin=i, description="fictif")
        for i, t in enumerate(types, start=1)
    ]
    return LectureDossier(segments=segments, confiance=0.9)


def _dossier(c):
    return Piece.objects.create(
        candidature=c,
        type="dossier",
        nom_fichier="Dossier de candidature.pdf",
        storage_key=f"fixture://test/{c.pk}/dossier",
        content_type="application/pdf",
        sha256="a" * 64,
        taille=1000,
    )


def _extraction(piece, statut="terminee", donnees=None):
    return Extraction.objects.create(
        piece=piece,
        type_piece="dossier",
        methode="pdf_texte",
        statut=statut,
        donnees=donnees or {},
        modele="modele-fictif",
        prompt_nom="lecture_dossier",
        prompt_version="1",
        empreinte=piece.sha256,
        confiance=0.9,
        terminee_le=DATE,
    )


@pytest.mark.django_db
def test_ca47_pieces_obligatoires_sur_les_segments(concours_ref):
    _concours, p1, _p2 = concours_ref
    c = candidature(Candidat.objects.create(nom_complet="Dossier Lu"), p1)
    piece = _dossier(c)
    e = _extraction(piece, donnees=_dossier_lu("cv", "attestation_travail").model_dump(mode="json"))
    detecter(c)
    (a,) = anomalies(c, type="piece_manquante")
    assert (a.code, a.gravite) == ("diplome", "moyenne")
    assert a.details["source"] == "segments" and a.details["extraction_id"] == e.pk
    assert "découpage automatique" in a.description

    # Avec un segment diplôme : aucune piece_manquante (nouvelle candidature).
    c2 = candidature(Candidat.objects.create(nom_complet="Dossier Complet"), p1)
    _extraction(_dossier(c2), donnees=_dossier_lu("cv", "diplome").model_dump(mode="json"))
    detecter(c2)
    assert not anomalies(c2, type="piece_manquante")


@pytest.mark.django_db
@pytest.mark.parametrize("statut", [None, "en_attente", "echec"])
def test_ca47_dossier_non_lu_controle_non_execute(concours_ref, statut):
    _concours, p1, _p2 = concours_ref
    c = candidature(Candidat.objects.create(nom_complet="Dossier Non Lu"), p1)
    piece = _dossier(c)
    if statut:
        _extraction(piece, statut=statut)
    rapport = detecter(c)
    assert not anomalies(c, type="piece_manquante")
    assert rapport.non_executes["pieces_obligatoires"] == 1


@pytest.mark.django_db
def test_ca48_cv_remplace_entre_deux_synchronisations(settings):
    sync_from_source(FixtureSource(), compute_hashes=False)
    # Le compte U-9 a postulé à deux offres avec son CV, remplacé à la seconde synchronisation.
    anciens = list(Piece.objects.filter(candidature__candidat__source_id="U-9", type="cv"))
    assert anciens and all(p.candidature.type == "offre" for p in anciens)
    lue = Extraction.objects.create(piece=anciens[0], type_piece="cv", statut="terminee")
    settings.AI_LECTURE_APRES_SYNC = True
    with (
        mock.patch("apps.documents.lecture.ia_configuree", return_value=True),
        mock.patch("apps.documents.lecture.mettre_en_file") as file,
    ):
        report = sync_from_source(FixtureSource(seconde_synchronisation=True), compute_hashes=False)
    assert report.cv_remplaces == len(anciens)
    nouveaux = []
    for ancien in anciens:
        c = ancien.candidature
        ancien.refresh_from_db()
        assert ancien.remplacee_le is not None and not ancien.est_courante
        (nouveau,) = Piece.objects.filter(candidature=c).courantes()
        assert nouveau.source_id.startswith(f"{c.source_id}-cv-")
        assert nouveau.source_id != ancien.source_id
        nouveaux.append(nouveau.pk)
        detecter(c)
        assert not anomalies(c, type="piece_manquante")
    assert Extraction.objects.filter(pk=lue.pk, piece=anciens[0]).exists()
    assert sorted(p.pk for p in file.call_args.args[0]) == sorted(nouveaux)


@pytest.mark.django_db
def test_ca49_meme_cv_sur_deux_offres_sans_doublon_piece():
    sync_from_source(FixtureSource(), compute_hashes=True)
    par_compte = Counter(
        Candidature.objects.filter(type="offre").values_list("candidat_id", flat=True)
    )
    compte = next(k for k, n in par_compte.items() if n == 2)
    cands = list(Candidature.objects.filter(type="offre", candidat_id=compte))
    pieces = list(Piece.objects.filter(candidature__in=cands))
    assert len(pieces) == 2 and len({p.sha256 for p in pieces}) == 1
    detecter(*cands)
    assert not Anomalie.objects.filter(candidature__in=cands, type="doublon_piece")


def test_ca51_ni_photo_ni_autre_type_de_piece():
    s = FixtureSource()
    types = {a.source_id: a.type for a in s.list_candidatures()}
    for p in s.list_pieces():
        assert "photo" not in p.source_id and "photo" not in p.nom_fichier
        attendu = "dossier" if types[p.candidature_source_id] == "concours" else "cv"
        assert p.type == attendu

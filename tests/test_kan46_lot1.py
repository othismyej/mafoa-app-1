"""Tests d'acceptation de KAN-46, lot 1 (CA1 à CA28) : identifiants du site, référentiels,
moteur 2.0.0, dates limites, étapes et publications.

Spécification : ``docs/specs/KAN-46-alignement-site.md``. Données entièrement fictives.
"""

import hashlib
import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.audit.models import AuditAction, JournalAudit
from apps.evaluation.eligibility import referentiels
from apps.evaluation.eligibility.engine import (
    ENGINE_VERSION,
    CriteresPoste,
    Diplome,
    ProfilCandidat,
    Verdict,
    evaluate,
)
from apps.evaluation.eligibility.levels import NiveauEtudes, lire_niveau, parse_niveau
from apps.evaluation.services import criteres_from_cible, profil_from_declared
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    Fonction,
    OffreEmploi,
    Organisation,
    Piece,
    PosteConcours,
    PublicationPoste,
    ReferentielSite,
)
from integrations.site_source import identifiants
from integrations.site_source.correspondance import donnees_experiences
from integrations.site_source.dto import EtapeDTO, PosteConcoursDTO, PublicationDTO, ReferentielDTO
from integrations.site_source.fixture_source import FixtureSource
from integrations.site_source.identifiants import (
    identifiant_fixture,
    identifiant_organisation_privee,
    valider_source_id,
)
from integrations.site_source.sync import TYPES_OBJETS, SyncError, sync_from_source

from .conftest import make_user, sans_isolants

N = NiveauEtudes
NORD = identifiant_fixture("C-NORD-2026")
SUD = identifiant_fixture("C-SUD-2026")


def niveau(profil: ProfilCandidat, criteres: CriteresPoste):
    return next(c for c in evaluate(profil, criteres).criteres if c.critere == "niveau_etudes")


def experience(profil: ProfilCandidat, criteres: CriteresPoste):
    return next(c for c in evaluate(profil, criteres).criteres if c.critere == "experience")


def criteres_niveau(code: str) -> CriteresPoste:
    lu = referentiels.niveau_poste(code)
    return CriteresPoste(
        date_reference=date(2026, 12, 31),
        niveau_min=lu.niveau,
        niveau_min_partiel=lu.partiel,
        niveau_min_code=code,
    )


# --------------------------------------------------------------------------------------
# A. Identifiants (CA1 à CA7)
# --------------------------------------------------------------------------------------


def _tous_les_identifiants(s: FixtureSource):
    yield from ((identifiants.ORGANISATION, o.source_id) for o in s.list_organisations())
    yield from ((identifiants.CONCOURS, c.source_id) for c in s.list_concours())
    yield from ((identifiants.POSTE, p.source_id) for p in s.list_postes())
    yield from ((identifiants.OFFRE, o.source_id) for o in s.list_offres())
    yield from ((identifiants.CANDIDAT, c.source_id) for c in s.list_candidats())
    yield from ((identifiants.CANDIDATURE, a.source_id) for a in s.list_candidatures())
    yield from ((identifiants.PIECE, p.source_id) for p in s.list_pieces())
    yield from ((identifiants.PUBLICATION, p.source_id) for p in s.list_publications())


def test_ca1_formats_des_identifiants_de_la_fixture():
    s = FixtureSource()
    slugs = {c.slug for c in s.list_concours()} | {p.slug for p in s.list_postes()}
    slugs |= {o.slug for o in s.list_offres()}
    cins = [c.cin for c in s.list_candidats()]
    ids = list(_tous_les_identifiants(s))
    assert {t for t, _ in ids} == set(identifiants.FORMATS)
    for type_objet, sid in ids:
        assert valider_source_id(type_objet, sid), (type_objet, sid)
        assert sid not in slugs and "@" not in sid and "media/" not in sid
        assert not any(cin in sid or cin[2:] in sid for cin in cins), sid
    # Les références croisées sont au même format.
    for a in s.list_candidatures():
        assert valider_source_id(identifiants.CANDIDAT, a.candidat_source_id)
        assert a.poste_source_id is None or valider_source_id(identifiants.POSTE, a.poste_source_id)
        assert a.offre_source_id is None or valider_source_id(identifiants.OFFRE, a.offre_source_id)
        prefixe = {"concours": "CA-", "offre": "JA-", "spontanee": "CP-"}[a.type]
        assert a.source_id.startswith(prefixe)


@pytest.mark.parametrize(
    ("type_objet", "valeur"),
    [
        (identifiants.POSTE, "PC-abc"),
        (identifiants.POSTE, "P-N-01"),
        (identifiants.CONCOURS, "CB-6F1C2B4E-8D3A-5F70-9A1E-46A2B0C0F1D5"),  # majuscules
        (identifiants.OFFRE, "JO-0012"),  # zéro de tête
        (identifiants.CANDIDAT, "U-0007"),
        (identifiants.CANDIDATURE, "A-0001"),
        (identifiants.PIECE, "media/concour_applications/x.pdf"),
        (identifiants.ORGANISATION, "OP-groupe-hotelier"),
        (identifiants.PUBLICATION, "RX-6f1c2b4e-8d3a-5f70-9a1e-46a2b0c0f1d5"),
    ],
)
def test_ca1_formats_invalides(type_objet, valeur):
    assert not valider_source_id(type_objet, valeur)


def test_ca2_identifiants_deterministes():
    a, b = FixtureSource(seed=7), FixtureSource(seed=7)
    assert list(_tous_les_identifiants(a)) == list(_tous_les_identifiants(b))
    cb = identifiant_fixture("C-NORD-2026")
    assert valider_source_id(identifiants.CONCOURS, cb)
    assert identifiant_fixture("C-NORD-2026") == cb
    assert identifiant_fixture("U-0007") == "U-7"
    assert identifiant_fixture("J-1001") == "JO-1001"
    assert identifiant_fixture("A-0012", type_candidature="offre") == "JA-12"
    assert identifiant_fixture("A-0012").startswith("CA-")
    assert identifiant_fixture("SP-0003") == "CP-900003"


# --- Migration des identifiants (CA3, CA4) ---------------------------------------------

MIGRATION_AVANT = ("recruitment", "0005_kan42_pieces_obligatoires")


def _inserer_anciennes_donnees(apps_anciennes, source: FixtureSource) -> dict:
    """Base « synchronisée avec l'ancienne fixture » : objets aux identifiants hérités, insérés
    avec les modèles historiques (état de la migration 0005)."""
    M = {n: apps_anciennes.get_model("recruitment", n) for n in (
        "Organisation", "Concours", "PosteConcours", "OffreEmploi", "Candidat", "Candidature",
        "Piece",
    )}  # fmt: skip
    orgs, concours, postes, offres, candidats, candidatures = {}, {}, {}, {}, {}, {}
    for o in source.list_organisations():
        orgs[o.source_id] = M["Organisation"].objects.create(
            source_id=o.source_id, nom=o.nom, type=o.type, ville=o.ville
        )
    for c in source.list_concours():
        concours[c.source_id] = M["Concours"].objects.create(
            source_id=c.source_id,
            organisation=orgs[c.organisation_source_id],
            intitule=c.intitule,
            statut="ouvert",
        )
    for p in source.list_postes():
        postes[p.source_id] = M["PosteConcours"].objects.create(
            source_id=p.source_id,
            concours=concours[p.concours_source_id],
            intitule=p.intitule,
            reference=p.reference,
        )
    for o in source.list_offres():
        offres[o.source_id] = M["OffreEmploi"].objects.create(
            source_id=o.source_id, organisation=orgs[o.organisation_source_id], intitule=o.intitule
        )
    for c in source.list_candidats():
        candidats[c.source_id] = M["Candidat"].objects.create(
            source_id=c.source_id, nom=c.nom, prenom=c.prenom
        )
    for a in source.list_candidatures():
        poste = postes.get(a.poste_source_id)
        candidatures[a.source_id] = M["Candidature"].objects.create(
            source_id=a.source_id,
            candidat=candidats[a.candidat_source_id],
            poste_concours=poste,
            offre=offres.get(a.offre_source_id),
            concours=poste.concours if poste else None,
            type=a.type,
            date_candidature=a.date_candidature,
        )
    for f in source.list_pieces():
        M["Piece"].objects.create(
            source_id=f.source_id,
            candidature=candidatures[f.candidature_source_id],
            type=f.type,
            nom_fichier=f.nom_fichier,
            storage_key=f.storage_key,
        )
    return {nom: dict(model.objects.values_list("pk", "source_id")) for nom, model in M.items()}


@pytest.mark.django_db(transaction=True)
def test_ca3_ca4_migration_des_identifiants_puis_resynchronisation():
    from django.db.migrations.executor import MigrationExecutor

    from apps.evaluation.models import Anomalie, Decision, VerificationEligibilite

    executor = MigrationExecutor(connection)
    cibles = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([MIGRATION_AVANT])
        anciennes_apps = executor.loader.project_state([MIGRATION_AVANT]).apps
        ancienne = FixtureSource(seed=1234, nb_candidats=20, identifiants_herites=True)
        avant = _inserer_anciennes_donnees(anciennes_apps, ancienne)
        assert any(v.startswith("A-") for v in avant["Candidature"].values())

        # Décisions, vérifications, anomalies et journal créés AVANT la migration (tables hors
        # ``recruitment``, inchangées par 0006 et 0007).
        cible_pk = (
            anciennes_apps.get_model("recruitment", "Candidature")
            .objects.filter(type="concours")
            .order_by("pk")
            .values_list("pk", flat=True)
            .first()
        )
        dir1 = make_user("dir1@example.com", Role.DIRECTION)
        decision = Decision.objects.create(
            candidature_id=cible_pk, auteur=dir1, decision="preselectionnee", motif="Motif fictif"
        )
        verif = VerificationEligibilite.objects.create(
            candidature_id=cible_pk, resultat="eligible", moteur_version="t"
        )
        anomalie = Anomalie.objects.create(
            candidature_id=cible_pk, type="autre", gravite="info", description="Fictive"
        )
        for action in (AuditAction.VIEW, AuditAction.SYNC):
            JournalAudit.objects.create(
                action=action,
                actor=dir1,
                actor_repr=dir1.email,
                object_id=str(cible_pk),
                object_repr=f"Candidature {avant['Candidature'][cible_pk]}",
                metadata={"source_id": avant["Candidature"][cible_pk]},
            )

        def journal():
            return list(JournalAudit.objects.order_by("pk").values())

        journal_avant = journal()

        executor = MigrationExecutor(connection)
        executor.migrate(cibles)
        assert journal() == journal_avant  # la migration n'écrit ni ne modifie aucune entrée
        cible = Candidature.objects.get(pk=cible_pk)

        # Format du site, préfixe selon le type de la candidature.
        for c in Candidature.objects.all():
            attendu = {"concours": "CA-", "offre": "JA-", "spontanee": "CP-"}[c.type]
            assert c.source_id.startswith(attendu), c.source_id
        assert Candidature.objects.filter(type="offre").exists()

        migrees = set(Candidature.objects.values_list("source_id", flat=True))
        nouvelle = FixtureSource(seed=1234, nb_candidats=20)
        report = sync_from_source(nouvelle, compute_hashes=False)
        for modele in ("Organisation", "Concours", "PosteConcours", "OffreEmploi", "Candidat"):
            assert modele not in report.created, (modele, report.created)
        # KAN-46 lot 2 : seules les candidatures ajoutées par le lot 2 (même compte sur deux
        # postes, même CV sur deux offres) sont créées ; les pièces ont des identifiants
        # nouveaux (dossier unique, CV versionné), les anciennes sont conservées.
        ajoutees = {a.source_id for a in nouvelle.list_candidatures()} - migrees
        assert report.created.get("Candidature", 0) == len(ajoutees) == 2
        assert report.created["Piece"] == len(nouvelle.list_pieces())
        # KAN-46 lot 3 (règle 54) : les spontanées héritées hors de la nouvelle définition
        # (profil sans CV, compte ayant postulé, profil sans nom) ne sont plus lues ; elles sont
        # marquées, jamais supprimées.
        hors_definition = {f"CP-90000{k}" for k in (4, 5, 6)}
        assert report.updated["Candidature"] == len(avant["Candidature"]) - len(hors_definition)
        marquees = Candidature.objects.filter(source_id__in=hors_definition)
        assert marquees.count() == len(hors_definition)
        assert all(c.hors_perimetre_le or c.absente_du_site_le for c in marquees)
        assert report.refus_par_motif == {}
        for obj in (decision, verif, anomalie):
            obj.refresh_from_db()
            assert obj.candidature_id == cible.pk
        cible.refresh_from_db()
        assert cible.source_id.startswith("CA-")
        assert journal()[: len(journal_avant)] == journal_avant

        # KAN-46 lot 2 : l'annulation est refusée tant qu'un candidat a deux postes d'un même
        # concours (aucune suppression par une migration).
        executor = MigrationExecutor(connection)
        with pytest.raises(RuntimeError, match="Annulation impossible"):
            executor.migrate([MIGRATION_AVANT])
        # Les migrations postérieures (lot 3) ont pu être annulées avant le refus : schéma
        # rétabli au dernier état avant de nettoyer.
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(cibles)
        # Données de test créées par la synchronisation du lot 2, retirées par le test lui-même
        # pour vérifier la restauration des identifiants hérités.
        Piece.objects.exclude(pk__in=avant["Piece"]).delete()
        Candidature.objects.exclude(pk__in=avant["Candidature"]).delete()

        # CA4 : annulation → anciens identifiants restaurés à l'identique.
        executor = MigrationExecutor(connection)
        executor.migrate([MIGRATION_AVANT])
        anciennes_apps = executor.loader.project_state([MIGRATION_AVANT]).apps
        for nom, ids in avant.items():
            model = anciennes_apps.get_model("recruitment", nom)
            assert dict(model.objects.values_list("pk", "source_id")) == ids, nom
        assert journal()[: len(journal_avant)] == journal_avant
        for obj in (decision, verif, anomalie):
            obj.refresh_from_db()
            assert obj.candidature_id == cible_pk
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(cibles)


@pytest.mark.django_db
def test_ca5_garde_fou_identifiant_herite():
    org = Organisation.objects.create(nom="Organisation fictive", type="public")
    Concours.objects.create(organisation=org, intitule="Concours fictif", source_id="C-TEST")
    with pytest.raises(SyncError, match="^1 identifiant hérité non migré"):
        sync_from_source(FixtureSource(seed=1234, nb_candidats=20), compute_hashes=False)
    assert Organisation.objects.count() == 1 and Concours.objects.count() == 1
    assert not PosteConcours.objects.exists() and not Candidature.objects.exists()
    assert not ReferentielSite.objects.exists()
    assert not JournalAudit.objects.filter(action=AuditAction.SYNC).exists()


class SourcePosteInvalide(FixtureSource):
    def list_postes(self):
        postes = super().list_postes()
        intrus = replace(postes[-1], source_id="PC-abc", reference="X-99")
        return [*postes, intrus]


@pytest.mark.django_db
def test_ca6_dto_d_identifiant_invalide_refuse():
    report = sync_from_source(SourcePosteInvalide(seed=1234, nb_candidats=20), compute_hashes=False)
    assert report.refus_par_motif == {"identifiant_invalide": 1}
    (refus,) = report.objets_refuses
    assert refus["objet"] == "poste" and refus["motif"] == "identifiant_invalide"
    assert refus["source_id"].startswith("invalide:") and "PC-abc" not in refus["source_id"]
    assert (
        PosteConcours.objects.count() == 10
        and not PosteConcours.objects.filter(reference="X-99").exists()
    )
    assert Candidature.objects.count() == len(FixtureSource(1234, 20).list_candidatures())
    meta = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id").metadata
    assert meta["refus_par_motif"] == {"identifiant_invalide": 1}
    assert meta["objets_refuses"] == 1 and "PC-abc" not in json.dumps(meta)


def test_empreinte_hmac_a_cle_secrete(settings):
    from integrations.site_source.identifiants import empreinte_identifiant

    a = empreinte_identifiant("AB123456")
    assert re.fullmatch(r"invalide:[0-9a-f]{12}", a)
    assert a == empreinte_identifiant("AB123456")
    assert a[9:] not in hashlib.sha256(b"AB123456").hexdigest()  # pas un SHA-256 sans sel
    settings.SECRET_KEY = "autre-cle-de-test-fictive-" + "x" * 40
    assert empreinte_identifiant("AB123456") != a


class SourceParentInconnu(FixtureSource):
    def __init__(self, *args, parent, **kwargs):
        super().__init__(*args, **kwargs)
        self.parent = parent

    def list_postes(self):
        postes = super().list_postes()
        postes[0] = replace(postes[0], concours_source_id=self.parent)
        return postes


@pytest.mark.django_db
def test_parent_inconnu_jamais_recopie_brut():
    brut = "AB123456 Fictif"  # identifiant non conforme, pourrait contenir une donnée
    with pytest.raises(SyncError) as exc:
        sync_from_source(SourceParentInconnu(seed=1234, nb_candidats=20, parent=brut))
    assert brut not in str(exc.value) and "invalide:" in str(exc.value)
    conforme = "CB-00000000-0000-4000-8000-0000000000ee"
    with pytest.raises(SyncError, match=conforme):
        sync_from_source(SourceParentInconnu(seed=1234, nb_candidats=20, parent=conforme))


@pytest.mark.django_db
def test_garde_fou_filtre_en_base():
    from integrations.site_source.sync import identifiants_herites_non_migres

    org = Organisation.objects.create(nom="Organisation fictive", type="public")
    Concours.objects.create(organisation=org, intitule="Concours A", source_id="C-TEST")
    Concours.objects.create(organisation=org, intitule="Concours B", source_id=NORD)
    Concours.objects.create(organisation=org, intitule="Concours C", source_id=NORD + "x")
    with CaptureQueriesContext(connection) as q:
        assert identifiants_herites_non_migres() == 2
    assert len(q) == len(TYPES_OBJETS)  # une requête par modèle, rien chargé en mémoire


@pytest.mark.django_db
def test_admin_identifiants_herites_lecture_seule_admin_seul(rf):
    from django.contrib import admin as django_admin

    from apps.recruitment.models import IdentifiantHerite

    modele_admin = django_admin.site._registry[IdentifiantHerite]
    for role, visible in ((Role.ADMIN, True), (Role.DIRECTION, False)):
        request = rf.get("/admin/")
        request.user = make_user(f"{role}@example.com", role)
        assert modele_admin.has_view_permission(request) is visible
        assert modele_admin.has_module_permission(request) is visible
        assert not modele_admin.has_add_permission(request)
        assert not modele_admin.has_change_permission(request)
        assert not modele_admin.has_delete_permission(request)


def test_ca7_organisation_privee():
    a = identifiant_organisation_privee("Groupe Hôtelier Fictif")
    assert a == identifiant_organisation_privee("GROUPE  HOTELIER fictif")
    assert a != identifiant_organisation_privee("Groupe Hotelier Fictif SA")
    assert valider_source_id(identifiants.ORGANISATION, a)


# --------------------------------------------------------------------------------------
# B. Référentiels et moteur (CA8 à CA21)
# --------------------------------------------------------------------------------------

TABLE_NIVEAUX = [
    # code, candidat (rang, partiel), poste (rang, partiel)
    ("SANS", (None, False), (None, False)),
    ("QUALIFICATION_AVANT_BAC", (N.INFRA_BAC, False), (N.INFRA_BAC, False)),
    ("NIVEAU_BAC", (N.INFRA_BAC, True), (N.INFRA_BAC, True)),
    ("Bac", (N.BAC, False), (N.BAC, False)),
    ("NIVEAU_BAC+2", (N.BAC, True), (N.BAC, True)),
    ("Bac+2", (N.BAC_2, False), (N.BAC_2, False)),
    ("Bac+3", (N.BAC_3, False), (N.BAC_3, False)),
    ("Bac+5", (N.BAC_5, False), (N.BAC_5, False)),
    ("Plus Bac+5", (N.BAC_5, False), (N.BAC_5, False)),
]


@pytest.mark.parametrize(("code", "candidat", "poste"), TABLE_NIVEAUX)
def test_ca8_table_des_9_codes(code, candidat, poste):
    c, p = referentiels.niveau_candidat(code), referentiels.niveau_poste(code)
    assert (c.niveau, c.partiel) == candidat
    assert (p.niveau, p.partiel) == poste


def test_ca8_code_inconnu_et_infra_bac():
    assert len(referentiels.NIVEAUX_SITE) == 9
    for code in ("BAC+4", "bac+5", ""):
        assert referentiels.niveau_candidat(code).niveau is None
        assert referentiels.niveau_poste(code).niveau is None
    assert N.INFRA_BAC.value == -1 and N.INFRA_BAC.label == "Infra-Bac"
    assert N.INFRA_BAC < N.BAC


@pytest.mark.parametrize(
    ("libelle", "code"),
    [
        ("Bac +5", "Bac+5"),
        ("bac+5", "Bac+5"),
        ("Niveau Bac +2", "NIVEAU_BAC+2"),
        ("Plus Bac +5", "Plus Bac+5"),
        ("Sans", "SANS"),
        ("SANS", "SANS"),
        ("Qualification avant Bac", "QUALIFICATION_AVANT_BAC"),
        ("Baccalauréat international", None),
    ],
)
def test_ca9_libelles_du_snapshot(libelle, code):
    assert referentiels.code_niveau_depuis_libelle(libelle) == code


def test_ca10_parse_niveau_prudent():
    assert parse_niveau("Niveau Bac+2") == N.BAC
    assert lire_niveau("Niveau Bac+2").partiel
    assert parse_niveau("niveau bac") == N.INFRA_BAC and lire_niveau("niveau bac").partiel
    assert parse_niveau("Bac+5 et plus") == N.BAC_5
    assert parse_niveau("Plus Bac +5") == N.BAC_5
    assert parse_niveau("Qualification avant Bac") == N.INFRA_BAC
    assert parse_niveau("Sans") is None
    assert parse_niveau("Master 2") == N.BAC_5 and not lire_niveau("Master 2").partiel
    assert parse_niveau("DUT") == N.BAC_2
    assert parse_niveau("Doctorat") == N.DOCTORAT
    assert ENGINE_VERSION == "2.0.0"


@pytest.mark.parametrize(
    ("libelle", "attendu"),
    [
        ("Diplôme de niveau Bac+5", N.BAC_5),
        ("Master, niveau bac+5", N.BAC_5),
        ("Titre de niveau Bac+2", N.BAC_2),
        ("Licence professionnelle (niveau Bac+3)", N.BAC_3),
    ],
)
def test_ca10_niveau_qualifiant_un_diplome_non_partiel(libelle, attendu):
    lu = lire_niveau(libelle)
    assert (lu.niveau, lu.partiel) == (attendu, False)


@pytest.mark.parametrize(
    ("libelle", "attendu"),
    [("Niveau Bac+2 en gestion", N.BAC), ("NIVEAU BAC", N.INFRA_BAC), ("Niveau Bac +5", N.BAC_4)],
)
def test_ca10_libelle_commencant_par_niveau_partiel(libelle, attendu):
    lu = lire_niveau(libelle)
    assert (lu.niveau, lu.partiel) == (attendu, True)


@pytest.mark.parametrize(
    ("code_candidat", "verdict"),
    [
        ("NIVEAU_BAC+2", Verdict.A_VERIFIER),
        ("Bac+2", Verdict.ELIGIBLE),
        ("Bac", Verdict.NON_ELIGIBLE),
        ("SANS", Verdict.A_VERIFIER),
    ],
)
def test_ca11_poste_bac2(code_candidat, verdict):
    r = niveau(ProfilCandidat(niveau_declare=code_candidat), criteres_niveau("Bac+2"))
    assert r.verdict == verdict
    if code_candidat == "NIVEAU_BAC+2":
        assert r.raison.startswith("Niveau partiel")
        assert r.constate == "Niveau Bac+2 (Bac validé)"


@pytest.mark.parametrize(
    ("code_candidat", "verdict"),
    [("NIVEAU_BAC+2", Verdict.ELIGIBLE), ("Bac", Verdict.A_VERIFIER), ("Bac+3", Verdict.ELIGIBLE)],
)
def test_ca12_poste_niveau_bac2_partiel(code_candidat, verdict):
    criteres = criteres_niveau("NIVEAU_BAC+2")
    r = niveau(ProfilCandidat(niveau_declare=code_candidat), criteres)
    assert r.verdict == verdict
    assert r.attendu == "Niveau Bac+2 minimum"


def test_ca12_diplome_libre_partiel_jamais_surclasse():
    profil = ProfilCandidat(diplomes=[Diplome(intitule="Niveau Bac+2 en gestion")])
    assert niveau(profil, criteres_niveau("Bac+2")).verdict == Verdict.A_VERIFIER
    profil = ProfilCandidat(diplomes=[Diplome(intitule="Baccalauréat")])
    assert niveau(profil, criteres_niveau("Bac+2")).verdict == Verdict.NON_ELIGIBLE


def test_ca13_plus_bac5_et_poste_sans_minimum():
    r = niveau(ProfilCandidat(niveau_declare="Plus Bac+5"), criteres_niveau("Bac+5"))
    assert r.verdict == Verdict.ELIGIBLE and "Plus Bac+5" in r.constate
    r = niveau(ProfilCandidat(niveau_declare="Bac"), criteres_niveau("SANS"))
    assert r.verdict == Verdict.ELIGIBLE and r.raison == "Aucun niveau exigé."


def test_ca14_ecart_diplome_et_niveau_du_profil():
    profil = profil_from_declared(
        {"formation": [{"intitule": "Master", "specialite": "Gestion"}], "niveau_declare": "Bac+2"}
    )
    r = niveau(profil, criteres_niveau("Bac+3"))
    assert r.verdict == Verdict.A_VERIFIER
    assert r.raison.startswith("Écart entre le diplôme déclaré et le niveau du profil")
    # Même rang : aucun écart, le diplôme est retenu.
    profil = profil_from_declared(
        {"formation": [{"intitule": "Master"}], "niveau_declare": "Plus Bac+5"}
    )
    assert niveau(profil, criteres_niveau("Bac+5")).verdict == Verdict.ELIGIBLE


def test_ca14_ecart_de_rang_partiel():
    """Relecture conformité : l'écart se mesure en rangs (règle 11). « Baccalauréat » (Bac,
    rang 0) et un profil « Niveau Bac+2 » (Bac partiel, rang 1) ont le même niveau diplômé
    mais pas le même rang : « à vérifier », jamais « non éligible »."""
    profil = profil_from_declared(
        {"formation": [{"intitule": "Baccalauréat"}], "niveau_declare": "NIVEAU_BAC+2"}
    )
    r = niveau(profil, criteres_niveau("Bac+2"))
    assert r.verdict == Verdict.A_VERIFIER
    assert r.raison.startswith("Écart entre le diplôme déclaré et le niveau du profil")
    assert "(diplôme)" in r.constate and "(profil)" in r.constate
    # Même rang partiel des deux côtés : pas d'écart.
    profil = profil_from_declared(
        {"formation": [{"intitule": "Niveau Bac+2"}], "niveau_declare": "NIVEAU_BAC+2"}
    )
    assert niveau(profil, criteres_niveau("Bac+2")).raison.startswith("Niveau partiel")


def test_ca15_tranches_d_offre():
    attendus = {"0": 0, "<1": 0, "1-2": 1, "3-5": 3, "5-10": 5, ">10": 10}
    for code, mini in attendus.items():
        e = referentiels.exigence_offre(code)
        assert e.minimum == Decimal(mini) and e.autres_criteres == "", code
    assert referentiels.exigence_offre("", "1-2/3-5").minimum == Decimal(1)
    e = referentiels.exigence_offre("", "selon profil")
    assert e.minimum is None and "selon profil" in e.autres_criteres


@pytest.mark.django_db
def test_ca15_offres_synchronisees(synced):
    o1 = OffreEmploi.objects.get(source_id=identifiant_fixture("J-1001"))
    assert (o1.experience_min_annees, o1.experience_max_annees) == (5, None)
    assert o1.experience_tranche == "5-10"
    o3 = OffreEmploi.objects.get(source_id=identifiant_fixture("J-1003"))
    assert o3.experience_min_annees == 1
    o4 = OffreEmploi.objects.get(source_id=identifiant_fixture("J-1004"))
    assert o4.experience_min_annees is None and "Selon profil" in o4.autres_criteres
    assert criteres_from_cible(o4).autres_criteres


@pytest.mark.parametrize(
    ("tranche", "mot"),
    [("5-10", "compatible"), ("3-5", "chevauchant"), ("<1", "inférieure"), (">10", "compatible")],
)
def test_ca16_tranche_declaree_jamais_conclusive(tranche, mot):
    criteres = CriteresPoste(date_reference=date(2026, 12, 31), experience_min=Decimal(5))
    r = experience(ProfilCandidat(experience_declaree=tranche), criteres)
    assert r.verdict == Verdict.A_VERIFIER
    assert mot in r.raison


def test_ca17_liste_vide_n_est_pas_aucune_experience():
    assert donnees_experiences({"work_experiences": []}) == {}
    assert donnees_experiences({}) == {} and donnees_experiences("pas un objet") == {}
    donnees = {
        "formation": [{"intitule": "Master"}],
        **donnees_experiences({"work_experiences": []}),
    }
    assert "experiences" not in donnees
    criteres = CriteresPoste(date_reference=date(2026, 12, 31), experience_min=Decimal(3))
    r = experience(profil_from_declared(donnees), criteres)
    assert r.verdict == Verdict.A_VERIFIER and r.raison.startswith("Expérience non renseignée")
    rempli = donnees_experiences(
        {"work_experiences": [{"company": "Société Fictive", "job_title": "Chargé d'études",
                               "start_date": "2020-01-06", "end_date": None, "city": "Agadir"}]}
    )  # fmt: skip
    assert rempli == {
        "experiences": [
            {"employeur": "Société Fictive", "poste": "Chargé d'études", "debut": "2020-01-06",
             "fin": None}
        ]
    }  # fmt: skip


def test_ca18_fonctions():
    assert len(Fonction.choices) == 13
    assert referentiels.fonction_depuis_libelle("Cadre") == "cadre"
    assert referentiels.fonction_depuis_libelle("Employé") == "employe"
    assert referentiels.fonction_depuis_libelle("Chef de service") == "chef_service"
    assert referentiels.fonction_depuis_libelle("Achats / Supply Chain") == ""
    assert set(referentiels.FONCTIONS) == set(Fonction.values)
    assert referentiels.IDS_FONCTIONS_CONNUS == {47: "cadre", 48: "employe"}


class SourceFamilleMetiers(FixtureSource):
    def list_postes(self):
        postes = super().list_postes()
        postes[0] = replace(
            postes[0], fonction_id_site=3, fonction_libelle_site="Achats / Supply Chain"
        )
        return postes


@pytest.mark.django_db
def test_ca18_famille_de_metiers_conservee_et_affichee(client):
    sync_from_source(SourceFamilleMetiers(seed=1234, nb_candidats=20), compute_hashes=False)
    poste = PosteConcours.objects.get(reference="N-01")
    assert (poste.fonction, poste.fonction_id_site, poste.fonction_libelle_site) == (
        "", 3, "Achats / Supply Chain",
    )  # fmt: skip
    cadre = OffreEmploi.objects.get(source_id=identifiant_fixture("J-1003"))
    assert (cadre.fonction, cadre.fonction_id_site) == ("cadre", 47)
    employe = OffreEmploi.objects.get(source_id=identifiant_fixture("J-1005"))
    assert (employe.fonction, employe.fonction_id_site) == ("employe", 48)
    client.force_login(make_user("dir1@example.com", Role.DIRECTION))
    html = client.get(poste_url(poste)).content.decode()
    assert "Achats / Supply Chain" in html and "id site 3" in html


class SourceSecteurRenomme(FixtureSource):
    def list_referentiels(self):
        result = []
        for r in super().list_referentiels():
            if r.type == "secteur" and r.id_site == 4:
                continue  # « BTP » disparu de la source
            if r.type == "secteur" and r.id_site == 12:
                r = replace(r, libelle="Administration publique (renommé)")
            result.append(r)
        return result


@pytest.mark.django_db
def test_ca19_secteur_renomme_et_secteur_disparu():
    sync_from_source(FixtureSource(seed=1234, nb_candidats=20), compute_hashes=False)
    assert PosteConcours.objects.get(reference="N-01").secteur == "Service public / Administration"
    report = sync_from_source(
        SourceSecteurRenomme(seed=1234, nb_candidats=20), compute_hashes=False
    )
    poste = PosteConcours.objects.get(reference="N-01")
    assert (poste.secteur_id_site, poste.secteur) == (12, "Administration publique (renommé)")
    btp = ReferentielSite.objects.get(type="secteur", id_site=4)
    assert btp.actif is False and btp.libelle == "BTP"
    assert report.referentiels["desactives"] == 1
    assert ReferentielSite.objects.filter(type="secteur", actif=True).count() == 8


def test_ca20_mentions_jamais_un_critere():
    assert referentiels.libelle_mention("TRES_BIEN") == "Très bien"
    assert referentiels.libelle_mention("Assez_Bien") == "Assez bien"
    assert referentiels.libelle_mention("assez_bien") == "assez_bien"  # brut
    profil = profil_from_declared(
        {"formation": [{"intitule": "Master", "mention": "TRES_BIEN"}], "experiences": []}
    )
    resultat = evaluate(profil, criteres_niveau("Bac+5"))
    assert {c.critere for c in resultat.criteres} == {"niveau_etudes", "specialite", "experience"}
    assert "mention" not in json.dumps(resultat.details()).lower()


def test_ca21_contrats_et_modes():
    assert referentiels.libelle_contrat("INTERNSHIP") == "Stage"
    assert referentiels.libelle_contrat("INTERIME") == "Intérim"
    assert referentiels.libelle_contrat("CDI") == "CDI"
    assert referentiels.libelle_contrat("FREELANCE") == "FREELANCE"
    assert referentiels.mode_travail("NO") == "presentiel"
    assert referentiels.mode_travail("YES") == "teletravail"
    assert referentiels.mode_travail("HYBRID") == "hybride"
    assert referentiels.mode_travail("AUTRE") == "AUTRE"


@pytest.mark.django_db
def test_ca21_types_de_diplome_indicatifs(client, synced):
    poste = PosteConcours.objects.get(reference="S-02")
    assert poste.types_diplome_acceptes == ["Ingénieur d'État", "Master"]
    client.force_login(make_user("dir1@example.com", Role.DIRECTION))
    html = client.get(poste_url(poste)).content.decode()
    assert "Types de diplôme acceptés (indicatif)" in html
    assert "Ingénieur d&#x27;État, Master" in html or "Ingénieur d'État, Master" in html
    profil = profil_from_declared({"formation": [{"intitule": "Licence", "specialite": "Droit"}]})
    avec = evaluate(profil, criteres_from_cible(poste)).details()
    poste.types_diplome_acceptes = []
    sans = evaluate(profil, criteres_from_cible(poste)).details()
    assert avec == sans


@pytest.mark.django_db
def test_offre_synchronisee_contrat_mode_et_niveau(synced):
    stage = OffreEmploi.objects.get(source_id=identifiant_fixture("J-1005"))
    assert (stage.type_contrat, stage.mode_travail) == ("Stage", "presentiel")
    assert stage.niveau_etudes_min is None and stage.niveau_etudes_code_site == "SANS"
    partiel = OffreEmploi.objects.get(source_id=identifiant_fixture("J-1004"))
    assert (partiel.niveau_etudes_min, partiel.niveau_etudes_code_site) == (0, "NIVEAU_BAC+2")
    assert criteres_from_cible(partiel).niveau_min_partiel
    assert PosteConcours.objects.get(reference="N-02").niveau_etudes_code_site == "Plus Bac+5"
    org = Organisation.objects.get(nom="Groupe Hôtelier Fictif")
    assert org.source_id == identifiant_organisation_privee("Groupe Hôtelier Fictif")


@pytest.mark.django_db
def test_code_de_niveau_inconnu_d_un_poste_jamais_un_minimum_invente():
    class Source(FixtureSource):
        def list_postes(self):
            postes = super().list_postes()
            postes[0] = replace(postes[0], niveau_etudes_code_site="BAC+4")
            return postes

    sync_from_source(Source(seed=1234, nb_candidats=20), compute_hashes=False)
    poste = PosteConcours.objects.get(reference="N-01")
    assert poste.niveau_etudes_min is None
    assert "BAC+4" in poste.autres_criteres  # vérification humaine


# --------------------------------------------------------------------------------------
# C. Dates limites, statut du concours, étapes et publications (CA22 à CA28)
# --------------------------------------------------------------------------------------


def poste_url(poste: PosteConcours) -> str:
    return reverse("recruitment:poste_candidatures", args=[poste.concours_id, poste.pk])


def concours_url(concours: Concours) -> str:
    return reverse("recruitment:concours_detail", args=[concours.pk])


def poste_non_enregistre(jour, heure=None) -> PosteConcours:
    concours = Concours(intitule="Concours fictif")
    return PosteConcours(concours=concours, intitule="Poste fictif", date_limite=jour,
                         heure_limite=heure)  # fmt: skip


CASABLANCA = ZoneInfo("Africa/Casablanca")


def texte_cloture_attendu(instant: datetime, heure_site: str) -> str:
    """Rendu attendu à l'heure du Maroc, selon la base tz installée (UTC+1 ou UTC+0)."""
    local = instant.astimezone(CASABLANCA)
    texte = local.strftime("%d/%m/%Y à %H:%M")
    if local.strftime("%H:%M") != heure_site:
        texte += (
            ' <span class="text-xs font-normal text-ink-600" data-heure-site>'
            f"({heure_site} selon le site, UTC+1)</span>"
        )
    return texte


def test_ca22_cloture_utc_plus_1_fixe():
    poste = poste_non_enregistre(date(2026, 12, 20), time(17, 0))
    assert poste.cloture_le == datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    if poste.cloture_le.astimezone(CASABLANCA).utcoffset() == timedelta(hours=1):
        assert poste.cloture_affichee == {"texte": "20/12/2026 à 17:00", "heure_site": ""}
    else:  # base tz du système où le Maroc est à UTC+0 ce jour-là (cf. CA23)
        assert poste.cloture_affichee == {"texte": "20/12/2026 à 16:00", "heure_site": "17:00"}
    sans_heure = poste_non_enregistre(date(2026, 12, 20))
    assert sans_heure.cloture_le == datetime(2026, 12, 20, 22, 59, 59, tzinfo=UTC)
    # La date de référence du calcul d'expérience reste la date seule.
    assert poste.date_reference == date(2026, 12, 20)


@pytest.mark.django_db
def test_ca22_ecran(client, synced):
    poste = PosteConcours.objects.get(reference="S-01")
    assert poste.heure_limite == time(17, 0)
    client.force_login(make_user("dir1@example.com", Role.DIRECTION))
    attendu = texte_cloture_attendu(poste.cloture_le, "17:00")
    assert attendu in sans_isolants(client.get(poste_url(poste)).content.decode())
    assert attendu in sans_isolants(client.get(concours_url(poste.concours)).content.decode())


def test_ca23_maroc_a_utc_0():
    instant = datetime(2026, 3, 1, 22, 59, tzinfo=UTC)
    if instant.astimezone(CASABLANCA).utcoffset() != timedelta(0):
        pytest.skip("Prérequis non rempli : Africa/Casablanca n'est pas à UTC+0 le 01/03/2026.")
    poste = poste_non_enregistre(date(2026, 3, 1), time(23, 59))
    assert poste.cloture_affichee == {"texte": "01/03/2026 à 22:59", "heure_site": "23:59"}
    html = sans_isolants(
        render_to_string("recruitment/_cloture.html", {"cl": poste.cloture_affichee})
    )
    assert re.sub(r"\s+", " ", html).strip() == (
        '01/03/2026 à 22:59 <span class="text-xs font-normal text-ink-600" data-heure-site>'
        "(23:59 selon le site, UTC+1)</span>"
    )


def test_ca24_ouverture_et_cloture():
    poste = poste_non_enregistre(date(2026, 12, 20), time(17, 0))
    t = poste.cloture_le
    assert not poste.est_clos(t - timedelta(minutes=1))
    assert poste.est_clos(t)


class SourceConcours(FixtureSource):
    """Concours Sud : postes clos (dates passées), archivé ou non publié selon les options."""

    def __init__(self, *args, sud_clos=False, sud_archive=False, sud_actif=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.sud_clos, self.sud_archive, self.sud_actif = sud_clos, sud_archive, sud_actif

    def list_concours(self):
        return [
            replace(c, archive=self.sud_archive, actif=self.sud_actif) if c.source_id == SUD else c
            for c in super().list_concours()
        ]

    def list_postes(self):
        postes = super().list_postes()
        if self.sud_clos:
            postes = [
                replace(p, date_limite=date(2026, 1, 15)) if p.concours_source_id == SUD else p
                for p in postes
            ]
        return postes


@pytest.mark.django_db
def test_ca25_statut_du_concours_derive():
    sync_from_source(SourceConcours(seed=1234, nb_candidats=20), compute_hashes=False)
    nord, sud = Concours.objects.get(source_id=NORD), Concours.objects.get(source_id=SUD)
    assert nord.statut == Concours.Statut.CLOTURE  # date limite passée
    assert (nord.date_publication, nord.date_limite) == (date(2026, 9, 1), date(2026, 10, 15))
    assert (nord.plusieurs_postes_autorises, sud.plusieurs_postes_autorises) == (False, True)
    assert (nord.formulaire_simplifie, sud.nombre_postes_annonce) == (True, 12)
    if timezone.now() < PosteConcours.objects.get(reference="S-02").cloture_le:
        assert sud.statut == Concours.Statut.OUVERT
    # « En évaluation » (posé par Mafoa) n'est jamais écrasé.
    Concours.objects.filter(pk=nord.pk).update(statut=Concours.Statut.EN_EVALUATION)
    Concours.objects.filter(pk=sud.pk).update(statut=Concours.Statut.OUVERT)
    sync_from_source(
        SourceConcours(seed=1234, nb_candidats=20, sud_clos=True), compute_hashes=False
    )
    nord.refresh_from_db(), sud.refresh_from_db()
    assert nord.statut == Concours.Statut.EN_EVALUATION
    assert sud.statut == Concours.Statut.CLOTURE
    # Archivé mais publié : jamais « Terminé ».
    Concours.objects.filter(pk=sud.pk).update(statut=Concours.Statut.OUVERT)
    sync_from_source(
        SourceConcours(seed=1234, nb_candidats=20, sud_archive=True), compute_hashes=False
    )
    sud.refresh_from_db()
    assert sud.archive_site and sud.statut != Concours.Statut.TERMINE
    # Non publié : brouillon.
    sync_from_source(
        SourceConcours(seed=1234, nb_candidats=20, sud_actif=False), compute_hashes=False
    )
    sud.refresh_from_db()
    assert sud.statut == Concours.Statut.BROUILLON


class SourceSansPostesOuverts(FixtureSource):
    """Seconde lecture : le concours Sud ne renvoie plus que S-01, dont la date est passée."""

    def list_postes(self):
        postes = [p for p in super().list_postes() if p.concours_source_id != SUD]
        s01 = next(p for p in super().list_postes() if p.reference == "S-01")
        return [*postes, replace(s01, date_limite=date(2026, 1, 15))]

    def list_candidatures(self):
        lus = {p.source_id for p in self.list_postes()}
        return [
            a
            for a in super().list_candidatures()
            if a.poste_source_id is None or a.poste_source_id in lus
        ]

    def list_pieces(self):
        lues = {a.source_id for a in self.list_candidatures()}
        return [f for f in super().list_pieces() if f.candidature_source_id in lues]


@pytest.mark.django_db
def test_ca25_poste_absent_de_la_source_ignore_pour_dates_et_statut():
    """Revue PR #26 : un poste importé auparavant puis absent de la source ne compte plus pour
    les dates ni le statut du concours ; il reste en base, sans marque (lot 3)."""
    sync_from_source(FixtureSource(seed=1234, nb_candidats=20), compute_hashes=False)
    sud = Concours.objects.get(source_id=SUD)
    nb_postes = sud.postes.count()
    absent = sud.postes.exclude(reference="S-01").order_by("pk").first()
    PosteConcours.objects.filter(pk=absent.pk).update(date_limite=date(2027, 6, 30))
    Concours.objects.filter(pk=sud.pk).update(statut=Concours.Statut.OUVERT)

    sync_from_source(SourceSansPostesOuverts(seed=1234, nb_candidats=20), compute_hashes=False)
    sud.refresh_from_db()
    assert sud.statut == Concours.Statut.CLOTURE
    assert sud.date_limite == date(2026, 1, 15)
    absent.refresh_from_db()  # conservé tel quel
    assert sud.postes.count() == nb_postes and absent.date_limite == date(2027, 6, 30)


class SourceEtapes(FixtureSource):
    def __init__(self, *args, etapes, **kwargs):
        super().__init__(*args, **kwargs)
        self.etapes = etapes

    def list_postes(self):
        postes = super().list_postes()
        postes[0] = replace(postes[0], etapes=self.etapes)
        return postes


@pytest.mark.django_db
def test_ca26_etapes(client):
    today = timezone.localdate()
    etapes = [
        EtapeDTO(1, "Candidature", today - timedelta(days=60)),
        EtapeDTO(2, "", today - timedelta(days=45)),
        EtapeDTO(3, "Présélection", today - timedelta(days=10)),
        EtapeDTO(4, "  ", None),
        EtapeDTO(5, "Oral", today + timedelta(days=10)),
        EtapeDTO(6, "", today + timedelta(days=20)),
        EtapeDTO(7, "Résultats", today + timedelta(days=30)),
    ]
    sync_from_source(SourceEtapes(seed=1234, nb_candidats=20, etapes=etapes), compute_hashes=False)
    poste = PosteConcours.objects.get(reference="N-01")
    assert [e["libelle"] for e in poste.etapes] == ["Candidature", "Présélection", "Oral",
                                                    "Résultats"]  # fmt: skip
    assert poste.etape_courante()["libelle"] == "Présélection"  # la 2e affichée
    assert [e["courante"] for e in poste.etapes_affichees] == [False, True, False, False]
    client.force_login(make_user("dir1@example.com", Role.DIRECTION))
    html = client.get(poste_url(poste)).content.decode()
    assert html.index("Candidature</span>") < html.index("Présélection") < html.index("Oral")
    assert "data-etape-courante" in html and "Aucune étape franchie" not in html

    futures = [EtapeDTO(1, "Oral", today + timedelta(days=5))]
    sync_from_source(SourceEtapes(seed=1234, nb_candidats=20, etapes=futures), compute_hashes=False)
    poste.refresh_from_db()
    assert poste.etape_courante() is None
    assert "Aucune étape franchie" in client.get(poste_url(poste)).content.decode()


@pytest.mark.django_db
def test_ca27_publications(client):
    report = sync_from_source(FixtureSource(seed=1234, nb_candidats=20), compute_hashes=False)
    (pub,) = PublicationPoste.objects.all()
    assert pub.source_id.startswith("RR-") and pub.titre == "Liste des candidats présélectionnés"
    assert report.publications == {"importees": 1, "non_publiees": 1, "retirees": 0}
    assert {f.name for f in PublicationPoste._meta.fields}.isdisjoint(
        {"content", "contenu", "media_file", "fichier"}
    )
    client.force_login(make_user("dir1@example.com", Role.DIRECTION))
    html = sans_isolants(client.get(poste_url(pub.poste)).content.decode())
    assert (
        f'data-publication="{pub.pk}"' in html and "30/10/2026</span> Liste des candidats" in html
    )
    assert "Report de l’épreuve orale" not in html and "Report de l'épreuve orale" not in html

    sync_from_source(
        FixtureSource(seed=1234, nb_candidats=20, seconde_synchronisation=True),
        compute_hashes=False,
    )
    pub.refresh_from_db()
    assert pub.retiree_du_site_le is not None
    for url in (poste_url(pub.poste), concours_url(pub.poste.concours)):
        html = client.get(url).content.decode()
        assert f'data-publication="{pub.pk}"' not in html
    assert PublicationPoste.objects.filter(pk=pub.pk).exists()


def _concours_volumineux(nb_postes: int) -> Concours:
    org = Organisation.objects.create(nom=f"Organisation fictive {nb_postes}", type="public")
    concours = Concours.objects.create(organisation=org, intitule=f"Concours volume {nb_postes}")
    jour = date(2026, 12, 1)
    etapes = [{"rang": i, "libelle": f"Étape {i}", "date": (jour + timedelta(days=i)).isoformat()}
              for i in range(1, 8)]  # fmt: skip
    for i in range(nb_postes):
        poste = PosteConcours.objects.create(
            concours=concours,
            intitule=f"Poste fictif {i}",
            reference=f"V-{i:02d}",
            date_limite=jour,
            heure_limite=time(12, 0),
            etapes=etapes,
        )
        PublicationPoste.objects.bulk_create(
            PublicationPoste(poste=poste, nature="resultats", titre=f"Publication {k}",
                             date_publication=timezone.now())
            for k in range(nb_postes)
        )  # fmt: skip
    return concours


@pytest.mark.django_db
def test_ca28_requetes_constantes_et_acces(client):
    petit, grand = _concours_volumineux(1), _concours_volumineux(30)
    dir1 = make_user("dir1@example.com", Role.DIRECTION)
    client.force_login(dir1)
    client.get(concours_url(petit))  # préchauffage
    mesures = []
    for concours in (petit, grand):
        poste = concours.postes.order_by("pk").first()
        with CaptureQueriesContext(connection) as q_concours:
            assert client.get(concours_url(concours)).status_code == 200
        with CaptureQueriesContext(connection) as q_poste:
            assert client.get(poste_url(poste)).status_code == 200
        mesures.append((len(q_concours), len(q_poste)))
    assert mesures[0] == mesures[1], mesures

    cons1 = make_user("cons1@example.com", Role.CONSULTANT)
    client.force_login(cons1)
    poste = grand.postes.first()
    for url in (concours_url(grand), poste_url(poste)):
        n = JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED).count()
        response = client.get(url)
        assert response.status_code == 403
        assert "Publication 0" not in response.content.decode()
        assert JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED).count() == n + 1


# --------------------------------------------------------------------------------------
# Audit et contrat
# --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_audit_sync_lot1_sans_donnee_personnelle():
    source = FixtureSource(seed=1234, nb_candidats=20)
    sync_from_source(source, compute_hashes=False)
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    meta = entree.metadata
    assert meta["referentiels"]["crees"] == len(source.list_referentiels())
    assert meta["publications"]["importees"] == 1 and meta["refus_par_motif"] == {}
    texte = json.dumps(meta, ensure_ascii=False)
    for c in source.list_candidats():
        for valeur in (c.nom_complet, c.email, c.telephone, c.cin):
            assert valeur not in texte


def test_dto_compatibles_et_sources_par_defaut():
    """Les nouveaux champs ont des valeurs par défaut ; une source sans référentiel ni
    publication renvoie des listes vides."""
    dto = PosteConcoursDTO(
        "PC-00000000-0000-4000-8000-000000000001", "CB-00000000-0000-4000-8000-000000000002",
        "R", "Poste", "poste", "", "", 1, "NO", "", "", "", None, None, None,
    )  # fmt: skip
    assert dto.etapes == [] and dto.heure_limite is None and dto.niveau_etudes_code_site == ""
    assert isinstance(ReferentielDTO("secteur", 1, "X"), ReferentielDTO)
    assert PublicationDTO("RR-x", "PC-y", "resultats", "T", None).publiee is True


@pytest.mark.django_db
def test_candidats_et_pieces_conservent_leurs_donnees(synced):
    assert Candidat.objects.filter(source_id__regex=r"^U-[1-9][0-9]*$").count() == (
        Candidat.objects.count()
    )
    assert all(
        valider_source_id(identifiants.PIECE, sid)
        for sid in Piece.objects.values_list("source_id", flat=True)
    )

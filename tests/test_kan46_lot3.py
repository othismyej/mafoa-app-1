"""Tests d'acceptation de KAN-46, lot 3 — spontanées CVthèque, retraits, ``DatabaseSource``.

Les attentes sont fondées sur ``docs/specs/KAN-46-alignement-site.md`` (règles 54 à 80, CA52 à
CA70). Données fictives uniquement (``FixtureSource`` et sources de test en mémoire) ; aucun
appel IA.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.audit.models import AuditAction, JournalAudit
from apps.evaluation.decisions import ConfirmationRequise, DecisionError
from apps.evaluation.models import Anomalie, Decision
from apps.evaluation.services import record_decision
from apps.exports.candidatures import presence_sur_le_site
from apps.recruitment import spontanees as service
from apps.recruitment.models import Candidat, Candidature, DetailsSpontanee, Piece
from apps.recruitment.selectors import tableau_de_bord
from integrations.site_source.base import SiteSource, get_source
from integrations.site_source.checks import check_disparitions_max_pourcent
from integrations.site_source.dto import (
    CandidatDTO,
    CandidatureDTO,
    IdentifiantsSource,
    OffreEmploiDTO,
    OrganisationDTO,
    ProfilCVthequeDTO,
)
from integrations.site_source.fixture_source import FixtureSource
from integrations.site_source.router import SiteRouter
from integrations.site_source.stockage import cle_objet_autorisee
from integrations.site_source.sync import SyncError, sync_from_source

from .conftest import make_user
from .test_actions_en_lot import ref  # noqa: F401  (fixture des lots KAN-15)
from .test_candidatures_spontanees import by_attr
from .test_poste_candidatures import parse, row_ids

pytestmark = pytest.mark.django_db

S = Candidature.Statut
MOTIF = "Décision fictive motivée pour les tests du lot 3."
LISTE_SPONTANEES = reverse("recruitment:spontanees_liste")

# Identifiants de la fixture (règle 54) : P1 Salma (CV, jamais postulé), Anas (postule au
# cycle), Rim (CV retiré au cycle), Omar (sans CV), profil au nom vide, compte ayant postulé.
SALMA, ANAS, RIM, OMAR = "CP-900001", "CP-900002", "CP-900003", "CP-900004"
OFFRE_ANAS = "JA-9003"  # candidature d'Anas au cycle de vie
OFFRE_SUPPRIMEE = "JA-9002"
COMPTE_DESACTIVE, COMPTE_SUPPRIME = "U-2", "U-4"


@pytest.fixture
def dir1(db):
    return make_user("dir1@mafoa.test", Role.DIRECTION)


@pytest.fixture
def cons1(db):
    return make_user("cons1@mafoa.test", Role.CONSULTANT)


def sync(**kwargs):
    options = {k: kwargs.pop(k) for k in ("since", "forcer_disparitions", "actor") if k in kwargs}
    return sync_from_source(FixtureSource(**kwargs), compute_hashes=False, **options)


def cand(source_id) -> Candidature:
    return Candidature.objects.get(source_id=source_id)


def fiche(c) -> str:
    return reverse("recruitment:candidature_detail", args=[c.pk])


def marques(c, operation):
    return JournalAudit.objects.filter(
        action=AuditAction.UPDATE, object_id=str(c.pk), metadata__operation=operation
    )


def get(client, user, url):
    client.force_login(user)
    return client.get(url)


def liste_spontanees(client, user, **params) -> list[int]:
    client.force_login(user)
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return row_ids(parse(client.get(f"{LISTE_SPONTANEES}?{query}")))


# --------------------------------------------------------------------------------------
# Source de test en mémoire (garde-fou, empreinte de profil)
# --------------------------------------------------------------------------------------

ORG = "ET-00000000-0000-4000-8000-0000000000e1"


class SourceMemoire(SiteSource):
    """Une organisation, une offre ; candidats, candidatures et identifiants fournis."""

    name = "memoire"

    def __init__(self, candidats, candidatures, identifiants=None):
        self.candidats, self.candidatures, self.identifiants = candidats, candidatures, identifiants

    def list_organisations(self):
        return [OrganisationDTO(ORG, "Organisation fictive", "prive")]

    def list_concours(self):
        return []

    def list_postes(self):
        return []

    def list_offres(self):
        return [
            OffreEmploiDTO(
                "JO-1", ORG, "Offre fictive", "o-f", False, "", "CDI", "presentiel", "",
                "", 1, "", "", [], None, None, "ouverte", None,
            )
        ]  # fmt: skip

    def list_candidats(self, since=None):
        return list(self.candidats)

    def list_candidatures(self, since=None):
        return list(self.candidatures)

    def list_pieces(self, since=None):
        return []

    def list_identifiants(self):
        if self.identifiants is not None:
            return self.identifiants
        return IdentifiantsSource(
            candidatures=frozenset(a.source_id for a in self.candidatures),
            profils=frozenset(a.source_id for a in self.candidatures if a.type == "spontanee"),
            comptes=frozenset(c.source_id for c in self.candidats),
        )

    def read_piece(self, storage_key, *, max_bytes=None, timeout=None):
        raise FileNotFoundError(storage_key)


DATE = datetime(2026, 10, 1, 9, tzinfo=UTC)


def volume(n):
    candidats = [CandidatDTO(f"U-{i}", f"Fictif Volume{i}") for i in range(1, n + 1)]
    candidatures = [
        CandidatureDTO(f"JA-{i}", f"U-{i}", DATE, {}, offre_source_id="JO-1", type="offre")
        for i in range(1, n + 1)
    ]
    return candidats, candidatures


# --------------------------------------------------------------------------------------
# CA52 à CA58 — candidatures spontanées (profils CVthèque)
# --------------------------------------------------------------------------------------


def test_ca52_perimetre_des_spontanees():
    source = FixtureSource()
    sp = {a.source_id: a for a in source.list_candidatures() if a.type == "spontanee"}
    assert set(sp) == {SALMA, ANAS, RIM}
    ids = source.list_identifiants()
    assert OMAR in ids.profils and OMAR not in ids.candidatures  # P2 : sans CV
    ont_postule = {
        a.candidat_source_id for a in source.list_candidatures() if a.type != "spontanee"
    }
    assert not {a.candidat_source_id for a in sp.values()} & ont_postule  # P3 exclu
    sync()
    assert set(
        Candidature.objects.filter(type="spontanee").values_list("source_id", flat=True)
    ) == set(sp)
    # Le profil au nom complet vide n'est jamais importé ni listé.
    assert not Candidat.objects.filter(nom_complet="").exists()


def test_ca52_compte_ayant_postule_refuse():
    candidats = [CandidatDTO("U-1", "Fictive Une"), CandidatDTO("U-2", "Fictif Deux")]
    candidatures = [
        CandidatureDTO("JA-1", "U-1", DATE, {}, offre_source_id="JO-1", type="offre"),
        CandidatureDTO("CP-1", "U-1", DATE, {}, type="spontanee"),
        CandidatureDTO("CP-2", "U-2", DATE, {}, type="spontanee"),
    ]
    report = sync_from_source(SourceMemoire(candidats, candidatures), compute_hashes=False)
    assert report.refus_par_motif.get("a_deja_postule") == 1
    assert set(Candidature.objects.values_list("source_id", flat=True)) == {"JA-1", "CP-2"}


def test_ca53_profil_qui_postule_ensuite(client, dir1):
    sync()
    sp = cand(ANAS)
    record_decision(sp, dir1, S.VIVIER, MOTIF, confirmer_avertissements=True)
    avant_compteurs = service.compteurs_spontanees()
    assert sp.pk in liste_spontanees(client, dir1)

    report = sync(cycle_de_vie=True)
    sp.refresh_from_db()
    assert report.spontanees["sorties_a_postule"] == 1
    assert (sp.motif_hors_perimetre, sp.statut) == ("a_postule", S.VIVIER)
    assert sp.hors_perimetre_le is not None
    assert sp.decisions.count() == 1
    # Liste, compteurs et tableau de bord hors spontanées figées.
    assert sp.pk not in liste_spontanees(client, dir1)
    compteurs = service.compteurs_spontanees()
    # Rim sort aussi au même cycle (CV retiré).
    assert (compteurs.total, compteurs.vivier) == (avant_compteurs.total - 2, 0)
    assert tableau_de_bord().candidatures_spontanees == compteurs.total
    # Audit ``update`` de la sortie, acteur « synchronisation », statut conservé.
    (entree,) = marques(sp, "sortie_perimetre")
    assert entree.actor_repr == "synchronisation"
    assert entree.after["motif_hors_perimetre"] == "a_postule"
    assert entree.metadata["statut"] == S.VIVIER
    # Fiche : bandeau « dossier figé », pas de formulaire de décision.
    root = parse(get(client, dir1, fiche(sp)))
    (bandeau,) = by_attr(root, "data-fige", "a_postule")
    texte = bandeau.text()
    assert (
        "Ce candidat a postulé depuis à un poste ou une offre : dossier spontané figé au" in texte
    )
    assert timezone.localtime(sp.hors_perimetre_le).strftime("%d/%m/%Y") in texte
    assert not by_attr(root, "data-decision-form")
    assert by_attr(root, "data-decision-indisponible")
    # Refus serveur ``hors_perimetre`` (formulaire et service), tracé.
    response = client.post(
        reverse("recruitment:decision_enregistrer", args=[sp.pk]),
        {
            "decision": S.REJETEE,
            "motif": MOTIF,
            "statut_attendu": S.VIVIER,
            "derniere_decision_id": sp.decisions.get().pk,
        },
    )
    assert response.status_code == 400
    assert JournalAudit.objects.filter(metadata__refus="hors_perimetre").exists()
    with pytest.raises(DecisionError) as exc:
        record_decision(sp, dir1, S.REJETEE, MOTIF)
    assert exc.value.code == "hors_perimetre"
    assert Candidature.objects.get(pk=sp.pk).statut == S.VIVIER
    # La nouvelle candidature n'hérite de rien ; elle mène au dossier figé.
    ja = cand(OFFRE_ANAS)
    assert ja.candidat_id == sp.candidat_id and ja.statut == S.RECUE
    assert not Decision.objects.filter(candidature=ja).exists()
    assert not Anomalie.objects.filter(candidature=ja, candidature_liee=sp).exists()
    root = parse(get(client, dir1, fiche(ja)))
    (lien,) = by_attr(root, "data-dossier-spontane", str(sp.pk))
    assert "figée au" in lien.text()


def test_ca54_sortie_definitive_meme_si_la_candidature_disparait(dir1):
    sync()
    sync(cycle_de_vie=True)
    report = sync()  # JA-9003 n'existe plus au site
    sp, ja = cand(ANAS), cand(OFFRE_ANAS)
    assert sp.motif_hors_perimetre == "a_postule" and sp.hors_perimetre_le is not None
    assert report.spontanees["figees_ignorees"] == 1
    assert not marques(sp, "reintegration_perimetre").exists()
    assert ja.motif_absence == "supprimee"


def test_ca55_cv_retire_puis_redepose(client, dir1):
    sync()
    rim = cand(RIM)
    record_decision(rim, dir1, S.REJETEE, MOTIF)
    report = sync(cycle_de_vie=True)
    rim.refresh_from_db()
    assert report.spontanees["sorties_cv_retire"] == 1
    assert rim.motif_hors_perimetre == "cv_retire"
    assert rim.pk not in liste_spontanees(client, dir1)
    root = parse(client.get(fiche(rim)))
    assert by_attr(root, "data-fige", "cv_retire")
    report = sync()
    rim.refresh_from_db()
    assert report.spontanees["reintegrees"] == 1
    assert rim.hors_perimetre_le is None and rim.motif_hors_perimetre == ""
    assert rim.statut == S.REJETEE and rim.decisions.count() == 1
    assert rim.pk in liste_spontanees(client, dir1)
    assert marques(rim, "sortie_perimetre").count() == 1
    assert marques(rim, "reintegration_perimetre").count() == 1
    # Décisions de nouveau applicables (KAN-39 : rejetée → vivier, révision).
    with pytest.raises(ConfirmationRequise):
        record_decision(rim, dir1, S.VIVIER, MOTIF)


def test_ca56_situation_actuelle_et_filtres(client, dir1):
    sync()
    salma = cand(SALMA)
    d = salma.details_spontanee
    assert (d.fonction_souhaitee, d.secteur_souhaite, d.lieu_souhaite, d.disponibilite) == (
        "", "", "", "",
    )  # fmt: skip
    assert d.consentement_vivier is None
    assert d.poste_actuel == "Ingénieure hydraulicienne"
    assert (d.fonction_actuelle, d.secteur_actuel, d.pays_recherche) == (
        "ingenieur", "Eau et assainissement", "Maroc",
    )  # fmt: skip
    assert d.message.startswith("Ingénieure hydraulicienne") and d.experience_declaree == "5-10"
    rim = cand(RIM).details_spontanee
    assert rim.fonction_actuelle == "" and rim.fonction_actuelle_brute == "Achats / Supply Chain"
    # Colonnes de la règle 61.
    root = parse(get(client, dir1, LISTE_SPONTANEES))
    entetes = [n.text() for n in root.find_all(lambda n: n.tag == "th")]
    for libelle in ("Poste / fonction actuels", "Secteur actuel", "Pays de recherche"):
        assert any(libelle in e for e in entetes)
    assert not any("souhaité" in e for e in entetes)
    (ligne,) = [r for r in by_attr(root, "data-candidature-id", str(salma.pk))]
    assert "Maroc" in by_attr(ligne, "data-col", "pays")[0].text()
    assert "Ingénieure hydraulicienne" in by_attr(ligne, "data-col", "fonction")[0].text()
    # Filtres combinés en ET.
    anas, rim_c = cand(ANAS), cand(RIM)
    assert liste_spontanees(client, dir1, fonction="ingenieur") == [salma.pk]
    assert liste_spontanees(client, dir1, pays="Maroc") == [salma.pk, anas.pk]
    assert liste_spontanees(client, dir1, pays="Maroc", secteur="Électricité") == [anas.pk]
    assert liste_spontanees(client, dir1, fonction="technicien", pays="France") == []
    assert liste_spontanees(client, dir1, fonction="non_precisee") == [rim_c.pk]
    # Fiche : bloc « Situation et souhaits ».
    root = parse(client.get(fiche(salma)))
    (pays,) = by_attr(root, "data-situation", "pays")
    assert pays.text() == "Maroc"
    (consentement,) = by_attr(root, "data-souhait", "consentement")
    assert consentement.text() == "Non renseigné (non recueilli par le site)"
    assert by_attr(root, "data-consentement-absent")


def test_ca57_vivier_demande_toujours_confirmation(dir1):
    sync()
    salma = cand(SALMA)
    with pytest.raises(ConfirmationRequise) as exc:
        record_decision(salma, dir1, S.VIVIER, MOTIF)
    assert exc.value.avertissements == ["consentement_inconnu"]
    assert not salma.decisions.exists()
    record_decision(salma, dir1, S.VIVIER, MOTIF, confirmer_avertissements=True)
    entree = JournalAudit.objects.filter(action=AuditAction.DECISION).latest("id")
    assert entree.metadata["consentement_vivier"] == "inconnu"
    assert entree.metadata["avertissements_confirmes"] == ["consentement_inconnu"]


def test_ca58_empreinte_du_profil_date_la_mise_a_jour(client, dir1):
    maj = datetime(2026, 9, 1, 8, tzinfo=UTC)
    profil = ProfilCVthequeDTO(pays_recherche="Maroc")
    candidats = [CandidatDTO("U-1", "Fictive Profil")]

    def source(experiences):
        donnees = {"experiences": experiences}
        return SourceMemoire(
            candidats,
            [CandidatureDTO("CP-1", "U-1", DATE, donnees, type="spontanee", profil=profil, date_mise_a_jour=maj)],
        )  # fmt: skip

    t1, t2 = datetime(2026, 12, 1, 9, tzinfo=UTC), datetime(2027, 1, 15, 9, tzinfo=UTC)
    with mock.patch("django.utils.timezone.now", return_value=t1):
        sync_from_source(source([{"poste": "Agent fictif"}]), compute_hashes=False)
        sync_from_source(source([{"poste": "Agent fictif"}]), compute_hashes=False)
    d = DetailsSpontanee.objects.get()
    assert d.mise_a_jour_source_le == maj  # aucun changement d'empreinte
    with mock.patch("django.utils.timezone.now", return_value=t2):
        sync_from_source(
            source([{"poste": "Agent fictif"}, {"poste": "Technicien fictif"}]),
            compute_hashes=False,
        )
    d.refresh_from_db()
    assert d.mise_a_jour_source_le == t2
    c = Candidature.objects.get(source_id="CP-1")
    assert c.modifiee_source_le is None  # profil mis à jour sur place (règle 63, pas 46)
    assert service.fin_conservation(c) == date(2029, 1, 15)
    root = parse(get(client, dir1, fiche(c)))
    assert "15/01/2029" in by_attr(root, "data-fin-conservation")[0].text()


# --------------------------------------------------------------------------------------
# CA59 à CA64 — retraits et suppressions
# --------------------------------------------------------------------------------------


def _preselectionner(c, dir1):
    Candidature.objects.filter(pk=c.pk).update(statut=S.ELIGIBLE)
    c.refresh_from_db()
    return record_decision(c, dir1, S.PRESELECTIONNEE, MOTIF)


def test_ca59_candidature_retiree_du_site(client, dir1):
    sync()
    ja = cand(OFFRE_SUPPRIMEE)
    decision = _preselectionner(ja, dir1)
    Anomalie.objects.create(candidature=ja, type="autre", gravite="info", description="Fictive")
    nb_pieces = ja.pieces.count()
    sync(cycle_de_vie=True)
    ja.refresh_from_db()
    assert ja.motif_absence == "supprimee" and ja.absente_du_site_le is not None
    assert ja.statut == S.PRESELECTIONNEE and list(ja.decisions.all()) == [decision]
    assert ja.pieces.count() == nb_pieces and ja.anomalies.count() == 1
    (entree,) = marques(ja, "absence_site")
    assert entree.before == {"absente_du_site_le": None, "motif_absence": ""}
    assert entree.after["motif_absence"] == "supprimee"
    # Badge dans la liste et la fiche ; filtre « absentes ».
    liste = reverse("recruitment:offre_detail", args=[ja.offre_id])
    root = parse(get(client, dir1, liste))
    (badge,) = by_attr(root, "data-presence", "supprimee")
    assert badge.text() == "Retirée du site"
    assert row_ids(parse(client.get(f"{liste}?presence=absentes"))) == [ja.pk]
    assert ja.pk not in row_ids(parse(client.get(f"{liste}?presence=presentes")))
    root = parse(client.get(fiche(ja)))
    (bandeau,) = by_attr(root, "data-absence", "supprimee")
    assert "Retirée du site" in bandeau.text()
    # Export KAN-37 : colonne « Présence sur le site » réelle.
    attendu = timezone.localtime(ja.absente_du_site_le).strftime("%d/%m/%Y")
    assert presence_sur_le_site(ja) == f"Retirée du site (depuis le {attendu})"


def test_ca60_compte_supprime_et_compte_desactive(client, dir1):
    sync()
    report = sync(cycle_de_vie=True)
    supprime = Candidature.objects.filter(candidat__source_id=COMPTE_SUPPRIME)
    desactive = Candidature.objects.filter(candidat__source_id=COMPTE_DESACTIVE)
    assert supprime.exists() and desactive.exists()
    assert set(supprime.values_list("motif_absence", flat=True)) == {"compte_supprime"}
    assert set(desactive.values_list("motif_absence", flat=True)) == {"compte_desactive"}
    compte_supprime = Candidat.objects.get(source_id=COMPTE_SUPPRIME)
    compte_desactive = Candidat.objects.get(source_id=COMPTE_DESACTIVE)
    assert compte_supprime.compte_absent_le is not None
    assert compte_desactive.compte_absent_le is None
    assert compte_desactive.compte_desactive_le is not None
    assert report.disparitions == "appliquees"
    c = desactive.first()
    root = parse(get(client, dir1, fiche(c)))
    assert (
        by_attr(root, "data-absence", "compte_desactive")[0].text().startswith("Compte désactivé")
    )
    # Liste KAN-10 du poste : badge textuel.
    poste = c.poste_concours
    url = reverse("recruitment:poste_candidatures", args=[poste.concours_id, poste.pk])
    root = parse(client.get(f"{url}?presence=absentes"))
    assert c.pk in row_ids(root)
    assert by_attr(root, "data-presence", "compte_desactive")


def test_ca61_reapparition_leve_la_marque(dir1):
    sync()
    sync(cycle_de_vie=True)
    ja = cand(OFFRE_SUPPRIMEE)
    assert ja.absente_du_site_le is not None
    report = sync()
    ja.refresh_from_db()
    assert ja.absente_du_site_le is None and ja.motif_absence == ""
    (entree,) = marques(ja, "reapparition_site")
    assert entree.after == {"absente_du_site_le": None, "motif_absence": ""}
    assert report.disparitions_detail["candidatures"]["levees"] >= 1
    compte = Candidat.objects.get(source_id=COMPTE_SUPPRIME)
    assert compte.compte_absent_le is None
    assert (
        not Candidature.objects.filter(absente_du_site_le__isnull=False)
        .exclude(source_id=OFFRE_ANAS)
        .exists()
    )


def test_ca62_garde_fou_suspend_puis_forcage_trace(dir1):
    candidats, candidatures = volume(100)
    sync_from_source(SourceMemoire(candidats, candidatures), compute_hashes=False)
    reste = SourceMemoire(candidats, candidatures[:70])
    report = sync_from_source(reste, compute_hashes=False)
    assert report.disparitions == "suspendues"
    detail = report.disparitions_detail["candidatures"]
    assert (detail["importes"], detail["a_marquer"], detail["marques"]) == (100, 30, 0)
    assert not Candidature.objects.filter(absente_du_site_le__isnull=False).exists()
    meta = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id").metadata
    assert meta["disparitions"] == "suspendues"
    assert meta["disparitions_detail"]["candidatures"]["a_marquer"] == 30
    assert meta["forcer_disparitions"] is False
    # Ensemble vide : suspendu aussi.
    vide = SourceMemoire([], [], IdentifiantsSource())
    assert sync_from_source(vide, compute_hashes=False).disparitions == "suspendues"
    assert not Candidature.objects.filter(absente_du_site_le__isnull=False).exists()
    # Forçage sans auteur : refusé, rien n'est marqué.
    with pytest.raises(SyncError, match="admin ou direction"):
        sync_from_source(reste, compute_hashes=False, forcer_disparitions=True)
    assert not Candidature.objects.filter(absente_du_site_le__isnull=False).exists()
    # Forçage humain, tracé dans l'audit avec son auteur et son motif.
    report = sync_from_source(
        reste,
        compute_hashes=False,
        forcer_disparitions=True,
        actor=dir1,
        motif_forcage="Retraits confirmés par le site.",
    )
    assert report.disparitions == "forcees"
    assert Candidature.objects.filter(absente_du_site_le__isnull=False).count() == 30
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert entree.actor_id == dir1.pk
    assert entree.metadata["forcer_disparitions"] is True
    assert entree.metadata["disparitions"] == "forcees"
    assert entree.metadata["motif_forcage"] == "Retraits confirmés par le site."
    marque = JournalAudit.objects.filter(metadata__operation="absence_site").latest("id")
    assert marque.actor_id == dir1.pk


def test_ca62_commande_forcer_disparitions(capsys, dir1):
    call_command(
        "sync_site", "--forcer-disparitions", "--acteur", "DIR1@mafoa.test", "--motif", "Vu."
    )
    out = capsys.readouterr().out
    assert "Garde-fou des disparitions forcé (tracé)." in out
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert entree.actor_id == dir1.pk
    assert entree.metadata["forcer_disparitions"] is True
    assert entree.metadata["motif_forcage"] == "Vu."


def test_ca62_commande_forcer_sans_acteur_valide_refusee(dir1, cons1):
    inactif = make_user("inactif@mafoa.test", Role.DIRECTION)
    inactif.is_active = False
    inactif.save()
    for args in (
        (),
        ("--acteur", "inconnu@mafoa.test"),
        ("--acteur", cons1.email),
        ("--acteur", inactif.email),
    ):
        with pytest.raises(CommandError):
            call_command("sync_site", "--forcer-disparitions", *args)
    with pytest.raises(CommandError, match="--forcer-disparitions"):
        call_command("sync_site", "--acteur", dir1.email)
    assert not JournalAudit.objects.filter(action=AuditAction.SYNC).exists()


@pytest.mark.parametrize("valeur", [0, 101, -5, "20", True, None])
def test_ca62_seuil_invalide_refuse_au_demarrage(valeur):
    with override_settings(SYNC_DISPARITIONS_MAX_POURCENT=valeur):
        (erreur,) = check_disparitions_max_pourcent()
    assert erreur.id == "site_source.E001"


def test_ca62_seuil_valide():
    assert settings.SYNC_DISPARITIONS_MAX_POURCENT == 20
    assert check_disparitions_max_pourcent() == []


def test_ca63_synchronisation_incrementale_ne_marque_rien():
    sync()
    report = sync(cycle_de_vie=True, since=timezone.now() - timedelta(days=3650))
    assert report.disparitions == "incrementale" and report.disparitions_detail == {}
    assert not Candidature.objects.filter(absente_du_site_le__isnull=False).exists()
    assert not Candidat.objects.filter(compte_absent_le__isnull=False).exists()
    assert (
        not Piece.objects.filter(absente_du_site_le__isnull=False)
        .exclude(source_id__contains="-ancien-")
        .exists()
    )


def test_ca64_decision_sur_candidature_absente(client, dir1):
    sync()
    sync(cycle_de_vie=True)
    ja = cand(OFFRE_SUPPRIMEE)
    with pytest.raises(ConfirmationRequise) as exc:
        record_decision(ja, dir1, S.ELIGIBLE, MOTIF)
    assert "candidature_absente_du_site" in exc.value.avertissements
    assert not ja.decisions.exists()
    # Depuis la fiche : avertissement affiché, puis confirmation.
    url = reverse("recruitment:decision_enregistrer", args=[ja.pk])
    client.force_login(dir1)
    data = {"decision": S.ELIGIBLE, "motif": MOTIF, "statut_attendu": ja.statut}
    response = client.post(url, data)
    assert "n’est plus présente sur le site" in response.content.decode()
    assert not ja.decisions.exists()
    response = client.post(url, {**data, "confirmer_avertissements": "1"})
    assert response.status_code == 302
    entree = JournalAudit.objects.filter(action=AuditAction.DECISION).latest("id")
    assert "candidature_absente_du_site" in entree.metadata["avertissements_confirmes"]


def test_ca64_spontanee_absente_avertit_aussi(dir1):
    sync()
    salma = cand(SALMA)
    Candidature.objects.filter(pk=salma.pk).update(
        absente_du_site_le=timezone.now(), motif_absence="supprimee"
    )
    salma.refresh_from_db()
    with pytest.raises(ConfirmationRequise) as exc:
        record_decision(salma, dir1, S.REJETEE, MOTIF)
    assert exc.value.avertissements == ["candidature_absente_du_site"]


# --------------------------------------------------------------------------------------
# CA65 à CA69 — DatabaseSource préparée
# --------------------------------------------------------------------------------------


def test_ca65_database_source_non_configuree():
    """KAN-26 : ``DatabaseSource`` est branchée ; sans ``SITE_DATABASE_URL`` (alias ``site``
    absent), ``get_source("database")`` refuse avec un message de configuration (tests de la
    source sur la base simulée : ``tests/test_kan26_27_database_source.py``)."""
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured, match="SITE_DATABASE_URL"):
        get_source("database")
    assert "site" not in settings.DATABASES


@pytest.mark.parametrize(
    "cle",
    ["media/concour_applications/x/y/u-abc/f.pdf", "media/cv/u-abc/f.docx", "media/resumes/f.pdf"],
)
def test_ca66_prefixes_autorises(cle):
    assert cle_objet_autorisee(cle)


@pytest.mark.parametrize(
    "cle",
    [
        "media/profile_picture/u-abc/p.jpg",
        "media/profile_pictures/p.png",
        "media/tmp/uploads/x.pdf",
        "media/cv/../profile_picture/p.jpg",
        "concour_applications/f.pdf",
        "media/cv/",
        "",
        None,
        " media/cv/f.pdf",
    ],
)
def test_ca66_prefixes_refuses(cle):
    assert not cle_objet_autorisee(cle)


def _modele(app_label):
    return SimpleNamespace(_meta=SimpleNamespace(app_label=app_label))


def test_ca67_router_lecture_seule():
    router = SiteRouter()
    with pytest.raises(PermissionError):
        router.db_for_write(_modele("site_db"))
    assert router.db_for_read(_modele("site_db")) == "site"
    assert router.allow_migrate("site", "recruitment") is False
    assert router.allow_migrate("site", "site_db") is False
    assert router.allow_migrate("default", "site_db") is False
    # Rien ne change pour ``default``.
    assert router.db_for_read(_modele("recruitment")) is None
    assert router.db_for_write(_modele("recruitment")) is None
    assert router.allow_migrate("default", "recruitment") is None
    assert "integrations.site_source.router.SiteRouter" in settings.DATABASE_ROUTERS


def test_ca69_document_database_source():
    doc = (settings.BASE_DIR / "docs" / "site" / "database-source.md").read_text(encoding="utf-8")
    for methode in (
        "list_organisations", "list_concours", "list_postes", "list_offres", "list_candidats",
        "list_candidatures", "list_pieces", "list_referentiels", "list_publications",
        "list_identifiants", "read_piece",
    ):  # fmt: skip
        assert f"`{methode}" in doc, methode
    for attendu in ("mafoa_ro", "CREATE VIEW", "GRANT SELECT", "since", "10 min"):
        assert attendu in doc, attendu


# --------------------------------------------------------------------------------------
# CA70 — audit ``sync`` sans donnée personnelle
# --------------------------------------------------------------------------------------


def test_ca70_audit_sync_compteurs_sans_donnee_personnelle():
    source = FixtureSource(cycle_de_vie=True)
    sync()
    sync_from_source(source, compute_hashes=False)
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    meta = entree.metadata
    for cle in (
        "refus_par_motif", "referentiels", "cv_remplaces", "dossiers_modifies_source",
        "absences_detail", "spontanees", "disparitions", "disparitions_detail",
        "forcer_disparitions",
    ):  # fmt: skip
        assert cle in meta, cle
    assert meta["spontanees"]["sorties_a_postule"] == 1
    assert meta["disparitions_detail"]["candidatures"]["marques"] >= 4
    texte = json.dumps(meta, ensure_ascii=False) + entree.object_repr
    valeurs = []
    for c in FixtureSource().list_candidats():
        valeurs += [c.nom_complet, c.email, c.telephone, c.cin]
        if c.date_naissance:
            valeurs += [c.date_naissance.isoformat(), c.date_naissance.strftime("%d/%m/%Y")]
    valeurs += [p.storage_key for p in FixtureSource().list_pieces()]
    for valeur in filter(None, valeurs):
        assert valeur not in texte, valeur
    # Entrées ``update`` des marques : sans nom non plus.
    for e in JournalAudit.objects.filter(
        action=AuditAction.UPDATE, metadata__operation__in=["absence_site", "sortie_perimetre"]
    ):
        assert e.object_repr.split(" #")[0] in ("Candidature", "Candidat", "Pièce")
        assert e.actor_repr == "synchronisation"


# --------------------------------------------------------------------------------------
# Permissions des vues modifiées
# --------------------------------------------------------------------------------------


def _urls_modifiees():
    sync()
    ja = cand(OFFRE_SUPPRIMEE)
    ca = Candidature.objects.filter(type="concours").first()
    poste = ca.poste_concours
    return [
        LISTE_SPONTANEES + "?pays=Maroc",
        reverse("recruitment:poste_candidatures", args=[poste.concours_id, poste.pk])
        + "?presence=absentes",
        reverse("recruitment:offre_detail", args=[ja.offre_id]) + "?presence=absentes",
        fiche(ja),
        fiche(cand(SALMA)),
        reverse("exports:poste_candidatures_xlsx", args=[poste.concours_id, poste.pk])
        + "?presence=absentes",
    ]


def test_permissions_vues_modifiees(client, dir1, cons1):
    urls = _urls_modifiees()
    for url in urls:
        assert get(client, dir1, url).status_code == 200, url
    for url in urls:
        response = get(client, cons1, url)
        assert response.status_code == 403, url
    assert JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED).count() >= len(urls)
    client.logout()
    for url in urls:
        response = client.get(url)
        assert response.status_code == 302 and "login" in response.url, url


def test_permission_decision_sur_spontanee_figee(client, dir1, cons1):
    sync()
    sync(cycle_de_vie=True)
    sp = cand(ANAS)
    client.force_login(cons1)
    url = reverse("recruitment:decision_enregistrer", args=[sp.pk])
    assert client.post(url, {"decision": S.REJETEE, "motif": MOTIF}).status_code == 403
    assert not sp.decisions.exists()


def test_contrat_identifiants_frozen():
    ids = FixtureSource().list_identifiants()
    assert isinstance(ids, IdentifiantsSource)
    assert all(isinstance(v, frozenset) for v in asdict(ids).values())


def test_ca64_lot_signale_les_candidatures_absentes():
    """KAN-15 : une candidature absente est un avertissement du lot, à inclure ou exclure."""
    from apps.evaluation import decisions, lots

    assert decisions.AVERTISSEMENT_ABSENTE in lots.AVERTISSEMENTS_LOT
    assert lots.avertissements_candidature(S.PRESELECTIONNEE, None, "eligible", absente=True) == [
        decisions.AVERTISSEMENT_ABSENTE
    ]
    assert lots.avertissements_candidature(S.PRESELECTIONNEE, None, "eligible") == []
    assert lots.CODES_ECHEC["hors_perimetre"] == lots.ECHEC_TRANSITION


# --------------------------------------------------------------------------------------
# Relecture de conformité (PR #28)
# --------------------------------------------------------------------------------------


def _spontanees(n):
    candidats = [CandidatDTO(f"U-{i}", f"Fictif Profil{i}") for i in range(1, n + 1)]
    candidatures = [
        CandidatureDTO(f"CP-{i}", f"U-{i}", DATE, {}, type="spontanee") for i in range(1, n + 1)
    ]
    return candidats, candidatures


def _ids_sans_cp(candidats, candidatures, garder=()):
    """Identifiants d'une source qui omet des ``CP-`` du périmètre mais renvoie les profils."""
    return IdentifiantsSource(
        candidatures=frozenset(garder),
        profils=frozenset(a.source_id for a in candidatures),
        comptes=frozenset(c.source_id for c in candidats),
    )


def test_garde_fou_cv_retire_source_qui_omet_les_cp(dir1):
    candidats, candidatures = _spontanees(12)
    sync_from_source(SourceMemoire(candidats, candidatures), compute_hashes=False)
    omet = SourceMemoire(candidats, candidatures, _ids_sans_cp(candidats, candidatures))
    report = sync_from_source(omet, compute_hashes=False)
    detail = report.disparitions_detail["spontanees_cv_retire"]
    assert (detail["etat"], detail["importes"], detail["a_marquer"]) == ("suspendues", 12, 12)
    assert report.disparitions == "suspendues"
    assert report.spontanees["sorties_cv_retire"] == 0
    assert not Candidature.objects.filter(hors_perimetre_le__isnull=False).exists()
    # Proportion : 3 sur 12 (25 %) suspendu ; 2 sur 12 (17 %) appliqué.
    garder = [a.source_id for a in candidatures[3:]]
    trois = SourceMemoire(candidats, candidatures, _ids_sans_cp(candidats, candidatures, garder))
    assert sync_from_source(trois, compute_hashes=False).disparitions == "suspendues"
    assert not Candidature.objects.filter(hors_perimetre_le__isnull=False).exists()
    garder = [a.source_id for a in candidatures[2:]]
    deux = SourceMemoire(candidats, candidatures, _ids_sans_cp(candidats, candidatures, garder))
    report = sync_from_source(deux, compute_hashes=False)
    assert report.disparitions_detail["spontanees_cv_retire"]["etat"] == "appliquees"
    assert Candidature.objects.filter(motif_hors_perimetre="cv_retire").count() == 2
    # Forçage humain : toutes sortent, l'auteur est tracé.
    report = sync_from_source(omet, compute_hashes=False, forcer_disparitions=True, actor=dir1)
    assert report.disparitions_detail["spontanees_cv_retire"]["etat"] == "forcees"
    assert Candidature.objects.filter(motif_hors_perimetre="cv_retire").count() == 12
    sortie = JournalAudit.objects.filter(metadata__operation="sortie_perimetre").latest("id")
    assert sortie.actor_id == dir1.pk


def test_synchro_incrementale_candidature_nouvelle_d_un_compte_inchange():
    """Un compte déjà importé postule sans modifier son profil : absent du lot des candidats
    (``updated_at > since``), il est retrouvé en base ; la synchronisation aboutit."""
    candidats, candidatures = volume(2)
    sync_from_source(SourceMemoire(candidats, candidatures[1:]), compute_hashes=False)
    assert Candidat.objects.filter(source_id="U-1").exists()  # compte importé, sans candidature

    class Incrementale(SourceMemoire):
        def list_candidats(self, since=None):
            return [] if since is not None else super().list_candidats(since)

    nouvelle = CandidatureDTO("JA-50", "U-1", DATE, {}, offre_source_id="JO-1", type="offre")
    report = sync_from_source(
        Incrementale(candidats, [nouvelle]),
        compute_hashes=False,
        since=timezone.now() - timedelta(minutes=10),
    )
    assert report.disparitions == "incrementale"
    ja = cand("JA-50")
    assert ja.candidat.source_id == "U-1"
    assert Candidat.objects.filter(source_id="U-1").count() == 1
    # Compte inconnu de l'application : toujours un échec explicite.
    inconnue = CandidatureDTO("JA-51", "U-99", DATE, {}, offre_source_id="JO-1", type="offre")
    with pytest.raises(SyncError, match="U-99"):
        sync_from_source(
            Incrementale(candidats, [inconnue]),
            compute_hashes=False,
            since=timezone.now() - timedelta(minutes=10),
        )


class SourceSansIdentifiants(SourceMemoire):
    def list_identifiants(self):
        return None


def test_presence_non_verifiee_export_et_filtre(client, dir1):
    from apps.recruitment.filters import CandidatureFilter

    candidats, candidatures = volume(2)
    sync_from_source(SourceSansIdentifiants(candidats, candidatures), compute_hashes=False)
    ja = cand("JA-1")
    assert ja.presence_verifiee_le is None
    assert presence_sur_le_site(ja) == "Non vérifiée"
    qs = Candidature.objects.filter(source_id__in=["JA-1", "JA-2"])

    def filtre(presence):
        flt = CandidatureFilter(presence=presence)
        return set(flt.apply(qs).values_list("source_id", flat=True))

    assert filtre("presentes") == set()
    assert filtre("non_verifiees") == {"JA-1", "JA-2"}
    assert filtre("absentes") == set()
    # Synchronisation complète avec identifiants : présence vérifiée.
    sync_from_source(SourceMemoire(candidats, candidatures), compute_hashes=False)
    ja.refresh_from_db()
    assert ja.presence_verifiee_le is not None
    assert presence_sur_le_site(ja) == "Présente"
    assert filtre("presentes") == {"JA-1", "JA-2"}
    assert filtre("non_verifiees") == set()


def test_requete_en_lecture():
    from integrations.site_source.router import requete_en_lecture

    for sql in (
        "SELECT 1",
        '  select "a"."id" FROM "mafoa_ro"."profils" "a" WHERE "a"."nom" = \'UPDATE x\'',
        "WITH t AS (SELECT 1 AS x) SELECT x FROM t",
        "(SELECT 1) UNION (SELECT 2);",
        "SELECT 1 -- DELETE\n",
    ):
        assert requete_en_lecture(sql), sql
    for sql in (
        "UPDATE t SET a = 1",
        "INSERT INTO t VALUES (1)",
        "DELETE FROM t",
        "WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d",
        "SELECT * INTO copie FROM t",
        "SELECT * FROM t FOR UPDATE",
        "SELECT 1; DROP TABLE t",
        "SET ROLE postgres",
        "TRUNCATE t",
        "",
        None,
    ):
        assert not requete_en_lecture(sql), sql


def test_garde_lecture_seule_installee_sur_l_alias_site():
    from django.db import connection
    from django.db.backends.signals import connection_created

    from integrations.site_source.router import refuser_hors_lecture

    site = SimpleNamespace(alias="site", execute_wrappers=[])
    autre = SimpleNamespace(alias="default", execute_wrappers=[])
    connection_created.send(sender=None, connection=site)
    connection_created.send(sender=None, connection=site)
    connection_created.send(sender=None, connection=autre)
    assert site.execute_wrappers == [refuser_hors_lecture]
    assert autre.execute_wrappers == []
    # Sur une vraie connexion : lecture acceptée, écriture refusée avant la base.
    with connection.execute_wrapper(refuser_hors_lecture), connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        assert cursor.fetchone() == (1,)
        with pytest.raises(PermissionError, match="lecture seule"):
            cursor.execute("UPDATE recruitment_candidature SET statut = statut")


def test_lecture_des_pieces_derriere_la_liste_blanche(client, dir1):
    from apps.documents import lecture
    from integrations.site_source.base import CleNonAutorisee, lire_piece

    spaces = SourceMemoire([], [])
    with pytest.raises(CleNonAutorisee):
        lire_piece(spaces, "media/profile_pictures/fictive.jpg")
    with pytest.raises(FileNotFoundError):
        lire_piece(spaces, "media/cv/fictif.pdf")  # autorisée : la source est appelée
    fixture = FixtureSource()
    assert fixture.cle_autorisee("fixture://media/x.pdf")
    for cle in ("media/cv/x.pdf", "fixture://", "fixture://../x", "fixture://a//b"):
        assert not fixture.cle_autorisee(cle)
    # Visionneuse et lecture IA : même chemin commun.
    sync()
    piece = Piece.objects.filter(candidature__type="concours").order_by("pk").first()
    Piece.objects.filter(pk=piece.pk).update(storage_key="media/profile_pictures/fictive.jpg")
    piece.refresh_from_db()
    with mock.patch.object(FixtureSource, "read_piece") as lu:
        client.force_login(dir1)
        url = reverse("recruitment:piece_contenu", args=[piece.candidature_id, piece.pk])
        response = client.get(url)
        assert response.status_code == 403
        with pytest.raises(lecture._Arret) as exc:
            lecture._lire_contenu(piece)
        assert exc.value.code == "cle_non_autorisee"
        assert not lu.called
    entree = JournalAudit.objects.filter(metadata__piece_id=piece.pk).latest("id")
    assert entree.metadata["resultat"] == "cle_non_autorisee"
    assert "profile_pictures" not in json.dumps(entree.metadata)


def test_synchro_ignore_une_piece_hors_liste_blanche():
    class AvecPhoto(SourceMemoire):
        def list_pieces(self, since=None):
            from integrations.site_source.dto import PieceDTO

            return [
                PieceDTO(
                    "JA-1-cv-0123456789ab", "JA-1", "cv", "photo.jpg",
                    "media/profile_pictures/fictive.jpg", "image/jpeg", DATE,
                )
            ]  # fmt: skip

    candidats, candidatures = volume(1)
    report = sync_from_source(AvecPhoto(candidats, candidatures), compute_hashes=True)
    # KAN-27 : comptée à part (clé refusée) et signalée par une anomalie sur la candidature.
    assert report.pieces_cle_refusee == ["JA-1-cv-0123456789ab"]
    assert report.pieces_ignorees == []
    assert not Piece.objects.exists()
    from apps.evaluation.models import Anomalie

    assert Anomalie.objects.get().type == "piece_emplacement_non_autorise"


# --- Lots : seuls les avertissements montrés à la préparation sont confirmés -----------


def _lot(client, user, poste, cands, action="convoquee"):
    from .test_actions_en_lot import jeton, recap

    return jeton(recap(client, user, poste, action, cands))


def _absente(c):
    Candidature.objects.filter(pk=c.pk).update(
        absente_du_site_le=timezone.now(), motif_absence="supprimee"
    )


def test_lot_nouvel_avertissement_apres_preparation_non_confirme(client, direction_user, ref):  # noqa: F811 (fixture importée)
    from .test_actions_en_lot import executer

    # G : signalée à la préparation pour une anomalie haute (incluse par l'utilisateur).
    token = _lot(client, direction_user, ref.p1, [ref.G])
    _absente(ref.G)  # devenue absente du site après la préparation
    executer(client, ref.p1, token, "convoquee", choix={"anomalie_haute": "inclure"})
    assert not Decision.objects.filter(candidature=ref.G, lot_id__isnull=False).exists()
    fin = JournalAudit.objects.filter(metadata__etape="termine").latest("id")
    assert ref.G.pk in fin.metadata["echecs_ids"]["nouvel_avertissement"]


def test_record_decision_en_lot_refuse_un_avertissement_non_montre(direction_user, ref):  # noqa: F811 (fixture importée)
    _absente(ref.G)
    ref.G.refresh_from_db()
    with pytest.raises(ConfirmationRequise) as exc:
        record_decision(
            ref.G, direction_user, S.CONVOQUEE, MOTIF,
            confirmer_avertissements=True, lot_id="lot-fictif",
            avertissements_lot=["anomalie_haute"],
        )  # fmt: skip
    assert exc.value.avertissements == ["candidature_absente_du_site"]
    assert not ref.G.decisions.filter(lot_id__isnull=False).exists()


def test_lot_candidature_absente_exclure_puis_inclure(client, direction_user, ref):  # noqa: F811 (fixture importée)
    from .test_actions_en_lot import executer, recap

    _absente(ref.B)
    response = recap(client, direction_user, ref.p1, "convoquee", [ref.B, ref.H])
    assert "Absentes du site" in response.content.decode()
    from .test_actions_en_lot import jeton

    choix = {"candidature_absente_du_site": "exclure"}
    executer(client, ref.p1, jeton(response), "convoquee", choix=choix)
    assert not Decision.objects.filter(candidature=ref.B, lot_id__isnull=False).exists()
    assert Decision.objects.filter(candidature=ref.H, lot_id__isnull=False).exists()
    # Nouveau lot : la candidature absente est incluse, avertissement confirmé et tracé.
    token = _lot(client, direction_user, ref.p1, [ref.B])
    executer(client, ref.p1, token, "convoquee", choix={"candidature_absente_du_site": "inclure"})
    decision = Decision.objects.get(candidature=ref.B, lot_id__isnull=False)
    entree = JournalAudit.objects.filter(
        action=AuditAction.DECISION, object_id=str(decision.candidature_id)
    ).latest("id")
    assert "candidature_absente_du_site" in entree.metadata["avertissements_confirmes"]


def test_document_database_source_coherent():
    """Toute vue ``mafoa_ro`` citée est créée au §4 ; privilèges et vérification documentés."""
    import re

    doc = (settings.BASE_DIR / "docs" / "site" / "database-source.md").read_text(encoding="utf-8")
    citees = set(re.findall(r"mafoa_ro\.([a-z_]+)", doc))
    creees = set(re.findall(r"CREATE (?:VIEW|FUNCTION) mafoa_ro\.([a-z_]+)", doc))
    assert citees - creees <= {"biais"}  # vue future, vague 2
    for attendu in (
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
        "REVOKE TEMPORARY ON DATABASE",
        "ALTER ROLE mafoa_lecture SET default_transaction_read_only = on",
        "has_table_privilege",
        "jsonb_build_object",
        "WHERE q.a_postule OR",
        "KAN-45",
        "À valider par le PO et le DPO",
    ):
        assert attendu in doc, attendu
    assert "profile_snapshot - " not in doc  # plus de liste d'exclusion

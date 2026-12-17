"""Tests d'acceptation de KAN-22 / KAN-31 — Conservation, purge, droits des personnes et
anonymisation du journal d'audit.

Attentes fondées sur ``docs/specs/KAN-22-31-conservation-purge.md``. Toutes les données sont
fictives (domaine exemple.test, CIN et téléphones inventés, IP de documentation RFC 5737 et
RFC 3849). Aucun appel IA réel (traces ``AppelIA`` créées à la main), aucun accès au stockage.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from ai.models import AppelIA
from apps.accounts.models import Role
from apps.adequation.models import AnalyseAdequation
from apps.audit import anonymisation
from apps.audit.models import AppendOnlyError, AuditAction, JournalAudit
from apps.audit.services import log
from apps.conformite import checks as conformite_checks
from apps.conformite import droits, exclusions, purge
from apps.conformite.models import ExclusionSynchronisation, VersionCleExclusion
from apps.conformite.tasks import purge_quotidienne
from apps.documents.models import Extraction
from apps.evaluation.models import (
    Anomalie,
    CorrectionNote,
    Critere,
    Decision,
    GrilleEvaluation,
    Score,
    ScoreCritere,
    VerificationEligibilite,
)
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
from integrations.site_source.dto import CandidatureDTO
from integrations.site_source.fixture_source import FixtureSource
from integrations.site_source.sync import sync_from_source

from .conftest import make_user

pytestmark = pytest.mark.django_db

PASSWORD = "Mot-de-passe-solide-42"
NOM = "Zineb Testkan"
EMAIL = "zineb.testkan@exemple.test"
CIN = "ZT123456"
TEL = "0612345678"
MESSAGE = "Message libre fictif : disponible immédiatement, mobilité Agadir."
NOMINATIF = ("Zineb", "Testkan", "testkan", EMAIL, CIN, TEL, "Agadir")
IP4 = "203.0.113.57"
IP6 = "2001:db8:abcd:12:3456::1"
S = Candidature.Statut


def maintenant():
    return timezone.now()


def plus_tard(jours: int = 800):
    """Date de référence dans le futur : évite de reculer les dates en base (ajout seul)."""
    return timezone.now() + timedelta(days=jours)


# --------------------------------------------------------------------------------------
# Jeu de données fictif
# --------------------------------------------------------------------------------------


@pytest.fixture
def admin1(db):
    return make_user("admin1@mafoa.test", Role.ADMIN)


@pytest.fixture
def dir1(db):
    return make_user("dir1@mafoa.test", Role.DIRECTION)


@pytest.fixture
def org(db):
    return Organisation.objects.create(nom="SRM Fictive Sud", type=Organisation.Type.PUBLIC)


def creer_concours(org, *, statut=Concours.Statut.TERMINE, cloture: date | None = None):
    concours = Concours.objects.create(
        organisation=org, intitule="Concours fictif", statut=statut, date_limite=cloture
    )
    poste = PosteConcours.objects.create(
        concours=concours, intitule="Ingénieur fictif", date_limite=cloture
    )
    return concours, poste


def creer_candidat(nom=NOM, email=EMAIL, cin=CIN, tel=TEL, **kw):
    return Candidat.objects.create(nom_complet=nom, email=email, cin=cin, telephone=tel, **kw)


def candidature_concours(candidat, poste, *, depot=None, **kw):
    return Candidature.objects.create(
        candidat=candidat,
        poste_concours=poste,
        date_candidature=depot or maintenant() - timedelta(days=30),
        **kw,
    )


def dossier_complet(candidature, auteur, poste=None):
    """Rattache à la candidature toutes les données que l'application peut détenir."""
    piece = Piece.objects.create(
        candidature=candidature,
        type=Piece.Type.CV,
        nom_fichier="CV.pdf",
        storage_key="fixture://cv-fictif.pdf",
        sha256="a" * 64,
    )
    Extraction.objects.create(
        piece=piece, statut=Extraction.Statut.TERMINEE, texte=f"CV de {NOM}", donnees={"nom": NOM}
    )
    VerificationEligibilite.objects.create(
        candidature=candidature, resultat="eligible", moteur_version="test"
    )
    Anomalie.objects.create(
        candidature=candidature,
        piece=piece,
        type=Anomalie.Type.AUTRE,
        gravite=Anomalie.Gravite.INFO,
        description="Anomalie fictive",
    )
    AppelIA.objects.create(
        tache="lecture_piece",
        modele="modele-test",
        prompt_nom="lecture",
        prompt_version="1",
        entree={"user": "[NOM_1] texte pseudonymisé"},
        sortie={"ok": True},
        statut=AppelIA.Statut.SUCCES,
        piece=piece,
    )
    AppelIA.objects.create(
        tache="notation",
        modele="modele-test",
        prompt_nom="notation",
        prompt_version="1",
        entree={"user": "texte"},
        statut=AppelIA.Statut.SUCCES,
        candidature=candidature,
    )
    if poste is not None:
        grille = GrilleEvaluation.objects.create(
            nom="Grille fictive",
            concours=poste.concours,
            poste_concours=poste,
            statut=GrilleEvaluation.Statut.ACTIVE,
        )
        critere = Critere.objects.create(grille=grille, code="k1", libelle="Expérience")
        score = Score.objects.create(
            candidature=candidature,
            grille=grille,
            statut=Score.Statut.TERMINEE,
            origine=Score.Origine.IA,
        )
        note = ScoreCritere.objects.create(score=score, critere=critere)
        CorrectionNote.objects.create(
            score_critere=note,
            auteur=auteur,
            etat_avant="a_verifier",
            etat_apres="evalue",
            note_apres=10,
            motif=f"Correction concernant {NOM}",
        )
    Decision.objects.create(
        candidature=candidature, auteur=auteur, decision=S.ELIGIBLE, motif=f"Dossier de {NOM} ok"
    )
    return piece


def compter_tables() -> dict:
    modeles = (
        Candidat,
        Candidature,
        DetailsSpontanee,
        Piece,
        Extraction,
        VerificationEligibilite,
        Score,
        ScoreCritere,
        CorrectionNote,
        Decision,
        Anomalie,
        AnalyseAdequation,
        AppelIA,
        JournalAudit,
        ExclusionSynchronisation,
        LogEntry,
    )
    return {m.__name__: m.objects.count() for m in modeles}


def texte_journal(qs=None) -> str:
    qs = JournalAudit.objects.all() if qs is None else qs
    return json.dumps(
        list(qs.values("actor_repr", "object_repr", "before", "after", "metadata")),
        ensure_ascii=False,
        default=str,
    ).casefold()


def assert_sans_donnee_personnelle(qs) -> None:
    texte = texte_journal(qs)
    for valeur in NOMINATIF:
        assert valeur.casefold() not in texte, valeur


# --------------------------------------------------------------------------------------
# CA1 à CA5 — Durées de conservation
# --------------------------------------------------------------------------------------


def test_ca1_concours_purge_apres_cloture_plus_duree(org, admin1):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=10))
    c = candidature_concours(creer_candidat(), poste)
    # Avant l'échéance (clôture + 730 j) : rien.
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(700))
    assert rapport.compteurs["candidatures"] == 0 and Candidature.objects.filter(pk=c.pk).exists()
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(730))
    assert rapport.compteurs["candidatures"] == 1
    assert not Candidature.objects.filter(pk=c.pk).exists()
    assert not Candidat.objects.exists()


def test_ca1_derniere_decision_prolonge_la_conservation(org, admin1):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=400))
    c = candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=500))
    Decision.objects.create(candidature=c, auteur=admin1, decision=S.ELIGIBLE, motif="Motif ok")
    # Clôture + 730 j atteinte, mais la décision (aujourd'hui) repousse l'échéance.
    purge.purger_donnees_personnelles(reference=plus_tard(400))
    assert Candidature.objects.filter(pk=c.pk).exists()
    purge.purger_donnees_personnelles(reference=plus_tard(731))
    assert not Candidature.objects.filter(pk=c.pk).exists()


def test_ca1_offre_et_spontanee(org):
    offre = OffreEmploi.objects.create(
        organisation=org,
        intitule="Offre fictive",
        statut=OffreEmploi.Statut.FERMEE,
        date_limite=date.today() - timedelta(days=5),
    )
    co = Candidature.objects.create(
        candidat=creer_candidat(), offre=offre, date_candidature=maintenant()
    )
    spont = Candidature.objects.create(
        candidat=creer_candidat("Autre Fictif", "autre@exemple.test", "ZZ000001", ""),
        type=Candidature.Type.SPONTANEE,
        date_candidature=maintenant() - timedelta(days=100),
    )
    DetailsSpontanee.objects.create(
        candidature=spont, message=MESSAGE, mise_a_jour_source_le=maintenant()
    )
    # Spontanée : la mise à jour du profil (aujourd'hui) est la dernière activité.
    purge.purger_donnees_personnelles(reference=plus_tard(729))
    assert Candidature.objects.filter(pk__in=[co.pk, spont.pk]).count() == 2
    purge.purger_donnees_personnelles(reference=plus_tard(731))
    assert not Candidature.objects.filter(pk__in=[co.pk, spont.pk]).exists()
    assert not DetailsSpontanee.objects.exists()


def test_ca2_duree_configurable(org, settings):
    settings.CONSERVATION_CANDIDATS_JOURS = 30
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=200))
    candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=250))
    settings.DELAI_RECOURS_JOURS = 10
    rapport = purge.purger_donnees_personnelles()
    assert rapport.compteurs["candidatures"] == 1
    assert rapport.metadata()["conservation_jours"] == 30


@pytest.mark.parametrize(
    "nom, valeur",
    [
        ("CONSERVATION_CANDIDATS_JOURS", 0),
        ("CONSERVATION_AUDIT_PII_JOURS", -1),
        ("CONSERVATION_CANDIDATS_JOURS", "730"),
        ("DELAI_RECOURS_JOURS", -5),
    ],
)
def test_ca2_controle_systeme_refuse_une_duree_invalide(settings, nom, valeur):
    setattr(settings, nom, valeur)
    erreurs = conformite_checks.check_durees_conservation()
    assert erreurs and nom in erreurs[0].msg


def test_ca2_variables_par_defaut():
    assert dj_settings.CONSERVATION_CANDIDATS_JOURS == 730
    assert dj_settings.CONSERVATION_AUDIT_PII_JOURS == 730
    assert dj_settings.DELAI_RECOURS_JOURS == 60
    assert conformite_checks.check_durees_conservation() == []
    exemple = (Path(dj_settings.BASE_DIR) / ".env.example").read_text()
    for nom in (
        "CONSERVATION_CANDIDATS_JOURS",
        "CONSERVATION_AUDIT_PII_JOURS",
        "DELAI_RECOURS_JOURS",
        "CONSERVATION_EXCLUSION_CLE",
    ):
        assert f"{nom}=" in exemple


def test_ca3_cible_en_cours_sans_date_jamais_purgee(org):
    _, poste = creer_concours(org, statut=Concours.Statut.EN_EVALUATION, cloture=None)
    c = candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=2000))
    offre = OffreEmploi.objects.create(organisation=org, intitule="Offre ouverte")
    co = Candidature.objects.create(
        candidat=c.candidat, offre=offre, date_candidature=maintenant() - timedelta(days=2000)
    )
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(3000))
    assert rapport.ignorees["date_cloture_inconnue"] == 2
    assert Candidature.objects.filter(pk__in=[c.pk, co.pk]).count() == 2


def test_ca3_concours_termine_sans_date_utilise_sa_derniere_modification(org):
    _, poste = creer_concours(org, statut=Concours.Statut.TERMINE, cloture=None)
    c = candidature_concours(creer_candidat(), poste)
    purge.purger_donnees_personnelles(reference=plus_tard(740))
    assert not Candidature.objects.filter(pk=c.pk).exists()


def test_ca4_delai_de_recours_respecte(org, settings):
    settings.CONSERVATION_CANDIDATS_JOURS = 5
    settings.DELAI_RECOURS_JOURS = 60
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=20))
    c = candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=40))
    purge.purger_donnees_personnelles()
    assert Candidature.objects.filter(pk=c.pk).exists()
    purge.purger_donnees_personnelles(reference=plus_tard(45))
    assert not Candidature.objects.filter(pk=c.pk).exists()


def test_ca5_candidat_conserve_tant_qu_une_candidature_reste(org):
    _, ancien = creer_concours(org, cloture=date.today() - timedelta(days=1000))
    _, recent = creer_concours(org, cloture=date.today() - timedelta(days=10))
    candidat = creer_candidat()
    c1 = candidature_concours(candidat, ancien, depot=maintenant() - timedelta(days=1100))
    c2 = candidature_concours(candidat, recent)
    rapport = purge.purger_donnees_personnelles()
    assert rapport.compteurs["candidatures"] == 1 and rapport.compteurs["candidats"] == 0
    assert not Candidature.objects.filter(pk=c1.pk).exists()
    assert (
        Candidature.objects.filter(pk=c2.pk).exists()
        and Candidat.objects.filter(pk=candidat.pk).exists()
    )


def test_ca5_candidat_sans_candidature_purge_apres_la_duree():
    candidat = creer_candidat()
    purge.purger_donnees_personnelles(reference=plus_tard(700))
    assert Candidat.objects.filter(pk=candidat.pk).exists()
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(731))
    assert rapport.compteurs["candidats"] == 1 and not Candidat.objects.exists()


# --------------------------------------------------------------------------------------
# CA6 à CA10 — Purge complète, traitements en cours, simulation, commande, tâche
# --------------------------------------------------------------------------------------


def test_ca6_purge_supprime_toutes_les_donnees_du_dossier(org, admin1, monkeypatch):
    def interdit(*args, **kwargs):
        raise AssertionError("La purge ne lit ni ne supprime jamais un fichier.")

    monkeypatch.setattr("integrations.site_source.base.lire_piece", interdit)
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=5))
    candidat = creer_candidat()
    c = candidature_concours(candidat, poste)
    piece = dossier_complet(c, admin1, poste)
    offre = OffreEmploi.objects.create(
        organisation=org, intitule="Offre", statut="fermee", date_limite=date.today()
    )
    co = Candidature.objects.create(candidat=candidat, offre=offre, date_candidature=maintenant())
    AnalyseAdequation.objects.create(
        candidature=co,
        offre=offre,
        statut=AnalyseAdequation.Statut.TERMINEE,
        lance_par=admin1,
        ponderations_version="1",
        adequation_version="1",
        moteur_version="1",
    )
    LogEntry.objects.create(
        user=admin1,
        content_type=ContentType.objects.get_for_model(Candidat),
        object_id=str(candidat.pk),
        object_repr=NOM,
        action_flag=CHANGE,
    )
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(800))
    attendu = {
        "candidats": 1,
        "candidatures": 2,
        "pieces": 1,
        "extractions": 1,
        "verifications_eligibilite": 1,
        "scores": 1,
        "notes_criteres": 1,
        "corrections_notes": 1,
        "decisions": 1,
        "anomalies": 1,
        "analyses_adequation": 1,
        "appels_ia": 2,
        "historique_admin_supprime": 1,
    }
    for cle, n in attendu.items():
        assert rapport.compteurs[cle] == n, cle
    restant = compter_tables()
    for modele in (
        "Candidat",
        "Candidature",
        "Piece",
        "Extraction",
        "VerificationEligibilite",
        "Score",
        "ScoreCritere",
        "CorrectionNote",
        "Decision",
        "Anomalie",
        "AnalyseAdequation",
        "AppelIA",
        "LogEntry",
    ):
        assert restant[modele] == 0, modele
    # Les grilles (référentiel, sans donnée personnelle) restent.
    assert GrilleEvaluation.objects.count() == 1
    assert piece.pk is not None


def test_ca7_traitement_ia_en_cours_reporte(org, admin1):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=5))
    c = candidature_concours(creer_candidat(), poste)
    piece = Piece.objects.create(
        candidature=c, type=Piece.Type.CV, nom_fichier="CV.pdf", storage_key="fixture://x"
    )
    Extraction.objects.create(piece=piece, statut=Extraction.Statut.EN_COURS)
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(800))
    assert rapport.ignorees["traitement_en_cours"] == 1
    assert Candidature.objects.filter(pk=c.pk).exists()


def test_ca8_simulation_sans_ecriture_et_memes_compteurs(org, admin1):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=5))
    c = candidature_concours(creer_candidat(), poste, source_id="")
    dossier_complet(c, admin1, poste)
    log(AuditAction.DECISION, obj=c, metadata={"candidature_id": c.pk, "motif": NOM})
    avant = compter_tables()
    contenu_journal = texte_journal()
    simulation = purge.purger_donnees_personnelles(simulation=True, reference=plus_tard(800))
    assert compter_tables() == avant
    assert texte_journal() == contenu_journal
    assert not JournalAudit.objects.filter(action=AuditAction.PURGE).exists()
    assert simulation.compteurs["candidatures"] == 1
    reel = purge.purger_donnees_personnelles(reference=plus_tard(800))
    assert reel.compteurs == simulation.compteurs


def test_ca8_commande_simulation_sans_ecriture(org, admin1):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=1000))
    candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=1100))
    log(AuditAction.VIEW, metadata={"recherche": NOM})
    avant = compter_tables()
    sortie = StringIO()
    call_command("purger_donnees_personnelles", "--simulation", stdout=sortie)
    assert compter_tables() == avant
    assert "SIMULATION" in sortie.getvalue() and "candidatures : 1" in sortie.getvalue()


def test_ca9_commande_exige_un_admin_actif(org, dir1):
    with pytest.raises(CommandError, match="--acteur"):
        call_command("purger_donnees_personnelles", stdout=StringIO())
    with pytest.raises(CommandError, match="administrateur actif"):
        call_command("purger_donnees_personnelles", "--acteur", dir1.email, stdout=StringIO())
    assert not JournalAudit.objects.filter(action=AuditAction.PURGE).exists()


def recapitulatif_purge():
    return JournalAudit.objects.filter(
        action=AuditAction.PURGE, metadata__operation="purge_conservation"
    ).latest("pk")


def test_ca9_commande_journalise_des_compteurs(org, admin1):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=1000))
    candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=1100))
    call_command("purger_donnees_personnelles", "--acteur", admin1.email, stdout=StringIO())
    entree = recapitulatif_purge()
    assert entree.actor == admin1
    assert entree.metadata["candidatures"] == 1 and entree.metadata["candidats"] == 1
    assert entree.metadata["simulation"] is False
    assert "utilisateur_systeme" in entree.metadata
    assert JournalAudit.objects.filter(action=AuditAction.AUDIT_ANONYMISATION).count() == 1
    assert_sans_donnee_personnelle(JournalAudit.objects.all())


def test_ca10_tache_quotidienne_planifiee(org):
    planif = dj_settings.CELERY_BEAT_SCHEDULE["conformite-purge-quotidienne"]
    assert planif["task"] == "conformite.purge_quotidienne"
    assert planif["schedule"].hour == {2}
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=1000))
    candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=1100))
    resultat = purge_quotidienne.delay().get()
    assert resultat["purge"]["candidatures"] == 1
    entree = recapitulatif_purge()
    assert entree.actor is None and entree.actor_repr == "purge automatique"
    assert json.dumps(resultat)  # sérialisable, compteurs seulement


# --------------------------------------------------------------------------------------
# CA11 à CA13 — Liste d'exclusion et synchronisation
# --------------------------------------------------------------------------------------


def test_ca11_exclusion_par_hmac_seulement(settings):
    exclusions.exclure("candidature", ["CA-identifiant-fictif"], "purge")
    e = ExclusionSynchronisation.objects.get()
    assert "CA-identifiant-fictif" not in e.empreinte and len(e.empreinte) == 64
    assert e.empreinte == exclusions.empreinte("candidature", "CA-identifiant-fictif")
    # Idempotent.
    assert exclusions.exclure("candidature", ["CA-identifiant-fictif", ""], "purge") == 0
    # Version de la clé enregistrée avec la première exclusion (HMAC d'une constante).
    version = VersionCleExclusion.objects.get()
    assert version.empreinte_version == exclusions.version_cle()
    assert dj_settings.CONSERVATION_EXCLUSION_CLE not in version.empreinte_version
    # Une autre clé donne d'autres empreintes : refusée tant que la liste existe.
    settings.CONSERVATION_EXCLUSION_CLE = "une-autre-cle-dediee-de-test-000000000000"
    assert e.empreinte != exclusions.empreinte("candidature", "CA-identifiant-fictif")
    with pytest.raises(exclusions.CleExclusionIncoherente, match="Rétablir la clé"):
        exclusions.exclure("candidature", ["CA-autre"], "purge")


@pytest.fixture
def synchronise(db):
    source = FixtureSource(seed=1234)
    sync_from_source(source, compute_hashes=False)
    return source


def _candidat_du_site():
    return (
        Candidat.objects.exclude(source_id="")
        .filter(candidatures__type=Candidature.Type.CONCOURS)
        .distinct()
        .order_by("pk")
        .first()
    )


def test_ca12_synchronisation_ne_reimporte_pas_un_dossier_supprime(synchronise, admin1):
    candidat = _candidat_du_site()
    sources = list(candidat.candidatures.values_list("source_id", flat=True))
    candidat_source = candidat.source_id
    nb_candidatures = Candidature.objects.count()
    purge.supprimer_dossiers(
        [], [candidat.pk], motif_exclusion="suppression", toutes_candidatures=True
    )
    assert Candidature.objects.count() == nb_candidatures - len(sources)
    rapport = sync_from_source(synchronise, compute_hashes=False)
    assert not Candidat.objects.filter(source_id=candidat_source).exists()
    assert not Candidature.objects.filter(source_id__in=sources).exists()
    assert rapport.exclusions["candidats"] == 1
    assert rapport.exclusions["candidatures"] == len(sources)
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).order_by("-pk").first()
    assert entree.metadata["exclusions"]["candidatures"] == len(sources)
    # Ni identifiant en clair ni empreinte dans le journal de la synchronisation.
    texte = json.dumps(entree.metadata["exclusions"])
    assert candidat_source not in texte
    for empreinte in ExclusionSynchronisation.objects.values_list("empreinte", flat=True):
        assert empreinte not in texte_journal()


def test_ca12_purge_par_anciennete_exclut_aussi(synchronise):
    candidat = _candidat_du_site()
    sources = list(candidat.candidatures.values_list("source_id", flat=True))
    purge.supprimer_dossiers(
        list(candidat.candidatures.values_list("pk", flat=True)),
        [candidat.pk],
        motif_exclusion="purge",
    )
    sync_from_source(synchronise, compute_hashes=False, since=timezone.now() - timedelta(days=3650))
    sync_from_source(synchronise, compute_hashes=False)
    assert not Candidature.objects.filter(source_id__in=sources).exists()


class SourceAvecNouvelleCandidature(FixtureSource):
    """Fixture + une nouvelle candidature déposée aujourd'hui par un compte donné."""

    def __init__(self, *args, candidat_source_id: str, poste_source_id: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.nouvelle = CandidatureDTO(
            source_id="JA-987654",
            candidat_source_id=candidat_source_id,
            date_candidature=timezone.now() + timedelta(minutes=5),
            donnees_declarees={},
            type="concours",
            poste_source_id=poste_source_id,
        )

    def list_candidatures(self, since=None):
        return [*super().list_candidatures(since), self.nouvelle]


def test_ca13_nouvelle_candidature_posterieure_leve_l_exclusion_du_candidat(synchronise):
    candidat = _candidat_du_site()
    candidat_source = candidat.source_id
    anciennes = list(candidat.candidatures.values_list("source_id", flat=True))
    postes_pris = set(candidat.candidatures.values_list("poste_concours__source_id", flat=True))
    poste = PosteConcours.objects.exclude(source_id__in=postes_pris).exclude(source_id="").first()
    purge.supprimer_dossiers(
        [], [candidat.pk], motif_exclusion="suppression", toutes_candidatures=True
    )
    source = SourceAvecNouvelleCandidature(
        seed=1234, candidat_source_id=candidat_source, poste_source_id=poste.source_id
    )
    rapport = sync_from_source(source, compute_hashes=False)
    assert rapport.exclusions["levees"] == 1
    nouveau = Candidat.objects.get(source_id=candidat_source)
    assert list(nouveau.candidatures.values_list("source_id", flat=True)) == ["JA-987654"]
    # Les anciennes candidatures restent exclues.
    assert not Candidature.objects.filter(source_id__in=anciennes).exists()


# --------------------------------------------------------------------------------------
# CA14 et CA15 — Droit d'accès et permissions
# --------------------------------------------------------------------------------------


def reauthentifier(client, user):
    client.force_login(user)
    response = client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    assert response.status_code == 302


@pytest.fixture
def dossier_spontane(admin1):
    candidat = creer_candidat()
    c = Candidature.objects.create(
        candidat=candidat, type=Candidature.Type.SPONTANEE, date_candidature=maintenant()
    )
    DetailsSpontanee.objects.create(candidature=c, message=MESSAGE)
    dossier_complet(c, admin1)
    return candidat, c


def test_ca14_recherche_sans_journaliser_le_terme(client, admin1, dossier_spontane):
    candidat, _ = dossier_spontane
    client.force_login(admin1)
    for q in ("testkan", EMAIL.upper(), CIN.lower(), "06 12 34 56 78"):
        response = client.post(reverse("conformite:droits_recherche"), {"q": q})
        assert response.status_code == 200
        assert reverse("conformite:droits_candidat", args=[candidat.pk]).encode() in (
            response.content
        ), q
    entrees = JournalAudit.objects.filter(metadata__vue="droits_recherche")
    assert entrees.count() == 4
    assert all(e.metadata["nb_resultats"] == 1 for e in entrees)
    assert_sans_donnee_personnelle(entrees)


def test_ca14_recherche_en_post_avec_csrf_terme_jamais_dans_l_url(admin1, dossier_spontane):
    """Relecture, point 9 : formulaire POST avec jeton CSRF ; un ``?q=`` en GET est ignoré."""
    from django.test import Client

    candidat, _ = dossier_spontane
    client = Client(enforce_csrf_checks=True)
    client.force_login(admin1)
    url = reverse("conformite:droits_recherche")
    page = client.get(url, {"q": "testkan"})
    assert page.status_code == 200
    assert b'method="post"' in page.content and b"csrfmiddlewaretoken" in page.content
    lien = reverse("conformite:droits_candidat", args=[candidat.pk]).encode()
    assert lien not in page.content  # le terme passé dans l'URL n'est pas recherché
    assert client.post(url, {"q": "testkan"}).status_code == 403  # sans jeton CSRF
    jeton = page.cookies["csrftoken"].value
    reponse = client.post(url, {"q": "testkan", "csrfmiddlewaretoken": jeton})
    assert reponse.status_code == 200 and lien in reponse.content


def test_ca14_fiche_journalisee(client, admin1, dossier_spontane):
    candidat, _ = dossier_spontane
    client.force_login(admin1)
    response = client.get(reverse("conformite:droits_candidat", args=[candidat.pk]))
    assert response.status_code == 200 and NOM.encode() in response.content
    entree = JournalAudit.objects.get(metadata__vue="droits_candidat")
    assert entree.metadata["candidat_id"] == candidat.pk and entree.object_repr == (
        f"Candidat #{candidat.pk}"
    )


def test_ca14_export_exige_une_reauthentification(client, admin1, dossier_spontane):
    candidat, _ = dossier_spontane
    client.force_login(admin1)
    url = reverse("conformite:droits_export", args=[candidat.pk])
    response = client.post(url, {"confirmation": "on"})
    assert response.status_code == 302 and reverse("account_reauthenticate") in response.url
    assert not JournalAudit.objects.filter(action=AuditAction.DROIT_ACCES).exists()


def test_ca14_export_json_complet_et_journalise(client, admin1, dossier_spontane):
    candidat, c = dossier_spontane
    log(AuditAction.VIEW, actor=admin1, obj=c, metadata={"vue": "fiche", "candidature_id": c.pk})
    reauthentifier(client, admin1)
    url = reverse("conformite:droits_export", args=[candidat.pk])
    assert client.post(url, {}).status_code == 302  # confirmation obligatoire
    response = client.post(url, {"confirmation": "on"})
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/json")
    assert "attachment" in response["Content-Disposition"]
    donnees = json.loads(response.content)
    assert donnees["candidat"]["email"] == EMAIL and donnees["candidat"]["cin"] == CIN
    dossier = donnees["candidatures"][0]
    assert dossier["souhaits_spontanee"]["message"] == MESSAGE
    assert dossier["pieces"][0]["extractions"][0]["texte"] == f"CV de {NOM}"
    assert dossier["decisions"][0]["motif"] == f"Dossier de {NOM} ok"
    assert dossier["decisions"][0]["auteur"].startswith("Mafoa")
    assert dossier["anomalies"] and dossier["verifications_eligibilite"]
    assert len(donnees["appels_ia"]) == 2
    assert any(x["vue"] == "fiche" for x in donnees["consultations_et_actions"])
    # Les auteurs ne sont désignés que par leur rôle.
    assert admin1.email not in response.content.decode()
    entree = JournalAudit.objects.get(action=AuditAction.DROIT_ACCES)
    assert entree.actor == admin1 and entree.metadata["candidat_id"] == candidat.pk
    assert entree.metadata["candidatures"] == 1 and entree.metadata["appels_ia"] == 2
    assert_sans_donnee_personnelle(JournalAudit.objects.filter(pk=entree.pk))


URLS_DROITS = [
    ("get", "conformite:droits_recherche", False),
    ("post", "conformite:droits_recherche", False),
    ("get", "conformite:droits_candidat", True),
    ("post", "conformite:droits_export", True),
    ("post", "conformite:droits_suppression", True),
]


@pytest.mark.parametrize("methode, nom, avec_pk", URLS_DROITS)
def test_ca15_direction_refusee_et_journalisee(client, dir1, methode, nom, avec_pk):
    candidat = creer_candidat()
    url = reverse(nom, args=[candidat.pk] if avec_pk else [])
    client.force_login(dir1)
    donnees = {"confirmation": "on", "motif": "Demande de suppression reçue"}
    response = getattr(client, methode)(url, donnees if methode == "post" else {"q": "test"})
    assert response.status_code == 403
    assert JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED, actor=dir1).count() == 1
    assert Candidat.objects.filter(pk=candidat.pk).exists()
    assert not JournalAudit.objects.filter(
        action__in=[AuditAction.DROIT_ACCES, AuditAction.DROIT_SUPPRESSION]
    ).exists()


@pytest.mark.parametrize("methode, nom, avec_pk", URLS_DROITS)
def test_ca15_anonyme_renvoye_vers_la_connexion(client, methode, nom, avec_pk):
    candidat = creer_candidat()
    url = reverse(nom, args=[candidat.pk] if avec_pk else [])
    response = getattr(client, methode)(url, {"confirmation": "on"})
    assert response.status_code == 302 and reverse("account_login") in response.url
    assert Candidat.objects.filter(pk=candidat.pk).exists()


def test_ca15_lien_de_navigation_reserve_a_l_admin(client, admin1, dir1):
    client.force_login(dir1)
    assert b"data-nav-droits" not in client.get(reverse("dashboard")).content
    client.force_login(admin1)
    assert b"data-nav-droits" in client.get(reverse("dashboard")).content


# --------------------------------------------------------------------------------------
# CA16 et CA17 — Droit de suppression
# --------------------------------------------------------------------------------------

SUPPRESSION_VALIDE = {
    "motif": f"Demande écrite de {NOM} ({EMAIL}, CIN {CIN}) reçue le 01/12",
    "confirmation": "on",
}


def test_ca16_suppression_complete_exclusion_et_motif_masque(client, admin1, dossier_spontane):
    candidat, c = dossier_spontane
    c.source_id = "CP-424242"
    c.save(update_fields=["source_id"])
    Candidat.objects.filter(pk=candidat.pk).update(source_id="U-424242")
    log(
        AuditAction.DECISION,
        actor=admin1,
        obj=c,
        metadata={"candidature_id": c.pk, "motif": f"Motif citant {NOM}"},
    )
    reauthentifier(client, admin1)
    url = reverse("conformite:droits_suppression", args=[candidat.pk])
    response = client.post(url, SUPPRESSION_VALIDE)
    assert response.status_code == 302
    assert response.url == reverse("conformite:droits_recherche")
    assert not Candidat.objects.filter(pk=candidat.pk).exists()
    for modele in (Candidature, DetailsSpontanee, Piece, Extraction, Decision, AppelIA, Anomalie):
        assert not modele.objects.exists(), modele
    types = set(ExclusionSynchronisation.objects.values_list("type_objet", "motif"))
    assert types == {("candidat", "suppression"), ("candidature", "suppression")}
    entree = JournalAudit.objects.get(action=AuditAction.DROIT_SUPPRESSION)
    assert entree.actor == admin1 and entree.metadata["force"] is False
    assert entree.metadata["candidatures"] == 1 and entree.metadata["decisions"] == 1
    assert "[NOM_1]" in entree.metadata["motif"] and "[EMAIL_1]" in entree.metadata["motif"]
    # Le journal entier ne contient plus aucune donnée personnelle du candidat (CA20, CA21).
    assert_sans_donnee_personnelle(JournalAudit.objects.all())


@pytest.mark.parametrize(
    "donnees",
    [
        {"confirmation": "on"},
        {"motif": "court", "confirmation": "on"},
        {"motif": "Motif suffisamment long"},
    ],
)
def test_ca16_motif_et_confirmation_obligatoires(client, admin1, donnees):
    candidat = creer_candidat()
    reauthentifier(client, admin1)
    response = client.post(reverse("conformite:droits_suppression", args=[candidat.pk]), donnees)
    assert response.status_code == 400
    assert Candidat.objects.filter(pk=candidat.pk).exists()
    assert not JournalAudit.objects.filter(action=AuditAction.DROIT_SUPPRESSION).exists()


def test_ca16_suppression_exige_une_reauthentification(client, admin1):
    candidat = creer_candidat()
    client.force_login(admin1)
    url = reverse("conformite:droits_suppression", args=[candidat.pk])
    response = client.post(url, SUPPRESSION_VALIDE)
    assert response.status_code == 302 and reverse("account_reauthenticate") in response.url
    assert Candidat.objects.filter(pk=candidat.pk).exists()


def test_ca17_refus_pendant_le_delai_de_recours(client, admin1, org):
    _, poste = creer_concours(org, statut=Concours.Statut.TERMINE, cloture=date.today())
    candidat = creer_candidat()
    candidature_concours(candidat, poste)
    reauthentifier(client, admin1)
    url = reverse("conformite:droits_suppression", args=[candidat.pk])
    response = client.post(url, SUPPRESSION_VALIDE)
    assert response.status_code == 400
    assert "délai de recours" in response.content.decode()
    assert Candidat.objects.filter(pk=candidat.pk).exists()
    # Forçage sans motif renforcé : refusé.
    response = client.post(url, {**SUPPRESSION_VALIDE, "forcer": "on", "motif_forcage": "court"})
    assert response.status_code == 400 and Candidat.objects.filter(pk=candidat.pk).exists()
    # Forçage motivé : accepté et journalisé.
    motif_forcage = f"Accord écrit du client et avis du DPO, demande de {NOM} du 01/12"
    response = client.post(
        url, {**SUPPRESSION_VALIDE, "forcer": "on", "motif_forcage": motif_forcage}
    )
    assert response.status_code == 302 and not Candidat.objects.filter(pk=candidat.pk).exists()
    entree = JournalAudit.objects.get(action=AuditAction.DROIT_SUPPRESSION)
    assert entree.metadata["force"] is True
    assert entree.metadata["blocages"] == ["delai_recours"]
    assert "[NOM_1]" in entree.metadata["motif_forcage"]
    assert_sans_donnee_personnelle(JournalAudit.objects.all())


def test_ca17_refus_si_decision_en_cours(org, admin1):
    _, poste = creer_concours(
        org,
        statut=Concours.Statut.EN_EVALUATION,
        cloture=date.today() - timedelta(days=200),
    )
    candidat = creer_candidat()
    candidature_concours(candidat, poste, depot=maintenant() - timedelta(days=210))
    offre = OffreEmploi.objects.create(organisation=org, intitule="Offre ouverte")
    Candidature.objects.create(candidat=candidat, offre=offre, date_candidature=maintenant())
    with pytest.raises(droits.SuppressionRefusee) as exc:
        droits.supprimer_candidat(candidat, motif="Demande reçue par écrit", acteur=admin1)
    assert exc.value.blocages == ["concours_en_cours", "offre_en_cours"]
    assert Candidat.objects.filter(pk=candidat.pk).exists()


def test_ca17_traitement_ia_en_cours_non_forcable(org, admin1):
    candidat = creer_candidat()
    c = Candidature.objects.create(
        candidat=candidat, type=Candidature.Type.SPONTANEE, date_candidature=maintenant()
    )
    piece = Piece.objects.create(
        candidature=c, type=Piece.Type.CV, nom_fichier="CV.pdf", storage_key="fixture://x"
    )
    Extraction.objects.create(piece=piece, statut=Extraction.Statut.EN_ATTENTE)
    with pytest.raises(droits.SuppressionRefusee, match="Réessayez"):
        droits.supprimer_candidat(
            candidat,
            motif="Demande reçue par écrit",
            acteur=admin1,
            forcer=True,
            motif_forcage="x" * 40,
        )


def test_ca17_ecran_affiche_les_blocages(client, admin1, org):
    _, poste = creer_concours(org, statut=Concours.Statut.OUVERT, cloture=date.today())
    candidat = creer_candidat()
    candidature_concours(candidat, poste)
    client.force_login(admin1)
    response = client.get(reverse("conformite:droits_candidat", args=[candidat.pk]))
    assert b"data-blocages" in response.content and b"motif_forcage" in response.content


# --------------------------------------------------------------------------------------
# CA18 — Trigger d'ajout seul
# --------------------------------------------------------------------------------------


def _sql(sql, params=None):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql, params or [])


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE audit_journalaudit SET metadata = '{}'::jsonb, anonymise_le = now()",
        "UPDATE audit_journalaudit SET action = 'falsifie'",
        "DELETE FROM audit_journalaudit",
    ],
)
def test_ca18_trigger_refuse_hors_procedure(sql):
    log(AuditAction.VIEW, metadata={"recherche": NOM})
    with pytest.raises(DatabaseError, match="ajout seul"):
        _sql(sql)
    assert JournalAudit.objects.get().metadata == {"recherche": NOM}


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM audit_journalaudit",
        # Colonnes non anonymisables : action, acteur, objet, horodatage, navigateur.
        "UPDATE audit_journalaudit SET action = 'falsifie', anonymise_le = now()",
        "UPDATE audit_journalaudit SET actor_repr = 'autre', anonymise_le = now()",
        "UPDATE audit_journalaudit SET object_id = '999', anonymise_le = now()",
        "UPDATE audit_journalaudit SET timestamp = now() - interval '1 day', anonymise_le = now()",
        "UPDATE audit_journalaudit SET user_agent = 'x', anonymise_le = now()",
        # Sans date d'anonymisation.
        "UPDATE audit_journalaudit SET metadata = '{}'::jsonb",
    ],
)
def test_ca18_trigger_limite_la_procedure(sql):
    log(AuditAction.VIEW, metadata={"recherche": NOM}, actor_repr="système")
    with (
        pytest.raises(DatabaseError, match="ajout seul"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SELECT set_config('mafoa.audit_anonymisation', 'on', true)")
        cursor.execute(sql)
    assert JournalAudit.objects.get().metadata == {"recherche": NOM}


def test_ca18_procedure_autorisee_puis_variable_remise_a_off():
    log(AuditAction.VIEW, metadata={"recherche": NOM})
    with transaction.atomic():
        anonymisation.anonymiser_entrees(JournalAudit.objects.all())
        # La variable est remise à « off » : un UPDATE suivant de la même transaction échoue.
        with (
            pytest.raises(DatabaseError, match="ajout seul"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "UPDATE audit_journalaudit SET metadata = '{}'::jsonb, anonymise_le = now()"
            )
    assert JournalAudit.objects.get().metadata == {"recherche": anonymisation.ANONYMISE}


def test_ca18_protections_du_modele_inchangees():
    entree = log(AuditAction.VIEW)
    with pytest.raises(AppendOnlyError):
        JournalAudit.objects.update(action="x")
    with pytest.raises(AppendOnlyError):
        JournalAudit.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        entree.save()


# --------------------------------------------------------------------------------------
# CA19 à CA21 — Anonymisation du journal
# --------------------------------------------------------------------------------------


class _Requete:
    def __init__(self, ip):
        self.META = {"REMOTE_ADDR": ip, "HTTP_USER_AGENT": "Navigateur-Fictif/1.0"}
        self.user = type("Anonyme", (), {"is_authenticated": False})()


def test_ca19_anonymisation_par_anciennete(admin1):
    candidat = creer_candidat()
    ct = ContentType.objects.get_for_model(Candidat)
    e1 = log(
        AuditAction.VIEW,
        actor=admin1,
        request=_Requete(IP4),
        object_repr="Liste",
        metadata={"vue": "fiche", "recherche": "testkan", "page": 2, "candidature_id": 7},
    )
    e2 = log(
        AuditAction.UPDATE,
        actor=admin1,
        obj=candidat,
        request=_Requete(IP6),
        before={"email": EMAIL, "telephone": TEL},
        after={"email": "nouveau@exemple.test", "telephone": ""},
        metadata={"operation": "administration", "champs": ["email", "telephone"]},
    )
    e3 = log(AuditAction.LOGIN_FAILED, metadata={"identifiant": EMAIL})
    e4 = log(
        AuditAction.SYNC,
        metadata={
            "refusees_detail": [{"source_id": "CA-123", "motif": "doublon_poste"}],
            "motif_forcage": f"Forçage par {NOM}",
            "filtres": {"ip": IP4},
        },
    )
    assert e2.object_repr == NOM  # libellé nominatif d'origine (administration)
    rapport = anonymisation.anonymiser_journal(reference=plus_tard(731))
    assert rapport.anonymisees == 4 and rapport.valeurs_remplacees >= 9
    e1.refresh_from_db()
    assert e1.metadata == {
        "vue": "fiche",
        "recherche": "[anonymisé]",
        "page": 2,
        "candidature_id": 7,
    }
    assert e1.ip_address == "203.0.113.0" and e1.anonymise_le is not None
    assert e1.action == AuditAction.VIEW and e1.actor == admin1
    assert e1.user_agent == "Navigateur-Fictif/1.0"
    e2.refresh_from_db()
    assert e2.before == {"email": "[anonymisé]", "telephone": "[anonymisé]"}
    assert e2.after == {"email": "[anonymisé]", "telephone": ""}
    assert e2.ip_address == "2001:db8:abcd::"
    assert e2.object_repr == f"candidat #{candidat.pk}" and e2.content_type == ct
    assert e2.object_id == str(candidat.pk)
    e3.refresh_from_db()
    assert e3.metadata == {"identifiant": "[anonymisé]"}
    e4.refresh_from_db()
    assert e4.metadata["refusees_detail"] == [{"source_id": "[anonymisé]", "motif": "[anonymisé]"}]
    # Dans le JSON, une IP est effacée (seul effacement admis par le trigger) ; la colonne
    # ip_address est, elle, tronquée.
    assert e4.metadata["filtres"] == {"ip": "[anonymisé]"}
    assert e4.metadata["motif_forcage"] == "[anonymisé]"
    passage = JournalAudit.objects.get(action=AuditAction.AUDIT_ANONYMISATION)
    assert passage.metadata["anonymisees"] == 4 and passage.anonymise_le is None
    assert_sans_donnee_personnelle(JournalAudit.objects.all())


def test_ca19_entrees_recentes_intactes_et_passage_idempotent():
    entree = log(AuditAction.VIEW, metadata={"recherche": "testkan"})
    rapport = anonymisation.anonymiser_journal()
    assert rapport.anonymisees == 0
    entree.refresh_from_db()
    assert entree.metadata == {"recherche": "testkan"} and entree.anonymise_le is None
    anonymisation.anonymiser_journal(reference=plus_tard(731))
    second = anonymisation.anonymiser_journal(reference=plus_tard(731))
    # Le second passage ne traite que l'entrée « audit_anonymisation » du passage précédent ;
    # les deux entrées déjà anonymisées (consultation, premier passage) ne sont pas reprises.
    assert second.anonymisees == 1 and second.deja_anonymisees == 2


def test_ca19_simulation_de_l_anonymisation_sans_ecriture():
    log(AuditAction.VIEW, metadata={"recherche": "testkan"})
    avant = texte_journal()
    rapport = anonymisation.anonymiser_journal(simulation=True, reference=plus_tard(731))
    assert rapport.anonymisees == 1 and texte_journal() == avant
    assert not JournalAudit.objects.filter(action=AuditAction.AUDIT_ANONYMISATION).exists()


def test_ca19_duree_du_journal_configurable(settings):
    settings.CONSERVATION_AUDIT_PII_JOURS = 1
    log(AuditAction.VIEW, metadata={"recherche": "testkan"})
    assert anonymisation.anonymiser_journal(reference=plus_tard(2)).anonymisees == 1


@pytest.mark.parametrize(
    "ip, attendu",
    [
        ("203.0.113.57", "203.0.113.0"),
        ("2001:db8:abcd:12:3456::1", "2001:db8:abcd::"),
        (None, None),
        ("pas-une-ip", None),
    ],
)
def test_ca19_troncature_ip(ip, attendu):
    assert anonymisation.tronquer_ip(ip) == attendu


def test_ca20_entrees_du_dossier_anonymisees_a_la_purge(org, admin1):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=5))
    c = candidature_concours(creer_candidat(), poste)
    autre = candidature_concours(creer_candidat("Autre Fictif", "a@exemple.test", "", ""), poste)
    log(
        AuditAction.DECISION,
        actor=admin1,
        obj=c,
        metadata={"candidature_id": c.pk, "motif": f"Décision sur {NOM}"},
    )
    temoin = log(
        AuditAction.DECISION,
        actor=admin1,
        obj=autre,
        metadata={"candidature_id": autre.pk, "motif": "Motif de l'autre dossier"},
    )
    purge.supprimer_dossiers([c.pk], [c.candidat_id], motif_exclusion="purge")
    entree = JournalAudit.objects.get(action=AuditAction.DECISION, metadata__candidature_id=c.pk)
    assert entree.metadata["motif"] == "[anonymisé]"
    assert entree.object_repr == f"candidature #{c.pk}" and entree.action == AuditAction.DECISION
    temoin.refresh_from_db()
    assert temoin.metadata["motif"] == "Motif de l'autre dossier" and temoin.anonymise_le is None


def test_ca21_aucune_donnee_personnelle_dans_les_entrees_creees(client, admin1, org):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=1000))
    c = candidature_concours(creer_candidat(), poste, depot=maintenant() - timedelta(days=1100))
    dossier_complet(c, admin1, poste)
    debut = JournalAudit.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
    client.force_login(admin1)
    client.post(reverse("conformite:droits_recherche"), {"q": "Testkan"})
    client.get(reverse("conformite:droits_candidat", args=[c.candidat_id]))
    call_command("purger_donnees_personnelles", "--acteur", admin1.email, stdout=StringIO())
    nouvelles = JournalAudit.objects.filter(pk__gt=debut)
    assert set(nouvelles.values_list("action", flat=True)) >= {
        AuditAction.VIEW,
        AuditAction.PURGE,
        AuditAction.AUDIT_ANONYMISATION,
    }
    assert_sans_donnee_personnelle(nouvelles)


# --------------------------------------------------------------------------------------
# CA22 — Migrations réversibles
# --------------------------------------------------------------------------------------


def _fonction_trigger() -> str:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT prosrc FROM pg_proc WHERE proname = 'audit_journalaudit_append_only'"
        )
        return cursor.fetchone()[0]


def _tables() -> set[str]:
    return set(connection.introspection.table_names())


def test_ca22_migrations_aller_retour():
    assert "mafoa.audit_anonymisation" in _fonction_trigger()
    executor = MigrationExecutor(connection)
    executor.migrate([("audit", "0006_kan18_actions_mfa"), ("conformite", None)])
    assert "mafoa.audit_anonymisation" not in _fonction_trigger()
    assert "conformite_exclusionsynchronisation" not in _tables()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'audit_journalaudit'"
        )
        colonnes = {r[0] for r in cursor.fetchall()}
    assert "anonymise_le" not in colonnes
    # Après retour : le trigger refuse toujours, même avec la variable de session.
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO audit_journalaudit (timestamp, actor_repr, action, object_id, "
            "object_repr, user_agent, metadata) VALUES (now(), 'système', 'view', '', '', '', "
            "'{}') RETURNING id"
        )
        # Contrôles de clés étrangères différés : à vérifier avant l'ALTER TABLE.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    with (
        pytest.raises(DatabaseError, match="ajout seul"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SELECT set_config('mafoa.audit_anonymisation', 'on', true)")
        cursor.execute("UPDATE audit_journalaudit SET metadata = '{}'::jsonb")
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    assert "mafoa.audit_anonymisation" in _fonction_trigger()
    assert "audit_jsonb_effacement_valide" in _fonction_trigger()
    assert "conformite_exclusionsynchronisation" in _tables()
    assert "conformite_versioncleexclusion" in _tables()


def _existe(sql: str) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()[0]


SQL_TRIGGER_TRUNCATE = (
    "SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'audit_journalaudit_no_truncate')"
)
SQL_FONCTION_JSON = (
    "SELECT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'audit_jsonb_effacement_valide')"
)


def test_ca22_migration_0008_aller_retour():
    assert _existe(SQL_TRIGGER_TRUNCATE) and _existe(SQL_FONCTION_JSON)
    executor = MigrationExecutor(connection)
    executor.migrate([("audit", "0007_kan31_anonymisation"), ("conformite", "0001_initial")])
    assert not _existe(SQL_TRIGGER_TRUNCATE) and not _existe(SQL_FONCTION_JSON)
    assert "audit_jsonb_effacement_valide" not in _fonction_trigger()
    assert "conformite_versioncleexclusion" not in _tables()
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    assert _existe(SQL_TRIGGER_TRUNCATE) and _existe(SQL_FONCTION_JSON)


# --------------------------------------------------------------------------------------
# CA23 — Dossier de transfert hors du Maroc
# --------------------------------------------------------------------------------------


def test_ca23_dossier_de_transfert_present():
    texte = (Path(dj_settings.BASE_DIR) / "docs/conformite/transfert-hors-maroc.md").read_text()
    for attendu in ("Francfort", "API Claude", "pseudonymisation", "à confirmer", "CNDP"):
        assert attendu.casefold() in texte.casefold(), attendu


# --------------------------------------------------------------------------------------
# Relecture conformité — trigger d'effacement monotone (CA18, points 1, 10 et 15)
# --------------------------------------------------------------------------------------


def _entree_a_effacer(admin1):
    candidat = creer_candidat()
    return log(
        AuditAction.UPDATE,
        actor=admin1,
        obj=candidat,
        request=_Requete(IP4),
        object_repr=f"Fiche de {NOM}",
        before={"email": EMAIL, "liste": [TEL, "garde"]},
        after={"email": "nouveau@exemple.test"},
        metadata={"motif": f"Motif sur {NOM}", "page": 2, "deja": "[anonymisé]"},
    )


def _update_avec_variable(sql: str, params=None) -> None:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('mafoa.audit_anonymisation', 'on', true)")
        cursor.execute(sql, params)


REECRITURES_REFUSEES = [
    # Réécriture d'une valeur (au lieu d'un effacement).
    """UPDATE audit_journalaudit SET metadata = '{"motif": "autre", "page": 2,
       "deja": "[anonymisé]"}'::jsonb""",
    """UPDATE audit_journalaudit SET metadata = '{"motif":"autre"}'::jsonb""",
    'UPDATE audit_journalaudit SET after = \'{"email": "autre@exemple.test"}\'::jsonb',
    # Valeur non personnelle changée en autre chose que « [anonymisé] ».
    "UPDATE audit_journalaudit SET metadata = jsonb_set(metadata, '{page}', '3')",
    # Clé ajoutée ou retirée ; longueur de liste changée.
    'UPDATE audit_journalaudit SET metadata = metadata || \'{"ajout": "[anonymisé]"}\'',
    "UPDATE audit_journalaudit SET metadata = metadata - 'page'",
    'UPDATE audit_journalaudit SET before = \'{"email": "[anonymisé]", "liste": []}\'::jsonb',
    # Conteneur remplacé par une feuille.
    "UPDATE audit_journalaudit SET before = jsonb_set(before, '{liste}', '\"[anonymisé]\"')",
    # Ré-anonymisation d'une valeur déjà effacée.
    "UPDATE audit_journalaudit SET metadata = jsonb_set(metadata, '{deja}', '\"autre\"')",
    "UPDATE audit_journalaudit SET metadata = jsonb_set(metadata, '{deja}', '\"\"')",
    # IP arbitraire, IP d'un autre réseau, troncature au mauvais préfixe.
    "UPDATE audit_journalaudit SET ip_address = '198.51.100.7'",
    "UPDATE audit_journalaudit SET ip_address = '203.0.113.58'",
    "UPDATE audit_journalaudit SET ip_address = '203.0.0.0'",
    # Libellé arbitraire.
    "UPDATE audit_journalaudit SET object_repr = 'Autre personne'",
    "UPDATE audit_journalaudit SET object_repr = 'Candidat #1'",
    # Date d'anonymisation ancienne ou future.
    "UPDATE audit_journalaudit SET anonymise_le = '2020-01-01T00:00:00Z'",
    "UPDATE audit_journalaudit SET anonymise_le = now() + interval '1 day'",
]


@pytest.mark.parametrize("sql", REECRITURES_REFUSEES)
def test_ca18_reecriture_arbitraire_refusee_meme_avec_la_variable(admin1, sql):
    entree = _entree_a_effacer(admin1)
    avant = JournalAudit.objects.filter(pk=entree.pk).values().get()
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(sql.replace("\n", " ") + f" WHERE id = {entree.pk}")
    assert JournalAudit.objects.filter(pk=entree.pk).values().get() == avant


def test_ca18_effacement_monotone_accepte_puis_fige(admin1):
    entree = _entree_a_effacer(admin1)
    _update_avec_variable(
        """
        UPDATE audit_journalaudit SET
            metadata = jsonb_set(metadata, '{motif}', '"[anonymisé]"'),
            before = '{"email": "[anonymisé]", "liste": ["0612345678", "garde"]}'::jsonb,
            ip_address = '203.0.113.0',
            object_repr = 'candidat #' || object_id,
            anonymise_le = now()
        WHERE id = %s
        """,
        [entree.pk],
    )
    entree.refresh_from_db()
    assert entree.metadata["motif"] == "[anonymisé]" and entree.metadata["page"] == 2
    assert entree.ip_address == "203.0.113.0" and entree.anonymise_le is not None
    assert entree.object_repr == f"candidat #{entree.object_id}"
    # Une fois posée, la date ne change plus ; l'IP peut encore être vidée (effacement).
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET anonymise_le = anonymise_le + interval '1 second' "
            "WHERE id = %s",
            [entree.pk],
        )
    _update_avec_variable(
        "UPDATE audit_journalaudit SET ip_address = NULL, "
        'after = \'{"email": "[anonymisé]"}\'::jsonb WHERE id = %s',
        [entree.pk],
    )
    entree.refresh_from_db()
    assert entree.ip_address is None and entree.after == {"email": "[anonymisé]"}


def test_ca18_procedure_python_conforme_au_trigger(admin1):
    """La procédure applicative ne produit que des effacements admis (IPv4 et IPv6, listes,
    dictionnaires imbriqués, libellé neutre)."""
    entree = _entree_a_effacer(admin1)
    autre = log(
        AuditAction.SYNC,
        request=_Requete(IP6),
        metadata={
            "souhaits_ignores_detail": ["CA-1", "CA-2"],
            "refusees_detail": [{"source_id": "CA-3", "motif": "doublon_poste"}],
            "donnees_declarees": {"diplome": {"intitule": "Master", "annee": 2015}},
            "compte": 3,
        },
    )
    rapport = anonymisation.anonymiser_entrees(JournalAudit.objects.all())
    assert rapport.anonymisees == 2
    autre.refresh_from_db()
    assert autre.metadata == {
        "souhaits_ignores_detail": ["[anonymisé]", "[anonymisé]"],
        "refusees_detail": [{"source_id": "[anonymisé]", "motif": "[anonymisé]"}],
        "donnees_declarees": {"diplome": {"intitule": "[anonymisé]", "annee": "[anonymisé]"}},
        "compte": 3,
    }
    assert autre.ip_address == "2001:db8:abcd::"
    entree.refresh_from_db()
    # « liste » n'est pas une clé personnelle : inchangée.
    assert entree.before == {"email": "[anonymisé]", "liste": [TEL, "garde"]}
    # Second passage : rien ne change (date d'anonymisation figée).
    date_avant = entree.anonymise_le
    anonymisation.anonymiser_entrees(JournalAudit.objects.all())
    entree.refresh_from_db()
    assert entree.anonymise_le == date_avant


def test_ca18_truncate_refuse_hors_base_de_test():
    assert _existe(SQL_TRIGGER_TRUNCATE)
    source = _fonction_trigger()
    assert "TRUNCATE interdit" in source and "test\\_%" in source


def test_ca18_procedure_en_echec_ne_masque_pas_l_erreur():
    """Point 10 : en cas d'erreur, aucune requête « off » n'est envoyée dans une transaction
    en échec ; l'annulation rétablit la variable."""
    from django.db import DataError

    with (
        pytest.raises(DataError, match="division by zero"),
        anonymisation._procedure_autorisee(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SELECT 1 / 0")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('mafoa.audit_anonymisation', true)")
        assert cursor.fetchone()[0] in (None, "", "off")


def test_ca18_controle_systeme_refuse_la_variable_hors_procedure():
    from django.core.exceptions import ImproperlyConfigured

    assert conformite_checks.check_variable_anonymisation(databases=["default"]) == []
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('mafoa.audit_anonymisation', 'on', false)")
        erreurs = conformite_checks.check_variable_anonymisation(databases=["default"])
        assert [e.id for e in erreurs] == ["conformite.E010"] and "session" in erreurs[0].msg
        with pytest.raises(ImproperlyConfigured, match="hors de la procédure"):
            conformite_checks.refuser_variable_a_la_connexion(None, connection)
        transaction.set_rollback(True)
    assert conformite_checks.check_variable_anonymisation(databases=["default"]) == []


# --------------------------------------------------------------------------------------
# Relecture conformité — purge revalidée sous verrou, lots, orphelins (points 2, 7, 8, 11)
# --------------------------------------------------------------------------------------


def _dossier_purgeable(org, nom=NOM, email=EMAIL, cin=CIN, tel=TEL):
    _, poste = creer_concours(org, cloture=date.today() - timedelta(days=1000))
    candidat = creer_candidat(nom=nom, email=email, cin=cin, tel=tel)
    return candidature_concours(candidat, poste, depot=maintenant() - timedelta(days=1100))


def test_point2_candidature_importee_entre_selection_et_suppression_conservee(
    org, admin1, monkeypatch
):
    ancienne = _dossier_purgeable(org)
    ancienne.source_id = "CA-ancienne"
    ancienne.save(update_fields=["source_id"])
    candidat = ancienne.candidat
    candidat.source_id = "U-1"
    candidat.save(update_fields=["source_id"])
    _, poste = creer_concours(org, statut=Concours.Statut.EN_EVALUATION)
    originale = purge.conservation.selection_a_purger
    inseree = {}

    def selection_puis_import(reference=None):
        selection = originale(reference)
        assert ancienne.pk in selection.candidatures and candidat.pk in selection.candidats
        # Une synchronisation importe une nouvelle candidature du même candidat.
        inseree["c"] = candidature_concours(candidat, poste, source_id="CA-nouvelle")
        return selection

    monkeypatch.setattr(purge.conservation, "selection_a_purger", selection_puis_import)
    rapport = purge.purger_donnees_personnelles()
    assert not Candidature.objects.filter(pk=ancienne.pk).exists()
    assert Candidature.objects.filter(pk=inseree["c"].pk).exists()
    assert Candidat.objects.filter(pk=candidat.pk).exists()
    assert rapport.compteurs["candidatures"] == 1 and rapport.compteurs["candidats"] == 0
    # Ni la nouvelle candidature ni le candidat ne sont exclus de la synchronisation.
    assert ExclusionSynchronisation.objects.count() == 1
    assert exclusions.Exclusions("candidature").contient("CA-ancienne")
    assert not exclusions.Exclusions("candidature").contient("CA-nouvelle")
    assert not exclusions.Exclusions("candidat").contient("U-1")


def test_point2_revalidation_sous_verrou(org, admin1, monkeypatch):
    c = _dossier_purgeable(org)
    originale = purge.conservation.selection_a_purger

    def selection_puis_activite(reference=None):
        selection = originale(reference)
        # Activité survenue depuis la sélection : nouvelle date de dépôt (réimport).
        Candidature.objects.filter(pk=c.pk).update(date_candidature=maintenant())
        return selection

    monkeypatch.setattr(purge.conservation, "selection_a_purger", selection_puis_activite)
    rapport = purge.purger_donnees_personnelles()
    assert Candidature.objects.filter(pk=c.pk).exists()
    assert rapport.ignorees["plus_purgeables_sous_verrou"] == 1
    assert rapport.compteurs["candidatures"] == 0


def test_point8_purge_par_lots_journalises_et_recapitulatif(org, admin1):
    dossiers = [
        _dossier_purgeable(org, nom=f"Fictif{i} Lot", email=f"lot{i}@exemple.test", cin="", tel="")
        for i in range(3)
    ]
    simulation = purge.purger_donnees_personnelles(simulation=True, taille_lot=1)
    assert simulation.lots == 3 and simulation.compteurs["candidatures"] == 3
    assert not JournalAudit.objects.filter(action=AuditAction.PURGE).exists()
    assert Candidature.objects.count() == 3
    rapport = purge.purger_donnees_personnelles(acteur=admin1, taille_lot=1)
    assert rapport.lots == 3 and rapport.compteurs["candidatures"] == 3
    lots = JournalAudit.objects.filter(
        action=AuditAction.PURGE, metadata__operation="purge_conservation_lot"
    ).order_by("pk")
    assert [e.metadata["lot"] for e in lots] == [1, 2, 3]
    assert all(e.metadata["lots"] == 3 and e.metadata["candidatures"] == 1 for e in lots)
    recap = recapitulatif_purge()
    assert recap.pk > lots.last().pk and recap.metadata["candidatures"] == 3
    assert recap.metadata["lots"] == 3
    assert not Candidature.objects.filter(pk__in=[d.pk for d in dossiers]).exists()


def test_point8_un_candidat_n_est_jamais_coupe_entre_deux_lots():
    selection = purge.conservation.Selection(
        candidatures=[1, 2, 3, 4, 5],
        candidats=[10, 11, 12, 13],
        ignorees={},
        candidat_par_candidature={1: 10, 2: 10, 3: 11, 4: 11, 5: 12},
        candidats_sans_candidature=[13],
    )
    lots = purge.decouper_en_lots(selection, taille=2)
    assert lots == [([1, 2], [10]), ([3, 4], [11]), ([5], [12]), ([], [13])]
    vide = purge.conservation.Selection(candidatures=[], candidats=[], ignorees={})
    assert purge.decouper_en_lots(vide) == [([], [])]


def test_codex_un_candidat_volumineux_ne_depasse_pas_la_taille_des_lots():
    """Un candidat qui a plus de candidatures que la taille d'un lot est réparti en lots
    pleins ; il n'est rattaché qu'au dernier (supprimé avec sa dernière candidature)."""
    selection = purge.conservation.Selection(
        candidatures=[1, 2, 3, 4, 5, 6, 7],
        candidats=[10, 11, 12],
        ignorees={},
        candidat_par_candidature={1: 10, 2: 11, 3: 11, 4: 11, 5: 11, 6: 11, 7: 12},
        candidats_sans_candidature=[],
    )
    lots = purge.decouper_en_lots(selection, taille=2)
    assert lots == [([1], [10]), ([2, 3], []), ([4, 5], []), ([6, 7], [11, 12])]
    assert all(len(c) <= 2 for c, _ in lots)
    exact = purge.conservation.Selection(
        candidatures=[1, 2, 3, 4],
        candidats=[10],
        ignorees={},
        candidat_par_candidature={1: 10, 2: 10, 3: 10, 4: 10},
    )
    assert purge.decouper_en_lots(exact, taille=2) == [([1, 2], []), ([3, 4], [10])]


def _appel_orphelin():
    return AppelIA.objects.create(
        tache="lecture_piece",
        modele="modele-test",
        prompt_nom="lecture",
        prompt_version="1",
        entree={"user": "[NOM_1] texte pseudonymisé"},
        statut=AppelIA.Statut.SUCCES,
    )


def test_point7_appels_ia_orphelins_purges_apres_la_duree(admin1):
    ancien = _appel_orphelin()
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(729))
    assert rapport.appels_ia_orphelins == 0 and AppelIA.objects.filter(pk=ancien.pk).exists()
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(731), acteur=admin1)
    assert rapport.appels_ia_orphelins == 1 and not AppelIA.objects.exists()
    assert recapitulatif_purge().metadata["appels_ia_orphelins"] == 1


def test_point11_identifiants_herites_purges(org, admin1):
    from apps.recruitment.models import IdentifiantHerite

    c = _dossier_purgeable(org)
    piece = dossier_complet(c, admin1)
    IdentifiantHerite.objects.create(
        modele="Candidat", objet_id=c.candidat_id, ancien="a", nouveau="U-9"
    )
    IdentifiantHerite.objects.create(
        modele="Candidature", objet_id=c.pk, ancien="b", nouveau="CA-9"
    )
    IdentifiantHerite.objects.create(modele="Piece", objet_id=piece.pk, ancien="c", nouveau="PI-9")
    temoin = IdentifiantHerite.objects.create(
        modele="Candidature", objet_id=c.pk + 1000, ancien="d", nouveau="CA-10"
    )
    rapport = purge.purger_donnees_personnelles(reference=plus_tard(800))
    assert list(IdentifiantHerite.objects.all()) == [temoin]
    assert rapport.compteurs["identifiants_herites"] == 3


def test_point12_motif_d_anomalie_liee_d_un_autre_dossier_masque(org, admin1):
    c = _dossier_purgeable(org)
    _, poste = creer_concours(org, statut=Concours.Statut.EN_EVALUATION)
    autre = candidature_concours(
        creer_candidat(nom="Autre Personne", email="autre@exemple.test", cin="", tel=""), poste
    )
    liee = Anomalie.objects.create(
        candidature=autre,
        candidature_liee=c,
        type=Anomalie.Type.AUTRE,
        gravite=Anomalie.Gravite.INFO,
        description="Un autre compte candidat a une candidature.",
        resolue=True,
        motif_resolution=f"Ce n'est pas {NOM} ({EMAIL}) : personnes différentes.",
    )
    rapport = purge.purger_donnees_personnelles()
    liee.refresh_from_db()
    assert liee.candidature_liee_id is None
    assert NOM not in liee.motif_resolution and EMAIL not in liee.motif_resolution
    assert "personnes différentes" in liee.motif_resolution
    assert rapport.compteurs["motifs_anomalies_liees_masques"] == 1


# --------------------------------------------------------------------------------------
# Relecture conformité — synchronisation (points 3, 4 et 13)
# --------------------------------------------------------------------------------------


def test_point3_synchronisation_et_suppression_prennent_le_verrou_commun(synchronise, monkeypatch):
    from apps.conformite import verrous

    constats = []

    class SourceTemoin(FixtureSource):
        def list_candidats(self, since=None):
            constats.append(("sync", verrous.verrou_detenu()))
            return super().list_candidats(since)

    sync_from_source(SourceTemoin(seed=1234), compute_hashes=False)
    originale = exclusions.exclure

    def exclure_temoin(*args, **kwargs):
        constats.append(("suppression", verrous.verrou_detenu()))
        return originale(*args, **kwargs)

    monkeypatch.setattr(purge.exclusions, "exclure", exclure_temoin)
    candidat = _candidat_du_site()
    purge.supprimer_dossiers(
        [], [candidat.pk], motif_exclusion="suppression", toutes_candidatures=True
    )
    assert constats and all(detenu for _, detenu in constats)
    assert {nom for nom, _ in constats} == {"sync", "suppression"}
    assert not verrous.verrou_detenu() or connection.in_atomic_block


def test_point3_exclusions_reverifiees_juste_avant_l_import(synchronise):
    candidat = Candidat.objects.exclude(source_id="").order_by("pk").first()
    poste = PosteConcours.objects.exclude(source_id="").order_by("pk").last()

    class SourceExclusionTardive(SourceAvecNouvelleCandidature):
        def list_candidatures(self, since=None):
            # Exclusion enregistrée après le chargement de l'index de la synchronisation.
            exclusions.exclure("candidature", ["JA-987654"], "suppression")
            return super().list_candidatures(since)

    source = SourceExclusionTardive(
        seed=1234, candidat_source_id=candidat.source_id, poste_source_id=poste.source_id
    )
    rapport = sync_from_source(source, compute_hashes=False)
    assert not Candidature.objects.filter(source_id="JA-987654").exists()
    assert rapport.exclusions["detectees_a_la_reverification"] == 1
    assert rapport.exclusions["candidatures"] == 1


def test_point4_synchronisation_refusee_si_la_cle_a_change(synchronise, settings):
    from integrations.site_source.sync import SyncError

    exclusions.exclure("candidature", ["CA-fictif"], "purge")
    settings.CONSERVATION_EXCLUSION_CLE = "une-autre-cle-dediee-de-test-000000000000"
    with pytest.raises(SyncError, match="ne correspond plus"):
        sync_from_source(synchronise, compute_hashes=False)
    # Liste existante sans version enregistrée : refus aussi.
    settings.CONSERVATION_EXCLUSION_CLE = dj_settings.CONSERVATION_EXCLUSION_CLE
    VersionCleExclusion.objects.all().delete()
    with pytest.raises(exclusions.CleExclusionIncoherente):
        exclusions.verifier_cle()


def test_point4_cle_dediee_obligatoire_en_production(monkeypatch):
    import importlib

    from django.core.exceptions import ImproperlyConfigured

    base = importlib.import_module("config.settings.base")
    prod = importlib.import_module("config.settings.prod")
    try:
        for valeur in ("", "trop-courte-31-octets-0000000000"[:31], " " * 32, " " * 8 + "x" * 30):
            monkeypatch.setenv("CONSERVATION_EXCLUSION_CLE", valeur)
            importlib.reload(base)
            with pytest.raises(ImproperlyConfigured, match="CONSERVATION_EXCLUSION_CLE"):
                importlib.reload(prod)
        monkeypatch.setenv("CONSERVATION_EXCLUSION_CLE", "x" * 32)
        importlib.reload(base)
        importlib.reload(prod)
    finally:
        monkeypatch.undo()
        importlib.reload(base)
        importlib.reload(prod)


def test_point13_incrementale_signale_le_candidat_exclu_sans_rien_importer(synchronise):
    candidat = _candidat_du_site()
    candidat_source = candidat.source_id
    postes_pris = set(candidat.candidatures.values_list("poste_concours__source_id", flat=True))
    poste = PosteConcours.objects.exclude(source_id__in=postes_pris).exclude(source_id="").first()
    purge.supprimer_dossiers(
        [], [candidat.pk], motif_exclusion="suppression", toutes_candidatures=True
    )
    source = SourceAvecNouvelleCandidature(
        seed=1234, candidat_source_id=candidat_source, poste_source_id=poste.source_id
    )
    # Incrémentale : le profil du candidat (non modifié) n'est pas dans le lot.
    source.list_candidats = lambda since=None: []
    rapport = sync_from_source(source, compute_hashes=False, since=timezone.now())
    assert rapport.exclusions["nouvelles_candidatures_en_attente"] == 1
    assert rapport.exclusions["levees"] == 0
    assert not Candidat.objects.filter(source_id=candidat_source).exists()
    assert exclusions.Exclusions("candidat").contient(candidat_source)


def test_point13_exclusion_levee_seulement_apres_creation():
    from integrations.site_source.sync import SyncReport, _ExclusionsSync

    exclusions.exclure("candidat", ["U-77"], "purge")
    reimporte = creer_candidat(source_id="U-77")
    exclus = _ExclusionsSync(
        exclusions.Exclusions("candidat"), exclusions.Exclusions("candidature")
    )
    exclus.levees_en_attente["U-77"] = reimporte
    rapport = SyncReport()
    candidats = {"U-77": reimporte}
    exclus.finaliser(rapport, candidats)  # aucune candidature créée : rien n'est levé
    assert rapport.exclusions["levees_annulees"] == 1 and rapport.exclusions["levees"] == 0
    assert not Candidat.objects.filter(pk=reimporte.pk).exists() and not candidats
    assert exclusions.Exclusions("candidat").contient("U-77")


# --------------------------------------------------------------------------------------
# Relecture conformité — traces citant un candidat supprimé (points 5 et 6)
# --------------------------------------------------------------------------------------


def test_point5_suppression_anonymise_recherches_et_cite_les_rapports_de_synchronisation(
    client, admin1, dossier_spontane
):
    candidat, c = dossier_spontane
    Candidat.objects.filter(pk=candidat.pk).update(source_id="U-4242")
    Candidature.objects.filter(pk=c.pk).update(source_id="CA-4242")
    visees = [
        log(AuditAction.VIEW, actor=admin1, metadata={"vue": "liste", "recherche": terme})
        for terme in (
            "Zineb Testkan",
            "testkan  ZINEB ingénieur",
            EMAIL.upper(),
            "06 12 34 56 78",
            CIN.lower(),
        )
    ]
    temoins = [
        log(AuditAction.VIEW, actor=admin1, metadata={"vue": "liste", "recherche": terme})
        for terme in ("Testkan", "zineb", "ingénieur", "Autre Nom", "0699999999", "zt")
    ]
    sync_visee = log(
        AuditAction.SYNC,
        metadata={
            "souhaits_ignores_detail": ["CA-4242", "CA-AUTRE"],
            "refusees_detail": [
                {"source_id": "CA-4242", "motif": "doublon_poste"},
                {"source_id": "CA-AUTRE-2", "motif": "doublon_poste"},
            ],
            "absences_detail": [{"source_id": "U-4242", "motif": "absente"}],
            "motif_forcage": "Forçage motivé du garde-fou",
            "refusees": 2,
        },
    )
    sync_temoin = log(AuditAction.SYNC, metadata={"souhaits_ignores_detail": ["CA-AUTRE"]})
    reauthentifier(client, admin1)
    response = client.post(
        reverse("conformite:droits_suppression", args=[candidat.pk]),
        {"motif": "Demande écrite de la personne reçue le 1er du mois", "confirmation": "on"},
    )
    assert response.status_code == 302
    for e in visees:
        e.refresh_from_db()
        assert e.metadata["recherche"] == "[anonymisé]" and e.anonymise_le is not None, e.pk
    for e in temoins:
        e.refresh_from_db()
        assert e.metadata["recherche"] != "[anonymisé]" and e.anonymise_le is None
    # Point 3 : seules les citations des identifiants supprimés sont effacées.
    sync_visee.refresh_from_db()
    assert sync_visee.metadata == {
        "souhaits_ignores_detail": ["[anonymisé]", "CA-AUTRE"],
        "refusees_detail": [
            {"source_id": "[anonymisé]", "motif": "doublon_poste"},
            {"source_id": "CA-AUTRE-2", "motif": "doublon_poste"},
        ],
        "absences_detail": [{"source_id": "[anonymisé]", "motif": "absente"}],
        "motif_forcage": "Forçage motivé du garde-fou",
        "refusees": 2,
    }
    # Effacement partiel : l'anonymisation par ancienneté reprendra l'entrée entière.
    assert sync_visee.anonymise_le is None
    sync_temoin.refresh_from_db()
    assert sync_temoin.metadata == {"souhaits_ignores_detail": ["CA-AUTRE"]}
    assert "U-4242" not in texte_journal() and "CA-4242" not in texte_journal()
    anonymisation.anonymiser_journal(reference=plus_tard(800))
    sync_visee.refresh_from_db()
    assert sync_visee.metadata["souhaits_ignores_detail"] == ["[anonymisé]", "[anonymisé]"]
    assert sync_visee.metadata["motif_forcage"] == "[anonymisé]"
    assert sync_visee.anonymise_version == anonymisation.VERSION_INVENTAIRE


def test_point6_inventaire_des_cles_detail_de_la_synchronisation():
    import re

    from integrations.site_source import sync

    source = Path(sync.__file__).read_text()
    cles = set(re.findall(r'"(\w+_detail)"', source))
    assert cles, "inventaire vide : motif de recherche à revoir"
    couvertes = (
        anonymisation.CLES_PERSONNELLES
        | anonymisation.DETAILS_SYNC_SOURCE_ID_SOUS_CLE
        | anonymisation.DETAILS_SYNC_SANS_IDENTIFIANT_SITE
    )
    assert cles <= couvertes, f"clés *_detail non classées : {sorted(cles - couvertes)}"
    for cle in anonymisation.DETAILS_SYNC_SOURCE_ID_SOUS_CLE:
        assert cle in cles


def test_point6_rapport_de_synchronisation_sans_identifiant_du_site_apres_anonymisation():
    from integrations.site_source.sync import SyncReport

    rapport = SyncReport()
    ids = [f"SITE-{i}" for i in range(8)]
    rapport.refusees.append({"source_id": ids[0], "motif": "x"})
    rapport.conflits_type.append({"candidature_id": 1, "source_id": ids[1]})
    rapport.souhaits_ignores.append(ids[2])
    rapport.pieces_trop_volumineuses.append(ids[3])
    rapport.objets_refuses.append({"objet": "poste", "source_id": ids[4], "motif": "x"})
    rapport.absences_detail.append({"source_id": ids[5], "motif": "absente"})
    rapport.empreintes_differentes.append(7)
    rapport.cv_remplaces_detail.append(8)
    rapport.dossiers_modifies_source.append(9)
    masque = json.dumps(anonymisation.masquer(rapport.audit_metadata()))
    for i in ids[:6]:
        assert i not in masque, i


def test_ca18_controle_systeme_detecte_un_parametre_de_role_ou_de_base():
    """Paramètre ``ALTER ROLE / DATABASE ... SET`` (exige un superutilisateur : simulé)."""

    class CurseurFactice:
        def __init__(self):
            self.resultats = [[("off",)], [("mafoa", "*"), ("*", "mafoa")]]

        def execute(self, sql, params=None):
            self.courant = self.resultats.pop(0)
            if params and "%" in str(params[-1]):
                assert params == ["mafoa.audit_anonymisation=%"]

        def fetchone(self):
            return self.courant[0]

        def fetchall(self):
            return self.courant

    sources = anonymisation.sources_variable_active(CurseurFactice())
    assert sources == ["rôle mafoa, base *", "rôle *, base mafoa"]


# --------------------------------------------------------------------------------------
# Contre-relecture — listes figées du trigger, version de l'inventaire, rotation de clé
# --------------------------------------------------------------------------------------


def _liste_sql(fonction: str) -> list[str]:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {fonction}()")
        return list(cursor.fetchone()[0])


def test_cr2_listes_du_trigger_identiques_au_code():
    assert sorted(_liste_sql("audit_cles_effacables")) == sorted(
        anonymisation.CLES_PERSONNELLES | anonymisation.CLES_IP
    )
    assert _liste_sql("audit_modeles_libelle_neutre") == [
        m for _, m in anonymisation.MODELES_DOSSIER
    ]


@pytest.mark.parametrize("cle", ["decision", "statut", "candidature_id", "force"])
def test_cr2_effacement_d_une_cle_non_inventoriee_refuse(admin1, cle):
    entree = log(
        AuditAction.DECISION,
        actor=admin1,
        metadata={"decision": "retenue", "statut": "eligible", "candidature_id": 5, "force": True},
    )
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET metadata = jsonb_set(metadata, %s, "
            "'\"[anonymisé]\"'), anonymise_le = now() WHERE id = %s",
            ["{" + cle + "}", entree.pk],
        )
    entree.refresh_from_db()
    assert entree.metadata[cle] != "[anonymisé]"


def test_cr2_effacement_sous_une_cle_inventoriee_a_toute_profondeur(admin1):
    entree = log(
        AuditAction.SYNC,
        metadata={"refusees_detail": [{"source_id": "CA-1", "motif": "x", "objet": "poste"}]},
    )
    _update_avec_variable(
        "UPDATE audit_journalaudit SET metadata = "
        '\'{"refusees_detail": [{"source_id": "[anonymisé]", "motif": "x", '
        '"objet": "poste"}]}\'::jsonb WHERE id = %s',
        [entree.pk],
    )
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET metadata = "
            '\'{"refusees_detail": [{"source_id": "[anonymisé]", "motif": "x", '
            '"objet": "[anonymisé]"}]}\'::jsonb WHERE id = %s',
            [entree.pk],
        )


def test_cr1_libelle_par_renommage_du_content_type_refuse(admin1):
    candidat = creer_candidat()
    entree = log(AuditAction.VIEW, actor=admin1, obj=candidat, object_repr="Fiche nominative")
    ct = ContentType.objects.get_for_model(Candidat)
    with connection.cursor() as cursor:
        # Attaque : le rôle applicatif renomme temporairement le type de contenu.
        cursor.execute(
            "UPDATE django_content_type SET model = 'libelle choisi' WHERE id = %s", [ct.pk]
        )
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET object_repr = 'libelle choisi #' || object_id "
            "WHERE id = %s",
            [entree.pk],
        )
    with connection.cursor() as cursor:
        cursor.execute("UPDATE django_content_type SET model = 'candidat' WHERE id = %s", [ct.pk])
    ContentType.objects.clear_cache()
    # Seuls les noms figés sont admis (et l'identifiant de l'objet visé).
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET object_repr = 'candidat #999' WHERE id = %s",
            [entree.pk],
        )
    _update_avec_variable(
        "UPDATE audit_journalaudit SET object_repr = 'candidat #' || object_id WHERE id = %s",
        [entree.pk],
    )
    entree.refresh_from_db()
    assert entree.object_repr == f"candidat #{candidat.pk}"


def test_cr5_version_de_l_inventaire_reprise_par_anciennete(admin1):
    entree = log(
        AuditAction.UPDATE,
        actor=admin1,
        metadata={"recherche": NOM, "email": EMAIL},
    )
    # Entrée anonymisée selon une version antérieure (seule la recherche effacée).
    _update_avec_variable(
        "UPDATE audit_journalaudit SET metadata = jsonb_set(metadata, '{recherche}', "
        "'\"[anonymisé]\"'), anonymise_le = now(), anonymise_version = 1 WHERE id = %s",
        [entree.pk],
    )
    rapport = anonymisation.anonymiser_journal(reference=plus_tard(800))
    entree.refresh_from_db()
    assert entree.metadata == {"recherche": "[anonymisé]", "email": "[anonymisé]"}
    assert entree.anonymise_version == anonymisation.VERSION_INVENTAIRE
    assert rapport.anonymisees >= 1
    # La version ne décroît jamais ; elle exige une date d'anonymisation.
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET anonymise_version = 1 WHERE id = %s", [entree.pk]
        )
    neuve = log(AuditAction.VIEW, metadata={"page": 1})
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET anonymise_version = 9 WHERE id = %s", [neuve.pk]
        )
    # Second passage : l'entrée à jour n'est plus reprise.
    second = anonymisation.anonymiser_journal(reference=plus_tard(800))
    assert second.deja_anonymisees >= 1
    assert not JournalAudit.objects.filter(
        pk=entree.pk, anonymise_version__lt=anonymisation.VERSION_INVENTAIRE
    ).exists()


def test_cr10_anonymisation_du_journal_par_lots(monkeypatch):
    for i in range(5):
        log(AuditAction.VIEW, metadata={"recherche": f"terme {i}"})
    monkeypatch.setattr(anonymisation, "TAILLE_LOT", 2)
    rapport = anonymisation.anonymiser_journal(reference=plus_tard(800))
    assert rapport.anonymisees == 5
    assert not JournalAudit.objects.filter(
        action=AuditAction.VIEW, anonymise_le__isnull=True
    ).exists()


def test_cr7_base_de_test_refusee_en_production(settings):
    assert conformite_checks.check_base_de_production() == []
    settings.MAFOA_PRODUCTION = True
    erreurs = conformite_checks.check_base_de_production()
    assert dj_settings.DATABASES["default"]["NAME"].startswith("test_")
    assert [e.id for e in erreurs] == ["conformite.E011"]
    assert conformite_checks.erreurs_bases_de_test({"default": {"NAME": "mafoa_prod"}}) == []


@pytest.mark.parametrize(
    "terme, attendu",
    [
        ("Zineb Testkan", True),
        ("TESTKAN zineb", True),
        ("zineb testkan ingénieur", True),
        ("Testkan", False),
        ("zineb", False),
        ("zt", False),
        ("ab", False),
        (EMAIL, True),
        ("zineb.testkan@", True),
        ("0612345678", True),
        ("+212 6 12 34 56 78", True),
        ("98765", False),
        ("12345", True),  # fragment de CIN (4 caractères au moins)
        (CIN.lower(), True),
        ("ZT12", True),
        ("ingénieur", False),
    ],
)
def test_cr8_correspondance_des_recherches(terme, attendu):
    identite = purge.Identite.de(creer_candidat())
    assert identite.recherchee_par(terme) is attendu


def test_cr9_rotation_de_cle_par_reenrobage(settings, admin1, synchronise):
    ancienne = dj_settings.CONSERVATION_EXCLUSION_CLE
    exclusions.exclure("candidature", ["CA-1", "CA-2"], "purge")
    avant = set(ExclusionSynchronisation.objects.values_list("empreinte", flat=True))
    nouvelle = "nouvelle-cle-apres-fuite-0000000000000000"
    settings.CONSERVATION_EXCLUSION_CLE = nouvelle
    with pytest.raises(exclusions.CleExclusionIncoherente):
        exclusions.verifier_cle()
    with pytest.raises(CommandError, match="Aucune clé enrobée"):
        call_command("reenrober_cle_exclusion", "--acteur", admin1.email, stdout=StringIO())
    settings.CONSERVATION_EXCLUSION_CLES_ENROBEES = ["mauvaise-cle"]
    with pytest.raises(CommandError, match="ne correspond pas"):
        call_command("reenrober_cle_exclusion", "--acteur", admin1.email, stdout=StringIO())
    settings.CONSERVATION_EXCLUSION_CLES_ENROBEES = [ancienne]
    sortie = StringIO()
    call_command("reenrober_cle_exclusion", "--acteur", admin1.email, stdout=sortie)
    assert "2 empreinte(s)" in sortie.getvalue()
    apres = set(ExclusionSynchronisation.objects.values_list("empreinte", flat=True))
    assert apres.isdisjoint(avant)
    exclusions.verifier_cle()
    assert exclusions.Exclusions("candidature").contient("CA-1")
    assert not exclusions.Exclusions("candidature").contient("CA-3")
    sync_from_source(synchronise, compute_hashes=False)  # la clé est acceptée
    with pytest.raises(CommandError, match="déjà enrobée"):
        call_command("reenrober_cle_exclusion", "--acteur", admin1.email, stdout=StringIO())
    entree = JournalAudit.objects.get(metadata__operation="reenrobage_cle_exclusion")
    assert entree.actor == admin1 and entree.metadata["empreintes"] == 2
    assert nouvelle not in json.dumps(entree.metadata) and ancienne not in json.dumps(
        entree.metadata
    )


# --------------------------------------------------------------------------------------
# Vérification finale — libellé du bon modèle, version de l'inventaire bornée
# --------------------------------------------------------------------------------------


def test_vf1_libelle_neutre_d_un_autre_modele_refuse():
    ct_candidature = ContentType.objects.get_for_model(Candidature)
    # Entrée rattachée à une candidature : seul « candidature #<id> » est admis.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            'INSERT INTO audit_journalaudit ("timestamp", actor_repr, action, content_type_id, '
            "object_id, object_repr, user_agent, metadata, before, after) VALUES (now(), "
            "'système', 'decision', %s, '42', 'Décision fictive', '', '{}', null, null) "
            "RETURNING id",
            [ct_candidature.pk],
        )
        pk = cursor.fetchone()[0]
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET object_repr = 'decision #42', anonymise_le = now() "
            "WHERE id = %s",
            [pk],
        )
    _update_avec_variable(
        "UPDATE audit_journalaudit SET object_repr = 'candidature #42', anonymise_le = now() "
        "WHERE id = %s",
        [pk],
    )
    assert JournalAudit.objects.get(pk=pk).object_repr == "candidature #42"


def test_vf2_version_d_inventaire_bornee_a_la_version_courante(admin1):
    entree = log(AuditAction.DECISION, actor=admin1, metadata={"motif": "x"})
    with pytest.raises(DatabaseError, match="effacement"):
        _update_avec_variable(
            "UPDATE audit_journalaudit SET anonymise_version = 32767, anonymise_le = now() "
            "WHERE id = %s",
            [entree.pk],
        )
    _update_avec_variable(
        "UPDATE audit_journalaudit SET anonymise_version = %s, anonymise_le = now() WHERE id = %s",
        [anonymisation.VERSION_INVENTAIRE, entree.pk],
    )


def test_vf2_version_figee_du_trigger_identique_au_code():
    import importlib

    migration = importlib.import_module("apps.audit.migrations.0008_kan31_effacement_monotone")
    assert migration.VERSION_INVENTAIRE == anonymisation.VERSION_INVENTAIRE


def test_codex_purge_d_un_candidat_volumineux_en_plusieurs_lots(org, admin1):
    premiere = _dossier_purgeable(org)
    candidat = premiere.candidat
    autres = []
    for _ in range(2):
        _, poste = creer_concours(org, cloture=date.today() - timedelta(days=1000))
        autres.append(
            candidature_concours(candidat, poste, depot=maintenant() - timedelta(days=1100))
        )
    rapport = purge.purger_donnees_personnelles(acteur=admin1, taille_lot=2)
    assert rapport.lots == 2 and rapport.compteurs["candidatures"] == 3
    assert not Candidature.objects.filter(candidat_id=candidat.pk).exists()
    assert not Candidat.objects.filter(pk=candidat.pk).exists()
    lots = JournalAudit.objects.filter(
        action=AuditAction.PURGE, metadata__operation="purge_conservation_lot"
    )
    assert all(e.metadata["candidatures"] <= 2 for e in lots)

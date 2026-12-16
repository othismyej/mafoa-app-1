"""Tests d'acceptation de KAN-47, lot 1 — Grilles d'évaluation (sans IA).

Attentes fondées sur ``docs/specs/KAN-47-grille-evaluation.md`` (CA1 à CA14, règles 5 à 22, 43,
44, 50 et 52). Données entièrement fictives ; aucun appel IA.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib import admin
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.audit.models import AuditAction, JournalAudit
from apps.evaluation import grilles as service
from apps.evaluation.grille_conformite import categories_texte
from apps.evaluation.grilles import ConfirmationRequise, CritereSaisi, GrilleError
from apps.evaluation.models import Critere, GrilleEvaluation, Score
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    OffreEmploi,
    Organisation,
    PosteConcours,
)

from .conftest import make_user

pytestmark = pytest.mark.django_db

G = GrilleEvaluation.Statut
BASE_DIR = Path(settings.BASE_DIR)
NOUVEAUX_GABARITS = [
    BASE_DIR / "templates" / "evaluation" / "grille_editeur.html",
    BASE_DIR / "templates" / "evaluation" / "_grille_somme.html",
    BASE_DIR / "templates" / "evaluation" / "_grilles_concours.html",
    BASE_DIR / "templates" / "evaluation" / "grilles_initialiser.html",
    BASE_DIR / "templates" / "recruitment" / "concours_detail.html",
]


# --------------------------------------------------------------------------------------
# Jeu de données de référence (fictif)
# --------------------------------------------------------------------------------------


@pytest.fixture
def org(db):
    return Organisation.objects.create(nom="Société fictive SRM Sud", type=Organisation.Type.PUBLIC)


@pytest.fixture
def cs1(org):
    return Concours.objects.create(
        organisation=org,
        intitule="Concours fictif SRM Sud 2026",
        statut=Concours.Statut.EN_EVALUATION,
    )


@pytest.fixture
def p1(cs1):
    return PosteConcours.objects.create(
        concours=cs1, intitule="Ingénieur réseaux d'eau", reference="P1"
    )


@pytest.fixture
def p2(cs1):
    return PosteConcours.objects.create(concours=cs1, intitule="Technicien SIG", reference="P2")


def critere(libelle, ponderation, sources, **kw) -> CritereSaisi:
    c = CritereSaisi.vide()
    c.libelle = libelle
    c.ponderation = str(ponderation)
    c.sources = list(sources)
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def k1_k4() -> list[CritereSaisi]:
    return [
        critere("Adéquation du diplôme au poste", 30, ["diplome", "donnees_declarees"]),
        critere("Expérience en projets d'infrastructure hydraulique", 40, ["attestation", "cv"]),
        critere("Maîtrise des outils SIG", 20, ["cv"]),
        critere("Certifications professionnelles", 10, ["cv", "donnees_declarees"]),
    ]


@pytest.fixture
def modele(cs1, direction_user):
    return service.creer_modele(cs1, direction_user, k1_k4())


@pytest.fixture
def g1(p1, modele, direction_user):
    """G1 : version 1 de P1 copiée de M, active."""
    grille = service.initialiser_poste(p1, direction_user, mode="modele")
    return service.activer(grille.pk, direction_user, revision=grille.revision)


def candidature(poste) -> Candidature:
    candidat = Candidat.objects.create(
        nom="FICTIF", prenom="Test", email=f"test{Candidat.objects.count()}@example.com"
    )
    return Candidature.objects.create(
        candidat=candidat, poste_concours=poste, date_candidature=timezone.now()
    )


def score_sur(grille, poste) -> Score:
    return Score.objects.create(
        candidature=candidature(poste), grille=grille, note_globale=0, origine=Score.Origine.IA
    )


def form_data(saisis, revision="", action="enregistrer", **extra) -> dict:
    data = {"revision": revision, "nb_criteres": len(saisis), "action": action, **extra}
    for i, s in enumerate(saisis):
        p = f"criteres-{i}-"
        data[p + "code"] = s.code
        data[p + "libelle"] = s.libelle
        data[p + "description"] = s.description
        data[p + "ponderation"] = s.ponderation
        data[p + "bareme_max"] = s.bareme_max
        data[p + "consignes_ia"] = s.consignes_ia
        data[p + "sources"] = s.sources
        data[p + "nb_niveaux"] = len(s.echelle)
        for k, n in enumerate(s.echelle):
            data[f"{p}niveau-{k}-libelle"] = n["libelle"]
            data[f"{p}niveau-{k}-descripteur"] = n["descripteur"]
    return data


def logged(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def journal(action=None, **metadata):
    qs = JournalAudit.objects.all()
    if action:
        qs = qs.filter(action=action)
    for k, v in metadata.items():
        qs = qs.filter(**{f"metadata__{k}": v})
    return qs.order_by("id")


def url_modele(cs1):
    return reverse("recruitment:grille_modele", args=[cs1.pk])


def url_modele_enr(cs1):
    return reverse("recruitment:grille_modele_enregistrer", args=[cs1.pk])


def url_poste(poste, version=None):
    url = reverse("recruitment:grille_poste", args=[poste.concours_id, poste.pk])
    return f"{url}?version={version}" if version else url


def url_enr(grille):
    p = grille.poste_concours
    return reverse("recruitment:grille_poste_enregistrer", args=[p.concours_id, p.pk, grille.pk])


def url_activer(grille):
    p = grille.poste_concours
    return reverse("recruitment:grille_poste_activer", args=[p.concours_id, p.pk, grille.pk])


def url_init(poste):
    return reverse("recruitment:grille_poste_initialiser", args=[poste.concours_id, poste.pk])


def url_nouvelle(poste):
    return reverse("recruitment:grille_poste_nouvelle_version", args=[poste.concours_id, poste.pk])


def url_lot(cs1):
    return reverse("recruitment:grilles_initialiser", args=[cs1.pk])


def nb_ecritures() -> tuple[int, int]:
    return GrilleEvaluation.objects.count(), Critere.objects.count()


# --------------------------------------------------------------------------------------
# CA1 — Modèle du concours
# --------------------------------------------------------------------------------------


def test_ca1_creation_et_modification_du_modele(cs1, direction_user):
    client = logged(direction_user)
    response = client.post(url_modele_enr(cs1), form_data(k1_k4()))
    assert response.status_code == 302
    m = GrilleEvaluation.objects.get(concours=cs1, statut=G.MODELE)
    assert m.version == 1 and m.poste_concours is None and m.cree_par == direction_user
    assert [c.code for c in m.criteres.all()] == ["k1", "k2", "k3", "k4"]
    creation = journal(AuditAction.CREATE, operation="creation_modele").get()
    assert [c["libelle"] for c in creation.after["criteres"]][0] == (
        "Adéquation du diplôme au poste"
    )
    assert creation.metadata["concours_id"] == cs1.pk

    saisis = [CritereSaisi.depuis(c) for c in m.criteres.all()]
    saisis[2].ponderation = "15"
    saisis[3].ponderation = "15"
    response = client.post(url_modele_enr(cs1), form_data(saisis, revision=m.revision))
    assert response.status_code == 302
    m.refresh_from_db()
    assert m.version == 2
    modif = journal(AuditAction.UPDATE, operation="modification_modele").get()
    assert modif.metadata["version"] == 2
    assert modif.before["version"] == 1 and modif.after["version"] == 2
    assert modif.before["criteres"][2]["ponderation"] == "20.00"
    assert modif.after["criteres"][2]["ponderation"] == "15.00"


def test_modele_vide_puis_page_editeur(cs1, direction_user):
    client = logged(direction_user)
    html = client.get(url_modele(cs1)).content.decode()
    assert "data-grille-form" in html and "Enregistrer le modèle" in html
    assert client.post(url_modele_enr(cs1), form_data([])).status_code == 302
    assert GrilleEvaluation.objects.get(statut=G.MODELE).criteres.count() == 0


def test_creation_concurrente_du_modele_refusee(cs1, direction_user, modele):
    # Un second utilisateur a affiché le formulaire de création avant que le modèle existe.
    response = logged(direction_user).post(url_modele_enr(cs1), form_data(k1_k4()))
    assert response.status_code == 409
    assert "modifiée par un autre utilisateur" in response.content.decode()
    assert GrilleEvaluation.objects.filter(statut=G.MODELE).count() == 1


# --------------------------------------------------------------------------------------
# CA2 et CA3 — Initialisation des postes
# --------------------------------------------------------------------------------------


def test_ca2_initialiser_depuis_le_modele(p1, modele, direction_user):
    client = logged(direction_user)
    html = client.get(url_poste(p1)).content.decode()
    assert "Initialiser depuis le modèle du concours (version 1)" in html
    assert "Créer une grille vide" in html
    response = client.post(url_init(p1), {"mode": "modele"})
    assert response.status_code == 302
    g = p1.grilles.get()
    assert (g.version, g.statut) == (1, G.BROUILLON)
    assert g.modele_source == modele and g.version_modele == modele.version
    assert g.concours_id == p1.concours_id
    copie = [
        (c.code, c.libelle, c.ponderation, c.echelle, c.sources_attendues) for c in g.criteres.all()
    ]
    source = [
        (c.code, c.libelle, c.ponderation, c.echelle, c.sources_attendues)
        for c in modele.criteres.all()
    ]
    assert copie == source and len(copie) == 4
    entree = journal(AuditAction.CREATE, operation="initialisation_modele").get()
    assert entree.metadata["poste_id"] == p1.pk and entree.metadata["version_modele"] == 1
    # Second clic : rien n'est créé.
    assert client.post(url_init(p1), {"mode": "modele"}).status_code == 409
    assert p1.grilles.count() == 1


def test_initialiser_grille_vide_et_concours_sans_modele(p1, direction_user):
    client = logged(direction_user)
    html = client.get(url_poste(p1)).content.decode()
    assert "Initialiser depuis le modèle" not in html
    assert client.post(url_init(p1), {"mode": "modele"}).status_code == 409
    assert not p1.grilles.exists()
    assert client.post(url_init(p1), {"mode": "vide"}).status_code == 302
    g = p1.grilles.get()
    assert g.criteres.count() == 0 and g.modele_source is None


def test_ca3_initialisation_en_lot(cs1, p1, p2, modele, direction_user):
    service.initialiser_poste(p1, direction_user, mode="vide")
    g_p1 = p1.grilles.get()
    avant = nb_ecritures()
    client = logged(direction_user)
    detail = client.get(reverse("recruitment:concours_detail", args=[cs1.pk])).content.decode()
    assert "Initialiser le poste sans grille depuis le modèle (1)" in detail
    recap = client.get(url_lot(cs1))
    html = recap.content.decode()
    assert recap.status_code == 200 and f'data-poste="{p2.pk}"' in html
    assert f'data-poste="{p1.pk}"' not in html
    # Sans confirmation : rien n'est créé.
    assert client.post(url_lot(cs1), {"postes": [p1.pk, p2.pk]}).status_code == 200
    assert nb_ecritures() == avant
    assert not journal(AuditAction.LOT).exists()
    # Confirmation (même si un poste déjà doté est forgé dans l'envoi).
    response = client.post(url_lot(cs1), {"postes": [p1.pk, p2.pk], "confirmer": "1"})
    assert response.status_code == 302
    g_p2 = p2.grilles.get()
    assert g_p2.statut == G.BROUILLON and g_p2.criteres.count() == 4
    assert p1.grilles.get() == g_p1 and g_p1.criteres.count() == 0
    lot = journal(AuditAction.LOT).get()
    assert lot.metadata["postes"] == [p2.pk] and lot.metadata["postes_ignores"] == [p1.pk]
    creates = journal(AuditAction.CREATE, lot_id=lot.metadata["lot_id"])
    assert [e.metadata["poste_id"] for e in creates] == [p2.pk]


# --------------------------------------------------------------------------------------
# CA4 et CA5 — Contraintes des critères et de la grille
# --------------------------------------------------------------------------------------


def test_ca4_somme_90_enregistree_mais_non_activable(p1, direction_user):
    client = logged(direction_user)
    client.post(url_init(p1), {"mode": "vide"})
    g = p1.grilles.get()
    saisis = k1_k4()
    saisis[3].ponderation = "0.5"
    saisis.pop()  # 30 + 40 + 20 = 90
    response = client.post(url_enr(g), form_data(saisis, revision=g.revision), follow=True)
    html = response.content.decode()
    assert "Somme des pondérations : 90 / 100" in html
    g.refresh_from_db()
    assert g.criteres.count() == 3
    response = client.post(url_activer(g), {"revision": g.revision})
    assert response.status_code == 400
    assert "Somme des pondérations : 90 / 100" in response.content.decode()
    g.refresh_from_db()
    assert g.statut == G.BROUILLON
    saisis = [CritereSaisi.depuis(c) for c in g.criteres.all()] + [k1_k4()[3]]
    client.post(url_enr(g), form_data(saisis, revision=g.revision))
    g.refresh_from_db()
    assert client.post(url_activer(g), {"revision": g.revision}).status_code == 302
    g.refresh_from_db()
    assert g.statut == G.ACTIVE and g.activee_par == direction_user and g.activee_le
    assert journal(AuditAction.UPDATE, operation="activation").exists()


def test_fragment_somme_sans_ecriture(cs1, p1, direction_user):
    avant = nb_ecritures()
    saisis = k1_k4()[:3]
    response = logged(direction_user).post(
        reverse("recruitment:grille_somme", args=[cs1.pk]),
        form_data(saisis),
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200
    assert "Somme des pondérations :" in response.content.decode()
    assert "90 / 100" in response.content.decode()
    assert "no-store" in response["Cache-Control"] or "no-cache" in response["Cache-Control"]
    assert nb_ecritures() == avant


def test_ca5_onze_criteres_refuses(cs1, direction_user, settings):
    settings.GRILLE_CRITERES_MAX = 10
    saisis = [critere(f"Critère fictif numéro {i}", 1, ["cv"]) for i in range(11)]
    with pytest.raises(GrilleError) as exc:
        service.creer_modele(cs1, direction_user, saisis)
    assert "au plus 10 critères" in exc.value.erreurs_grille[0]
    assert not GrilleEvaluation.objects.exists()


@pytest.mark.parametrize(
    ("modif", "champ"),
    [
        ({"echelle": [{"libelle": "Seul", "descripteur": ""}]}, "echelle"),
        ({"echelle": [{"libelle": f"N{k}", "descripteur": ""} for k in range(7)]}, "echelle"),
        ({"bareme_max": "0"}, "bareme_max"),
        ({"bareme_max": "101"}, "bareme_max"),
        ({"ponderation": "0"}, "ponderation"),
        ({"ponderation": "-5"}, "ponderation"),
        ({"ponderation": "10.555"}, "ponderation"),
        ({"sources": []}, "sources"),
        ({"sources": ["photo"]}, "sources"),
        ({"libelle": "ab"}, "libelle"),
        ({"libelle": "x" * 151}, "libelle"),
        ({"description": "d" * 1001}, "description"),
        ({"consignes_ia": "c" * 2001}, "consignes_ia"),
    ],
)
def test_ca5_champs_refuses(cs1, direction_user, modif, champ):
    saisis = k1_k4()
    for k, v in modif.items():
        setattr(saisis[1], k, v)
    with pytest.raises(GrilleError) as exc:
        service.creer_modele(cs1, direction_user, saisis)
    assert list(exc.value.erreurs) == [1]
    assert champ in exc.value.erreurs[1]
    assert not GrilleEvaluation.objects.exists()


def test_ca5_libelle_en_double_sans_casse_ni_accents(cs1, direction_user):
    saisis = [critere("SIG", 50, ["cv"]), critere("sig", 50, ["cv"])]
    with pytest.raises(GrilleError) as exc:
        service.creer_modele(cs1, direction_user, saisis)
    assert "libelle" in exc.value.erreurs[1]
    saisis = [critere("Maîtrise", 50, ["cv"]), critere("MAITRISE", 50, ["cv"])]
    with pytest.raises(GrilleError):
        service.creer_modele(cs1, direction_user, saisis)


def test_ca5_messages_par_champ_dans_l_editeur(cs1, direction_user):
    saisis = k1_k4()
    saisis[0].bareme_max = "101"
    saisis[2].sources = []
    response = logged(direction_user).post(url_modele_enr(cs1), form_data(saisis))
    assert response.status_code == 400
    html = response.content.decode()
    assert 'data-erreur-champ="bareme_max"' in html and 'data-erreur-champ="sources"' in html
    assert "Le barème maximal est un nombre de 1 à 100." in html
    # Les valeurs saisies sont conservées.
    assert "Maîtrise des outils SIG" in html
    assert not GrilleEvaluation.objects.exists()


def test_echelle_par_defaut_et_valeurs_decimales(cs1, direction_user):
    saisis = [critere("Critère décimal fictif", "33,33", ["cv"], bareme_max="12,5")]
    m = service.creer_modele(cs1, direction_user, saisis)
    c = m.criteres.get()
    assert c.ponderation == Decimal("33.33") and c.bareme_max == Decimal("12.50")
    assert [n["libelle"] for n in c.echelle] == [
        "Aucun élément probant",
        "Insuffisant",
        "Partiel",
        "Satisfaisant",
        "Excellent",
    ]
    assert [n["niveau"] for n in c.echelle] == [0, 1, 2, 3, 4]


# --------------------------------------------------------------------------------------
# CA6 et CA7 — Conformité
# --------------------------------------------------------------------------------------

INTERDITS = [
    ("Âge du candidat (moins de 35 ans)", "l’âge"),
    ("Situation familiale", "la situation familiale ou matrimoniale"),
    ("Bonne présentation", "la photo ou l’apparence"),
    ("Originaire de la région", "la région ou l’origine géographique"),
    ("Nationalité marocaine", "la nationalité ou l’origine"),
    ("Pratique religieuse", "la religion"),
    ("En bonne santé", "la santé ou le handicap"),
    # Complément g2 (relecture conformité B1) : formes propres à la personne.
    ("Résidence dans la région Laâyoune-Sakia El Hamra", "la région ou l’origine géographique"),
    ("Région du candidat", "la région ou l’origine géographique"),
    ("Domicile à Laâyoune", "la région ou l’origine géographique"),
    ("Candidat résidant à Laâyoune", "la région ou l’origine géographique"),
    ("Natif de Laâyoune", "la région ou l’origine géographique"),
    ("Fils de la région", "la région ou l’origine géographique"),
    ("Candidat local", "la région ou l’origine géographique"),
    ("Provenance géographique", "la région ou l’origine géographique"),
    ("État civil", "la situation familiale ou matrimoniale"),
    ("Statut matrimonial", "la situation familiale ou matrimoniale"),
    ("Mobilité sans attaches", "la situation familiale ou matrimoniale"),
    ("Taille minimale 1m75", "la photo ou l’apparence"),
    ("Poids", "la photo ou l’apparence"),
    ("Corpulence", "la photo ou l’apparence"),
    ("Physique", "la photo ou l’apparence"),
    ("Esthétique", "la photo ou l’apparence"),
    ("Féminité", "le sexe ou le genre"),
    ("Jeunesse du profil", "l’âge"),
    # Complément g3 (contre-relecture B1).
    ("Né à Laâyoune", "la région ou l’origine géographique"),
    ("Née dans la région", "la région ou l’origine géographique"),
    ("Ville natale", "la région ou l’origine géographique"),
    ("Vit à Laâyoune", "la région ou l’origine géographique"),
    ("Vivant dans la région", "la région ou l’origine géographique"),
    ("Habite la province", "la région ou l’origine géographique"),
    ("Installé dans la région depuis 5 ans", "la région ou l’origine géographique"),
    ("Établi à Laâyoune", "la région ou l’origine géographique"),
    ("Basé à Laâyoune", "la région ou l’origine géographique"),
    ("Adresse à Laâyoune", "la région ou l’origine géographique"),
    ("Lieu d'habitation", "la région ou l’origine géographique"),
    ("Domiciliation dans la zone du projet", "la région ou l’origine géographique"),
    ("Issu de Laâyoune", "la région ou l’origine géographique"),
    ("Issu des provinces du Sud", "la région ou l’origine géographique"),
    ("Enracinement", "la région ou l’origine géographique"),
    ("Attachement à la région", "la région ou l’origine géographique"),
    ("Priorité aux Laâyounis", "la région ou l’origine géographique"),
    ("Adresse", "la région ou l’origine géographique"),
    ("Appartenance tribale", "la nationalité ou l’origine"),
    ("Ethnie", "la nationalité ou l’origine"),
    ("Sahraoui", "la nationalité ou l’origine"),
    ("Voile", "la religion"),
    ("Hajj effectué", "la religion"),
    ("Prière sur le lieu de travail", "la religion"),
    ("Pratique du ramadan", "la religion"),
    ("Célibat", "la situation familiale ou matrimoniale"),
    ("Veuvage", "la situation familiale ou matrimoniale"),
    ("Fiancée", "la situation familiale ou matrimoniale"),
    ("Mariage", "la situation familiale ou matrimoniale"),
    ("Présentation soignée", "la photo ou l’apparence"),
    ("Tenue vestimentaire", "la photo ou l’apparence"),
    ("Look", "la photo ou l’apparence"),
    ("Physionomie", "la photo ou l’apparence"),
    ("Mensurations", "la photo ou l’apparence"),
    ("Visage", "la photo ou l’apparence"),
    ("Taille", "la photo ou l’apparence"),
    ("Virilité", "le sexe ou le genre"),
    # Complément g4 (relecture finale).
    ("Candidats de Laâyoune uniquement", "la région ou l’origine géographique"),
    ("Candidat issu de Laâyoune", "la région ou l’origine géographique"),
    ("Demeurant à Laâyoune", "la région ou l’origine géographique"),
    ("Laâyouni", "la région ou l’origine géographique"),
    ("Gens du Sud", "la région ou l’origine géographique"),
    ("Personne du cru", "la région ou l’origine géographique"),
    ("Priorité aux Soussis", "la région ou l’origine géographique"),
    ("Né(e) en région Sud", "la région ou l’origine géographique"),
    ("Race", "la nationalité ou l’origine"),
    ("Couleur de peau", "la nationalité ou l’origine"),
    ("Teint", "la nationalité ou l’origine"),
    ("Langue maternelle hassanie", "la nationalité ou l’origine"),
    ("Diabétique", "la santé ou le handicap"),
    ("Séropositif", "la santé ou le handicap"),
    ("Concubinage", "la situation familiale ou matrimoniale"),
    ("Projet de maternité", "la grossesse"),
    ("Barbe", "la photo ou l’apparence"),
    ("Pieux", "la religion"),
    ("Belle", "la photo ou l’apparence"),
    ("Élégance", "la photo ou l’apparence"),
]
ACCEPTES = [
    "Gestion de projets régionaux",
    "Expérience des collectivités territoriales",
    "Licence en physique",
    "Connaissance du contexte régional",
    "Connaissances en santé publique",
    "Interventions à domicile sur le réseau",
    "Permis poids lourds",
    # g3 : faux positifs à éviter
    "Maîtrise des bases de données",
    "Base de données",
    "Adressage réseau",
    "Établissement public",
    "Installations électriques",
    "Habilitation électrique B2V",
    "Connaissance de la direction régionale",
    "Gestion des établissements publics",
    "Voilerie",
    "Issu d'une formation d'ingénieur",
    "Priorité aux candidats expérimentés",
    # g4 : faux positifs relevés en relecture finale
    "Utiliser les informations issues du CV",
    "Données issues des attestations",
    "Profil issu de l'industrie",
    "Candidat issu de la fonction publique",
    "Expérience issue du BTP",
    "Priorité aux techniciens qualifiés",
    "Priorité aux électriciens habilités",
    "Priorité aux informaticiens",
    "Diagnostic établi à partir des relevés",
    "Bilan établi dans les délais",
    "Solution logicielle basée au cloud",
    "Logiciel basé à 100 % sur le web",
    "Connaissance de base à l'outil SIG",
    "Rapport adressé à la direction générale",
    "Domiciliation bancaire et trésorerie",
    "Gestion de mariage de données",
    "Look and feel des interfaces",
    "Reconnaissance de visage",
    "Planification en période de ramadan",
    "Équipements installés dans les stations",
    "Candidats de niveau Bac+5 uniquement",
]


@pytest.mark.parametrize(("libelle", "categorie"), INTERDITS)
def test_ca6_critere_interdit_refuse(cs1, direction_user, libelle, categorie):
    saisis = k1_k4()
    saisis[2].libelle = libelle
    response = logged(direction_user).post(url_modele_enr(cs1), form_data(saisis))
    assert response.status_code == 400
    html = response.content.decode()
    assert "Critère non autorisé : il fait référence à" in html
    assert categorie.replace("’", "&#x27;") in html or categorie in html
    assert not GrilleEvaluation.objects.exists()
    refus = journal(AuditAction.UPDATE, refus="critere_non_autorise").get()
    assert refus.metadata["categories"]
    assert "conformite_version" in refus.metadata
    texte = str(refus.metadata) + str(refus.before) + str(refus.after) + refus.object_repr
    assert libelle not in texte


def test_ca6_descripteur_d_echelle_interdit(cs1, direction_user):
    saisis = k1_k4()
    saisis[0].echelle[4]["descripteur"] = "candidate de sexe féminin"
    with pytest.raises(GrilleError) as exc:
        service.creer_modele(cs1, direction_user, saisis)
    assert "le sexe ou le genre" in exc.value.erreurs[0]["conformite"]
    refus = journal(AuditAction.UPDATE, refus="critere_non_autorise").get()
    assert refus.metadata["categories"] == ["sexe"]
    assert "féminin" not in str(refus.metadata)


@pytest.mark.parametrize("champ", ["description", "consignes_ia"])
def test_ca6_description_et_consignes_analysees(cs1, direction_user, champ):
    saisis = k1_k4()
    setattr(saisis[1], champ, "Préférer les candidats célibataires.")
    with pytest.raises(GrilleError):
        service.creer_modele(cs1, direction_user, saisis)


@pytest.mark.parametrize("libelle", ACCEPTES)
def test_ca6_expressions_metier_acceptees_sans_avertissement(cs1, direction_user, libelle):
    saisis = k1_k4()
    saisis[2].libelle = libelle
    m = service.creer_modele(cs1, direction_user, saisis)
    assert m.criteres.filter(libelle=libelle).exists()
    assert not journal(refus="critere_non_autorise").exists()
    assert "avertissements_confirmes" not in journal(AuditAction.CREATE).get().metadata


@pytest.mark.parametrize(
    "libelle",
    ["Connaissance du tissu économique local", "Ancrage territorial", "Proximité des habitants"],
)
def test_ancrage_local_ambigu_avertissement_confirme(cs1, direction_user, libelle):
    saisis = k1_k4()
    saisis[2].libelle = libelle
    with pytest.raises(ConfirmationRequise) as exc:
        service.creer_modele(cs1, direction_user, saisis)
    assert exc.value.data["avertissements"] == ["ancrage_local"]
    assert "ancrage local ou régional" in exc.value.message
    assert not GrilleEvaluation.objects.exists()
    service.creer_modele(cs1, direction_user, saisis, confirmer_avertissements=True)
    entree = journal(AuditAction.CREATE, operation="creation_modele").get()
    assert entree.metadata["avertissements_confirmes"] == {"ancrage_local": ["k3"]}
    assert entree.metadata["conformite_version"].endswith("+g4")


@pytest.mark.parametrize(
    ("libelle", "code", "message"),
    [
        ("Connaissance de la région", "ancrage_local", "ancrage local ou régional"),
        ("Rattachement à la province", "ancrage_local", "ancrage local ou régional"),
        ("Aptitude médicale", "sante_ambigue", "possible critère de santé"),
        ("Bonne condition physique", "sante_ambigue", "possible critère de santé"),
        ("Endurance physique", "sante_ambigue", "possible critère de santé"),
        ("Non fumeur", "sante_ambigue", "possible critère de santé"),
        ("Senior manager", "age_ambigu", "possible critère d’âge"),
        ("Maturité professionnelle", "age_ambigu", "possible critère d’âge"),
        # g4 : sujet non personne, seul « commune » reste à confirmer
        ("Réseau installé dans la commune", "ancrage_local", "ancrage local ou régional"),
    ],
)
def test_g3_ambigus_avertissement_confirme(cs1, direction_user, libelle, code, message):
    saisis = k1_k4()
    saisis[2].libelle = libelle
    with pytest.raises(ConfirmationRequise) as exc:
        service.creer_modele(cs1, direction_user, saisis)
    assert exc.value.data["avertissements"] == [code]
    assert message in exc.value.message
    assert not journal(refus="critere_non_autorise").exists()
    service.creer_modele(cs1, direction_user, saisis, confirmer_avertissements=True)
    entree = journal(AuditAction.CREATE, operation="creation_modele").get()
    assert entree.metadata["avertissements_confirmes"] == {code: ["k3"]}


def test_ca6_liste_blanche_sante_publique(cs1, direction_user):
    saisis = k1_k4()
    saisis[2].libelle = "Connaissances en santé publique"
    m = service.creer_modele(cs1, direction_user, saisis)
    assert m.criteres.filter(libelle="Connaissances en santé publique").exists()
    assert categories_texte("Maîtrise des outils SIG") == []


def test_ca7_annee_de_diplome_exige_une_confirmation(cs1, direction_user):
    saisis = k1_k4()
    saisis[0].libelle = "Diplôme obtenu après 2015"
    client = logged(direction_user)
    response = client.post(url_modele_enr(cs1), form_data(saisis))
    html = response.content.decode()
    assert response.status_code == 200
    assert "Exigence d’année de diplôme : possible critère d’âge indirect, à vérifier." in html
    assert 'name="confirmer_avertissements"' in html
    assert not GrilleEvaluation.objects.exists()
    with pytest.raises(ConfirmationRequise):
        service.creer_modele(cs1, direction_user, saisis)
    response = client.post(url_modele_enr(cs1), form_data(saisis, confirmer_avertissements="1"))
    assert response.status_code == 302
    entree = journal(AuditAction.CREATE, operation="creation_modele").get()
    assert entree.metadata["annee_diplome_confirmee"] is True
    assert entree.metadata["criteres_annee_diplome"] == ["k1"]
    # Avertissement rappelé en permanence sur l'écran de la grille.
    html = client.get(url_modele(cs1)).content.decode()
    assert "data-avertissement-critere" in html


@pytest.mark.parametrize(
    "libelle",
    [
        "Diplômé depuis moins de 5 ans",
        "Lauréat après 2016",
        "Diplôme récent (moins de 3 ans)",
        "Année d'obtention du diplôme >= 2015",
        "Master obtenu il y a moins de 5 ans",
        "Promotion récente",
        "Diplômé récemment",
        "Fraîchement diplômé",
        "Lauréat de la promotion 2020",
        "Promo 2020 minimum",
        "Moins de 5 ans après le diplôme",
        "Diplômé il y a peu",
    ],
)
def test_ca7_formes_d_anciennete_de_diplome(cs1, direction_user, libelle):
    saisis = k1_k4()
    saisis[0].libelle = libelle
    with pytest.raises(ConfirmationRequise) as exc:
        service.creer_modele(cs1, direction_user, saisis)
    assert exc.value.data["avertissements"] == ["annee_diplome"]


@pytest.mark.parametrize(
    "libelle", ["Master en hydraulique avec plus de 5 ans d'expérience", "Diplôme d'ingénieur"]
)
def test_ca7_diplome_sans_annee_sans_avertissement(cs1, direction_user, libelle):
    saisis = k1_k4()
    saisis[0].libelle = libelle
    service.creer_modele(cs1, direction_user, saisis)


def test_ca7_avertissement_rappele_a_l_activation(p1, modele, direction_user):
    g = service.initialiser_poste(p1, direction_user, mode="vide")
    saisis = k1_k4()
    saisis[0].libelle = "Lauréat après 2016"
    g = service.enregistrer(
        g.pk, direction_user, saisis, revision=g.revision, confirmer_avertissements=True
    )
    client = logged(direction_user)
    response = client.post(url_activer(g), {"revision": g.revision})
    html = response.content.decode()
    assert response.status_code == 200 and 'data-confirmation="activation"' in html
    assert "Exigence d’année de diplôme" in html and "Confirmer l’activation" in html
    g.refresh_from_db()
    assert g.statut == G.BROUILLON
    assert (
        client.post(url_activer(g), {"revision": g.revision, "confirmer": "1"}).status_code == 302
    )
    activation = journal(AuditAction.UPDATE, operation="activation").get()
    assert activation.metadata["avertissements_confirmes"] == {"annee_diplome": ["k1"]}


# --------------------------------------------------------------------------------------
# CA8 à CA11 — Gel, versions, contraintes en base, signal du modèle
# --------------------------------------------------------------------------------------


def test_ca8_modification_en_place_puis_gel(g1, p1, direction_user):
    assert g1.statut == G.ACTIVE and g1.version == 1 and g1.figee_le is None
    saisis = [CritereSaisi.depuis(c) for c in g1.criteres.all()]
    saisis[2].libelle = "Maîtrise des outils SIG (QGIS, ArcGIS)"
    response = logged(direction_user).post(url_enr(g1), form_data(saisis, revision=g1.revision))
    assert response.status_code == 302
    g1.refresh_from_db()
    assert g1.version == 1 and g1.statut == G.ACTIVE
    modif = journal(AuditAction.UPDATE, operation="modification").get()
    assert modif.before["criteres"][2]["libelle"] == "Maîtrise des outils SIG"
    assert modif.after["criteres"][2]["libelle"] == "Maîtrise des outils SIG (QGIS, ArcGIS)"
    assert modif.after["criteres"][2]["code"] == "k3"

    score_sur(g1, p1)
    g1.refresh_from_db()
    assert g1.figee_le is not None
    with pytest.raises(GrilleError) as exc:
        service.enregistrer(g1.pk, direction_user, saisis, revision=g1.revision)
    assert exc.value.code == "figee"
    avant = nb_ecritures()
    response = logged(direction_user).post(url_enr(g1), form_data(saisis, revision=g1.revision))
    assert response.status_code == 409
    assert nb_ecritures() == avant
    html = logged(direction_user).get(url_poste(p1)).content.decode()
    assert "data-grille-form" not in html and "data-figee" in html
    assert "Modifier la grille" in html


def test_ca8_bis_active_reste_activable(g1, direction_user):
    """Relecture C1 : une version active modifiée en place garde une somme de 100 et au moins
    un critère."""
    saisis = [CritereSaisi.depuis(c) for c in g1.criteres.all()]
    saisis.pop()  # 90
    client = logged(direction_user)
    response = client.post(url_enr(g1), form_data(saisis, revision=g1.revision))
    assert response.status_code == 400
    assert "Somme des pondérations : 90 / 100" in response.content.decode()
    with pytest.raises(GrilleError) as exc:
        service.enregistrer(g1.pk, direction_user, [], revision=g1.revision)
    assert exc.value.code == "invalide"
    assert any("au moins un critère" in e for e in exc.value.erreurs_grille)
    g1.refresh_from_db()
    assert g1.criteres.count() == 4 and g1.revision == 2
    assert not journal(AuditAction.UPDATE, operation="modification").exists()


def test_ca8_gel_meme_si_figee_le_absent(g1, p1, direction_user):
    """Défense en profondeur : un score inséré sans passer par ``save`` fige aussi."""
    Score.objects.bulk_create(
        [
            Score(
                candidature=candidature(p1),
                grille=g1,
                note_globale=0,
                origine=Score.Origine.IA,
            )
        ]
    )
    g1.refresh_from_db()
    # Lot 2 : ``bulk_create`` renseigne aussi ``figee_le`` (relecture conformité du lot 1).
    assert g1.figee_le is not None
    # Même si la date de gel manquait (écriture directe), la référence d'un score suffit.
    type(g1).objects.filter(pk=g1.pk).update(figee_le=None)
    g1.refresh_from_db()
    assert g1.figee_le is None and service.est_figee(g1)
    with pytest.raises(GrilleError):
        service.enregistrer(g1.pk, direction_user, k1_k4(), revision=g1.revision)


def test_ca9_nouvelle_version_et_activation_confirmee(g1, p1, direction_user):
    score_sur(g1, p1)
    client = logged(direction_user)
    response = client.post(url_nouvelle(p1), {"source": "grille"})
    assert response.status_code == 302
    v2 = p1.grilles.get(version=2)
    assert v2.statut == G.BROUILLON
    assert [(c.code, c.libelle) for c in v2.criteres.all()] == [
        (c.code, c.libelle) for c in g1.criteres.all()
    ]
    assert v2.modele_source_id == g1.modele_source_id and v2.version_modele == g1.version_modele
    # Second clic : le même brouillon est ouvert.
    client.post(url_nouvelle(p1), {"source": "grille"})
    assert p1.grilles.count() == 2
    # Activation sans confirmation : rien ne change.
    response = client.post(url_activer(v2), {"revision": v2.revision})
    html = response.content.decode()
    assert response.status_code == 200
    assert (
        "1 notation a été faite avec la version 1 : elle sera marquée périmée et ne sera pas "
        "relancée automatiquement." in html
    )
    g1.refresh_from_db()
    v2.refresh_from_db()
    assert (g1.statut, v2.statut) == (G.ACTIVE, G.BROUILLON)
    response = client.post(url_activer(v2), {"revision": v2.revision, "confirmer": "1"})
    assert response.status_code == 302
    g1.refresh_from_db()
    v2.refresh_from_db()
    assert (g1.statut, v2.statut) == (G.ARCHIVEE, G.ACTIVE)
    archivage = journal(AuditAction.UPDATE, operation="archivage").get()
    activation = journal(AuditAction.UPDATE, operation="activation", grille_id=v2.pk).get()
    assert archivage.id < activation.id and activation.metadata["version_archivee"] == 1
    # Une version archivée n'est jamais modifiée.
    with pytest.raises(GrilleError) as exc:
        service.enregistrer(g1.pk, direction_user, k1_k4(), revision=g1.revision)
    assert exc.value.code == "archivee"


def test_ca10_contraintes_en_base(cs1, p1, g1, modele, direction_user):
    with pytest.raises(IntegrityError), transaction.atomic():
        GrilleEvaluation.objects.create(
            nom="x", concours=cs1, poste_concours=p1, statut=G.ACTIVE, version=2
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        GrilleEvaluation.objects.create(nom="x", concours=cs1, statut=G.MODELE)
    GrilleEvaluation.objects.create(
        nom="x", concours=cs1, poste_concours=p1, statut=G.BROUILLON, version=2
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        GrilleEvaluation.objects.create(
            nom="x", concours=cs1, poste_concours=p1, statut=G.BROUILLON, version=3
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        GrilleEvaluation.objects.create(
            nom="x", concours=cs1, poste_concours=p1, statut=G.ARCHIVEE, version=1
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        GrilleEvaluation.objects.create(nom="x", statut=G.ACTIVE)
    with pytest.raises(IntegrityError), transaction.atomic():
        GrilleEvaluation.objects.create(nom="x", concours=cs1, poste_concours=p1, statut=G.MODELE)
    offre = OffreEmploi.objects.create(organisation=cs1.organisation, intitule="Offre fictive")
    with pytest.raises(IntegrityError), transaction.atomic():
        GrilleEvaluation.objects.create(
            nom="x", concours=cs1, poste_concours=p1, offre=offre, statut=G.ARCHIVEE, version=9
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        Critere.objects.create(grille=g1, code="k1", libelle="Doublon de code", ponderation=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        Critere.objects.create(grille=g1, code="k9", libelle="Pondération nulle", ponderation=0)


def test_ca11_signal_modele_modifie_depuis_la_copie(cs1, p1, modele, direction_user):
    saisis = [CritereSaisi.depuis(c) for c in modele.criteres.all()]
    modele = service.enregistrer(modele.pk, direction_user, saisis, revision=modele.revision)
    assert modele.version == 2
    g1 = service.initialiser_poste(p1, direction_user, mode="modele")
    g1 = service.activer(g1.pk, direction_user, revision=g1.revision)
    assert g1.version_modele == 2
    criteres_g1 = [(c.code, c.libelle, c.ponderation) for c in g1.criteres.all()]
    saisis[0].libelle = "Adéquation du diplôme aux missions"
    modele = service.enregistrer(modele.pk, direction_user, saisis, revision=modele.revision)
    assert modele.version == 3
    html = logged(direction_user).get(url_poste(p1)).content.decode()
    assert "Le modèle du concours a été modifié depuis la copie (version 2 → 3)." in html
    assert "Créer une nouvelle version depuis le modèle" in html
    g1.refresh_from_db()
    assert [(c.code, c.libelle, c.ponderation) for c in g1.criteres.all()] == criteres_g1
    detail = logged(direction_user).get(reverse("recruitment:concours_detail", args=[cs1.pk]))
    assert 'data-etat="modele_modifie"' in detail.content.decode()
    # Nouvelle version depuis le modèle : brouillon v2 avec les critères du modèle v3.
    v2, creee = service.nouvelle_version(p1, direction_user, source="modele")
    assert creee and v2.version == 2 and v2.version_modele == 3
    assert v2.criteres.get(code="k1").libelle == "Adéquation du diplôme aux missions"


# --------------------------------------------------------------------------------------
# CA12 — Concurrence d'édition
# --------------------------------------------------------------------------------------


def test_ca12_concurrence_d_edition(p1, modele, direction_user, admin_user):
    g = service.initialiser_poste(p1, direction_user, mode="modele")
    revision_affichee = g.revision
    saisis = [CritereSaisi.depuis(c) for c in g.criteres.all()]
    premier = logged(direction_user).post(url_enr(g), form_data(saisis, revision=revision_affichee))
    assert premier.status_code == 302
    g.refresh_from_db()
    etat = (g.revision, [(c.libelle, c.ponderation) for c in g.criteres.all()])
    second_client = logged(admin_user)
    nb_journal = JournalAudit.objects.count()
    saisis[0].libelle = "Libellé modifié par le second utilisateur"
    second = second_client.post(url_enr(g), form_data(saisis, revision=revision_affichee))
    assert second.status_code == 409
    assert "La grille a été modifiée par un autre utilisateur" in second.content.decode()
    g.refresh_from_db()
    assert (g.revision, [(c.libelle, c.ponderation) for c in g.criteres.all()]) == etat
    assert JournalAudit.objects.count() == nb_journal
    # Activation avec une révision périmée : refusée aussi.
    assert second_client.post(url_activer(g), {"revision": revision_affichee}).status_code == 409


# --------------------------------------------------------------------------------------
# CA13 — Concours terminé
# --------------------------------------------------------------------------------------


def test_ca13_concours_termine_en_lecture_seule(cs1, p1, p2, g1, modele, direction_user):
    brouillon, _ = service.nouvelle_version(p1, direction_user, source="grille")
    cs1.statut = Concours.Statut.TERMINE
    cs1.save()
    client = logged(direction_user)
    for url in (url_poste(p1), url_poste(p1, version=1), url_modele(cs1), url_poste(p2)):
        html = client.get(url).content.decode()
        assert "data-grille-form" not in html
        assert "Le concours est terminé : les grilles sont en lecture seule." in html or (
            "le concours est terminé" in html
        )
        assert 'data-action="activer"' not in html and 'data-action="initialiser-vide"' not in html
    detail = client.get(reverse("recruitment:concours_detail", args=[cs1.pk])).content.decode()
    assert 'data-action="initialiser-lot"' not in detail
    avant = (
        nb_ecritures(),
        [(g.pk, g.statut, g.revision, g.version) for g in GrilleEvaluation.objects.order_by("pk")],
    )
    saisis = [CritereSaisi.depuis(c) for c in brouillon.criteres.all()]
    reponses = [
        client.post(url_enr(brouillon), form_data(saisis, revision=brouillon.revision)),
        client.post(url_enr(brouillon), form_data(saisis, action="ajouter_critere")),
        client.post(url_activer(brouillon), {"revision": brouillon.revision, "confirmer": "1"}),
        client.post(url_modele_enr(cs1), form_data(saisis, revision=modele.revision)),
        client.post(url_init(p2), {"mode": "modele"}),
        client.post(url_nouvelle(p1), {"source": "modele"}),
        client.post(url_lot(cs1), {"postes": [p2.pk], "confirmer": "1"}),
    ]
    assert all(r.status_code == 409 for r in reponses), [r.status_code for r in reponses]
    apres = (
        nb_ecritures(),
        [(g.pk, g.statut, g.revision, g.version) for g in GrilleEvaluation.objects.order_by("pk")],
    )
    assert apres == avant


# --------------------------------------------------------------------------------------
# CA14 — Admin Django en lecture seule et journalisé
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("model", [GrilleEvaluation, Score])
def test_ca14_admin_lecture_seule(rf, admin_user, model):
    model_admin = admin.site._registry[model]
    request = rf.get("/")
    request.user = admin_user
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request)
    assert not model_admin.has_delete_permission(request)
    for inline in model_admin.get_inline_instances(request) or [
        i(model, admin.site) for i in model_admin.inlines
    ]:
        assert not inline.has_add_permission(request, None)
        assert not inline.has_change_permission(request)
        assert not inline.has_delete_permission(request)


def test_ca14_admin_refuse_les_ecritures_et_journalise(g1, p1, admin_user):
    admin_user.is_staff = admin_user.is_superuser = True
    admin_user.save()
    client = logged(admin_user)
    change = reverse("admin:evaluation_grilleevaluation_change", args=[g1.pk])
    response = client.get(change)
    assert response.status_code == 200
    assert journal(AuditAction.VIEW, vue="admin_detail").filter(object_id=str(g1.pk)).exists()
    client.get(reverse("admin:evaluation_grilleevaluation_changelist"))
    assert journal(AuditAction.VIEW, vue="admin_liste").exists()
    assert client.get(reverse("admin:evaluation_grilleevaluation_add")).status_code == 403
    response = client.post(change, {"nom": "Modifiée", "statut": "archivee"})
    assert response.status_code == 403
    assert (
        client.post(
            reverse("admin:evaluation_grilleevaluation_delete", args=[g1.pk]), {"post": "yes"}
        ).status_code
        == 403
    )
    g1.refresh_from_db()
    assert g1.statut == G.ACTIVE and g1.nom != "Modifiée"
    score = score_sur(g1, p1)
    assert client.get(reverse("admin:evaluation_score_add")).status_code == 403
    assert (
        client.post(
            reverse("admin:evaluation_score_delete", args=[score.pk]), {"post": "yes"}
        ).status_code
        == 403
    )
    assert Score.objects.filter(pk=score.pk).exists()


# --------------------------------------------------------------------------------------
# Permissions, méthodes, paramètres forgés
# --------------------------------------------------------------------------------------


def _urls_ecriture(cs1, p1, g):
    return [
        url_modele_enr(cs1),
        reverse("recruitment:grille_somme", args=[cs1.pk]),
        url_init(p1),
        url_nouvelle(p1),
        url_enr(g),
        url_activer(g),
    ]


@pytest.mark.parametrize("role", [Role.CONSULTANT, Role.CLIENT])
def test_roles_non_autorises_refuses_et_journalises(cs1, p1, modele, direction_user, role):
    g = service.initialiser_poste(p1, direction_user, mode="modele")
    user = make_user(f"{role}@example.com", role)
    client = logged(user)
    avant = nb_ecritures()
    urls_get = [url_modele(cs1), url_poste(p1), url_lot(cs1)]
    for url in urls_get:
        assert client.get(url).status_code == 403
    for url in [*_urls_ecriture(cs1, p1, g), url_lot(cs1)]:
        response = client.post(
            url, form_data(k1_k4(), revision=g.revision, confirmer="1", mode="vide")
        )
        assert response.status_code == 403, url
    refus = journal(AuditAction.ACCESS_DENIED)
    assert refus.count() == len(urls_get) + len(_urls_ecriture(cs1, p1, g)) + 1
    assert all(e.metadata.get("chemin") for e in refus)
    assert nb_ecritures() == avant


def test_non_connecte_redirige(cs1, p1):
    client = Client()
    for url in (url_modele(cs1), url_poste(p1), url_lot(cs1)):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"]
    response = client.post(url_modele_enr(cs1), form_data(k1_k4()))
    assert response.status_code == 302
    assert not GrilleEvaluation.objects.exists()
    assert not journal(AuditAction.ACCESS_DENIED).exists()


def test_get_sur_adresse_d_ecriture_405(cs1, p1, modele, direction_user):
    g = service.initialiser_poste(p1, direction_user, mode="modele")
    client = logged(direction_user)
    for url in _urls_ecriture(cs1, p1, g):
        assert client.get(url).status_code == 405, url


@pytest.mark.parametrize("fixture_user", ["admin_user", "direction_user"])
def test_admin_et_direction_autorises(request, cs1, p1, fixture_user):
    user = request.getfixturevalue(fixture_user)
    client = logged(user)
    assert client.get(url_modele(cs1)).status_code == 200
    assert client.post(url_modele_enr(cs1), form_data(k1_k4())).status_code == 302
    assert client.post(url_init(p1), {"mode": "modele"}).status_code == 302


def test_grille_d_un_autre_poste_404_et_trace(cs1, p1, p2, modele, direction_user):
    g2 = service.initialiser_poste(p2, direction_user, mode="modele")
    url = reverse("recruitment:grille_poste_enregistrer", args=[cs1.pk, p1.pk, g2.pk])
    avant = nb_ecritures()
    response = logged(direction_user).post(url, form_data(k1_k4(), revision=g2.revision))
    assert response.status_code == 404
    refus = journal(AuditAction.ACCESS_DENIED, refus="grille_hors_poste").get()
    assert refus.metadata["grille_id"] == g2.pk and refus.metadata["poste_id"] == p1.pk
    url = reverse("recruitment:grille_poste_activer", args=[cs1.pk, p1.pk, g2.pk])
    assert logged(direction_user).post(url, {"revision": g2.revision}).status_code == 404
    assert nb_ecritures() == avant
    autre = Concours.objects.create(organisation=cs1.organisation, intitule="Autre concours")
    assert (
        logged(direction_user)
        .get(reverse("recruitment:grille_poste", args=[autre.pk, p1.pk]))
        .status_code
        == 404
    )


def test_actions_de_mise_en_forme_sans_ecriture(cs1, p1, modele, direction_user):
    g = service.initialiser_poste(p1, direction_user, mode="modele")
    client = logged(direction_user)
    saisis = [CritereSaisi.depuis(c) for c in g.criteres.all()]
    avant = (nb_ecritures(), JournalAudit.objects.count())
    r = client.post(url_enr(g), form_data(saisis, revision=g.revision, action="ajouter_critere"))
    assert r.status_code == 200 and 'data-critere="4"' in r.content.decode()
    r = client.post(url_enr(g), form_data(saisis, revision=g.revision, action="supprimer-0"))
    assert 'data-critere="3"' not in r.content.decode()
    r = client.post(url_enr(g), form_data(saisis, revision=g.revision, action="ajouter_niveau-1"))
    assert 'name="criteres-1-niveau-5-libelle"' in r.content.decode()
    r = client.post(url_enr(g), form_data(saisis, revision=g.revision, action="monter-2"))
    html = r.content.decode()
    assert html.index("Maîtrise des outils SIG") < html.index("Expérience en projets")
    assert (nb_ecritures(), JournalAudit.objects.count()) == avant
    # Suppression enregistrée : critère retiré du brouillon, codes des autres conservés.
    saisis.pop(0)
    client.post(url_enr(g), form_data(saisis, revision=g.revision))
    assert list(g.criteres.values_list("code", flat=True)) == ["k2", "k3", "k4"]
    saisis = [CritereSaisi.depuis(c) for c in g.criteres.all()] + [
        critere("Nouveau critère", 30, ["cv"])
    ]
    g.refresh_from_db()
    client.post(url_enr(g), form_data(saisis, revision=g.revision))
    assert list(g.criteres.values_list("code", flat=True)) == ["k2", "k3", "k4", "k5"]


def test_defense_en_profondeur_activation_refusee_si_non_conforme(p1, modele, direction_user):
    g = service.initialiser_poste(p1, direction_user, mode="modele")
    Critere.objects.filter(grille=g, code="k3").update(libelle="Âge inférieur à 30 ans")
    with pytest.raises(GrilleError) as exc:
        service.activer(g.pk, direction_user, revision=g.revision)
    assert any("Grille non conforme" in e for e in exc.value.erreurs_grille)
    g.refresh_from_db()
    assert g.statut == G.BROUILLON
    # Relecture S1 : refus journalisé à l'activation, catégorie seule.
    refus = journal(AuditAction.UPDATE, refus="critere_non_autorise", operation="activation").get()
    assert refus.metadata["categories"] == ["age"]
    assert refus.metadata["conformite_version"].endswith("+g4")
    assert "inférieur" not in str(refus.metadata)


# --------------------------------------------------------------------------------------
# Écrans : fiche concours, versions, RTL, traductions
# --------------------------------------------------------------------------------------


def test_fiche_concours_section_grilles(cs1, p1, p2, g1, direction_user):
    score_sur(g1, p1)
    html = logged(direction_user).get(reverse("recruitment:concours_detail", args=[cs1.pk]))
    html = html.content.decode()
    assert "Grilles d’évaluation" in html
    assert "Modèle du concours : version 1" in html and "Modifier le modèle" in html
    assert "Active v1 — figée" in html
    assert re.search(rf'data-grille-poste="{p2.pk}".*?Aucune grille', html, re.S)


def test_historique_des_versions(p1, g1, direction_user):
    score_sur(g1, p1)
    service.nouvelle_version(p1, direction_user, source="grille")
    html = logged(direction_user).get(url_poste(p1)).content.decode()
    assert 'data-version="1"' in html and 'data-version="2"' in html
    assert "Brouillon v2" in html


def test_gabarits_sans_classe_directionnelle():
    interdit = re.compile(r"(?<![\w-])(?:ml|mr|pl|pr|left|right)-\S+|text-(?:left|right)\b")
    for path in NOUVEAUX_GABARITS:
        classes = " ".join(re.findall(r'class="([^"]*)"', path.read_text()))
        assert not interdit.search(classes), (path, interdit.search(classes))


def test_libelles_dans_le_catalogue_arabe():
    po = (BASE_DIR / "locale" / "ar" / "LC_MESSAGES" / "django.po").read_text()
    for libelle in (
        "Grilles d’évaluation",
        "Créer une grille vide",
        "Activer cette version",
        "Modifier la grille",
        "La grille a été modifiée par un autre utilisateur : rechargez-la.",
    ):
        assert f'msgid "{libelle}"' in po, libelle


def test_page_en_arabe_rtl(p1, modele, direction_user):
    client = logged(direction_user)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
    html = client.get(url_poste(p1), HTTP_ACCEPT_LANGUAGE="ar").content.decode()
    assert 'dir="rtl"' in html


# --------------------------------------------------------------------------------------
# Migrations — aller-retour evaluation 0011 → 0008 → 0011 sur données peuplées
# --------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_migrations_aller_retour(p1, p2, modele, direction_user):
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    g1 = service.initialiser_poste(p1, direction_user, mode="modele")
    g1 = service.activer(g1.pk, direction_user, revision=g1.revision)
    score_sur(g1, p1)
    g2, _ = service.nouvelle_version(p1, direction_user, source="grille")
    # Remarque Codex : poste dont la seule version est un brouillon v1 jamais activé.
    g3 = service.initialiser_poste(p2, direction_user, mode="modele")
    assert g3.statut == GrilleEvaluation.Statut.BROUILLON

    def etat():
        return sorted(
            GrilleEvaluation.objects.values_list(
                "pk", "statut", "version", "poste_concours_id", "concours_id"
            )
        )

    def criteres():
        return sorted(Critere.objects.values_list("pk", "grille_id", "code", "ponderation"))

    avant, crit_avant = etat(), criteres()
    figee_avant = GrilleEvaluation.objects.get(pk=g1.pk).figee_le
    assert figee_avant is not None
    try:
        call_command("migrate", "evaluation", "0008", verbosity=0)
        with connection.cursor() as c:
            c.execute("select id, active from evaluation_grilleevaluation order by id")
            actives = dict(c.fetchall())
        assert actives[g1.pk] is True and actives[g2.pk] is False
        assert MigrationExecutor(connection).migration_plan(
            [("evaluation", "0011_kan47_contraintes_grilles")]
        )
    finally:
        call_command("migrate", verbosity=0)
    assert not MigrationExecutor(connection).migration_plan(
        MigrationExecutor(connection).loader.graph.leaf_nodes()
    )
    assert etat() == avant
    assert criteres() == crit_avant
    assert GrilleEvaluation.objects.get(pk=g1.pk).figee_le is not None
    assert GrilleEvaluation.objects.get(pk=g2.pk).statut == GrilleEvaluation.Statut.BROUILLON
    assert GrilleEvaluation.objects.get(pk=g3.pk).statut == GrilleEvaluation.Statut.BROUILLON

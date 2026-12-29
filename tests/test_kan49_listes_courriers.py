"""Tests d'acceptation de KAN-49 — Listes officielles PDF/Excel et courriers aux candidats.

Spécification : ``docs/specs/KAN-49-listes-courriers.md``. Données fictives uniquement
(``Fictif``, ``@exemple.test``) ; aucun appel IA. Les PDF sont relus avec pypdf, les classeurs
avec openpyxl, les archives avec zipfile.
"""

from __future__ import annotations

import io
import json
import re
import socket
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from django.conf import settings
from django.core import checks
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from pypdf import PdfReader

from apps.accounts.models import Role
from apps.audit.models import AuditAction, JournalAudit
from apps.evaluation.models import Decision
from apps.exports import courriers, listes, pdf, views
from apps.recruitment.models import Candidat, Candidature, Concours, Organisation, PosteConcours

from .conftest import make_user, sans_isolants

pytestmark = pytest.mark.django_db

S = Candidature.Statut
PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ZIP = "application/zip"

# Valeurs repères : ne doivent jamais apparaître dans un document (règle 6, CA6).
REPERES = ("QX998877", "1987", "REGIONREPERE", "VILLEREPERE", "@exemple.test", "0611223344")

# --------------------------------------------------------------------------------------
# Jeu de données fictif
# --------------------------------------------------------------------------------------


def at(y, m, d, hh=10) -> datetime:
    return timezone.make_aware(datetime(y, m, d, hh, 0))


_seq = {"n": 0}


def new_candidature(poste, nom, statut=S.RECUE):
    _seq["n"] += 1
    n = _seq["n"]
    candidat = Candidat.objects.create(
        nom=nom,
        prenom=f"Prenom{n}",
        email=f"candidat{n}@exemple.test",
        telephone="0611223344",
        cin="QX998877",
        ville="VILLEREPERE",
        region="REGIONREPERE",
        sexe="F",
        date_naissance=date(1987, 5, 4),
    )
    return Candidature.objects.create(
        candidat=candidat,
        poste_concours=poste,
        date_candidature=at(2026, 2, 1),
        statut=statut,
    )


def decider(candidature, auteur, *decisions, motif="Motif interne fictif MOTIFSECRET."):
    for d in decisions:
        Decision.objects.create(candidature=candidature, auteur=auteur, decision=d, motif=motif)
    candidature.statut = decisions[-1]
    candidature.save(update_fields=["statut"])
    return candidature


@pytest.fixture(autouse=True)
def _cache_vide():
    """Verrous de génération (cache) : aucun ne survit d'un test à l'autre."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def dir1(db):
    return make_user("dir1@mafoa.test", Role.DIRECTION)


@pytest.fixture
def admin1(db):
    return make_user("admin1@mafoa.test", Role.ADMIN)


@pytest.fixture
def cons1(db):
    return make_user("cons1@mafoa.test", Role.CONSULTANT)


@pytest.fixture
def ref(admin1):
    org = Organisation.objects.create(nom="SRM Fictive", type=Organisation.Type.PUBLIC)
    concours = Concours.objects.create(
        organisation=org, intitule="Concours fictif 2026", statut=Concours.Statut.EN_EVALUATION
    )
    p1 = PosteConcours.objects.create(
        concours=concours, reference="ING-01", intitule="Ingénieur fictif"
    )
    p2 = PosteConcours.objects.create(concours=concours, reference="TEC-02", intitule="Technicien")
    autre = Concours.objects.create(organisation=org, intitule="Autre concours fictif")
    d = {
        "concours": concours,
        "autre": autre,
        "p1": p1,
        "p2": p2,
        # Noms choisis pour vérifier le tri alphabétique (indépendant de l'ordre de création).
        "E1": decider(new_candidature(p1, "Zahir"), admin1, S.ELIGIBLE),
        "E2": decider(new_candidature(p1, "Bennani"), admin1, S.ELIGIBLE, S.PRESELECTIONNEE),
        "V": decider(new_candidature(p1, "Moussaoui"), admin1, S.ELIGIBLE, S.CONVOQUEE),
        "R": decider(new_candidature(p1, "Alaoui"), admin1, S.ELIGIBLE, S.CONVOQUEE, S.RETENUE),
        "N": decider(new_candidature(p1, "Naciri"), admin1, S.NON_ELIGIBLE),
        "J": decider(new_candidature(p1, "Jabri"), admin1, S.ELIGIBLE, S.REJETEE),
        # Statut posé par le moteur seul : jamais dans une liste ni destinataire d'un courrier.
        "M": new_candidature(p1, "Moteur", S.ELIGIBLE),
        "M2": new_candidature(p1, "Moteurbis", S.NON_ELIGIBLE),
        # Convoqué puis rejeté : n'est plus éligible ni convoqué (règle 5).
        "X": decider(new_candidature(p1, "Xavier"), admin1, S.ELIGIBLE, S.CONVOQUEE, S.REJETEE),
        # Autre poste : jamais dans les documents de P1.
        "Q": decider(new_candidature(p2, "Autreposte"), admin1, S.ELIGIBLE, S.CONVOQUEE),
    }
    return d


def url_page(p):
    return reverse("exports:poste_listes", args=[p.concours_id, p.pk])


def url_liste(p, code, fmt="pdf"):
    return reverse(f"exports:liste_{fmt}", args=[p.concours_id, p.pk, code])


def url_courrier(p, code):
    return reverse("exports:courriers", args=[p.concours_id, p.pk, code])


def convocation_data(**extra):
    demain = timezone.localdate() + timedelta(days=10)
    return {"date": demain.isoformat(), "heure": "09:30", "lieu": "Siège fictif, salle 2", **extra}


def exports():
    return JournalAudit.objects.filter(action=AuditAction.EXPORT)


def texte_pdf(contenu: bytes) -> tuple[PdfReader, list[str]]:
    reader = PdfReader(io.BytesIO(contenu))
    return reader, [p.extract_text() for p in reader.pages]


def lignes_xlsx(contenu: bytes) -> tuple:
    wb = load_workbook(io.BytesIO(contenu))
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True))
    i = next(k for k, r in enumerate(rows) if r and r[0] == "N° d’ordre")
    return wb, ws, rows, i


def noms(ref, *cles):
    return [ref[k].candidat.nom_affiche for k in cles]


# --------------------------------------------------------------------------------------
# Permissions (CA1 à CA3)
# --------------------------------------------------------------------------------------


def toutes_les_requetes(ref):
    p = ref["p1"]
    return [
        ("get", url_page(p), {}),
        ("get", url_liste(p, "eligibles", "pdf"), {}),
        ("get", url_liste(p, "convoques", "xlsx"), {}),
        ("post", url_courrier(p, "convocation"), convocation_data()),
        ("post", url_courrier(p, "non_retenue"), {}),
    ]


def test_ca1_anonyme_redirige_vers_la_connexion(client, ref):
    for methode, url, data in toutes_les_requetes(ref):
        response = getattr(client, methode)(url, data)
        assert response.status_code == 302, url
        assert "/accounts/login/" in response["Location"]
    assert not JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED).exists()
    assert not exports().exists()


def test_ca2_role_non_autorise_refuse_et_journalise(client, cons1, ref):
    client.force_login(cons1)
    requetes = toutes_les_requetes(ref)
    for methode, url, data in requetes:
        response = getattr(client, methode)(url, data)
        assert response.status_code == 403, url
        assert response["Content-Type"].startswith("text/html")
    refus = JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED)
    assert refus.count() == len(requetes)
    assert not exports().exists()


@pytest.mark.parametrize("role", ["admin1", "dir1"])
def test_ca3_admin_et_direction_autorises(client, ref, role, request):
    client.force_login(request.getfixturevalue(role))
    p = ref["p1"]
    assert client.get(url_page(p)).status_code == 200
    assert client.get(url_liste(p, "resultats", "pdf"))["Content-Type"] == PDF
    assert client.get(url_liste(p, "resultats", "xlsx"))["Content-Type"] == XLSX
    response = client.post(url_courrier(p, "non_retenue"))
    assert response.status_code == 200 and response["Content-Type"] == ZIP


# --------------------------------------------------------------------------------------
# Contenu des listes (CA4 à CA9)
# --------------------------------------------------------------------------------------


def test_ca4_seulement_les_decisions_humaines(client, dir1, ref):
    client.force_login(dir1)
    attendu = {
        "eligibles": noms(ref, "R", "E2", "V", "E1"),
        "convoques": noms(ref, "R", "V"),
        "resultats": noms(ref, "R"),
    }
    for code, noms_attendus in attendu.items():
        _wb, _ws, rows, i = lignes_xlsx(client.get(url_liste(ref["p1"], code, "xlsx")).content)
        assert [r[2] for r in rows[i + 1 :]] == noms_attendus, code
        _reader, pages = texte_pdf(client.get(url_liste(ref["p1"], code, "pdf")).content)
        texte = "\n".join(pages)
        for nom in noms_attendus:
            assert nom in texte
        for exclu in noms(ref, "N", "J", "M", "M2", "X", "Q"):
            assert exclu not in texte, (code, exclu)


def test_decision_en_vigueur_differente_du_statut_exclue(client, dir1, admin1, ref):
    """Règle 1 : statut modifié hors décision (données importées) → exclue."""
    e1 = ref["E1"]
    Candidature.objects.filter(pk=e1.pk).update(statut=S.PRESELECTIONNEE)
    codes = [c.pk for c in listes.decidees(ref["p1"], listes.LISTES["eligibles"].statuts)]
    assert e1.pk not in codes


def test_ca5_tri_alphabetique_et_numerotation(client, dir1, ref):
    client.force_login(dir1)
    _wb, _ws, rows, i = lignes_xlsx(client.get(url_liste(ref["p1"], "eligibles", "xlsx")).content)
    donnees = rows[i + 1 :]
    assert [r[0] for r in donnees] == [1, 2, 3, 4]
    assert [r[1] for r in donnees] == [ref[k].pk for k in ("R", "E2", "V", "E1")]


def test_ca6_colonnes_interdites_absentes(client, dir1, ref):
    client.force_login(dir1)
    for code in listes.LISTES:
        _wb, ws, rows, i = lignes_xlsx(client.get(url_liste(ref["p1"], code, "xlsx")).content)
        assert rows[i] == ("N° d’ordre", "N° de dossier", "Nom et prénom")
        cellules = " ".join(str(v) for r in rows for v in r if v is not None)
        _reader, pages = texte_pdf(client.get(url_liste(ref["p1"], code, "pdf")).content)
        for repere in REPERES:
            assert repere not in cellules, (code, repere)
            assert repere not in "\n".join(pages), (code, repere)
        for interdit in ("CIN", "naissance", "Sexe", "Région", "Ville", "Email", "Téléphone"):
            assert interdit not in cellules


def test_ca7_pdf_valide_en_tete_et_pagination(client, dir1, ref):
    client.force_login(dir1)
    response = client.get(url_liste(ref["p1"], "convoques", "pdf"))
    assert response["Content-Type"] == PDF and response.content.startswith(b"%PDF-")
    reader, pages = texte_pdf(response.content)
    assert len(reader.pages) == 1
    texte = pages[0]
    for attendu in (
        "Concours fictif 2026",
        "ING-01 — Ingénieur fictif",
        "Liste des candidats convoqués à l’oral",
        "Document généré par Mafoa AI",
        f"Éditée le {timezone.localdate():%d/%m/%Y}",
        "Page 1 / 1",
    ):
        assert attendu in texte, attendu
    assert "SRM" in texte and "FICTIVE" in texte.upper()


def test_ca7_liste_longue_sur_plusieurs_pages(client, dir1, admin1, ref):
    for i in range(70):
        decider(new_candidature(ref["p2"], f"Fictif{i:03d}"), admin1, S.ELIGIBLE)
    client.force_login(dir1)
    reader, pages = texte_pdf(client.get(url_liste(ref["p2"], "eligibles", "pdf")).content)
    n = len(reader.pages)
    assert n >= 2
    for i, texte in enumerate(pages, start=1):
        assert f"Page {i} / {n}" in texte
        # En-tête répété sur chaque page.
        assert "Liste des candidats éligibles" in texte
    assert "FICTIF000" in pages[0] and "FICTIF069" in pages[-1]


def test_ca8_excel_titre_en_tete_fige_et_neutralisation(client, dir1, admin1, ref):
    decider(new_candidature(ref["p2"], "=HYPERLINK(1)"), admin1, S.ELIGIBLE)
    client.force_login(dir1)
    response = client.get(url_liste(ref["p2"], "eligibles", "xlsx"))
    assert response["Content-Type"] == XLSX
    wb, ws, rows, i = lignes_xlsx(response.content)
    assert wb.sheetnames == ["Éligibles"]
    titres = {r[0]: r[2] for r in rows[:i] if r and r[0]}
    assert titres["Entité organisatrice"] == "SRM Fictive"
    assert titres["Concours"] == "Concours fictif 2026"
    assert titres["Poste"] == "TEC-02 — Technicien"
    assert titres["Liste"] == "Liste des candidats éligibles"
    assert titres["Nombre de candidats"] == "2"
    assert any(r[2] == "Document généré par Mafoa AI" for r in rows[:i] if r)
    assert ws.freeze_panes == f"A{i + 2}"
    noms_xlsx = [r[2] for r in rows[i + 1 :]]
    assert any(n.startswith("'=") for n in noms_xlsx)


def test_ca9_liste_vide(client, dir1, ref):
    client.force_login(dir1)
    p = ref["p2"]
    _reader, pages = texte_pdf(client.get(url_liste(p, "resultats", "pdf")).content)
    assert "Aucun candidat dans cette liste." in pages[0]
    _wb, _ws, rows, i = lignes_xlsx(client.get(url_liste(p, "resultats", "xlsx")).content)
    assert rows[i + 1][0] == "Aucun candidat dans cette liste."


# --------------------------------------------------------------------------------------
# Courriers (CA10 à CA14)
# --------------------------------------------------------------------------------------


def test_ca10_convocation_unitaire(client, dir1, ref):
    client.force_login(dir1)
    v = ref["V"]
    data = convocation_data(candidature=v.pk)
    response = client.post(url_courrier(ref["p1"], "convocation"), data)
    assert response.status_code == 200 and response["Content-Type"] == PDF
    reader, pages = texte_pdf(response.content)
    texte = "\n".join(pages)
    jour = date.fromisoformat(data["date"])
    for attendu in (
        v.candidat.nom_affiche,
        f"Dossier n° {v.pk}",
        f"{jour:%d/%m/%Y}",
        "09:30",
        "Siège fictif, salle 2",
        "pièce d’identité",
        "Document généré par Mafoa AI",
    ):
        assert attendu in texte, attendu
    for repere in REPERES + ("MOTIFSECRET",):
        assert repere not in texte


@pytest.mark.parametrize(
    "champ, valeur, erreur",
    [
        ("date", "", "La date de l’oral est obligatoire."),
        ("heure", "", "L’heure de l’oral est obligatoire."),
        ("lieu", "", "Le lieu de l’oral est obligatoire."),
        ("date", "2020-01-01", "La date de l’oral ne peut pas être antérieure à aujourd’hui."),
    ],
)
def test_ca11_champs_obligatoires_de_convocation(client, dir1, ref, champ, valeur, erreur):
    client.force_login(dir1)
    for extra in ({}, {"candidature": ref["V"].pk}):
        data = convocation_data(**{champ: valeur, **extra})
        response = client.post(url_courrier(ref["p1"], "convocation"), data)
        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/html")
        assert erreur in response.content.decode()
    assert not exports().exists()


def test_ca12_lots_zip(client, dir1, ref):
    client.force_login(dir1)
    response = client.post(url_courrier(ref["p1"], "convocation"), convocation_data())
    assert response.status_code == 200 and response["Content-Type"] == ZIP
    zf = zipfile.ZipFile(io.BytesIO(response.content))
    assert zf.namelist() == [f"convocation-dossier-{ref['V'].pk}.pdf"]
    _reader, pages = texte_pdf(zf.read(zf.namelist()[0]))
    assert ref["V"].candidat.nom_affiche in pages[0]

    response = client.post(url_courrier(ref["p1"], "non_retenue"))
    zf = zipfile.ZipFile(io.BytesIO(response.content))
    # Ordre alphabétique : Jabri (J), Naciri (N), Xavier (X, convoqué puis rejeté) ; jamais M2.
    assert zf.namelist() == [f"non-retenue-dossier-{ref[k].pk}.pdf" for k in ("J", "N", "X")]
    for nom, k in zip(zf.namelist(), ("J", "N", "X"), strict=True):
        reader, pages = texte_pdf(zf.read(nom))
        assert ref[k].candidat.nom_affiche in pages[0]
        assert len(reader.pages) == 1
        for autre in ("J", "N", "X"):
            if autre != k:
                assert ref[autre].candidat.nom_affiche not in "\n".join(pages)


def test_ca13_non_retenue_motif_generique(client, dir1, ref):
    client.force_login(dir1)
    data = {"candidature": ref["N"].pk}
    response = client.post(url_courrier(ref["p1"], "non_retenue"), data)
    assert response["Content-Type"] == PDF
    _reader, pages = texte_pdf(response.content)
    texte = " ".join("\n".join(pages).split())
    assert "n’a pas été retenue à l’issue de la procédure de sélection" in texte
    assert "MOTIFSECRET" not in texte
    assert "éligib" not in texte.lower()


def test_ca14_candidature_non_destinataire_404(client, dir1, ref):
    client.force_login(dir1)
    p = ref["p1"]
    for code, cle in (
        ("convocation", "M"),
        ("convocation", "R"),  # retenue : n'est plus convoquée
        ("convocation", "Q"),  # autre poste
        ("non_retenue", "M2"),  # non éligible par le moteur seul
        ("non_retenue", "V"),
    ):
        data = convocation_data(candidature=ref[cle].pk) if code == "convocation" else {}
        data["candidature"] = ref[cle].pk
        assert client.post(url_courrier(p, code), data).status_code == 404, (code, cle)
    assert client.post(url_courrier(p, "non_retenue"), {"candidature": "abc"}).status_code == 404
    assert not exports().exists()


def test_lot_sans_destinataire(client, dir1, ref):
    client.force_login(dir1)
    response = client.post(url_courrier(ref["p2"], "non_retenue"), follow=True)
    assert "Aucun destinataire pour ce courrier." in response.content.decode()
    assert not exports().exists()


@override_settings(EXPORT_COURRIERS_MAX=2)
def test_plafond_des_lots(client, dir1, ref):
    client.force_login(dir1)
    response = client.post(url_courrier(ref["p1"], "non_retenue"))
    assert response.status_code == 302 and response["Location"] == url_page(ref["p1"])
    assert not exports().exists()


@override_settings(EXPORT_CANDIDATURES_MAX_ROWS=1)
def test_plafond_des_listes_excel(client, dir1, ref):
    """L'Excel d'une liste garde le plafond de KAN-37 ; le PDF n'en dépend pas."""
    client.force_login(dir1)
    response = client.get(url_liste(ref["p1"], "eligibles", "xlsx"))
    assert response.status_code == 302 and response["Location"] == url_page(ref["p1"])
    assert client.get(url_liste(ref["p1"], "resultats", "xlsx")).status_code == 200
    assert client.get(url_liste(ref["p1"], "eligibles", "pdf")).status_code == 200
    assert exports().count() == 2


@override_settings(EXPORT_LISTES_PDF_MAX=3)
def test_plafond_propre_aux_listes_pdf(client, dir1, ref):
    """Règle 20 : EXPORT_LISTES_PDF_MAX pour le PDF (4 éligibles > 3) ; l'Excel reste permis."""
    client.force_login(dir1)
    response = client.get(url_liste(ref["p1"], "eligibles", "pdf"), follow=True)
    assert "La liste PDF est limitée à 3 candidats (4 dans cette liste)" in sans_isolants(
        response.content.decode()
    )
    assert response.redirect_chain[0][0] == url_page(ref["p1"])
    assert not exports().exists()
    assert client.get(url_liste(ref["p1"], "eligibles", "xlsx"))["Content-Type"] == XLSX
    assert client.get(url_liste(ref["p1"], "convoques", "pdf"))["Content-Type"] == PDF


def test_reglages_par_defaut_des_rendus():
    from django.conf import settings

    assert settings.EXPORT_LISTES_PDF_MAX == 3000
    assert settings.EXPORT_COURRIERS_MAX == 200
    assert settings.EXPORT_COURRIERS_TRANCHE == 25
    assert 60 <= settings.EXPORT_VERROU_SECONDES <= 900


@override_settings(EXPORT_COURRIERS_TRANCHE=2)
def test_lot_rendu_par_tranches(client, dir1, ref, monkeypatch):
    """Règle 20 : un document WeasyPrint par tranche (3 destinataires, tranches de 2)."""
    appels = []
    vrai_rendre = courriers.rendre

    def espion(poste, code, candidatures, convocation=None):
        appels.append([c.pk for c in candidatures])
        return vrai_rendre(poste, code, candidatures, convocation)

    monkeypatch.setattr(courriers, "rendre", espion)
    client.force_login(dir1)
    response = client.post(url_courrier(ref["p1"], "non_retenue"))
    attendus = [ref[k].pk for k in ("J", "N", "X")]
    assert appels == [attendus[:2], attendus[2:]]
    zf = zipfile.ZipFile(io.BytesIO(response.content))
    assert zf.namelist() == [f"non-retenue-dossier-{pk}.pdf" for pk in attendus]
    for nom, k in zip(zf.namelist(), ("J", "N", "X"), strict=True):
        _reader, pages = texte_pdf(zf.read(nom))
        assert ref[k].candidat.nom_affiche in pages[0]


def _verrouiller(user, poste):
    cache.set(views.cle_verrou(user.pk, poste.pk), 1, 60)


def test_verrou_anti_double_generation(client, dir1, admin1, ref):
    """Règle 20 bis : une génération PDF en cours (même utilisateur, même poste) → refus clair,
    aucun fichier, rien de journalisé ; l'Excel, un autre poste ou un autre utilisateur ne sont
    pas bloqués."""
    p = ref["p1"]
    _verrouiller(dir1, p)
    client.force_login(dir1)
    for response in (
        client.get(url_liste(p, "eligibles", "pdf"), follow=True),
        client.post(url_courrier(p, "convocation"), convocation_data(), follow=True),
        client.post(url_courrier(p, "non_retenue"), {"candidature": ref["N"].pk}, follow=True),
    ):
        assert response.redirect_chain[0][0] == url_page(p)
        assert "Une génération de document est déjà en cours pour ce poste" in (
            response.content.decode()
        )
    assert not exports().exists()
    assert client.get(url_liste(p, "eligibles", "xlsx"))["Content-Type"] == XLSX
    assert client.get(url_liste(ref["p2"], "eligibles", "pdf"))["Content-Type"] == PDF
    client.force_login(admin1)
    assert client.get(url_liste(p, "eligibles", "pdf"))["Content-Type"] == PDF


def test_verrou_libere_apres_generation_et_erreur(client, dir1, ref, monkeypatch):
    p = ref["p1"]
    cle = views.cle_verrou(dir1.pk, p.pk)
    client.force_login(dir1)
    assert client.get(url_liste(p, "eligibles", "pdf")).status_code == 200
    assert cache.get(cle) is None
    assert client.post(url_courrier(p, "non_retenue")).status_code == 200
    assert cache.get(cle) is None

    def panne(*args, **kwargs):
        raise RuntimeError("panne simulée")

    monkeypatch.setattr(courriers, "rendre", panne)
    client.raise_request_exception = False
    assert client.post(url_courrier(p, "non_retenue")).status_code == 500
    assert cache.get(cle) is None


def test_verrou_pris_pendant_le_rendu(client, dir1, ref, monkeypatch):
    p = ref["p1"]
    vus = []
    vrai_rendre = courriers.rendre

    def espion(*args, **kwargs):
        vus.append(cache.get(views.cle_verrou(dir1.pk, p.pk)))
        return vrai_rendre(*args, **kwargs)

    monkeypatch.setattr(courriers, "rendre", espion)
    client.force_login(dir1)
    client.post(url_courrier(p, "non_retenue"), {"candidature": ref["N"].pk})
    assert vus == [1]


def test_boutons_desactives_apres_soumission(client, dir1, ref):
    """Script local (CSP) qui désactive les boutons après le premier clic."""
    client.force_login(dir1)
    html = client.get(url_page(ref["p1"])).content.decode()
    assert '<script src="/static/js/generation.js" defer></script>' in html
    assert html.count("<form") >= 2 and html.count("data-generation>") >= 2
    assert html.count('data-format="pdf" data-generation') == 3
    source = (Path(settings.BASE_DIR) / "static" / "js" / "generation.js").read_text()
    assert "form[data-generation]" in source and "disabled = true" in source


# --------------------------------------------------------------------------------------
# Journal, fichiers, réseau (CA15 à CA20)
# --------------------------------------------------------------------------------------


def _sans_donnee_personnelle(entree, ref):
    brut = json.dumps(entree.metadata, ensure_ascii=False)
    for k in ("E1", "E2", "V", "R", "N", "J", "X"):
        assert ref[k].candidat.nom.lower() not in brut.lower()
    for repere in REPERES:
        assert repere not in brut
    assert "candidature" not in entree.metadata and "candidatures" not in entree.metadata
    assert not any(k.endswith("_ids") for k in entree.metadata)
    assert ref["V"].candidat.nom not in entree.object_repr


def test_ca15_journalisation(client, dir1, ref):
    client.force_login(dir1)
    p = ref["p1"]
    client.get(url_liste(p, "eligibles", "pdf"))
    e = exports().get()
    assert e.actor == dir1 and e.object_id == str(p.pk)
    assert e.metadata == {
        "vue": "liste_officielle",
        "liste": "eligibles",
        "format": "pdf",
        "concours_id": p.concours_id,
        "poste_id": p.pk,
        "nb_lignes": 4,
    }
    _sans_donnee_personnelle(e, ref)

    client.get(url_liste(p, "resultats", "xlsx"))
    assert exports().count() == 2
    assert exports().order_by("-id").first().metadata["format"] == "xlsx"

    data = convocation_data()
    client.post(url_courrier(p, "convocation"), data)
    e = exports().order_by("-id").first()
    assert e.metadata == {
        "vue": "courrier",
        "courrier": "convocation",
        "format": "zip",
        "mode": "lot",
        "concours_id": p.concours_id,
        "poste_id": p.pk,
        "nb_courriers": 1,
        "date_oral": data["date"],
        "heure_oral": "09:30",
    }
    assert "lieu" not in json.dumps(e.metadata) and "Siège" not in json.dumps(e.metadata)
    _sans_donnee_personnelle(e, ref)

    client.post(url_courrier(p, "non_retenue"), {"candidature": ref["N"].pk})
    e = exports().order_by("-id").first()
    assert e.object_id == str(ref["N"].pk)
    assert e.object_repr == f"Candidature #{ref['N'].pk}"
    assert e.metadata["mode"] == "unitaire" and e.metadata["nb_courriers"] == 1
    assert e.metadata["format"] == "pdf" and e.metadata["courrier"] == "non_retenue"
    _sans_donnee_personnelle(e, ref)
    assert exports().count() == 4


def _reponses(client, ref):
    p = ref["p1"]
    yield client.get(url_liste(p, "eligibles", "pdf"))
    yield client.get(url_liste(p, "convoques", "xlsx"))
    yield client.post(url_courrier(p, "convocation"), convocation_data())
    yield client.post(url_courrier(p, "convocation"), convocation_data(candidature=ref["V"].pk))
    yield client.post(url_courrier(p, "non_retenue"))
    yield client.post(url_courrier(p, "non_retenue"), {"candidature": ref["J"].pk})


NOMS_FICHIERS = [
    r"liste-eligibles-poste-\d+-\d{8}-\d{4}\.pdf",
    r"liste-convoques-poste-\d+-\d{8}-\d{4}\.xlsx",
    r"convocations-poste-\d+-\d{8}-\d{4}\.zip",
    r"convocation-poste-\d+-dossier-\d+-\d{8}-\d{4}\.pdf",
    r"non-retenues-poste-\d+-\d{8}-\d{4}\.zip",
    r"non-retenue-poste-\d+-dossier-\d+-\d{8}-\d{4}\.pdf",
]


def test_ca16_ca17_noms_de_fichiers_et_en_tetes(client, dir1, ref):
    client.force_login(dir1)
    for response, motif in zip(_reponses(client, ref), NOMS_FICHIERS, strict=True):
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        m = re.fullmatch(r'attachment; filename="([^"]+)"', response["Content-Disposition"])
        assert m, response["Content-Disposition"]
        nom = m.group(1)
        assert re.fullmatch(motif, nom), nom
        assert str(ref["p1"].pk) in nom
        for k in ("V", "J", "N"):
            assert ref[k].candidat.nom.lower() not in nom.lower()


def test_ca18_aucun_acces_reseau(client, dir1, ref, monkeypatch):
    tentatives = []
    vrai_connect = socket.socket.connect

    def connect(self, adresse, *args, **kwargs):
        base_de_test = adresse[0] in ("127.0.0.1", "::1", "localhost") and adresse[1] == 5432
        if self.family in (socket.AF_INET, socket.AF_INET6) and not base_de_test:
            tentatives.append(adresse)
            raise OSError("Réseau interdit pendant la génération PDF")
        return vrai_connect(self, adresse, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    # Gabarit piégé : ressources externes, fichier local hors statiques, URI data.
    html = (
        '<html><head><link rel="stylesheet" href="https://exemple.test/x.css">'
        '<link rel="stylesheet" href="/static/exports/mafoa/impression.css"></head><body>'
        '<img src="https://exemple.test/logo.png"><img src="http://192.0.2.1/x.png">'
        '<img src="file:///etc/hostname"><p>Fictif</p></body></html>'
    )
    demandes = []
    origine = pdf.chemin_statique

    def espion(url):
        demandes.append(url)
        return origine(url)

    monkeypatch.setattr(pdf, "chemin_statique", espion)
    contenu = pdf.document(html).write_pdf()
    assert contenu.startswith(b"%PDF-")
    assert "https://exemple.test/logo.png" in demandes
    assert any(u.endswith("impression.css") for u in demandes)
    client.force_login(dir1)
    for response in _reponses(client, ref):
        assert response.status_code == 200
    assert tentatives == []


@pytest.mark.parametrize(
    "url",
    [
        "https://exemple.test/logo.png",
        "http://192.0.2.1/x.png",
        "file:///etc/hostname",
        "data:image/png;base64,AAAA",
        "https://pdf.mafoa.invalid/media/cv.pdf",
        "https://pdf.mafoa.invalid/static/../config/settings/base.py",
        "https://pdf.mafoa.invalid/static/inexistant.css",
    ],
)
def test_ca18_chargeur_refuse_hors_statiques(url):
    with pytest.raises(pdf.RessourceRefusee):
        pdf.chemin_statique(url)


def test_ca18_chargeur_accepte_les_statiques_locaux():
    chemin = pdf.chemin_statique(
        "https://pdf.mafoa.invalid/static/fonts/roboto-latin-400-normal.woff2"
    )
    assert chemin.is_file() and chemin.suffix == ".woff2"


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
    }
)
def test_ca18_chargeur_compatible_manifeste_de_production():
    """Réglages de production (noms avec empreinte) : le préfixe ne passe pas par le manifeste."""
    chemin = pdf.chemin_statique("https://pdf.mafoa.invalid/static/exports/mafoa/impression.css")
    assert chemin.name == "impression.css"


@pytest.mark.parametrize(
    "nom",
    [
        "css/app.css",  # hors des dossiers exports/ et fonts/
        "img/logo-mafoa.png",
        "js/lot.js",
        "vendor/htmx-2.0.4.min.js",
        "fonts/LICENSE-roboto.txt",  # extension non autorisée
    ],
)
def test_ca18_chargeur_limite_dossiers_et_extensions(nom):
    from django.contrib.staticfiles import finders

    assert finders.find(nom), nom  # le fichier existe bien : refus par la règle, pas par absence
    with pytest.raises(pdf.RessourceRefusee):
        pdf.chemin_statique(f"https://pdf.mafoa.invalid/static/{nom}")


def test_extensions_et_dossiers_autorises():
    assert pdf.DOSSIERS_AUTORISES == ("exports/", "fonts/")
    assert {".css", ".woff2", ".woff", ".ttf", ".png", ".svg"} == pdf.EXTENSIONS_AUTORISEES


@pytest.mark.parametrize("theme", ["../../etc", "Mafoa", "mafoa/x", "", "a b", "mafoa.v2"])
def test_theme_pdf_invalide_controle_systeme(theme):
    from apps.exports.checks import verifier_theme_pdf

    with override_settings(EXPORTS_PDF_THEME=theme):
        erreurs = verifier_theme_pdf()
        assert [e.id for e in erreurs] == ["exports.E001"]
        assert erreurs[0].level == checks.ERROR
        assert any(e.id == "exports.E001" for e in checks.run_checks())
        with pytest.raises(pdf.ThemeInvalide):
            pdf.theme()


@pytest.mark.parametrize("theme", ["mafoa", "srm_souss-massa", "srm2"])
def test_theme_pdf_valide(theme):
    from apps.exports.checks import verifier_theme_pdf

    with override_settings(EXPORTS_PDF_THEME=theme):
        assert verifier_theme_pdf() == []
        assert pdf.theme() == theme


def test_chaine_css_echappee():
    assert pdf.chaine_css("Page") == '"Page"'
    assert pdf.chaine_css('a"</style>') == '"a\\22 \\3c /style\\3e "'


def test_ca19_methodes_et_404(client, dir1, ref):
    client.force_login(dir1)
    p = ref["p1"]
    assert client.post(url_liste(p, "eligibles", "pdf")).status_code == 405
    assert client.post(url_liste(p, "eligibles", "xlsx")).status_code == 405
    assert client.get(url_courrier(p, "convocation")).status_code == 405
    assert client.post(url_page(p)).status_code == 405
    # HEAD refusé : ni rendu ni journal (règle 21).
    for url in (url_page(p), url_liste(p, "eligibles", "pdf"), url_liste(p, "eligibles", "xlsx")):
        assert client.head(url).status_code == 405, url
    assert not exports().exists()
    assert not JournalAudit.objects.filter(metadata__vue="listes_courriers").exists()
    mauvais = reverse("exports:liste_pdf", args=[ref["autre"].pk, p.pk, "eligibles"])
    assert client.get(mauvais).status_code == 404
    assert client.get(url_liste(p, "attente", "pdf")).status_code == 404
    assert client.post(url_courrier(p, "relance")).status_code == 404
    mauvais = reverse("exports:poste_listes", args=[ref["autre"].pk, p.pk])
    assert client.get(mauvais).status_code == 404


def test_ca20_page_listes_et_courriers(client, dir1, ref):
    client.force_login(dir1)
    p = ref["p1"]
    response = client.get(url_page(p))
    html = response.content.decode()
    assert "Listes et courriers" in html
    for code, n in (("eligibles", 4), ("convoques", 2), ("resultats", 1)):
        bloc = html.split(f'data-liste="{code}"', 1)[1].split("</li>", 1)[0]
        assert re.search(rf"data-nombre>\s*{n} candidats?\b", bloc), code
        assert url_liste(p, code, "pdf") in html and url_liste(p, code, "xlsx") in html
    assert listes.compter(p) == {"eligibles": 4, "convoques": 2, "resultats": 1}
    assert f'data-destinataire="{ref["V"].pk}"' in html
    for k in ("J", "N", "X"):
        assert f'data-destinataire="{ref[k].pk}"' in html
    for k in ("M", "M2", "R", "Q"):
        assert f'data-destinataire="{ref[k].pk}"' not in html
    assert "Générer toutes les convocations (ZIP)" in html
    assert "Générer toutes les lettres (ZIP)" in html
    vue = JournalAudit.objects.filter(action=AuditAction.VIEW, metadata__vue="listes_courriers")
    assert vue.count() == 1
    assert vue.get().object_id == str(p.pk)
    assert ref["V"].candidat.nom not in vue.get().object_repr


def test_bouton_sur_la_liste_des_candidatures(client, dir1, ref):
    client.force_login(dir1)
    p = ref["p1"]
    html = client.get(reverse("recruitment:poste_candidatures", args=[p.concours_id, p.pk]))
    assert url_page(p) in html.content.decode()
    assert "data-listes-courriers" in html.content.decode()

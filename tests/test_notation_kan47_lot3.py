"""Tests d'acceptation de KAN-47, lot 3 — Liste, notation en lot, exports.

Attentes fondées sur ``docs/specs/KAN-47-grille-evaluation.md`` (CA47 à CA53, règles 2, 3, 23,
25, 26, 37, 46, 47 et 49). Données entièrement fictives ; l'IA est **toujours simulée**
(transport factice) et le garde-fou de ``conftest.py`` fait échouer tout appel réel.
"""

from __future__ import annotations

import io
import re
from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from openpyxl import load_workbook

from apps.accounts.models import Role
from apps.audit.models import AuditAction
from apps.evaluation import notation
from apps.evaluation import notation_liste as liste
from apps.evaluation.models import (
    CorrectionNote,
    Decision,
    EtatNote,
    Score,
    ScoreCritere,
    VerificationEligibilite,
)
from apps.recruitment.models import Candidature, OffreEmploi

# Jeu de données et IA simulée du lot 2 (fonctions et fixtures, aucun test importé).
from . import test_notation_kan47 as lot2
from .conftest import make_user
from .test_notation_kan47 import (
    C_K1,
    C_K2,
    HX,
    MOTIF,
    candidature,
    cg,
    corriger,
    extraction,
    fiche,
    journal,
    logged,
    piece,
    r1,
)

# Fixtures du lot 2, réexposées dans ce module (affectations : pytest les enregistre).
org, cs1, p1, g1, a1 = lot2.org, lot2.cs1, lot2.p1, lot2.g1, lot2.a1
ia, noter = lot2.ia, lot2.noter

pytestmark = pytest.mark.django_db

S = Score.Statut
BASE_DIR = Path(settings.BASE_DIR)
AIDE = (
    "Aide à la décision, pas une décision : cette note ne modifie pas le statut de la "
    "candidature. La décision reste humaine et motivée."
)


# --------------------------------------------------------------------------------------
# Outils
# --------------------------------------------------------------------------------------


def url_liste(poste) -> str:
    return reverse("recruitment:poste_candidatures", args=[poste.concours_id, poste.pk])


def url_recap(poste) -> str:
    return reverse("recruitment:lot_recapitulatif", args=[poste.concours_id, poste.pk])


def url_executer(poste) -> str:
    return reverse("recruitment:lot_executer", args=[poste.concours_id, poste.pk])


def url_export(poste) -> str:
    return reverse("exports:poste_candidatures_xlsx", args=[poste.concours_id, poste.pk])


def lu(c: Candidature) -> Candidature:
    """Dossier PDF texte lu (même texte que A1 : les citations de R1 y sont vérifiées)."""
    extraction(piece(c))
    return c


def lignes(html: str) -> dict[int, str]:
    """Texte de la cellule « Note » de chaque ligne, par identifiant de candidature."""
    out = {}
    for pk, corps in re.findall(r'<tr[^>]*data-candidature-id="(\d+)"[^>]*>(.*?)</tr>', html, re.S):
        m = re.search(r'<td[^>]*data-col="note"[^>]*>(.*?)</td>', corps, re.S)
        if m:
            out[int(pk)] = " ".join(re.sub(r"<[^>]+>", " ", m.group(1)).split())
    return out


def ordre(html: str) -> list[int]:
    return [int(pk) for pk in re.findall(r'<tr[^>]*data-candidature-id="(\d+)"[^>]*>', html)]


def get_liste(client, poste, params=None) -> str:
    response = client.get(url_liste(poste), params or {}, **HX)
    assert response.status_code == 200
    return response.content.decode()


def perimer(c: Candidature) -> None:
    """Le dossier change (données déclarées) : le score courant devient périmé (règle 37)."""
    Candidature.objects.filter(pk=c.pk).update(donnees_declarees={"formation": "Modifiée"})


def en_cours(c: Candidature, user) -> Score:
    """Notation lancée, tâche jamais exécutée (les rappels ``on_commit`` ne sont pas joués)."""
    return notation.lancer_notation(c, user)


def recap(client, poste, ids, *, action="noter_grille", mode="ids", extra=None):
    data = {"action": action, "mode": mode, "ids": [str(i) for i in ids], **(extra or {})}
    return client.post(url_recap(poste), data, **HX)


def jeton(html: str) -> str:
    return re.search(r'name="jeton" value="([^"]+)"', html).group(1)


def executer(client, poste, html, **extra):
    return client.post(
        url_executer(poste), {"jeton": jeton(html), "action": "noter_grille", **extra}, **HX
    )


@pytest.fixture
def ref(ia, p1, g1, a1, direction_user, noter):
    """P1 : A1 notée puis corrigée (83,3), A4 notée puis périmée (77,8), A6 en cours, A3 sans
    note, A2 non éligible, A5 rejetée."""
    s1 = noter(a1, direction_user)
    corriger(s1, "k3", direction_user, note="15")
    a4 = lu(candidature(p1, verdict="a_verifier"))
    noter(a4, direction_user)
    perimer(a4)
    a6 = lu(candidature(p1))
    en_cours(a6, direction_user)
    a3 = candidature(p1, verdict=None)
    a2 = candidature(p1, verdict="non_eligible")
    a5 = candidature(p1, statut=Candidature.Statut.REJETEE)
    return {"a1": a1, "a2": a2, "a3": a3, "a4": a4, "a5": a5, "a6": a6, "s1": s1}


# --------------------------------------------------------------------------------------
# CA47 — Colonne, tri, filtre
# --------------------------------------------------------------------------------------


def test_ca47_colonne_note(ref, direction_user, p1):
    html = get_liste(logged(direction_user), p1)
    cellules = lignes(html)
    assert cellules[ref["a1"].pk] == "83,3 corrigée"
    assert cellules[ref["a4"].pk] == "77,8 périmée"
    assert cellules[ref["a6"].pk] == "en cours"
    for k in ("a2", "a3", "a5"):
        assert cellules[ref[k].pk] == "—"
    # Libellé de la règle 2 dans l'aide de la colonne ; aucun libellé de recommandation.
    assert AIDE in html
    for interdit in ("à retenir", "à rejeter", "recommandé"):
        assert interdit not in html.lower()


def test_ca47_tri_sans_note_toujours_en_fin(ref, direction_user, p1):
    client = logged(direction_user)
    a1, a4 = ref["a1"].pk, ref["a4"].pk
    autres = {ref[k].pk for k in ("a2", "a3", "a5", "a6")}
    desc = ordre(get_liste(client, p1, {"tri": "-note"}))
    assert desc[:2] == [a1, a4] and set(desc[2:]) == autres
    asc = ordre(get_liste(client, p1, {"tri": "note"}))
    assert asc[:2] == [a4, a1] and set(asc[2:]) == autres
    # Départage par identifiant parmi les candidatures sans note.
    assert desc[2:] == sorted(desc[2:], reverse=True) and asc[2:] == sorted(asc[2:])
    # Premier clic de l'en-tête : du plus élevé au plus bas.
    assert re.search(r'tri=-note"[^>]*data-tri="note"', get_liste(client, p1))


def test_ca47_filtre_etat_de_la_note(ref, direction_user, p1):
    client = logged(direction_user)
    assert ordre(get_liste(client, p1, {"etat_note": "perimee"})) == [ref["a4"].pk]
    assert ordre(get_liste(client, p1, {"etat_note": "a_jour"})) == [ref["a1"].pk]
    assert ordre(get_liste(client, p1, {"etat_note": "corrigee"})) == [ref["a1"].pk]
    assert ordre(get_liste(client, p1, {"etat_note": "en_cours"})) == [ref["a6"].pk]
    assert ordre(get_liste(client, p1, {"etat_note": "partielle"})) == []
    sans = set(ordre(get_liste(client, p1, {"etat_note": "sans_note"})))
    assert sans == {ref[k].pk for k in ("a2", "a3", "a5", "a6")}
    # Choix multiple : OU.
    ou = ordre(get_liste(client, p1, {"etat_note": ["perimee", "corrigee"]}))
    assert set(ou) == {ref["a1"].pk, ref["a4"].pk}
    # Le filtre est conservé dans les liens de tri et la case reste cochée.
    html = get_liste(client, p1, {"etat_note": "perimee"})
    assert re.search(r'href="\?etat_note=perimee&amp;tri=', html)
    page = client.get(url_liste(p1), {"etat_note": "perimee"}).content.decode()
    assert re.search(r'name="etat_note" value="perimee" checked', page)


def test_ca47_aucun_seuil_de_note_interprete(ref, direction_user, p1):
    client = logged(direction_user)
    base = ordre(get_liste(client, p1))
    for params in ({"note_min": "80"}, {"note": "80"}, {"seuil": "50"}, {"etat_note": "80"}):
        assert ordre(get_liste(client, p1, params)) == base, params
    html = client.get(url_liste(p1)).content.decode()
    assert not re.search(r'name="(note_min|note_max|seuil|note)"', html)


def test_ca47_partielle(ia, p1, g1, direction_user, noter):
    ia.reponse = r1(k2=cg("k2", "incertain"), k3=cg("k3", "non_evaluable"))
    c = lu(candidature(p1))
    s = noter(c, direction_user)
    assert s.couverture_retenue < 70
    client = logged(direction_user)
    assert lignes(get_liste(client, p1))[c.pk].endswith("partielle")
    assert ordre(get_liste(client, p1, {"etat_note": "partielle"})) == [c.pk]


def test_ca47_liste_d_une_offre_inchangee(ref, direction_user, org):
    offre = OffreEmploi.objects.create(organisation=org, intitule="Offre fictive")
    o1 = candidature(offre)
    client = logged(direction_user)
    url = reverse("recruitment:offre_detail", args=[offre.pk])
    html = client.get(url, {"tri": "-note", "etat_note": "perimee"}).content.decode()
    assert f'data-candidature-id="{o1.pk}"' in html
    assert 'data-col="note"' not in html and 'data-tri="note"' not in html
    assert 'name="etat_note"' not in html and "data-lot-noter-sans-note" not in html


def test_ca47_ecartee_et_echec_sans_note(ia, p1, g1, direction_user, noter):
    ia.reponse = r1(
        k1=cg("k1", niveau=4, extraits=[("D2", C_K1)], justification="jeune candidate dynamique")
    )
    c = lu(candidature(p1))
    s = noter(c, direction_user)
    assert s.statut == S.ECARTEE
    cellules = lignes(get_liste(logged(direction_user), p1))
    assert cellules[c.pk] == "—"


# --------------------------------------------------------------------------------------
# CA48 — Nombre de requêtes constant
# --------------------------------------------------------------------------------------


def _peupler(p1, g1, user, n: int) -> None:
    """``n`` candidatures notées, deux notations et une correction chacune (insertion directe :
    seul l'affichage est mesuré)."""
    critere = g1.criteres.order_by("ordre").first()
    for _i in range(n):
        c = candidature(p1)
        anciens = Score.objects.create(
            candidature=c,
            grille=g1,
            statut=S.TERMINEE,
            origine=Score.Origine.IA,
            note_globale=Decimal("60.0"),
            note_retenue=Decimal("60.0"),
            couverture=100,
            couverture_retenue=100,
            empreinte_dossier="x",
        )
        s = Score.objects.create(
            candidature=c,
            grille=g1,
            statut=S.TERMINEE,
            origine=Score.Origine.IA,
            note_globale=Decimal("70.0"),
            note_retenue=Decimal("72.5"),
            couverture=100,
            couverture_retenue=100,
            nb_corrections=1,
            empreinte_dossier="x",
            prompt_version=notation.PROMPT_VERSION,
        )
        for score in (anciens, s):
            ligne = ScoreCritere.objects.create(
                score=score,
                critere=critere,
                etat_ia=EtatNote.EVALUE,
                note=Decimal("10"),
                etat_retenu=EtatNote.EVALUE,
                note_retenue=Decimal("12"),
            )
        CorrectionNote.objects.create(
            score_critere=ligne,
            auteur=user,
            note_avant=Decimal("10"),
            etat_avant=EtatNote.EVALUE,
            note_apres=Decimal("12"),
            etat_apres=EtatNote.EVALUE,
            motif=MOTIF,
        )


@pytest.mark.parametrize(
    "params",
    [{}, {"tri": "-note"}, {"etat_note": ["a_jour", "perimee", "corrigee"], "tri": "note"}],
)
def test_ca48_requetes_constantes(p1, g1, direction_user, params):
    client = logged(direction_user)
    _peupler(p1, g1, direction_user, 5)

    def compter() -> int:
        with CaptureQueriesContext(connection) as ctx:
            response = client.get(url_liste(p1), params)
        assert response.status_code == 200
        return len(ctx.captured_queries)

    compter()  # mise en cache des types de contenu (journal d'audit)
    petit = compter()
    _peupler(p1, g1, direction_user, 145)
    assert compter() == petit


# --------------------------------------------------------------------------------------
# CA49 — Notation en lot
# --------------------------------------------------------------------------------------


@pytest.fixture
def selection(ia, p1, g1, a1, direction_user, noter):
    """A1 (note à jour), A2 (non notable), A4 (périmée), deux candidatures sans note."""
    noter(a1, direction_user)
    a2 = candidature(p1, verdict="non_eligible")
    a4 = lu(candidature(p1, verdict="a_verifier"))
    noter(a4, direction_user)
    perimer(a4)
    sans1, sans2 = lu(candidature(p1)), candidature(p1)
    return {"a1": a1, "a2": a2, "a4": a4, "sans1": sans1, "sans2": sans2}


def test_ca49_recapitulatif_sans_ecriture(selection, direction_user, p1):
    client = logged(direction_user)
    ids = [c.pk for c in selection.values()]
    avant = Score.objects.count()
    response = recap(client, p1, ids)
    assert response.status_code == 200
    html = response.content.decode()
    assert Score.objects.count() == avant
    assert "3 candidatures concernées" in html and "2 non concernées" in html
    groupes = dict(
        re.findall(r'data-lot-groupe="([^"]+)".*?data-lot-groupe-libelle>([^<]+)<', html, re.S)
    )
    assert groupes == {
        "non_notable": "Classée non éligible par le moteur : statuez d’abord sur l’éligibilité",
        "note_a_jour": "Note à jour",
    }
    assert AIDE in html
    assert re.search(r"data-lot-appels-ia>3 appels", html)
    assert "Lancer 3 notations" in html


def test_ca49_execution(selection, direction_user, p1):
    client = logged(direction_user)
    ids = [c.pk for c in selection.values()]
    statuts = dict(Candidature.objects.filter(pk__in=ids).values_list("pk", "statut"))
    nb_decisions, nb_verifs = Decision.objects.count(), VerificationEligibilite.objects.count()
    avant = set(Score.objects.values_list("pk", flat=True))
    html = recap(client, p1, ids).content.decode()
    response = executer(client, p1, html)
    assert response.status_code == 200
    assert "3 notations lancées en arrière-plan" in response.content.decode()
    nouveaux = Score.objects.exclude(pk__in=avant)
    attendus = {selection[k].pk for k in ("a4", "sans1", "sans2")}
    assert set(nouveaux.values_list("candidature_id", flat=True)) == attendus
    assert {s.statut for s in nouveaux} == {S.EN_ATTENTE}
    lot_ids = {s.lot_id for s in nouveaux}
    assert len(lot_ids) == 1 and None not in lot_ids
    lot_id = str(lot_ids.pop())
    # Entrées ``lot`` (lancement puis fin, convention KAN-15) et une ``create`` par notation.
    lots = journal(AuditAction.LOT, lot_id=lot_id)
    assert [e.metadata["etape"] for e in lots] == ["lance", "termine"]
    lance = lots[0].metadata
    assert lance["operation"] == "noter_grille" and lance["nb_concernees"] == 3
    assert lance["nb_appels_ia_prevus"] == 3 and lance["non_concernees"] == {
        "non_notable": 1,
        "note_a_jour": 1,
    }
    creates = journal(AuditAction.CREATE, operation="score_grille", lot_id=lot_id)
    assert sorted(e.metadata["candidature_id"] for e in creates) == sorted(attendus)
    # Humain dans la boucle : aucune décision, aucun statut modifié.
    assert Decision.objects.count() == nb_decisions
    assert VerificationEligibilite.objects.count() == nb_verifs
    assert dict(Candidature.objects.filter(pk__in=ids).values_list("pk", "statut")) == statuts
    # Lot rejoué : refusé, rien de plus.
    assert executer(client, p1, html).status_code == 409
    assert Score.objects.exclude(pk__in=avant).count() == 3


def test_ca49_mode_filtre_lien_sans_note_a_jour(selection, direction_user, p1):
    client = logged(direction_user)
    liste_html = client.get(url_liste(p1)).content.decode()
    form = re.search(r"<form[^>]*data-lot-noter-sans-note>(.*?)</form>", liste_html, re.S).group(1)
    assert 'name="lot_etat_note" value="sans_note"' in form
    assert 'name="lot_etat_note" value="perimee"' in form
    data = {"action": "noter_grille", "mode": "filtre", "lot_etat_note": ["sans_note", "perimee"]}
    html = client.post(url_recap(p1), data, **HX).content.decode()
    # A1 (à jour) n'est pas sélectionnée ; A2 (sans note, non notable) est non concernée.
    assert "4 candidatures sélectionnées" in html and "3 candidatures concernées" in html
    assert "État de la note : Sans note, Périmée" in html


def test_ca49_notes_corrigees_avertissement(ia, p1, g1, a1, direction_user, noter):
    s = noter(a1, direction_user)
    corriger(s, "k3", direction_user, note="15")
    perimer(a1)
    client = logged(direction_user)
    html = recap(client, p1, [a1.pk]).content.decode()
    assert 'data-lot-avertissement="notes_corrigees"' in html
    # Sans choix : réaffiché, rien n'est créé.
    response = executer(client, p1, html)
    assert response.status_code == 400 and Score.objects.count() == 1
    # Exclu : rien n'est créé ; inclus (relance confirmée) : une notation.
    html = recap(client, p1, [a1.pk]).content.decode()
    executer(client, p1, html, choix_notes_corrigees="exclure")
    assert Score.objects.count() == 1
    html = recap(client, p1, [a1.pk]).content.decode()
    executer(client, p1, html, choix_notes_corrigees="inclure")
    assert Score.objects.filter(statut=S.EN_ATTENTE).count() == 1
    # La correction reste dans l'historique de l'ancien score.
    assert CorrectionNote.objects.filter(score_critere__score=s).count() == 1


def test_ca49_note_devenue_a_jour_non_relancee(selection, direction_user, p1, noter):
    """Une candidature notée entre le récapitulatif et l'exécution n'est pas relancée."""
    client = logged(direction_user)
    sans1 = selection["sans1"]
    html = recap(client, p1, [sans1.pk]).content.decode()
    noter(sans1, direction_user)
    avant = Score.objects.count()
    response = executer(client, p1, html)
    assert "Modifiée entre-temps" in response.content.decode()
    assert Score.objects.count() == avant


def test_ca49_ia_non_configuree(selection, direction_user, p1, settings):
    settings.ANTHROPIC_API_KEY = ""
    client = logged(direction_user)
    avant = Score.objects.count()
    response = recap(client, p1, [selection["sans1"].pk])
    assert response.status_code == 503
    assert "Notation IA indisponible : service non configuré." in response.content.decode()
    assert Score.objects.count() == avant
    html = client.get(url_liste(p1)).content.decode()
    assert re.search(r'<option value="noter_grille" disabled', html)


def test_ca49_concours_termine(selection, direction_user, p1, cs1):
    client = logged(direction_user)
    html = recap(client, p1, [selection["sans1"].pk]).content.decode()
    cs1.statut = cs1.Statut.TERMINE
    cs1.save()
    avant = Score.objects.count()
    response = executer(client, p1, html)
    assert response.status_code == 400 and Score.objects.count() == avant


# --------------------------------------------------------------------------------------
# CA50 — Plafond GRILLE_LOT_MAX
# --------------------------------------------------------------------------------------


def test_ca50_plafond_au_recapitulatif(selection, direction_user, p1, settings):
    settings.GRILLE_LOT_MAX = 2
    client = logged(direction_user)
    avant = Score.objects.count()
    response = recap(client, p1, [c.pk for c in selection.values()])
    html = response.content.decode()
    assert response.status_code == 400 and "Affinez les filtres" in html
    assert "data-lot-execution" not in html
    assert Score.objects.count() == avant


def test_ca50_plafond_a_l_execution(selection, direction_user, p1, settings):
    client = logged(direction_user)
    html = recap(client, p1, [c.pk for c in selection.values()]).content.decode()
    settings.GRILLE_LOT_MAX = 2
    avant = Score.objects.count()
    response = executer(client, p1, html)
    assert response.status_code == 400 and "Affinez les filtres" in response.content.decode()
    assert Score.objects.count() == avant
    assert not journal(AuditAction.LOT, operation="noter_grille").exists()


# --------------------------------------------------------------------------------------
# CA51 — Export Excel
# --------------------------------------------------------------------------------------


def _feuille(client, poste, params=None):
    response = client.get(url_export(poste), params or {})
    assert response.status_code == 200
    ws = load_workbook(io.BytesIO(response.content)).worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    return rows[0], {r[0]: dict(zip(rows[0], r, strict=True)) for r in rows[1:]}


def test_ca51_export_excel(ia, p1, g1, a1, direction_user, noter):
    s = noter(a1, direction_user)
    corriger(s, "k3", direction_user, note="15")  # CA25
    ecartee = candidature(p1)
    Score.objects.create(candidature=ecartee, grille=g1, statut=S.ECARTEE, origine="ia")
    client = logged(direction_user)
    entetes, lignes_ = _feuille(client, p1)
    titres = [str(t) for t in entetes]
    i = titres.index("Anomalies non résolues")
    note_retenue = titres[i + 1]
    assert note_retenue.startswith("Note retenue (/100)") and AIDE in note_retenue
    assert titres[i + 2 : i + 11] == [
        "Note IA (/100)",
        "Couverture (%)",
        "Notes corrigées",
        "État de la note",
        "Grille (version)",
        "Adéquation du diplôme au poste (/20)",
        "Expérience en projets d'infrastructure hydraulique (/20)",
        "Maîtrise des outils SIG (/20)",
        "Certifications professionnelles (/20)",
    ]
    ligne = lignes_[a1.pk]
    assert ligne[note_retenue] == pytest.approx(83.3)
    assert ligne["Note IA (/100)"] == pytest.approx(77.8)
    assert ligne["Couverture (%)"] == 90 and ligne["Notes corrigées"] == 1
    assert ligne["État de la note"] == "À jour" and ligne["Grille (version)"] == 1
    assert [ligne[t] for t in titres[i + 7 : i + 11]] == [20, 15, 15, "Non évaluable"]
    vide = lignes_[ecartee.pk]
    assert all(vide[t] is None for t in [note_retenue, *titres[i + 2 : i + 5]])
    assert all(vide[t] is None for t in titres[i + 7 : i + 11])
    assert vide["État de la note"] == "Sans note"
    # Ni justification ni citation exportée (minimisation).
    cellules = {str(v) for r in lignes_.values() for v in r.values() if v is not None}
    for texte in (C_K1, C_K2, "Élément du dossier.", "Aucune certification attestée."):
        assert not any(texte in v for v in cellules), texte
    # Export journalisé avec le filtre d'état de la note.
    _feuille(client, p1, {"etat_note": "a_jour"})
    entree = journal(AuditAction.EXPORT).last()
    assert entree.metadata["filtres"]["etats_note"] == ["a_jour"]
    assert entree.metadata["nb_lignes"] == 1


def test_ca51_version_non_active_et_poste_sans_grille(ia, p1, g1, a1, direction_user, noter, cs1):
    from apps.evaluation import grilles as service
    from apps.recruitment.models import PosteConcours

    noter(a1, direction_user)
    g2, _ = service.nouvelle_version(p1, direction_user, source="grille")
    service.activer(g2.pk, direction_user, revision=g2.revision, confirmer=True)
    client = logged(direction_user)
    entetes, lignes_ = _feuille(client, p1)
    titres = [str(t) for t in entetes]
    ligne = lignes_[a1.pk]
    i = titres.index("Grille (version)")
    assert ligne["État de la note"] == "Périmée" and ligne["Grille (version)"] == 1
    assert ligne["Note IA (/100)"] == pytest.approx(77.8)
    assert all(ligne[t] is None for t in titres[i + 1 :])
    p2 = PosteConcours.objects.create(concours=cs1, intitule="Technicien SIG", reference="P2")
    entetes2, _l = _feuille(client, p2)
    assert str(entetes2[-1]) == "Grille (version)"


def test_ca51_export_concours_requetes_constantes(ia, p1, g1, direction_user):
    client = logged(direction_user)
    url = reverse("exports:concours_xlsx", args=[p1.concours_id])

    def compter() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(url).status_code == 200
        return len(ctx.captured_queries)

    _peupler(p1, g1, direction_user, 3)
    compter()  # mise en cache des types de contenu (journal d'audit)
    petit = compter()
    _peupler(p1, g1, direction_user, 30)
    assert compter() == petit


# --------------------------------------------------------------------------------------
# CA52 — Arabe et RTL
# --------------------------------------------------------------------------------------

GABARITS_LOT3 = [
    BASE_DIR / "templates" / "evaluation" / "_note_liste.html",
    BASE_DIR / "templates" / "recruitment" / "_candidatures_resultats.html",
    BASE_DIR / "templates" / "recruitment" / "_candidatures_filtres.html",
    BASE_DIR / "templates" / "recruitment" / "_lot_barre.html",
    BASE_DIR / "templates" / "recruitment" / "_lot_recapitulatif.html",
    BASE_DIR / "templates" / "recruitment" / "_lot_rapport.html",
]


def test_ca52_liste_et_fiche_en_arabe_rtl(ref, direction_user, p1):
    client = logged(direction_user)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
    html = client.get(url_liste(p1), HTTP_ACCEPT_LANGUAGE="ar").content.decode()
    assert 'dir="rtl"' in html and 'data-col="note"' in html
    assert 'dir="rtl"' in fiche(client, ref["a1"])


def test_ca52_gabarits_sans_classe_directionnelle():
    interdit = re.compile(r"(?<![\w-])(?:ml|mr|pl|pr|left|right)-\S+|text-(?:left|right)\b")
    for path in GABARITS_LOT3:
        classes = " ".join(re.findall(r'class="([^"]*)"', path.read_text()))
        assert not interdit.search(classes), (path, interdit.search(classes))


def test_ca52_libelles_dans_le_catalogue_arabe():
    po = (BASE_DIR / "locale" / "ar" / "LC_MESSAGES" / "django.po").read_text()
    for libelle in (
        "État de la note",
        "Sans note",
        "À jour",
        "Périmée",
        "Corrigée",
        "Noter sur la grille (IA)",
        "Noter les candidatures sans note à jour",
        "Note à jour",
        "Notation en cours",
        "Note retenue (/100)",
        "Note IA (/100)",
        "Couverture (%)",
        "Grille (version)",
        "Appels IA prévus",
        "corrigée",
        "périmée",
    ):
        assert f'msgid "{libelle}"' in po, libelle


# --------------------------------------------------------------------------------------
# CA53 — Aucun appel réseau
# --------------------------------------------------------------------------------------


def test_ca53_lot_execute_avec_transport_simule(
    selection, direction_user, p1, ia, django_capture_on_commit_callbacks
):
    client = logged(direction_user)
    html = recap(client, p1, [selection["sans1"].pk, selection["a4"].pk]).content.decode()
    appels = len(ia.calls)
    with django_capture_on_commit_callbacks(execute=True):
        executer(client, p1, html)
    assert len(ia.calls) == appels + 2
    nouveaux = Score.objects.filter(lot_id__isnull=False)
    assert {s.statut for s in nouveaux} == {S.TERMINEE}


def test_ca53_transport_reel_fait_echouer_le_test():
    import ai.client

    with pytest.raises(AssertionError, match="Appel réseau"):
        ai.client.anthropic_transport("m", "s", "u", None)


# --------------------------------------------------------------------------------------
# Permissions
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.CONSULTANT, Role.CLIENT])
def test_permissions_roles_vague_2(selection, p1, role):
    user = make_user(f"{role}@example.com", role)
    client = logged(user)
    avant = Score.objects.count()
    response = recap(client, p1, [selection["sans1"].pk])
    assert response.status_code == 403
    assert (
        client.post(url_executer(p1), {"jeton": "x", "action": "noter_grille"}).status_code == 403
    )
    assert client.get(url_export(p1)).status_code == 403
    assert client.get(url_liste(p1)).status_code == 403
    assert Score.objects.count() == avant
    assert journal(AuditAction.ACCESS_DENIED).count() >= 3


def test_permissions_non_connecte_et_methodes(selection, p1, client, direction_user):
    response = recap(client, p1, [selection["sans1"].pk])
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]
    assert Score.objects.filter(lot_id__isnull=False).count() == 0
    connecte = logged(direction_user)
    assert connecte.get(url_recap(p1)).status_code == 405
    assert connecte.get(url_executer(p1)).status_code == 405


@pytest.mark.parametrize("fixture_user", ["admin_user", "direction_user"])
def test_permissions_admin_et_direction(selection, p1, request, fixture_user):
    client = logged(request.getfixturevalue(fixture_user))
    html = recap(client, p1, [selection["sans1"].pk]).content.decode()
    assert executer(client, p1, html).status_code == 200
    assert Score.objects.filter(lot_id__isnull=False).count() == 1


def test_jeton_d_un_autre_utilisateur_refuse(selection, p1, direction_user, admin_user):
    html = recap(logged(direction_user), p1, [selection["sans1"].pk]).content.decode()
    response = executer(logged(admin_user), p1, html)
    assert response.status_code == 400
    assert Score.objects.filter(lot_id__isnull=False).count() == 0


# --------------------------------------------------------------------------------------
# Fonctions du module (réutilisation du lot 2)
# --------------------------------------------------------------------------------------


def test_peremption_identique_a_la_fiche(ref, direction_user):
    """La péremption groupée réutilise ``notation.motifs_peremption`` : même verdict que la
    fiche pour chaque candidature."""
    from apps.evaluation import notation_presenters

    ids = [ref[k].pk for k in ("a1", "a4")]
    perimees = liste.ids_perimees(ids)
    for k in ("a1", "a4"):
        c = Candidature.objects.select_related("poste_concours__concours").get(pk=ref[k].pk)
        ctx = notation_presenters.fiche_context(c)
        assert bool(ctx["ng_perimee"]) == (c.pk in perimees)
    assert perimees == {ref["a4"].pk}


# --------------------------------------------------------------------------------------
# Relecture conformité du lot 3
# --------------------------------------------------------------------------------------


def test_export_entete_de_critere_neutralise(ia, p1, g1, a1, direction_user, noter):
    """Un libellé de critère commençant par « = » n'est jamais une formule dans l'export."""
    from apps.evaluation.models import Critere

    Critere.objects.filter(grille=g1, code="k1").update(libelle="=1+1")
    noter(a1, direction_user)
    entetes, _l = _feuille(logged(direction_user), p1)
    titres = [str(t) for t in entetes]
    assert "'=1+1 (/20)" in titres
    assert not any(t.startswith(("=", "+", "-", "@")) for t in titres)


def test_export_notes_des_seules_candidatures_exportees(ref, direction_user, p1, monkeypatch):
    vus = []
    origine = liste.notes_export

    def espion(ids):
        ids = list(ids)
        vus.append(set(ids))
        return origine(ids)

    monkeypatch.setattr(liste, "notes_export", espion)
    _entetes, lignes_ = _feuille(logged(direction_user), p1, {"etat_note": "perimee"})
    assert set(lignes_) == {ref["a4"].pk}
    assert vus == [{ref["a4"].pk}]


def test_peremption_groupee_requetes_constantes(p1, g1, direction_user):
    _peupler(p1, g1, direction_user, 3)
    ids = list(Candidature.objects.values_list("pk", flat=True))

    def compter(ids) -> int:
        with CaptureQueriesContext(connection) as ctx:
            liste.ids_perimees(ids)
        return len(ctx.captured_queries)

    petit = compter(ids)
    _peupler(p1, g1, direction_user, 60)
    tous = list(Candidature.objects.values_list("pk", flat=True))
    assert compter(tous) == petit
    assert liste.ids_perimees(tous) == set(tous)  # empreinte « x » : toutes périmées


def test_aide_du_filtre_sans_note_inclut_en_cours(ref, direction_user, p1):
    html = logged(direction_user).get(url_liste(p1)).content.decode()
    assert "« Sans note » inclut les candidatures dont la notation est en cours" in html


def test_lot_au_dela_du_seuil_synchrone_en_tache(selection, direction_user, p1, settings):
    """Même schéma que la relance d'éligibilité : lancement journalisé dans la requête,
    notations et fin dans la tâche Celery (exécutée immédiatement en test)."""
    settings.LOT_ELIGIBILITE_SYNC_MAX = 1
    client = logged(direction_user)
    html = recap(client, p1, [c.pk for c in selection.values()]).content.decode()
    response = executer(client, p1, html)
    assert response.status_code == 200
    assert "Notation lancée en arrière-plan pour 3 candidatures" in response.content.decode()
    nouveaux = Score.objects.filter(lot_id__isnull=False)
    assert nouveaux.count() == 3 and {s.statut for s in nouveaux} == {S.EN_ATTENTE}
    lot_id = str(nouveaux.first().lot_id)
    etapes = [e.metadata["etape"] for e in journal(AuditAction.LOT, lot_id=lot_id)]
    assert etapes == ["lance", "termine"]


def test_tache_de_lot_idempotente_et_utilisateur_revérifie(selection, direction_user, p1):
    from apps.evaluation import lots

    client = logged(direction_user)
    html = recap(client, p1, [selection["sans1"].pk, selection["sans2"].pk]).content.decode()
    payload = lots.lire_jeton(jeton(html), user=direction_user, poste=p1)
    meta = lots.meta_lot(payload, exclues=[], a_traiter=payload["c"])
    lots.journaliser_lancement(p1, direction_user, None, meta)
    args = {
        "lot_id": payload["lot"],
        "user_id": direction_user.pk,
        "poste_id": p1.pk,
        "items": payload["c"],
        "inclus": [],
        "exclues": [],
        "meta": meta,
        "ip": None,
        "user_agent": "",
    }
    premier = lots.noter_en_tache(**args)
    second = lots.noter_en_tache(**args)  # tâche relivrée
    assert len(premier.succes) == 2 and len(second.succes) == 2
    assert Score.objects.filter(lot_id=payload["lot"]).count() == 2
    assert journal(AuditAction.LOT, lot_id=payload["lot"], etape="termine").count() == 1
    assert journal(AuditAction.CREATE, lot_id=payload["lot"]).count() == 2


def test_tache_de_lot_utilisateur_desactive(selection, direction_user, p1):
    from apps.evaluation import lots

    client = logged(direction_user)
    html = recap(client, p1, [selection["sans1"].pk]).content.decode()
    payload = lots.lire_jeton(jeton(html), user=direction_user, poste=p1)
    meta = lots.meta_lot(payload, exclues=[], a_traiter=payload["c"])
    direction_user.is_active = False
    direction_user.save()
    rapport = lots.noter_en_tache(
        lot_id=payload["lot"],
        user_id=direction_user.pk,
        poste_id=p1.pk,
        items=payload["c"],
        inclus=[],
        exclues=[],
        meta=meta,
        ip=None,
        user_agent="",
    )
    assert rapport.nb_echecs == 1 and not Score.objects.filter(lot_id=payload["lot"]).exists()
    fin = journal(AuditAction.LOT, lot_id=payload["lot"], etape="termine").get()
    assert fin.metadata["cause"] == "utilisateur_non_autorise"


def test_lot_file_indisponible(selection, direction_user, p1, settings, monkeypatch):
    from apps.evaluation import tasks

    def panne(**kwargs):
        raise ConnectionError("broker")

    settings.LOT_ELIGIBILITE_SYNC_MAX = 0
    monkeypatch.setattr(tasks.noter_grille_lot, "delay", panne)
    client = logged(direction_user)
    html = recap(client, p1, [selection["sans1"].pk]).content.decode()
    response = executer(client, p1, html)
    assert response.status_code == 503
    assert not Score.objects.filter(lot_id__isnull=False).exists()

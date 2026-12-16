"""Tests d'acceptation de KAN-33 — Liste des candidatures en cartes sur mobile.

Spécification : ``docs/specs/KAN-33-cartes-mobile.md``. La carte est le même ``<tr>`` que la
ligne du tableau, mis en forme par CSS sous ``md`` : on vérifie ici le balisage (libellés
traduits, une seule case et un seul lien par candidature, minimisation), le fragment HTMX, les
permissions et la présence des règles CSS. Données fictives uniquement ; aucun appel IA.
"""

import re
from datetime import date
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from apps.accounts.models import Role
from apps.recruitment.models import (
    Candidature,
    DetailsSpontanee,
    OffreEmploi,
    Organisation,
)

from .conftest import make_user
from .test_poste_candidatures import (
    HX,
    IDENTITES,
    ORDRE_DEFAUT,
    at,
    col,
    get,
    new_candidat,
    parse,
    ref,  # noqa: F401  (fixture du jeu de référence KAN-10)
    rows,
)

pytestmark = pytest.mark.django_db

BASE_DIR = Path(settings.BASE_DIR)
GABARITS = (
    BASE_DIR / "templates" / "recruitment" / "_candidatures_resultats.html",
    BASE_DIR / "templates" / "recruitment" / "_spontanees_resultats.html",
)
CSS_SOURCE = BASE_DIR / "frontend" / "app.css"
CSS_COMPILE = BASE_DIR / "static" / "css" / "app.css"
INTERDITS = re.compile(r'class="[^"]*\b(ml-|mr-|pl-|pr-|left-|right-|text-left|text-right)')

LIBELLES_POSTE = {
    "date": "Date de candidature",
    "statut": "Statut",
    "verdict": "Verdict d’éligibilité",
    "anomalies": "Anomalies",
    # Note sur grille (KAN-47, lot 3, règle 46).
    "note": "Note",
}


def cartes_wrap(root):
    wraps = root.find_all(lambda n: "table-cartes" in n.attrs.get("class", "").split())
    assert len(wraps) == 1
    return wraps[0]


def by_key(jeu, root):
    ids = {v: k for k, v in jeu["ids"].items()}
    return {ids[int(r.attrs["data-candidature-id"])]: r for r in rows(root)}


# --------------------------------------------------------------------------------------
# Liste d'un poste de concours
# --------------------------------------------------------------------------------------


def test_ca1_cartes_et_libelles_traduits(client, direction_user, ref):  # noqa: F811 (fixture importée)
    """CA1 — Conteneur .table-cartes ; chaque ligne est dedans et ses cellules de données
    portent un data-label ; l'en-tête porte la barre « Trier par »."""
    root = parse(get(client, direction_user, ref))
    wrap = cartes_wrap(root)
    lignes = rows(root)
    assert len(lignes) == 6
    assert all(r in list(wrap.iter()) for r in lignes)
    for ligne in lignes:
        for nom_col, libelle in LIBELLES_POSTE.items():
            assert col(ligne, nom_col).attrs.get("data-label") == libelle
        assert "data-label" not in col(ligne, "candidat").attrs
    en_tete = wrap.find_all(lambda n: n.tag == "tr" and "data-libelle-tri" in n.attrs)
    assert len(en_tete) == 1 and en_tete[0].attrs["data-libelle-tri"] == "Trier par :"
    tris = en_tete[0].find_all(lambda n: n.tag == "a" and "data-tri" in n.attrs)
    assert [a.attrs["data-tri"] for a in tris] == [
        "candidat",
        "date",
        "statut",
        "verdict",
        "anomalies",
        "note",
    ]


def test_ca2_un_seul_lien_vers_la_fiche_et_carte_non_lien(client, direction_user, ref):  # noqa: F811 (fixture importée)
    """CA2 — La cellule du nom contient un seul lien (la fiche) ; la carte n'est pas un lien."""
    root = parse(get(client, direction_user, ref))
    for key, ligne in by_key(ref, root).items():
        liens = ligne.find_all(lambda n: n.tag == "a")
        assert len(liens) == 1, key
        assert liens[0].attrs["href"] == reverse(
            "recruitment:candidature_detail", args=[ref["ids"][key]]
        )
        assert liens[0] in list(col(ligne, "candidat").iter())
        parent = ligne.parent
        while parent is not None:
            assert parent.tag != "a"
            parent = parent.parent


def test_ca3_une_seule_case_de_selection_par_candidature(client, direction_user, ref):  # noqa: F811 (fixture importée)
    """CA3 — Actions en lot actives : une case ``ids`` (formulaire ``lot``) par carte, et pas
    plus dans la page (aucun double envoi)."""
    response = get(client, direction_user, ref)
    root = parse(response)
    cases = root.find_all(lambda n: n.tag == "input" and n.attrs.get("name") == "ids")
    assert len(cases) == 6
    assert all(c.attrs.get("form") == "lot" for c in cases)
    tout = root.find_all(lambda n: "data-lot-tout-label" in n.attrs)
    assert len(tout) == 1 and tout[0].attrs.get("data-libelle-carte") == "Tout sélectionner"
    assert "hidden" in tout[0].attrs  # affiché par lot.js seulement (amélioration progressive)
    for key, ligne in by_key(ref, root).items():
        dans_ligne = ligne.find_all(lambda n: n.tag == "input" and n.attrs.get("name") == "ids")
        assert [c.attrs["value"] for c in dans_ligne] == [str(ref["ids"][key])]
        nom, prenom, *_ = IDENTITES[key]
        assert dans_ligne[0].attrs["aria-label"] == f"Sélectionner {nom.upper()} {prenom}"


def test_ca4_anomalies_vides_et_liseré_a_verifier(client, direction_user, ref):  # noqa: F811 (fixture importée)
    """CA4 — Sans anomalie, la cellule ne contient que « Aucune anomalie » en vrai texte
    (sr-only dans le tableau, visible en carte) ; les verdicts « à vérifier » portent
    data-a-verifier sur la carte, et seulement eux."""
    html = get(client, direction_user, ref).content.decode()
    root = parse(html)
    lignes = by_key(ref, root)
    for key in ("youssef", "karim", "nora"):
        cellule = col(lignes[key], "anomalies")
        assert "data-vide" not in cellule.attrs
        enfants = [n for n in cellule.children]
        assert len(enfants) == 1, key
        assert enfants[0].tag == "span"
        assert enfants[0].attrs["class"].split() == ["sr-only", "visible-en-carte"]
        assert cellule.text() == "Aucune anomalie"
    for key in ("sara", "imane", "omar"):
        assert "Aucune anomalie" not in col(lignes[key], "anomalies").text()
    assert col(lignes["omar"], "anomalies").text().startswith("2")
    a_verifier = {k for k, r in lignes.items() if "data-a-verifier" in r.attrs}
    assert a_verifier == {"sara", "omar"}


def test_ca5_memes_valeurs_que_le_tableau_et_minimisation(client, direction_user, ref):  # noqa: F811 (fixture importée)
    """CA5 — Valeurs identiques à KAN-10 ; aucune donnée sensible ni dans la page ni dans le
    fragment HTMX."""
    attendu = {
        "sara": ("EL AMRANI Sara", "01/02/2026 09:00", "À vérifier", "À vérifier"),
        "nora": ("ZIANI Nora", "05/02/2026 13:00", "Reçue", "Non évaluée"),
        "karim": ("ALAOUI Karim", "04/02/2026 12:00", "Convoquée", "Éligible"),
    }
    root = parse(get(client, direction_user, ref))
    lignes = by_key(ref, root)
    for key, (nom, quand, statut, verdict) in attendu.items():
        assert col(lignes[key], "candidat").text() == nom
        assert col(lignes[key], "date").text() == quand
        assert col(lignes[key], "statut").text() == statut
        assert col(lignes[key], "verdict").text() == verdict

    for extra in ({}, HX):
        body = get(client, direction_user, ref, **extra).content.decode().lower()
        for cand in ref["candidats"].values():
            cand.refresh_from_db()
            for valeur in (
                cand.cin,
                cand.email,
                cand.telephone,
                cand.ville,
                cand.region,
                cand.date_naissance.strftime("%d/%m/%Y"),
                cand.date_naissance.isoformat(),
            ):
                assert valeur.lower() not in body, valeur


def test_ca6_fragment_htmx_identique_et_cibles_inchangees(client, direction_user, ref):  # noqa: F811 (fixture importée)
    """CA6 — Le fragment contient les mêmes cartes (sans <html>) ; la page garde sa cible
    #resultats, le formulaire filtres et le rafraîchissement après lot."""
    page = get(client, direction_user, ref).content.decode()
    fragment = get(client, direction_user, ref, **HX).content.decode()
    assert "<html" not in fragment
    assert 'id="resultats"' not in fragment
    racine_page, racine_fragment = parse(page), parse(fragment)
    assert [r.attrs["data-candidature-id"] for r in rows(racine_page)] == [
        r.attrs["data-candidature-id"] for r in rows(racine_fragment)
    ]
    cartes_wrap(racine_fragment)
    assert re.search(r'<div id="resultats"[^>]*hx-target="#resultats"', page)
    assert 'hx-trigger="lot-execute from:body"' in page
    assert 'id="filtres"' in page
    assert 'name="tri"' in fragment and 'form="filtres"' in fragment


def test_ca6_tri_conserve_sur_mobile(client, direction_user, ref):  # noqa: F811 (fixture importée)
    """CA6 / règle 6 — Le tri par nom fonctionne toujours et l'en-tête actif garde aria-sort."""
    root = parse(get(client, direction_user, ref, {"tri": "-candidat"}))
    actifs = root.find_all(lambda n: n.tag == "th" and "aria-sort" in n.attrs)
    assert len(actifs) == 1 and actifs[0].attrs["aria-sort"] == "descending"
    noms = [col(r, "candidat").text() for r in rows(root)]
    # Tri insensible aux accents (KAN-10) : « ÉTTAHIRI » se range avec les « E ».
    assert len(noms) == len(ORDRE_DEFAUT)
    assert noms[0] == "ZIANI Nora" and noms[-1] == "ALAOUI Karim"


# --------------------------------------------------------------------------------------
# Page d'une offre d'emploi et candidatures spontanées
# --------------------------------------------------------------------------------------


@pytest.fixture
def offre():
    org = Organisation.objects.create(nom="Société fictive K33", type=Organisation.Type.PRIVE)
    offre = OffreEmploi.objects.create(organisation=org, intitule="Comptable fictif K33")
    for i in range(2):
        Candidature.objects.create(
            candidat=new_candidat(nom=f"Offrefictif{i}", prenom="Lina", cin=f"QK33{i:04d}"),
            offre=offre,
            date_candidature=at(2026, 11, 2 + i),
            statut=Candidature.Statut.RECUE,
        )
    return offre


def test_ca7_page_offre_en_cartes_sans_case(client, direction_user, offre):
    """CA7 — Page d'une offre : même mise en carte, libellé « Adéquation », pas de case."""
    client.force_login(direction_user)
    for extra in ({}, HX):
        response = client.get(reverse("recruitment:offre_detail", args=[offre.pk]), **extra)
        assert response.status_code == 200
        root = parse(response)
        cartes_wrap(root)
        lignes = rows(root)
        assert len(lignes) == 2
        for ligne in lignes:
            assert col(ligne, "adequation").attrs.get("data-label") == "Adéquation"
            assert col(ligne, "verdict").attrs.get("data-label") == "Verdict d’éligibilité"
            assert not ligne.find_all(lambda n: n.tag == "input")
        assert "QK33" not in response.content.decode()


@pytest.fixture
def spontanees():
    out = []
    for i in range(2):
        cand = new_candidat(
            nom=f"Spontanefictif{i}",
            prenom="Rim",
            cin=f"QS33{i:04d}",
            date_naissance=date(1992, 3, 4 + i),
            ville="Villefictivek33",
        )
        c = Candidature.objects.create(
            candidat=cand,
            type=Candidature.Type.SPONTANEE,
            date_candidature=at(2026, 11, 3 + i),
            statut=Candidature.Statut.RECUE,
        )
        DetailsSpontanee.objects.create(candidature=c, secteur_actuel="Secteur fictif")
        out.append(c)
    return out


def test_ca8_spontanees_en_cartes(client, direction_user, spontanees):
    """CA8 — Liste des spontanées en cartes : chaque cellule de données a un data-label, les
    en-têtes non triables portent data-sans-tri, « Aucune anomalie » reste dans le DOM."""
    client.force_login(direction_user)
    url = reverse("recruitment:spontanees_liste")
    for extra in ({}, HX):
        response = client.get(url, **extra)
        assert response.status_code == 200
        body = response.content.decode()
        root = parse(body)
        cartes_wrap(root)
        lignes = rows(root)
        assert len(lignes) == 2
        for ligne in lignes:
            for td in [n for n in ligne.children if n.tag == "td"]:
                if td.attrs.get("data-col") != "candidat":
                    assert td.attrs.get("data-label"), td.attrs
            assert col(ligne, "anomalies").text() == "Aucune anomalie"
        sans_tri = root.find_all(lambda n: n.tag == "th" and "data-sans-tri" in n.attrs)
        assert [th.text() for th in sans_tri] == ["Secteur actuel", "Pays de recherche", "Pièces"]
        for valeur in ("QS33", "Villefictivek33", "04/03/1992", "1992-03-04"):
            assert valeur not in body


# --------------------------------------------------------------------------------------
# Sémantique de tableau explicite (rôles ARIA)
# --------------------------------------------------------------------------------------

ROLES_ATTENDUS = {
    "table": "table",
    "thead": "rowgroup",
    "tbody": "rowgroup",
    "tr": "row",
    "th": "columnheader",
    "td": "cell",
}


def controle_roles(root):
    wrap = cartes_wrap(root)
    elements = wrap.find_all(lambda n: n.tag in ROLES_ATTENDUS)
    assert {n.tag for n in elements} == set(ROLES_ATTENDUS)
    for n in elements:
        assert n.attrs.get("role") == ROLES_ATTENDUS[n.tag], (n.tag, n.attrs)
    return wrap


@pytest.mark.parametrize("htmx", [False, True], ids=["page", "htmx"])
def test_ca4bis_roles_aria_poste(client, direction_user, ref, htmx):  # noqa: F811 (fixture importée)
    """CA4 bis — Poste : rôles explicites sur tous les éléments du tableau, aria-sort conservé
    sur l'en-tête actif (role columnheader)."""
    root = parse(get(client, direction_user, ref, {"tri": "statut"}, **(HX if htmx else {})))
    wrap = controle_roles(root)
    actifs = wrap.find_all(lambda n: "aria-sort" in n.attrs)
    assert len(actifs) == 1 and actifs[0].attrs["role"] == "columnheader"
    assert len(wrap.find_all(lambda n: n.attrs.get("role") == "row")) == 1 + 6


def test_ca4bis_roles_aria_offre_et_spontanees(client, direction_user, offre, spontanees):
    """CA4 bis — Offre et spontanées : mêmes rôles explicites."""
    client.force_login(direction_user)
    for url in (
        reverse("recruitment:offre_detail", args=[offre.pk]),
        reverse("recruitment:spontanees_liste"),
    ):
        controle_roles(parse(client.get(url)))


# --------------------------------------------------------------------------------------
# Permissions, gabarits, CSS
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.CONSULTANT, Role.CLIENT])
@pytest.mark.parametrize("htmx", [False, True], ids=["page", "htmx"])
def test_ca9_permissions_inchangees(client, ref, role, htmx):  # noqa: F811 (fixture importée)
    """CA9 — Consultant et client : 403, aucune carte ; non connecté : redirection."""
    user = make_user(f"{role}-k33@example.com", role)
    response = get(client, user, ref, **(HX if htmx else {}))
    assert response.status_code == 403
    assert "table-cartes" not in response.content.decode()
    assert "AMRANI" not in response.content.decode()


def test_ca9_non_connecte_redirige(client, ref):  # noqa: F811 (fixture importée)
    target = reverse("recruitment:poste_candidatures", args=[ref["concours"].pk, ref["p1"].pk])
    response = client.get(target)
    assert response.status_code == 302
    assert "login" in response["Location"]


def test_ca10_gabarits_traduits_logiques_et_sans_inline():
    """CA10 — Libellés via translate, propriétés logiques, ni style ni gestionnaire en ligne."""
    for gabarit in GABARITS:
        texte = gabarit.read_text(encoding="utf-8")
        assert not INTERDITS.search(texte), gabarit.name
        assert "style=" not in texte and "<script" not in texte
        assert not re.search(r"\son[a-z]+=", texte)
        for valeur in re.findall(r'data-(?:label|libelle-tri|libelle-carte)="([^"]*)"', texte):
            assert valeur.startswith("{% translate "), (gabarit.name, valeur)


def test_ca11_regles_css_limitees_au_mobile():
    """CA11 — Règles .table-cartes uniquement sous md, présentes dans le CSS compilé."""
    source = CSS_SOURCE.read_text(encoding="utf-8")
    bloc = re.search(r"@media not all and \(min-width: 768px\) \{(.*?)\n\}", source, re.S)
    assert bloc and ".table-cartes" in bloc.group(1)
    hors_bloc = source.replace(bloc.group(0), "")
    assert ".table-cartes" not in hors_bloc

    compile_ = CSS_COMPILE.read_text(encoding="utf-8")
    assert "@media not all and (min-width:768px){.table-cartes{" in compile_
    assert "content:attr(data-label)" in compile_
    assert "content:attr(data-libelle-tri)" in compile_
    assert "data-vide" not in source and "data-vide" not in compile_
    # « Tout sélectionner » masqué tant que la case est cachée (lot.js retire hidden).
    assert ".table-cartes th.cellule-selection:not(:has(.lot-case:not([hidden])))" in source

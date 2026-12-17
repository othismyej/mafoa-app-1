"""Tests d'acceptation de KAN-30 et KAN-34 — préparation de l'interface arabe.

Spécification : ``docs/specs/KAN-30-34-preparation-arabe.md``.

- KAN-30 : aucun texte visible en dur dans les gabarits (texte, ``title``, ``aria-label``,
  ``placeholder``, ``alt``, ``value`` des boutons) ; tout passe par ``{% translate %}`` ou
  ``{% blocktranslate %}``. Analyse simple des fichiers, avec une liste d'exceptions
  documentée (noms de marque).
- KAN-34 : police Noto Sans Arabic auto-hébergée (woff2, OFL, sous-ensembles arabe et latin,
  ``font-display: swap``, aucune origine externe), en tête de pile quand ``lang="ar"`` ;
  valeurs mixtes (dates, heures, notes, identifiants) isolées du sens du paragraphe.

Données fictives uniquement ; aucun appel IA.
"""

import re
from datetime import datetime
from pathlib import Path

import pytest
from django.conf import settings
from django.template import Context, Template
from django.urls import reverse
from django.utils import timezone

from apps.recruitment.models import Candidature
from apps.recruitment.templatetags.bidi import FSI, LRI, PDI, isole, ltr

BASE_DIR = Path(settings.BASE_DIR)
GABARITS = BASE_DIR / "templates"
FONTS = BASE_DIR / "static" / "fonts"
CSS_SOURCE = BASE_DIR / "frontend" / "app.css"
CSS_COMPILE = BASE_DIR / "static" / "css" / "app.css"

# --------------------------------------------------------------------------------------
# KAN-30 : analyse des gabarits
# --------------------------------------------------------------------------------------

# Textes visibles autorisés en dur, et pourquoi. Toute nouvelle entrée doit être justifiée.
EXCEPTIONS = {
    # Noms de marque : ne se traduisent pas (charte, § 7).
    "Mafoa Management",
    "Mafoa AI",
    "AI",
}

_COMMENTAIRES = re.compile(
    r"\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}|\{#.*?#\}|<!--.*?-->", re.S
)
_BLOCKTRANSLATE = re.compile(
    r"\{%\s*blocktrans(?:late)?\b.*?\{%\s*endblocktrans(?:late)?\s*%\}", re.S
)
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.S | re.I)
_BALISE_DJANGO = re.compile(r"\{%.*?%\}|\{\{.*?\}\}", re.S)
_ATTRIBUTS = re.compile(
    r"""\s(title|aria-label|placeholder|alt|aria-description)\s*=\s*("[^"]*"|'[^']*')""", re.I
)
_BOUTON_VALUE = re.compile(
    r"""<input\b[^>]*\btype\s*=\s*["']?(?:submit|button|reset)\b[^>]*>""", re.I | re.S
)
_VALUE = re.compile(r"""\bvalue\s*=\s*("[^"]*"|'[^']*')""", re.I)
_BALISE_HTML = re.compile(r"<[^>]*>", re.S)
# Un texte « visible » contient au moins deux lettres consécutives (latin, accents compris).
_MOT = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿŒœ]{2,}")


def _texte_visible(valeur: str) -> str | None:
    """Texte résiduel une fois les balises Django retirées, ou None s'il n'y a pas de mot."""
    texte = " ".join(_BALISE_DJANGO.sub(" ", valeur).split())
    if not _MOT.search(texte):
        return None
    if texte.strip(" ·—-|") in EXCEPTIONS:
        return None
    # « · Mafoa AI » (titre de page) : séparateur + marque.
    if all(
        morceau.strip() in EXCEPTIONS or not _MOT.search(morceau) for morceau in texte.split("·")
    ):
        return None
    return texte


def textes_en_dur(source: str) -> list[str]:
    """Liste des textes visibles écrits en dur dans un gabarit HTML Django."""
    s = _COMMENTAIRES.sub(" ", source)
    s = _BLOCKTRANSLATE.sub(" ", s)
    s = _SCRIPT_STYLE.sub(" ", s)
    trouves: list[str] = []
    for m in _ATTRIBUTS.finditer(s):
        texte = _texte_visible(m.group(2)[1:-1])
        if texte:
            trouves.append(f"{m.group(1)}={texte!r}")
    for bouton in _BOUTON_VALUE.finditer(s):
        v = _VALUE.search(bouton.group(0))
        if v and (texte := _texte_visible(v.group(1)[1:-1])):
            trouves.append(f"value={texte!r}")
    sans_balises = _BALISE_HTML.sub("\n", _BALISE_DJANGO.sub(" ", s))
    for ligne in sans_balises.splitlines():
        texte = _texte_visible(ligne)
        if texte:
            trouves.append(repr(texte))
    return trouves


def tous_les_gabarits() -> list[Path]:
    return sorted(GABARITS.rglob("*.html"))


def test_analyse_detecte_un_texte_en_dur():
    """Garde-fou : l'analyse n'est pas vide de sens (elle repère les cas visés)."""
    source = (
        '{% load i18n %}<h2>Concours</h2><img alt="Logo du client">'
        '<a title="Ouvrir" aria-label="{% translate \'Ouvrir\' %}">x</a>'
        '<input placeholder="Rechercher"><input type="submit" value="Envoyer">'
    )
    assert textes_en_dur(source) == [
        "alt='Logo du client'",
        "title='Ouvrir'",
        "placeholder='Rechercher'",
        "value='Envoyer'",
        "'Concours'",
    ]


def test_analyse_ignore_traductions_commentaires_et_marque():
    source = (
        "{% load i18n %}{# Commentaire libre #}{% comment %}Bloc libre{% endcomment %}"
        "<!-- note --><p>{% translate 'Tableau de bord' %}</p>"
        "<p>{% blocktranslate with n=1 %}Bonjour {{ n }}{% endblocktranslate %}</p>"
        '<img alt="Mafoa Management"><span>AI</span><title>{{ t }} · Mafoa AI</title>'
        '<input type="hidden" name="action" value="enregistrer">'
        "<script>var x = 'texte';</script><p>{{ valeur }} — 12 / 100</p>"
    )
    assert textes_en_dur(source) == []


@pytest.mark.parametrize("gabarit", tous_les_gabarits(), ids=lambda p: str(p.relative_to(GABARITS)))
def test_aucun_texte_en_dur_dans_les_gabarits(gabarit):
    """CA KAN-30 : tout texte visible passe par {% translate %} / {% blocktranslate %}."""
    assert textes_en_dur(gabarit.read_text(encoding="utf-8")) == []


def test_tableau_de_bord_libelles_traduits():
    source = (GABARITS / "dashboard" / "index.html").read_text(encoding="utf-8")
    for libelle in ("Concours", "Offres d’emploi", "Aucun concours."):
        assert f'{{% translate "{libelle}" %}}' in source


def test_catalogue_arabe_a_jour_sans_traduction_automatique():
    """Les nouvelles chaînes sont dans le catalogue ; les msgstr restent au traducteur."""
    po = (BASE_DIR / "locale" / "ar" / "LC_MESSAGES" / "django.po").read_text(encoding="utf-8")
    for msgid in (
        'msgid "Activer mon compte"\nmsgstr ""',
        'msgid "Créer mon compte"\nmsgstr ""',
        'msgid "Accueil"\nmsgstr ""',
        'msgid "Réinitialiser la double authentification"\nmsgstr ""',
    ):
        assert msgid in po


# --------------------------------------------------------------------------------------
# KAN-34 : police arabe auto-hébergée
# --------------------------------------------------------------------------------------

POIDS = (400, 500, 600, 700)


def test_police_arabe_fichiers_locaux_et_licence_ofl():
    for sous_ensemble in ("arabic", "latin"):
        for poids in POIDS:
            f = FONTS / f"noto-sans-arabic-{sous_ensemble}-{poids}-normal.woff2"
            assert f.is_file(), f
            assert f.read_bytes()[:4] == b"wOF2"
    # Uniquement les sous-ensembles arabe et latin.
    autres = [
        p.name
        for p in FONTS.glob("noto-sans-arabic-*.woff2")
        if not re.fullmatch(r"noto-sans-arabic-(arabic|latin)-\d00-normal\.woff2", p.name)
    ]
    assert autres == []
    licence = (FONTS / "LICENSE-noto-sans-arabic.txt").read_text(encoding="utf-8")
    assert "SIL Open Font License, Version 1.1" in licence


def _font_faces_noto(css: str) -> list[str]:
    return [
        bloc for bloc in re.findall(r"@font-face\s*\{[^}]*\}", css) if "Noto Sans Arabic" in bloc
    ]


@pytest.mark.parametrize("chemin", [CSS_SOURCE, CSS_COMPILE], ids=["source", "compile"])
def test_police_arabe_font_face_locale_swap(chemin):
    css = chemin.read_text(encoding="utf-8")
    blocs = _font_faces_noto(css)
    assert len(blocs) == 8
    for bloc in blocs:
        assert re.search(r"font-display:\s*swap", bloc)
        assert re.search(r"unicode-range:", bloc)
        urls = re.findall(r"url\(([^)]*)\)", bloc)
        assert urls and all(u.strip("\"'").startswith("../fonts/noto-sans-arabic-") for u in urls)
    # Aucune origine externe (CSP font-src 'self').
    assert not re.search(r"url\(\s*[\"']?(https?:)?//", css)


def test_police_arabe_en_tete_de_pile_quand_lang_ar():
    css = CSS_COMPILE.read_text(encoding="utf-8")
    m = re.search(r"html:lang\(ar\)\{font-family:([^}]*)\}", css)
    assert m and m.group(1).startswith("Noto Sans Arabic,Roboto")
    titres = re.search(r"html:lang\(ar\) :is\(([^)]*)\)\{font-family:Noto Sans Arabic", css)
    assert titres
    for selecteur in ("h1", "[class~=font-display]", "[class~=font-sans]", "[class~=page-title]"):
        assert selecteur in titres.group(1)
    # Pile française inchangée : Roboto puis Poppins en premier.
    assert "font-family:Roboto,Noto Sans Arabic" in css
    assert "font-family:Poppins,Roboto,Noto Sans Arabic" in css


def test_csp_polices_self_uniquement():
    """La police arabe ne requiert aucune ouverture de la CSP (aucun CDN)."""
    assert settings.CONTENT_SECURITY_POLICY["DIRECTIVES"]["font-src"] == ["'self'"]


# --------------------------------------------------------------------------------------
# KAN-34 : ordre bidirectionnel des valeurs mixtes
# --------------------------------------------------------------------------------------


def test_filtre_ltr_isole_et_echappe():
    assert ltr("15/09/2026 22:25") == f"{LRI}15/09/2026 22:25{PDI}"
    assert ltr("<b>") == f"{LRI}&lt;b&gt;{PDI}"
    assert ltr("") == "" and ltr(None) is None
    assert isole("≥ 5,00 an(s)") == f"{FSI}≥ 5,00 an(s){PDI}"
    assert isole("a & b") == f"{FSI}a &amp; b{PDI}"
    assert isole("") == ""


def test_filtre_ltr_compatible_avec_default_et_blocktranslate():
    t = Template(
        "{% load i18n bidi %}"
        '{{ vide|date:"d/m/Y H:i"|ltr|default:"—" }}|'
        '{% blocktranslate with d=quand|date:"d/m/Y H:i"|ltr %}le {{ d }}{% endblocktranslate %}'
    )
    quand = datetime(2026, 9, 15, 22, 25)
    assert t.render(Context({"vide": None, "quand": quand})) == (f"—|le {LRI}15/09/2026 22:25{PDI}")


_DATE_AFFICHEE = re.compile(r"""\|date:(["'])(?P<fmt>[^"']*)\1(?P<suite>\|ltr)?""")


def test_toutes_les_dates_affichees_sont_isolees():
    """Toute date affichée (hors champs de saisie ISO et infobulles) passe par |ltr."""
    oublis = []
    for gabarit in tous_les_gabarits():
        source = _COMMENTAIRES.sub(" ", gabarit.read_text(encoding="utf-8"))
        for m in _DATE_AFFICHEE.finditer(source):
            if m.group("fmt") == "Y-m-d" or m.group("suite"):
                continue
            avant = source[max(0, m.start() - 160) : m.start()]
            if re.search(r'title="[^"]*$', avant):
                continue  # Infobulle (attribut) : pas de balisage possible ni nécessaire.
            oublis.append(f"{gabarit.relative_to(GABARITS)} : {m.group(0)}")
    assert oublis == []


@pytest.fixture
def candidature(synced):
    c = (
        Candidature.objects.filter(poste_concours__isnull=False)
        .select_related("candidat")
        .order_by("pk")
        .first()
    )
    c.date_candidature = timezone.make_aware(datetime(2026, 9, 15, 22, 25))
    c.save(update_fields=["date_candidature"])
    return c


def test_fiche_date_heure_isolee_en_francais(client, admin_user, candidature):
    client.force_login(admin_user)
    html = client.get(reverse("recruitment:candidature_detail", args=[candidature.pk])).content
    html = html.decode()
    assert '<html lang="fr" dir="ltr">' in html
    assert f"{LRI}15/09/2026 22:25{PDI}" in html
    # Le texte lu par l'utilisateur francophone est inchangé.
    assert "15/09/2026 22:25" in html.replace(LRI, "").replace(PDI, "")


def test_fiche_date_heure_isolee_en_arabe(client, admin_user, candidature):
    client.force_login(admin_user)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
    html = client.get(reverse("recruitment:candidature_detail", args=[candidature.pk])).content
    html = html.decode()
    assert '<html lang="ar" dir="rtl">' in html
    # Isolée de gauche à droite : jamais « 22:25 15/09/2026 ».
    assert f"{LRI}15/09/2026 22:25{PDI}" in html
    assert "22:25 15/09/2026" not in html


def test_fiche_identifiants_et_criteres_isoles(client, admin_user, candidature):
    from apps.evaluation.services import run_eligibility

    run_eligibility(candidature)
    client.force_login(admin_user)
    html = client.get(reverse("recruitment:candidature_detail", args=[candidature.pk])).content
    html = html.decode()
    cand = candidature.candidat
    if cand.email:
        assert f"{LRI}{cand.email}{PDI}" in html
    if cand.cin:
        assert f"{LRI}{cand.cin}{PDI}" in html
    # Attendu / constaté des critères : texte libre isolé (sens du premier caractère fort).
    assert re.search(rf"{FSI}[^{PDI}]*an\(s\)[^{PDI}]*{PDI}", html)


def test_compteurs_de_motif_isoles():
    for nom in ("_decisions.html", "_anomalie_form.html", "_accepter_empreinte.html"):
        source = (GABARITS / "recruitment" / nom).read_text(encoding="utf-8")
        assert '<span class="shrink-0 tabular-nums" dir="ltr"><span id=' in source

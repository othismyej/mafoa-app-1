"""Tests d'acceptation de KAN-50 — textes traduisibles produits en Python et en JavaScript.

Spécification : ``docs/specs/KAN-50-textes-python-js.md``.

- Analyse AST d'``apps/`` : aucun littéral français passé sans ``gettext`` à ``messages.*``,
  à ``ValidationError``, à un ``label=`` / ``help_text=`` / ``verbose_name`` ni comme libellé de
  choix (liste d'exceptions justifiées ci-dessous).
- JavaScript : les chaînes affichées passent par le catalogue de Django (``gettext``,
  ``ngettext``) servi par ``/i18n/js/`` (CSP : fichier de même origine, aucun script en ligne).
- Langue ``ar`` forcée avec un catalogue factice (fichiers ``.mo`` écrits par le test, sans
  dépendre de ``msgfmt``) : les textes traduits sont appliqués à l'affichage ; les valeurs
  stockées (journal d'audit, entrée de l'IA) restent en français.
"""

from __future__ import annotations

import ast
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import translation

BASE_DIR = Path(settings.BASE_DIR)
APPS = BASE_DIR / "apps"
JS = BASE_DIR / "static" / "js"

# --------------------------------------------------------------------------------------
# Analyse AST des textes Python
# --------------------------------------------------------------------------------------

GETTEXT = {
    "_",
    "gettext",
    "gettext_lazy",
    "pgettext",
    "pgettext_lazy",
    "ngettext",
    "ngettext_lazy",
    "npgettext",
    "npgettext_lazy",
    "gettext_noop",
    "_noop",
}
NIVEAUX_MESSAGES = {"debug", "info", "success", "warning", "error"}
MOTS_CLES = {"label", "help_text", "verbose_name", "verbose_name_plural", "violation_error_message"}

#: Exceptions retenues : (fichier relatif à ``apps/``, texte) → justification. Toute autre
#: occurrence d'un littéral visé fait échouer le test.
EXCEPTIONS = {
    # Message d'une ``Http404`` : jamais affiché (page 404 générique, ``DEBUG`` désactivé en
    # production) ; seul le statut compte pour l'utilisateur.
    ("accounts/views.py", "Invitation invalide ou expirée."): "Http404, message non affiché",
    ("accounts/views.py", "Un compte existe déjà pour cet email."): "Http404, message non affiché",
}
#: Réponses et refus dont le message pourrait être affiché (contrôlés, sauf exceptions).
REPONSES = {"Http404", "PermissionDenied", "HttpResponse", "HttpResponseBadRequest"}


def _texte(node) -> str | None:
    """Texte d'un littéral (chaîne ou f-string) s'il contient des lettres ; sinon ``None``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        texte = node.value
    elif isinstance(node, ast.JoinedStr):
        texte = "".join(
            v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
    else:
        return None
    return texte if re.search(r"[A-Za-zÀ-ÿ]{2,}", texte) else None


def _nom(func) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _litteraux(node):
    """Littéraux non traduits portés par ``node`` (directement, ou valeurs d'un dict / tuple)."""
    if isinstance(node, ast.Call) and _nom(node.func) in GETTEXT:
        return
    if isinstance(node, ast.Dict):
        for v in node.values:
            yield from _litteraux(v)
        return
    if isinstance(node, ast.BinOp):  # « "…" % {...} » ou concaténation
        yield from _litteraux(node.left)
        yield from _litteraux(node.right)
        return
    texte = _texte(node)
    if texte is not None:
        yield texte


def textes_non_traduits(source: str) -> list[tuple[int, str, str]]:
    """``(ligne, nature, texte)`` des littéraux affichables passés sans ``gettext``."""
    tree = ast.parse(source)
    trouves: list[tuple[int, str, str]] = []

    def signaler(nature: str, node) -> None:
        trouves.extend((node.lineno, nature, t) for t in _litteraux(node))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            nom = _nom(node.func)
            racine = node.func.value if isinstance(node.func, ast.Attribute) else None
            if isinstance(racine, ast.Name) and racine.id == "messages":
                if nom in NIVEAUX_MESSAGES and len(node.args) >= 2:
                    signaler("messages", node.args[1])
                elif nom == "add_message" and len(node.args) >= 3:
                    signaler("messages", node.args[2])
            if nom == "ValidationError" and node.args:
                signaler("ValidationError", node.args[0])
            if nom in REPONSES and node.args:
                signaler(nom, node.args[0])
            if nom == "add_error" and len(node.args) >= 2:
                signaler("add_error", node.args[1])
            for kw in node.keywords:
                if kw.arg in MOTS_CLES:
                    signaler(kw.arg, kw.value)
                if kw.arg == "description" and nom == "display":
                    signaler("admin.display", kw.value)
                if kw.arg == "choices" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    for el in kw.value.elts:
                        if isinstance(el, ast.Tuple) and len(el.elts) == 2:
                            signaler("choices", el.elts[1])
            # Champ de modèle : premier argument positionnel = verbose_name.
            if (
                isinstance(racine, ast.Name)
                and racine.id == "models"
                and nom.endswith("Field")
                and node.args
            ):
                signaler("verbose_name", node.args[0])
        elif isinstance(node, ast.ClassDef):
            choix = any(ast.unparse(b).endswith("Choices") for b in node.bases)
            for stmt in node.body:
                if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1):
                    continue
                cible = stmt.targets[0]
                if isinstance(cible, ast.Name) and cible.id in {
                    "verbose_name",
                    "verbose_name_plural",
                }:
                    signaler(cible.id, stmt.value)
                elif choix and isinstance(stmt.value, ast.Tuple) and len(stmt.value.elts) >= 2:
                    signaler("choix", stmt.value.elts[-1])
    return trouves


def fichiers_python() -> list[Path]:
    return sorted(
        p for p in APPS.rglob("*.py") if "migrations" not in p.parts and "management" not in p.parts
    )


def test_analyse_detecte_les_litteraux_en_dur():
    """CA2 : l'analyse repère chaque cas visé…"""
    source = """
from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import models

class Statut(models.TextChoices):
    OUVERT = "ouvert", "Ouvert"

class Poste(models.Model):
    intitule = models.CharField("intitulé", max_length=10, help_text="Aide affichée")
    ville = models.CharField(verbose_name="ville du poste", max_length=10)

    class Meta:
        verbose_name = "poste"

class F(forms.Form):
    motif = forms.CharField(label="Motif de la décision")
    choix = forms.ChoiceField(choices=[("a", "Premier choix")])

def vue(request, n):
    messages.success(request, f"{n} dossiers enregistrés")
    messages.add_message(request, messages.INFO, "Information")
    raise ValidationError({"motif": "Le motif est obligatoire."})
"""
    trouves = sorted((nature, texte) for _, nature, texte in textes_non_traduits(source))
    assert trouves == sorted(
        [
            ("choix", "Ouvert"),
            ("help_text", "Aide affichée"),
            ("verbose_name", "intitulé"),
            ("verbose_name", "ville du poste"),
            ("verbose_name", "poste"),
            ("label", "Motif de la décision"),
            ("choices", "Premier choix"),
            ("messages", " dossiers enregistrés"),
            ("messages", "Information"),
            ("ValidationError", "Le motif est obligatoire."),
        ]
    )


def test_analyse_ignore_les_textes_traduits():
    """… et ignore les textes traduits, les codes et les valeurs techniques."""
    source = """
from django.contrib import messages
from django.db import models
from django.utils.translation import gettext as _, gettext_lazy, pgettext_lazy

class Statut(models.TextChoices):
    OUVERT = "ouvert", gettext_lazy("Ouvert")
    FERME = "ferme"

class Poste(models.Model):
    intitule = models.CharField(gettext_lazy("intitulé"), max_length=10)
    modele = models.CharField(pgettext_lazy("modèle de données", "modèle"), max_length=10)
    code = models.CharField(max_length=10, choices=[("1", "1")])

def vue(request, n):
    messages.success(request, _("%(n)s dossiers enregistrés") % {"n": n})
    messages.warning(request, message_deja_traduit)
"""
    assert textes_non_traduits(source) == []


def test_analyse_detecte_toutes_les_natures():
    """Garde-fou : chaque nature visée est bien repérée (l'ordre importe peu)."""
    source = (
        "from django.db import models\n"
        "class S(models.TextChoices):\n    A = 'a', 'Libellé'\n"
        "def f(request, form):\n"
        "    messages.error(request, 'Erreur affichée')\n"
        "    form.add_error('x', 'Champ invalide')\n"
        "    models.UniqueConstraint(fields=['a'], name='u', violation_error_message='Déjà pris')\n"
        "    raise Http404('Dossier introuvable')\n"
    )
    natures = {nature for _, nature, _ in textes_non_traduits(source)}
    assert natures == {"choix", "messages", "add_error", "violation_error_message", "Http404"}


@pytest.mark.parametrize("fichier", fichiers_python(), ids=lambda p: str(p.relative_to(APPS)))
def test_aucun_texte_python_en_dur(fichier):
    """CA1 : messages, erreurs, libellés de champs et de choix passent par ``gettext``."""
    relatif = str(fichier.relative_to(APPS))
    restants = [
        f"{relatif}:{ligne} [{nature}] {texte!r}"
        for ligne, nature, texte in textes_non_traduits(fichier.read_text(encoding="utf-8"))
        if (relatif, texte) not in EXCEPTIONS
    ]
    assert restants == []


def test_exceptions_toujours_utiles():
    """Une exception qui ne correspond plus à aucun littéral est retirée de la liste."""
    for relatif, texte in EXCEPTIONS:
        assert texte in (APPS / relatif).read_text(encoding="utf-8"), (relatif, texte)


def test_libelles_stockes_copies_exactes_des_moteurs():
    """Les textes fixes traduits à l'affichage figurent toujours dans le code des moteurs."""
    from apps.evaluation import libelles_stockes as ls

    engine = (APPS / "evaluation" / "eligibility" / "engine.py").read_text(encoding="utf-8")
    notation = (APPS / "evaluation" / "notation.py").read_text(encoding="utf-8")
    # Le moteur découpe certaines phrases sur deux lignes : comparaison sans les coupures.
    engine_plat = re.sub(r'"\s*\n\s*(?:else\s+)?"', "", engine)
    for texte in (*ls.LIBELLES_CRITERES_ELIGIBILITE.values(), *ls.RAISONS_ELIGIBILITE):
        assert f'"{texte}"' in engine_plat, texte
    for texte in ls.RAISONS_NOTATION:
        assert f'"{texte}"' in notation, texte
    for code in ls.LIBELLES_CRITERES_ELIGIBILITE:
        assert f'"{code}"' in engine, code


# --------------------------------------------------------------------------------------
# JavaScript
# --------------------------------------------------------------------------------------

_COMMENTAIRE_JS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_CHAINE_JS = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
_APPEL_GETTEXT_JS = re.compile(r"\b(?:n|p|np)?gettext\s*\(")


def _sans_appels_gettext(code: str) -> str:
    """Retire les appels ``gettext(…)`` / ``ngettext(…)`` (parenthèses équilibrées)."""
    out, i = [], 0
    for m in _APPEL_GETTEXT_JS.finditer(code):
        if m.start() < i:
            continue
        out.append(code[i : m.start()])
        profondeur, j = 0, m.end() - 1
        while j < len(code):
            c = code[j]
            if c in "\"'":
                fin = _CHAINE_JS.match(code, j)
                j = fin.end() if fin else j + 1
                continue
            profondeur += c == "("
            profondeur -= c == ")"
            j += 1
            if profondeur == 0:
                break
        i = j
    out.append(code[i:])
    return "".join(out)


def textes_js_en_dur(code: str) -> list[str]:
    """Chaînes JavaScript qui ressemblent à du texte affiché (mots, accents), hors gettext."""
    code = _sans_appels_gettext(_COMMENTAIRE_JS.sub("", code))
    trouves = []
    for m in _CHAINE_JS.finditer(code):
        texte = m.group(0)[1:-1]
        if re.search(r"[À-ÿ]", texte) or re.search(r"[A-Za-zÀ-ÿ]{2,} [A-Za-zÀ-ÿ]{2,}", texte):
            trouves.append(texte)
    return trouves


def test_analyse_js_detecte_et_ignore():
    code = (
        '// Commentaire libre\nel.textContent = "Clé copiée";\n'
        'var s = gettext("Élément traduit");\n'
        'var p = ngettext("%(n)s ligne sélectionnée", "%(n)s lignes sélectionnées", n);\n'
        'document.querySelector("[data-lot-case], [data-lot-tout]");\n'
    )
    assert textes_js_en_dur(code) == ["Clé copiée"]


@pytest.mark.parametrize("fichier", sorted(JS.glob("*.js")), ids=lambda p: p.name)
def test_js_passe_par_gettext(fichier):
    """CA3 : aucun texte affiché en dur dans ``static/js/*.js``."""
    assert textes_js_en_dur(fichier.read_text(encoding="utf-8")) == []


def test_lot_js_utilise_ngettext_et_le_catalogue():
    code = (JS / "lot.js").read_text(encoding="utf-8")
    assert "window.ngettext(" in code and "window.interpolate(" in code
    assert "data-singulier" not in code and "data-pluriel" not in code
    # Repli sans catalogue : nombre + libellé neutre traduit par le gabarit.
    assert 'typeof window.ngettext !== "function"' in code and "data-repli" in code


# --------------------------------------------------------------------------------------
# Catalogue JavaScript (CSP) et catalogue arabe
# --------------------------------------------------------------------------------------


def test_catalogue_js_servi_sans_session(client, db):
    """CA4 : ``/i18n/js/`` répond un script (public comme le reste de ``/i18n/``)."""
    response = client.get(reverse("javascript-catalog"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/javascript")
    corps = response.content.decode()
    assert "django.ngettext" in corps and "<script" not in corps and "eval(" not in corps


def test_pages_des_lots_chargent_le_catalogue_avant_lot_js(client, admin_user, synced):
    from apps.recruitment.models import PosteConcours

    poste = PosteConcours.objects.order_by("pk").first()
    client.force_login(admin_user)
    html = client.get(
        reverse("recruitment:poste_candidatures", args=[poste.concours_id, poste.pk])
    ).content.decode()
    catalogue = f'<script src="{reverse("javascript-catalog")}" defer></script>'
    assert catalogue in html
    assert html.index(catalogue) < html.index("js/lot.js")
    assert "data-singulier" not in html
    assert 'data-repli="candidature(s) sélectionnée(s)"' in html
    # CSP inchangée : scripts de la même origine uniquement.
    assert settings.CONTENT_SECURITY_POLICY["DIRECTIVES"]["script-src"] == ["'self'"]


def _msgids(chemin: Path) -> list[str]:
    po = chemin.read_text(encoding="utf-8")
    ids = []
    for bloc in po.split("\n\n"):
        m = re.search(r'^msgid ((?:".*"\n?)+)', bloc, re.M)
        if m:
            ids.append("".join(re.findall(r'"(.*)"', m.group(1))))
    return [i for i in ids if i]


def test_catalogues_arabes_a_jour_sans_traduction():
    """CA7 : nouvelles chaînes présentes, ``msgstr`` vides ; ``djangojs.po`` existe."""
    dossier = BASE_DIR / "locale" / "ar" / "LC_MESSAGES"
    django_ids = set(_msgids(dossier / "django.po"))
    for attendu in (
        "Compte créé. Connectez-vous puis configurez la double authentification.",
        "Données déclarées",
        "Niveau d'études",
        "Aucun niveau exigé.",
        "Le motif est obligatoire (%(n)s caractères minimum).",
        "postes de concours",
        "Administrateur (direction générale)",
    ):
        assert attendu in django_ids, attendu
    js = (dossier / "djangojs.po").read_text(encoding="utf-8")
    assert 'msgid "%(n)s candidature sélectionnée"' in js
    assert 'msgid_plural "%(n)s candidatures sélectionnées"' in js
    for po in (dossier / "django.po", js):
        texte = po if isinstance(po, str) else po.read_text(encoding="utf-8")
        assert not re.search(r'^msgstr(?:\[\d\])? "[^"]', texte, re.M)


# --------------------------------------------------------------------------------------
# Langue arabe forcée avec un catalogue factice
# --------------------------------------------------------------------------------------

#: Entrées factices : msgid (ou ``contexte\x04msgid``, ou ``(singulier, pluriel)``) → texte.
FAUX = {
    "Éligible": "[ar] مؤهل",
    "poste de concours": "[ar] منصب",
    "Niveau d'études": "[ar] المستوى الدراسي",
    "Aucun niveau exigé.": "[ar] لا يشترط مستوى.",
    "Données déclarées": "[ar] البيانات المصرح بها",
    "Compte créé. Connectez-vous puis configurez la double authentification.": "[ar] تم إنشاء الحساب.",
    "Direction (associés et directeurs)": "[ar] الإدارة",
    "Chef de service": "[ar] رئيس مصلحة",
    "modèle de données\x04modèle": "[ar] نموذج",
    "N° de dossier": "[ar] رقم الملف",
    "Référence": "[ar] المرجع",
    "Statut": "[ar] الحالة",
    "Diplôme": "[ar] شهادة",
    "Pièce présente mais illisible (emplacement non autorisé)": "[ar] قطعة غير مقروءة",
    "concours": "[ar] مباراة",
    "Consultation": "[ar] اطلاع",
    "Femme": "[ar] امرأة",
}
FAUX_JS = {
    ("%(n)s candidature sélectionnée", "%(n)s candidatures sélectionnées"): [
        "[ar0] %(n)s",
        "[ar1] %(n)s",
        "[ar2] %(n)s",
        "[ar3] %(n)s",
        "[ar4] %(n)s",
        "[ar5] %(n)s",
    ],
}
PLURIEL_AR = (
    "nplurals=6; plural=n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 : "
    "n%100>=11 && n%100<=99 ? 4 : 5;"
)


def ecrire_mo(chemin: Path, entrees: dict) -> None:
    """Écrit un catalogue GNU ``.mo`` minimal (format documenté de GNU gettext)."""
    paires = {
        "": f"Content-Type: text/plain; charset=UTF-8\nPlural-Forms: {PLURIEL_AR}\n",
    }
    for cle, valeur in entrees.items():
        if isinstance(cle, tuple):
            paires["\x00".join(cle)] = "\x00".join(valeur)
        else:
            paires[cle] = valeur
    cles = sorted(paires, key=lambda k: k.encode())
    ids = [k.encode() for k in cles]
    strs = [paires[k].encode() for k in cles]
    n = len(cles)
    debut_ids = 28
    debut_strs = debut_ids + 8 * n
    donnees = debut_strs + 8 * n
    table_ids, table_strs, blob = [], [], b""
    for b in ids:
        table_ids.append((len(b), donnees + len(blob)))
        blob += b + b"\x00"
    for b in strs:
        table_strs.append((len(b), donnees + len(blob)))
        blob += b + b"\x00"
    entete = struct.pack("<7I", 0x950412DE, 0, n, debut_ids, debut_strs, 0, donnees)
    corps = b"".join(struct.pack("<2I", *t) for t in table_ids + table_strs)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_bytes(entete + corps + blob)


@pytest.fixture
def catalogue_factice(tmp_path, settings):
    """Catalogue ``ar`` de test (``django`` et ``djangojs``) à la place du catalogue réel."""
    dossier = tmp_path / "locale" / "ar" / "LC_MESSAGES"
    ecrire_mo(dossier / "django.mo", FAUX)
    ecrire_mo(dossier / "djangojs.mo", FAUX_JS)
    settings.LOCALE_PATHS = [tmp_path / "locale"]  # vide le cache des traductions
    yield
    translation.trans_real._translations = {}
    translation.trans_real._default = None


def test_arabe_libelles_python_traduits(catalogue_factice):
    """CA5 : libellé de choix, ``verbose_name`` et contexte appliqués en arabe."""
    from apps.evaluation.models import Verdict
    from apps.recruitment.models import IdentifiantHerite, PosteConcours

    with translation.override("ar"):
        assert str(Verdict.ELIGIBLE.label) == FAUX["Éligible"]
        assert str(PosteConcours._meta.verbose_name) == FAUX["poste de concours"]
        champ = IdentifiantHerite._meta.get_field("modele")
        assert str(champ.verbose_name) == FAUX["modèle de données\x04modèle"]
    with translation.override("fr"):
        assert str(Verdict.ELIGIBLE.label) == "Éligible"
        assert str(PosteConcours._meta.verbose_name) == "poste de concours"


def test_arabe_libelles_stockes_traduits_a_l_affichage(catalogue_factice):
    """CA5 : critère et raison fixes traduits à l'affichage ; phrase composée inchangée."""
    from apps.recruitment import presenters

    details = [
        {
            "critere": "niveau_etudes",
            "libelle": "Niveau d'études",
            "verdict": "eligible",
            "raison": "Aucun niveau exigé.",
        },
        {
            "critere": "experience",
            "libelle": "Expérience",
            "verdict": "a_verifier",
            "raison": "Expérience calculée 3,50 an(s) insuffisante.",
        },
    ]
    with translation.override("ar"):
        lignes = presenters.criteres(details)
        assert lignes[0]["libelle"] == FAUX["Niveau d'études"]
        assert lignes[0]["raison"] == FAUX["Aucun niveau exigé."]
        assert lignes[1]["raison"] == "Expérience calculée 3,50 an(s) insuffisante."
        assert presenters.source_labels(["donnees_declarees"]) == [FAUX["Données déclarées"]]
    with translation.override("fr"):
        assert presenters.criteres(details)[0]["libelle"] == "Niveau d'études"
    # Le texte stocké n'est jamais modifié.
    assert details[0]["libelle"] == "Niveau d'études"


def test_arabe_message_flash_traduit(client, catalogue_factice, admin_user):
    """CA5 : un message ``messages.success`` est rendu dans la langue de l'utilisateur."""
    from apps.accounts.models import Invitation, Role

    invitation = Invitation.objects.create(
        email="invite@example.com", role=Role.DIRECTION, invited_by=admin_user
    )
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
    response = client.post(
        reverse("accept_invitation", args=[invitation.token]),
        {
            "full_name": "Personne Fictive",
            "password1": "Mot-de-passe-solide-42",
            "password2": "Mot-de-passe-solide-42",
        },
        follow=True,
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert FAUX["Compte créé. Connectez-vous puis configurez la double authentification."] in html
    assert "Compte créé." not in html


def test_arabe_catalogue_js_traduit(client, catalogue_factice, db):
    """CA5 : la chaîne de ``lot.js`` est servie traduite, avec la règle de pluriel arabe."""
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
    corps = client.get(reverse("javascript-catalog")).content.decode()
    assert "[ar0] %(n)s" in corps and "[ar5] %(n)s" in corps
    assert "n==2 ? 2" in corps  # règle de pluriel arabe (six formes)


def test_arabe_valeurs_stockees_restent_en_francais(catalogue_factice, admin_user):
    """CA6 : journal d'audit (``str(obj)``, métadonnées) et entrée de l'IA en français."""
    from apps.accounts.models import Invitation, Role
    from apps.adequation import entree
    from apps.audit.models import AuditAction
    from apps.audit.services import log
    from apps.recruitment.models import Fonction, OffreEmploi, Organisation

    invitation = Invitation.objects.create(
        email="invite@example.com", role=Role.DIRECTION, invited_by=admin_user
    )
    organisation = Organisation.objects.create(nom="Entreprise fictive", type="prive")
    offre = OffreEmploi.objects.create(
        organisation=organisation, intitule="Poste fictif", fonction=Fonction.CHEF_SERVICE
    )
    with translation.override("ar"):
        assert str(Role.DIRECTION.label) == FAUX["Direction (associés et directeurs)"]
        entree_ia = entree.exigences_offre(offre)
        entry = log(
            AuditAction.VIEW,
            obj=invitation,
            metadata={
                "statut": Role.DIRECTION.label,
                "liste": [Role.DIRECTION.label],
                Role.DIRECTION.label: "clé paresseuse",
            },
        )
    entry.refresh_from_db()
    assert entry.object_repr == "Invitation invite@example.com (Direction (associés et directeurs))"
    assert entry.metadata == {
        "statut": "Direction (associés et directeurs)",
        "liste": ["Direction (associés et directeurs)"],
        "Direction (associés et directeurs)": "clé paresseuse",
    }
    assert entree_ia["fonction"] == "Chef de service"


def test_francais_inchange_sans_catalogue():
    """Rendu français : les msgid sont les textes d'origine (aucun catalogue ``fr``)."""
    from apps.recruitment.models import Candidature

    with translation.override("fr"):
        assert str(Candidature.Statut.ELIGIBLE.label) == "Éligible"
        assert str(Candidature._meta.verbose_name) == "candidature"


def test_arabe_exports_excel_restent_en_francais(client, catalogue_factice, admin_user, synced):
    """CA9 : exports Excel KAN-37 (poste et concours) en français, comme les PDF de KAN-49."""
    import io

    from openpyxl import load_workbook

    from apps.recruitment.models import PosteConcours

    with translation.override("ar"):  # le catalogue factice est bien actif en arabe
        assert translation.gettext("N° de dossier") == FAUX["N° de dossier"]
    poste = PosteConcours.objects.order_by("pk").first()
    client.force_login(admin_user)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"
    urls = [
        reverse("exports:poste_candidatures_xlsx", args=[poste.concours_id, poste.pk]),
        reverse("exports:concours_xlsx", args=[poste.concours_id]),
    ]
    for url in urls:
        response = client.get(url)
        assert response.status_code == 200, url
        classeur = load_workbook(io.BytesIO(response.content))
        textes = [
            str(v)
            for ws in classeur.worksheets
            for v in next(ws.iter_rows(max_row=1, values_only=True), ())
            if v is not None
        ]
        assert all("[ar]" not in t for t in textes), (url, textes)
        onglet_poste = classeur.worksheets[-1]
        entetes = next(onglet_poste.iter_rows(max_row=1, values_only=True))
        assert "N° de dossier" in entetes
    synthese = load_workbook(io.BytesIO(client.get(urls[1]).content))["Synthèse"]
    entetes = next(synthese.iter_rows(max_row=1, values_only=True))
    assert "Référence" in entetes and any(str(e).startswith("Statut : ") for e in entetes)


def test_arabe_anomalie_emplacement_non_autorise_stockee_en_francais(catalogue_factice, synced):
    """KAN-27 × KAN-50 : libellé du type traduisible, description stockée en français."""
    from types import SimpleNamespace

    from apps.evaluation.models import Anomalie
    from apps.recruitment.models import Candidature, Piece
    from integrations.site_source import sync

    candidature = Candidature.objects.order_by("pk").first()
    fichier = SimpleNamespace(source_id="piece-fictive-1", type=Piece.Type.DIPLOME)
    with translation.override("ar"):
        assert (
            str(Anomalie.Type.PIECE_EMPLACEMENT_NON_AUTORISE.label)
            == FAUX["Pièce présente mais illisible (emplacement non autorisé)"]
        )
        sync._signaler_cle_refusee(SimpleNamespace(name="fixture"), candidature, fichier)
    anomalie = Anomalie.objects.get(
        candidature=candidature, type=Anomalie.Type.PIECE_EMPLACEMENT_NON_AUTORISE
    )
    assert anomalie.description.startswith("Une pièce de type « Diplôme » est présente")
    assert "[ar]" not in anomalie.description


def test_arabe_consultation_repr_en_francais(catalogue_factice, admin_user, synced):
    """CA6 : ``log_consultation`` d'un objet sans libellé dédié : ``verbose_name`` en français."""
    from django.test import RequestFactory

    from apps.audit.services import consultation_repr, log_consultation
    from apps.recruitment.models import Concours

    concours = Concours.objects.order_by("pk").first()
    request = RequestFactory().get("/")
    request.user = admin_user
    with translation.override("ar"):
        assert str(Concours._meta.verbose_name) == FAUX["concours"]
        assert consultation_repr(concours) == f"Concours #{concours.pk}"
        entry = log_consultation(request, concours, "fiche")
    entry.refresh_from_db()
    assert entry.object_repr == f"Concours #{concours.pk}"


def _journal_arabe(client, admin_user, synced):
    """Une consultation de concours (action « Consultation », type « concours ») à exporter."""
    from django.test import RequestFactory

    from apps.audit.services import log_consultation
    from apps.recruitment.models import Concours

    request = RequestFactory().get("/")
    request.user = admin_user
    log_consultation(request, Concours.objects.order_by("pk").first(), "fiche")
    client.force_login(admin_user)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "ar"


def test_arabe_export_csv_du_journal_en_francais(client, catalogue_factice, admin_user, synced):
    """Export CSV en flux du journal : action et type d'objet en français, même consommé après
    la vue, langue arabe active."""
    _journal_arabe(client, admin_user, synced)
    response = client.get(reverse("audit:journal_export", args=["csv"]))
    assert response.status_code == 200
    with translation.override("ar"):  # flux consommé hors de la vue, en arabe
        contenu = b"".join(response.streaming_content).decode("utf-8")
    assert "[ar]" not in contenu
    assert ";Consultation;concours;" in contenu


def test_arabe_export_xlsx_du_journal_en_francais(client, catalogue_factice, admin_user, synced):
    import io

    from openpyxl import load_workbook

    _journal_arabe(client, admin_user, synced)
    response = client.get(reverse("audit:journal_export", args=["xlsx"]))
    assert response.status_code == 200
    lignes = list(load_workbook(io.BytesIO(response.content)).active.iter_rows(values_only=True))
    textes = [str(v) for ligne in lignes for v in ligne if v is not None]
    assert all("[ar]" not in t for t in textes)
    assert any(ligne[2] == "Consultation" and ligne[3] == "concours" for ligne in lignes[1:])


def test_arabe_entrees_ia_notation_et_confidentialite_en_francais(catalogue_factice):
    """Critères envoyés à l'IA et valeurs interdites du candidat : libellés en français."""
    from apps.adequation.confidentialite import valeurs_candidat
    from apps.evaluation.models import Critere
    from apps.evaluation.notation import criteres_envoyes
    from apps.recruitment.models import Candidat

    critere = Critere(code="C1", libelle="Critère fictif", sources_attendues=["diplome"])
    candidat = Candidat(nom_complet="Personne Fictive", sexe=Candidat.Sexe.FEMME)
    with translation.override("ar"):
        assert str(Candidat.Sexe.FEMME.label) == FAUX["Femme"]
        envoyes = criteres_envoyes([critere])
        valeurs = valeurs_candidat(candidat)
    assert envoyes[0]["sources_attendues"] == ["Diplôme"]
    assert valeurs == ["Femme"]


_HARNAIS_NODE = r"""
const fs = require("fs");
const [catalogue, lot, lang, n] = process.argv.slice(2);
const handlers = {};
const compteur = {
  textContent: "",
  getAttribute: (k) => (k === "data-repli" ? "candidature(s) sélectionnée(s)" : null),
};
const cases = Array.from({ length: 3 }, (_, i) => ({ checked: i < Number(n) }));
globalThis.window = globalThis;
globalThis.document = {
  documentElement: { getAttribute: () => lang },
  addEventListener: (type, fn) => { handlers[type] = fn; },
  querySelector: (sel) => (sel === "[data-lot-compteur]" ? compteur : null),
  querySelectorAll: () => cases,
};
if (catalogue) (function () { eval(fs.readFileSync(catalogue, "utf8")); }).call(globalThis);
eval(fs.readFileSync(lot, "utf8"));
handlers.DOMContentLoaded();
process.stdout.write(compteur.textContent);
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
@pytest.mark.parametrize(
    "avec_catalogue, n, attendu",
    [
        (True, 0, "0 candidature sélectionnée"),
        (True, 1, "1 candidature sélectionnée"),
        (True, 2, "2 candidatures sélectionnées"),
        (False, 0, "0 candidature(s) sélectionnée(s)"),
        (False, 2, "2 candidature(s) sélectionnée(s)"),
    ],
)
def test_lot_js_compteur_francais_et_repli(client, db, tmp_path, avec_catalogue, n, attendu):
    """``lot.js`` exécuté par node : pluriel français (0 au singulier) avec le catalogue, et
    repli « candidature(s) sélectionnée(s) » sans catalogue."""
    harnais = tmp_path / "harnais.js"
    harnais.write_text(_HARNAIS_NODE, encoding="utf-8")
    catalogue = ""
    if avec_catalogue:
        chemin = tmp_path / "catalogue.js"
        chemin.write_bytes(client.get(reverse("javascript-catalog")).content)
        catalogue = str(chemin)
    node = shutil.which("node")
    sortie = subprocess.run(  # noqa: S603 — arguments produits par le test
        [node, str(harnais), catalogue, str(JS / "lot.js"), "fr", str(n)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert sortie.stdout == attendu

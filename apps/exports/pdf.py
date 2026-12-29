"""Rendu PDF (WeasyPrint) des listes officielles et des courriers (spec KAN-49).

Règle 25 : **aucun accès réseau**. Le chargeur de ressources n'accepte que les fichiers
statiques locaux (feuille d'impression, polices) ; toute autre URL est refusée et la ressource
ignorée par WeasyPrint.

Règle 14 : les gabarits sont regroupés par thème (``templates/exports/pdf/<thème>/``, feuille
``static/exports/<thème>/impression.css``) ; le thème est choisi par ``EXPORTS_PDF_THEME``.

WeasyPrint (et ses bibliothèques système pango / harfbuzz) n'est importé qu'au moment du rendu :
les commandes qui ne produisent pas de PDF (``collectstatic`` à la construction de l'image) n'en
dépendent pas.
"""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.exceptions import ImproperlyConfigured
from django.template.loader import render_to_string
from django.templatetags.static import PrefixNode
from django.utils import translation
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

#: Mention portée par chaque document (règles 9 et 10).
MENTION = gettext_lazy("Document généré par Mafoa AI")

#: Origine fictive des ressources : les URL relatives des gabarits (``/static/…``) sont résolues
#: contre elle, puis ramenées à un fichier local. Jamais ouverte (domaine réservé ``.invalid``).
BASE_URL = "https://pdf.mafoa.invalid/"
_ORIGINE = urlsplit(BASE_URL)

#: Langue des documents officiels (règle 13).
LANGUE_DOCUMENTS = "fr"

PDF_CONTENT_TYPE = "application/pdf"


#: Seuls ces dossiers et ces types de fichiers statiques peuvent être chargés (règle 25).
DOSSIERS_AUTORISES = ("exports/", "fonts/")
EXTENSIONS_AUTORISEES = frozenset({".css", ".woff2", ".woff", ".ttf", ".png", ".svg"})

#: Nom de thème permis (règle 14) : il compose des chemins de gabarit et de fichier statique.
THEME_RE = re.compile(r"^[a-z0-9_-]+$")


class ThemeInvalide(ImproperlyConfigured):
    """``EXPORTS_PDF_THEME`` ne respecte pas :data:`THEME_RE`."""


class RessourceRefusee(ValueError):
    """URL hors des fichiers statiques locaux : jamais chargée."""


def chemin_statique(url: str) -> Path:
    """Fichier statique local correspondant à ``url`` (``https://pdf.mafoa.invalid/static/…``),
    sinon :class:`RessourceRefusee`. Fichiers sources (``finders``), puis fichiers collectés
    (``STATIC_ROOT``, noms avec empreinte de production)."""
    parts = urlsplit(url)
    if (parts.scheme, parts.netloc) != (_ORIGINE.scheme, _ORIGINE.netloc):
        raise RessourceRefusee(f"Ressource externe refusée : {url}")
    # « /static/ » ; jamais ``static("")`` : le manifeste de production n'a pas d'entrée vide.
    prefixe = urlsplit(PrefixNode.handle_simple("STATIC_URL")).path
    chemin = unquote(parts.path)
    if not chemin.startswith(prefixe):
        raise RessourceRefusee(f"Ressource hors des fichiers statiques refusée : {url}")
    nom = chemin.removeprefix(prefixe)
    if not nom or nom.startswith("/") or ".." in Path(nom).parts:
        raise RessourceRefusee(f"Chemin refusé : {url}")
    if not nom.startswith(DOSSIERS_AUTORISES):
        raise RessourceRefusee(f"Dossier statique non autorisé : {url}")
    if Path(nom).suffix.lower() not in EXTENSIONS_AUTORISEES:
        raise RessourceRefusee(f"Type de fichier non autorisé : {url}")
    trouve = finders.find(nom)
    if trouve:
        return Path(trouve)
    racine = getattr(settings, "STATIC_ROOT", None)
    if racine:
        base = Path(racine).resolve()
        candidat = (base / nom).resolve()
        if candidat.is_relative_to(base) and candidat.is_file():
            return candidat
    raise RessourceRefusee(f"Fichier statique introuvable : {url}")


def _chargeur():
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    class ChargeurStatique(URLFetcher):
        """Chargeur WeasyPrint limité aux fichiers statiques locaux (règle 25)."""

        def fetch(self, url, headers=None):
            fichier = chemin_statique(url)
            type_mime = mimetypes.guess_type(fichier.name)[0] or "application/octet-stream"
            if fichier.suffix == ".woff2":
                type_mime = "font/woff2"
            return URLFetcherResponse(
                url, fichier.read_bytes(), headers={"Content-Type": type_mime}
            )

    return ChargeurStatique()


def theme_valide(valeur) -> bool:
    return isinstance(valeur, str) and THEME_RE.fullmatch(valeur) is not None


def theme() -> str:
    """Thème des gabarits, revalidé à chaque rendu (le contrôle système ``exports.E001`` le
    signale dès le démarrage)."""
    valeur = getattr(settings, "EXPORTS_PDF_THEME", "mafoa")
    if not theme_valide(valeur):
        raise ThemeInvalide("EXPORTS_PDF_THEME doit respecter ^[a-z0-9_-]+$.")
    return valeur


def gabarit(nom: str) -> str:
    return f"exports/pdf/{theme()}/{nom}"


def chaine_css(texte: str) -> str:
    """Chaîne CSS entre guillemets, sûre dans un élément ``<style>`` (aucun ``"``, ``\\``,
    ``<`` ni ``>`` littéral)."""
    sortie = []
    for car in str(texte):
        if car in '"\\<>' or ord(car) < 0x20:
            sortie.append(f"\\{ord(car):x} ")
        else:
            sortie.append(car)
    return mark_safe('"' + "".join(sortie) + '"')  # noqa: S308 (échappé ci-dessus)


def rendre_html(nom: str, context: dict) -> str:
    with translation.override(LANGUE_DOCUMENTS):
        return render_to_string(
            gabarit(nom),
            {
                **context,
                "feuille": f"exports/{theme()}/impression.css",
                "css_mention": chaine_css(MENTION),
                "css_page": chaine_css(_("Page")),
            },
        )


def document(html: str):
    """Document WeasyPrint mis en page (pages accessibles avant l'écriture)."""
    from weasyprint import HTML

    return HTML(string=html, base_url=BASE_URL, url_fetcher=_chargeur()).render()


def pdf(nom: str, context: dict) -> bytes:
    return document(rendre_html(nom, context)).write_pdf()

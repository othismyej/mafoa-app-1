"""Ordre bidirectionnel des valeurs mixtes (KAN-34).

En arabe (``dir="rtl"``), une date avec heure « 15/09/2026 22:25 » s'affichait
« 22:25 15/09/2026 » : l'espace qui sépare les deux nombres prend le sens du paragraphe.
Ces filtres isolent la valeur par les caractères d'isolement Unicode (UAX #9), équivalents
sans balise de ``<bdi>`` :

- ``ltr`` : U+2066 LEFT-TO-RIGHT ISOLATE … U+2069 POP DIRECTIONAL ISOLATE ; la valeur est
  toujours lue de gauche à droite (dates, heures, notes, identifiants, empreintes, numéros) ;
- ``isole`` : U+2068 FIRST STRONG ISOLATE … U+2069 ; le sens dépend du premier caractère
  fort (texte libre mêlant chiffres et mots : « ≥ 5,00 an(s) », libellés extraits, tailles).

Pourquoi des caractères plutôt qu'un élément ``<bdi>`` : un élément coupe le texte en deux
segments mis en forme séparément, ce qui décale d'une fraction de pixel le rendu des glyphes
en français ; les caractères d'isolement, invisibles et sans chasse, n'ont pas cet effet.

**Uniquement dans une langue de droite à gauche** (``get_language_bidi()``) : en français,
la valeur est rendue telle quelle. Les caractères d'isolement partent avec un copier-coller
(adresse email, CIN, date collée dans un client mail, une recherche ou Excel) : ils ne sont
donc ajoutés que là où ils sont utiles. Les exports (Excel, JSON) n'utilisent pas ces filtres.

Une valeur vide (``""`` ou ``None``) est renvoyée telle quelle pour que ``|default`` placé
après le filtre continue de fonctionner : ``{{ d|date:"d/m/Y H:i"|ltr|default:"—" }}``.
"""

from django import template
from django.utils.html import conditional_escape
from django.utils.safestring import mark_safe
from django.utils.translation import get_language_bidi

register = template.Library()

LRI = "\u2066"
FSI = "\u2068"
PDI = "\u2069"


def _vide(value) -> bool:
    return value is None or value == ""


def _isoler(value, ouverture: str, autoescape: bool):
    if _vide(value) or not get_language_bidi():
        return value
    # Échappement seulement si l'autoescape du gabarit est actif (même contrat que les
    # filtres de Django : {% autoescape off %} rend la valeur brute).
    contenu = conditional_escape(value) if autoescape else str(value)
    return mark_safe(f"{ouverture}{contenu}{PDI}")  # noqa: S308 (échappé si autoescape)


@register.filter(is_safe=True, needs_autoescape=True)
def ltr(value, autoescape=True):
    """Valeur toujours de gauche à droite, isolée du sens du paragraphe."""
    return _isoler(value, LRI, autoescape)


@register.filter(is_safe=True, needs_autoescape=True)
def isole(value, autoescape=True):
    """Valeur isolée, sens déterminé par son premier caractère fort."""
    return _isoler(value, FSI, autoescape)

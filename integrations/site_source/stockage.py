"""Clés d'objet Spaces autorisées à la lecture (KAN-46, règle 78 ; KAN-27).

Seuls les dossiers de candidature et les CV sont lus ; les photos de profil, les fichiers
temporaires et tout autre préfixe sont refusés. Les contrôles portent sur la forme **NFC** de
la clé (préfixes, ``..``, ``//``, segment ``.``) : une clé écrite en NFD (fichier déposé depuis
macOS) est acceptée, et la clé d'origine, **inchangée**, sert à ``HeadObject`` / ``GetObject``
(Spaces compare les octets). Sont refusés les caractères de contrôle, de format (invisibles,
inversion de sens), de substitution, d'usage privé, non attribués et les séparateurs de ligne
ou de paragraphe ; les espaces (catégorie Zs, dont U+00A0 et U+202F) sont admis.
"""

from __future__ import annotations

import unicodedata

PREFIXES_AUTORISES: tuple[str, ...] = (
    "media/concour_applications/",
    "media/cv/",
    "media/resumes/",
)

#: Catégories Unicode refusées dans une clé : contrôle, format, substitution, usage privé, non
#: attribué, séparateurs de ligne et de paragraphe.
CATEGORIES_REFUSEES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def caracteres_refuses(cle: str) -> bool:
    """Vrai si la clé contient un caractère d'une catégorie refusée."""
    return any(unicodedata.category(c) in CATEGORIES_REFUSEES for c in cle)


def cle_objet_autorisee(cle: str | None) -> bool:
    """Vrai si la clé désigne un fichier lisible par l'application (liste blanche de préfixes),
    contrôlée sous sa forme NFC ; la clé elle-même n'est jamais modifiée."""
    if not cle or not isinstance(cle, str) or caracteres_refuses(cle):
        return False
    nfc = unicodedata.normalize("NFC", cle)
    if ".." in nfc or "\\" in nfc or "//" in nfc or nfc != nfc.strip():
        return False
    if "." in nfc.split("/"):
        return False  # segment « . » (chemin équivalent sous un autre nom)
    return any(nfc.startswith(p) and len(nfc) > len(p) for p in PREFIXES_AUTORISES)

"""Clés d'objet Spaces autorisées à la lecture (KAN-46, règle 78).

Seuls les dossiers de candidature et les CV sont lus ; les photos de profil, les fichiers
temporaires et tout autre préfixe sont refusés, de même que toute clé contenant ``..``.
"""

from __future__ import annotations

PREFIXES_AUTORISES: tuple[str, ...] = (
    "media/concour_applications/",
    "media/cv/",
    "media/resumes/",
)


def cle_objet_autorisee(cle: str | None) -> bool:
    """Vrai si la clé désigne un fichier lisible par l'application (liste blanche de préfixes)."""
    if not cle or not isinstance(cle, str):
        return False
    if ".." in cle or "\\" in cle or "//" in cle or cle != cle.strip():
        return False
    return any(cle.startswith(p) and len(cle) > len(p) for p in PREFIXES_AUTORISES)

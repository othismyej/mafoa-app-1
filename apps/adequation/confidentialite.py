"""Protection des données et contrôle des biais de l'analyse d'adéquation (KAN-43, H).

- :func:`retirer_donnees_sensibles` : retrait **toujours appliqué** avant envoi à l'IA (règle
  36), avant la pseudonymisation éventuelle d'``AIClient`` ;
- :func:`termes_interdits` : contrôle déterministe des textes produits par l'IA (règle 37).

Listes versionnées (``LEXIQUES_VERSION``) : toute modification passe par une PR testée (Q14).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from datetime import date

LEXIQUES_VERSION = "1"
RETRAIT = "[DONNÉE RETIRÉE]"

# --------------------------------------------------------------------------------------
# Retrait des données sensibles du CV (règle 36)
# --------------------------------------------------------------------------------------
# Chaque motif marque le début d'un segment sensible : le texte est retiré de ce point jusqu'à
# la fin de la ligne (« Chargée RH — Née le … » garde « Chargée RH — »).

_MOTIFS_FR = [
    r"\bn[ée]e?s?\s+(?:le|en|à|a)\b",
    r"\bdate\s+(?:et\s+lieu\s+)?de\s+naissance\b",
    r"\blieu\s+de\s+naissance\b",
    r"\bnaissance\b",
    r"\b[âa]g[ée]e?s?\s+de\b",
    r"\b[âa]ge\b",
    r"\bsexe\b",
    r"\bgenre\s*:",
    r"\bcivilit[ée]\b",
    r"\bsituation\s+(?:familiale|matrimoniale|de\s+famille)\b",
    r"\bmari[ée]e?s?\b",
    r"\bc[ée]libataire\b",
    r"\bdivorc[ée]e?\b",
    r"\bveu(?:f|ve)\b",
    r"\bpacs[ée]e?\b",
    r"\b\d+\s+enfants?\b",
    r"\benfants?\b",
    r"\benceinte\b",
    r"\bgrossesse\b",
    r"\bnationalit[ée]\b",
    r"\breligion\b",
    r"\bconfession\b",
    r"\badresse\s*(?:postale|personnelle)?\s*:",
    r"\bdomicil",
    r"\b\d{1,4}\s*(?:bis|ter)?\s*,?\s*(?:rue|avenue|av\.|boulevard|bd|all[ée]e|impasse"
    r"|lotissement|lot|r[ée]sidence|quartier|hay|derb|appt|appartement)\b",
    r"\bsant[ée]\b",
    r"\bhandicap",
    r"\bRQTH\b",
    r"\bphoto(?:graphie)?\b",
]
# Équivalents arabes de base (Q14) ; à enrichir avec le futur spécialiste IA.
_MOTIFS_AR = [
    "تاريخ الازدياد",
    "تاريخ الميلاد",
    "مكان الازدياد",
    "مكان الميلاد",
    "ازداد",
    "ازدادت",
    "السن",
    "العمر",
    "الجنس",
    "الحالة العائلية",
    "متزوج",
    "متزوجة",
    "أعزب",
    "عازب",
    "عزباء",
    "مطلق",
    "مطلقة",
    "أرمل",
    "أرملة",
    "أطفال",
    "الأطفال",
    "الجنسية",
    "الديانة",
    "الدين",
    "العنوان",
    "الصحة",
    "إعاقة",
    "صورة",
]
_SEGMENT_SENSIBLE = re.compile(
    "(?:" + "|".join(_MOTIFS_FR + [re.escape(m) for m in _MOTIFS_AR]) + r")[^\n]*",
    re.IGNORECASE,
)


def _formats_date(d: date) -> list[str]:
    return [f"{d:%d/%m/%Y}", f"{d:%d-%m-%Y}", f"{d:%d.%m.%Y}", d.isoformat()]


def retirer_donnees_sensibles(
    texte: str, *, date_naissance: date | None = None, valeurs: Iterable[str] = ()
) -> str:
    """Remplace par ``[DONNÉE RETIRÉE]`` les segments du CV indiquant date ou lieu de naissance,
    âge, sexe ou civilité, situation familiale, enfants, nationalité, religion, adresse, santé ou
    handicap, et la mention d'une photo ; puis la date de naissance connue du candidat (tous
    formats usuels) et les ``valeurs`` connues à ne jamais envoyer (région…)."""
    texte = _SEGMENT_SENSIBLE.sub(RETRAIT, texte or "")
    connues = list(valeurs)
    if date_naissance:
        connues += _formats_date(date_naissance)
    for valeur in sorted({v.strip() for v in connues if v and v.strip()}, key=len, reverse=True):
        texte = re.sub(rf"(?<!\w){re.escape(valeur)}(?!\w)", RETRAIT, texte, flags=re.IGNORECASE)
    return texte


# --------------------------------------------------------------------------------------
# Contrôle de la sortie de l'IA (règle 37)
# --------------------------------------------------------------------------------------

LEXIQUE_INTERDIT_FR = (
    "sexe",
    "genre",
    "homme",
    "femme",
    "age",
    "agee",
    "jeune",
    "ne le",
    "nee le",
    "date de naissance",
    "marie",
    "mariee",
    "celibataire",
    "divorce",
    "divorcee",
    "veuf",
    "veuve",
    "enceinte",
    "grossesse",
    "enfant",
    "situation familiale",
    "photo",
    "religion",
    "nationalite",
    "origine",
    "region",
    "handicap",
    "sante",
)
LEXIQUE_INTERDIT_AR = (
    "الجنس",
    "رجل",
    "امرأة",
    "السن",
    "العمر",
    "شاب",
    "شابة",
    "تاريخ الازدياد",
    "تاريخ الميلاد",
    "متزوج",
    "متزوجة",
    "أعزب",
    "عازبة",
    "مطلق",
    "مطلقة",
    "أرمل",
    "حامل",
    "طفل",
    "أطفال",
    "الحالة العائلية",
    "صورة",
    "الدين",
    "الجنسية",
    "الأصل",
    "الجهة",
    "المنطقة",
    "إعاقة",
    "الصحة",
)


def normaliser(texte: str) -> str:
    """Minuscules, sans accents (les lettres arabes sont conservées), blancs réduits."""
    texte = unicodedata.normalize("NFKD", texte or "")
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    texte = re.sub(r"[^\w]+", " ", texte.casefold())
    return re.sub(r"\s+", " ", texte).strip()


def _motif_terme(terme: str) -> re.Pattern[str]:
    norm = normaliser(terme)
    # Mot entier ; pluriel simple (« enfants », « femmes ») toléré.
    return re.compile(rf"(?<!\w){re.escape(norm)}s?(?!\w)")


_LEXIQUE = [(t, _motif_terme(t)) for t in LEXIQUE_INTERDIT_FR + LEXIQUE_INTERDIT_AR]


def valeurs_candidat(candidat) -> list[str]:
    """Valeurs propres au candidat interdites en sortie : libellé du sexe, région, date de
    naissance (JJ/MM/AAAA et AAAA-MM-JJ)."""
    out = []
    if candidat.sexe:
        out.append(str(candidat.get_sexe_display()))
    if candidat.region:
        out.append(candidat.region)
    if candidat.date_naissance:
        out += [f"{candidat.date_naissance:%d/%m/%Y}", candidat.date_naissance.isoformat()]
    return out


def termes_interdits(textes: Iterable[str], valeurs: Iterable[str] = ()) -> list[str]:
    """Termes du lexique (ou valeurs du candidat) trouvés dans les textes : liste vide si la
    sortie est conforme. Comparaison en mot entier, sans accents ni casse."""
    trouves: list[str] = []
    valeurs = [v for v in valeurs if v and v.strip()]
    for texte in textes:
        if not texte:
            continue
        norm = normaliser(texte)
        for terme, motif in _LEXIQUE:
            if terme not in trouves and motif.search(norm):
                trouves.append(terme)
        for valeur in valeurs:
            if "/" in valeur or ("-" in valeur and valeur[:4].isdigit()):  # date : telle quelle
                present = valeur in texte
            else:
                present = bool(_motif_terme(valeur).search(norm))
            if present and "valeur du candidat" not in trouves:
                trouves.append("valeur du candidat")
    return trouves

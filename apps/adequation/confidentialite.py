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
# Retrait **non destructif** : jamais toute une ligne sur un simple mot. Deux familles :
# - libellés (« Situation familiale : », « Né(e) le », « Âge : », « Santé : »…) : le libellé et
#   sa valeur sont retirés, la valeur s'arrêtant à la fin de ligne, à un séparateur (« — », « | »,
#   « ; », « • », virgule) ou à 60 caractères (« Chargée RH — Née le … » garde « Chargée RH — ») ;
# - expressions autonomes (« mariée », « 2 enfants », « Mme », « mère de famille », âge
#   « 34 ans » en contexte personnel) : seule l'expression est retirée.
# « Marie » (prénom), « Master Santé publique », « ateliers pour enfants » ou « 5 ans
# d'expérience » ne sont jamais retirés.

_COURTE = r"[^\n,;|•·—–]{0,60}"  # valeur d'un libellé : bornée
_ADRESSE = r"[^\n;|•·—–]{0,100}"  # une adresse contient des virgules

_LIBELLES_FR = [
    (r"\bsituation\s+(?:familiale|matrimoniale|de\s+famille)\b\s*:?", _COURTE),
    (r"\bn(?:ée?|é\(e\)|ee)\s+(?:le|en|à)\b", _COURTE),  # jamais « ne le »
    (r"\bdate\s+(?:et\s+lieu\s+)?de\s+naissance\b\s*:?", _COURTE),
    (r"\blieu\s+de\s+naissance\b\s*:?", _COURTE),
    (r"\b[âa]ge\s*:", _COURTE),
    (r"\b[âa]g[ée]e?s?\s+de\s+\d{1,2}\s*ans\b", ""),
    (r"\bsexe\s*:", _COURTE),
    (r"\bgenre\s*:", _COURTE),
    (r"\bcivilit[ée]\s*:", _COURTE),
    (r"\bnationalit[ée]s?\s*:", _COURTE),
    (r"\bnationalit[ée]\s+(?=\w+(?:aine|aise|ienne|ane|ise|que)\b)", _COURTE),
    (r"\breligion\s*:", _COURTE),
    (r"\bconfession\s*:", _COURTE),
    (r"\b(?:[ée]tat\s+de\s+)?sant[ée]\s*:", _COURTE),
    (r"\bhandicap\w*\s*:", _COURTE),
    (r"\bRQTH\b", _COURTE),
    (r"\badresse(?:\s+(?:postale|personnelle))?\s*:", _ADRESSE),
    (r"\bdomicile\s*:", _ADRESSE),
    (r"\bdomicili[ée]e?\s+(?:à|au|a)\b", _COURTE),
    (
        r"\b\d{1,4}\s*(?:bis|ter)?\s*,?\s*(?:rue|avenue|av\.|boulevard|bd|all[ée]e|impasse"
        r"|lotissement|lot|r[ée]sidence|quartier|hay|derb|appt|appartement)\b",
        _ADRESSE,
    ),
    (r"\bphoto(?:graphie)?(?:\s+d['’]identit[ée])?\s*:", _COURTE),
]
_EXPRESSIONS_FR = [
    r"\b(?:Mme|Mlle|Madame|Mademoiselle|Monsieur)\b\.?",
    r"(?<!\w)M\.(?=\s)",
    r"\bmari(?:ée?s?|ees?)\b",  # « marié(e)(s) », jamais « Marie »
    r"\bc[ée]libataires?\b",
    r"\bdivorc(?:ée?s?|ees?)\b",
    r"\bveu(?:f|ve)s?\b",
    r"\bpacs(?:ée?s?|ees?)\b",
    r"\b(?:m[èe]re|p[èe]re)\s+de\s+famille\b",
    r"\b(?:m[èe]re|p[èe]re)\s+de\s+(?:\d{1,2}|un|deux|trois|quatre|cinq|six)\s+enfants?\b",
    r"\b(?:\d{1,2}|un|une|deux|trois|quatre|cinq|six)\s+enfants?\b",
    r"\bsans\s+enfants?\b",
    r"\benceinte\b",
    r"\bgrossesse\b",
    r"\b(?:en\s+situation\s+de\s+handicap|travailleur\s+handicap[ée]e?)\b",
    r"\bphoto\s+d['’]identit[ée]\b",
]
# Équivalents arabes de base (Q14) : libellés, valeur bornée ; à enrichir avec le spécialiste IA.
_LIBELLES_AR = [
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
    "|".join(
        [f"(?:{libelle}){valeur}" for libelle, valeur in _LIBELLES_FR]
        + _EXPRESSIONS_FR
        + [f"{re.escape(m)}{_COURTE}" for m in _LIBELLES_AR]
    ),
    re.IGNORECASE,
)
#: Âge en contexte personnel (« 34 ans », « (34 ans) ») ; jamais une durée (« 12 ans
#: d'expérience », « 10 ans dans la banque », « Expérience : 12 ans »).
_AGE = re.compile(
    r"\b(?:1[6-9]|[2-7]\d)\s*ans\b"
    r"(?!\s*(?:d['’]|de\b|des\b|du\b|dans\b|en\b|chez\b|au\b|aux\b|à\b|a\b|comme\b|sur\b"
    r"|pour\b|of\b|ou\b|et\s+plus|minimum|maximum|d\s))",
    re.IGNORECASE,
)
_CONTEXTE_DUREE = re.compile(r"exp[ée]rience|anciennet[ée]|pendant|durant|depuis", re.IGNORECASE)


def _retirer_age(texte: str) -> str:
    def remplacer(m: re.Match[str]) -> str:
        debut_ligne = texte.rfind("\n", 0, m.start()) + 1
        avant = texte[max(debut_ligne, m.start() - 40) : m.start()]
        return m.group(0) if _CONTEXTE_DUREE.search(avant) else RETRAIT

    return _AGE.sub(remplacer, texte)


def _formats_date(d: date) -> list[str]:
    return [f"{d:%d/%m/%Y}", f"{d:%d-%m-%Y}", f"{d:%d.%m.%Y}", d.isoformat()]


def retirer_donnees_sensibles(
    texte: str, *, date_naissance: date | None = None, valeurs: Iterable[str] = ()
) -> str:
    """Remplace par ``[DONNÉE RETIRÉE]`` les segments du CV indiquant date ou lieu de naissance,
    âge, sexe ou civilité, situation familiale, enfants, nationalité, religion, adresse, santé ou
    handicap, et la mention d'une photo (segments bornés, jamais toute une ligne sur un simple
    mot) ; puis la date de naissance connue du candidat (tous formats usuels) et les ``valeurs``
    connues à ne jamais envoyer (ville, région…)."""
    texte = _SEGMENT_SENSIBLE.sub(RETRAIT, texte or "")
    texte = _retirer_age(texte)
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

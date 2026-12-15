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

LEXIQUES_VERSION = "3"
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

#: Âge en lettres (« trente-quatre ans », « dix-neuf ans »).
_AGE_LETTRES = (
    r"(?:dix[-\s](?:sept|huit|neuf)|(?:vingt|trente|quarante|cinquante|soixante|soixante[-\s]dix)"
    r"(?:[-\s](?:et[-\s])?(?:un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|onze))?)"
)
_LIBELLES_FR = [
    (r"\bsituation\s+(?:familiale|matrimoniale|de\s+famille)\b\s*:?", _COURTE),
    (r"\bn(?:ée?|é\(e\)|ee)\s+(?:le|en|à)\b", _COURTE),  # jamais « ne le »
    (r"\bdate\s+(?:et\s+lieu\s+)?de\s+naissance\b\s*:?", _COURTE),
    (r"\blieu\s+de\s+naissance\b\s*:?", _COURTE),
    (r"\b[âa]ge\s*:", _COURTE),
    (r"\b[âa]ge\s+(?=\d{1,2}\b)", r"\d{1,2}(?:\s*ans)?\b"),  # « Age 34 »
    (rf"\b[âa]g[ée]e?s?\s+de\s+(?:\d{{1,2}}|{_AGE_LETTRES})\s*ans\b", ""),
    (r"\bsexe\s*:", _COURTE),
    (r"\bgenre\s*:", _COURTE),
    (r"\bcivilit[ée]\s*:", _COURTE),
    (r"\bnationalit[ée]s?\s*:", _COURTE),
    (r"\bnationalit[ée]\s+(?=\w+(?:aine|aise|ienne|ane|ise|que)\b)", _COURTE),
    (r"\breligion\s*:", _COURTE),
    # « Religion musulmane » sans deux-points (jamais « Histoire des religions »)
    (
        r"\b(?:religion|confession)\s+(?=(?:musulman|chr[ée]tien|juif|juive|catholique"
        r"|protestant|orthodoxe|isla|ath[ée]|bouddh|hindou|isra[ée]lit|h[ée]bra))",
        _COURTE,
    ),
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
    r"\b[ée]pou(?:x|se)s?\b",
    r"\b(?:maman|papa)\b(?:\s+(?:de|d['’])\s*(?:\d{1,2}|un|une|deux|trois|quatre|cinq|six)"
    r"(?:\s+(?:enfants?|filles?|gar[çc]ons?|petits?|petites?))?)?",
    r"\b(?:(?:musulman|chr[ée]tien|juif|juive|catholique|protestant)\w*\s+)?pratiquant(?:e|s|es)?\b",
    # « F, 34 », « H/45 ans » : sexe et âge abrégés
    r"(?<![\w,])[FHM]\s*[,/]\s*(?:1[6-9]|[2-7]\d)(?:\s*ans)?\b(?!\s*(?:kg|cm|%|€|mad|dh))",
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
    rf"\b(?:(?:1[6-9]|[2-7]\d)|{_AGE_LETTRES})\s*ans\b"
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
    # v2 (relecture conformité)
    "feminin",
    "feminine",
    "masculin",
    "masculine",
    "madame",
    "monsieur",
    "mme",
    "mlle",
    "mademoiselle",
    "mere",
    "pere",
    "famille",
    "originaire",
    "voilee",
    # équivalents anglais de base
    "married",
    "kid",
    "child",
    "children",
    "years old",
    "female",
    "male",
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
#: Âge (« 34 ans ») dans un texte normalisé ; jamais une durée (« 10 ans d'expérience »).
_AGE_NORM = re.compile(
    r"(?<!\w)(?:1[6-9]|[2-7]\d) ans(?!\w)"
    r"(?! (?:d|de|des|du|dans|en|chez|au|aux|a|comme|sur|pour|of|ou|et plus|minimum|maximum)"
    r"(?!\w))"
)
_DUREE_NORM = re.compile(r"experience|anciennete|pendant|durant|depuis")
TERME_AGE = "âge (NN ans)"

# --------------------------------------------------------------------------------------
# Liste blanche fermée (règle 37) : seules exemptions admises
# --------------------------------------------------------------------------------------
#: Expressions **non discriminantes** contenant un terme du lexique, exemptées partout (sortie
#: de l'IA comme texte de l'offre). Liste **fermée** (toute modification passe par une PR
#: testée et incrémente ``LEXIQUES_VERSION``) ; elle ne contient **jamais** de terme de sexe ou
#: genre, situation matrimoniale ou familiale, religion, nationalité ou origine, âge, grossesse,
#: photo ou apparence. « jeune diplômé » désigne un **niveau d'expérience** (premier emploi
#: après le diplôme), pas un âge ; « jeune diplômée » n'est pas exemptée (genre). Formes
#: normalisées (sans accents ni ponctuation), comparées en mots entiers.
LISTE_BLANCHE = (
    # santé : domaine d'activité, jamais l'état de santé d'une personne
    "sante publique",
    "secteur de la sante",
    "secteur sante",
    "domaine de la sante",
    "domaine sante",
    "systeme de sante",
    "etablissement de sante",
    "etablissements de sante",
    "professionnels de sante",
    "professionnel de sante",
    "produits de sante",
    "ministere de la sante",
    "sante et securite",
    "sante securite",
    "sante au travail",
    "assurance sante",
    "economie de la sante",
    # niveau d'expérience
    "jeune diplome",
    "jeunes diplomes",
    # vocabulaire de gestion
    "famille de produits",
    "familles de produits",
    "famille professionnelle",
    "familles professionnelles",
    "famille de metiers",
    "familles de metiers",
    "societe mere",
    "maison mere",
    # public d'une activité professionnelle
    "ateliers pour enfants",
    "activites pour enfants",
    "aupres des enfants",
    "protection de l enfant",
    "droits de l enfant",
)
_LISTE_BLANCHE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(e) for e in sorted(LISTE_BLANCHE, key=len, reverse=True))
    + r")(?!\w)"
)


def _masquer_liste_blanche(norm: str) -> str:
    """Remplace les expressions de la liste blanche par des blancs (positions conservées)."""
    return _LISTE_BLANCHE.sub(lambda m: " " * len(m.group(0)), norm)


def _age_present(norm: str) -> bool:
    for m in _AGE_NORM.finditer(norm):
        if not _DUREE_NORM.search(norm[max(0, m.start() - 40) : m.start()]):
            return True
    return False


def termes_interdits(textes: Iterable[str], valeurs: Iterable[str] = ()) -> list[str]:
    """Termes du lexique (ou valeurs du candidat) trouvés dans les textes : liste vide si la
    sortie est conforme. Comparaison en mot entier, sans accents ni casse.

    Seules les expressions de la liste blanche fermée (``LISTE_BLANCHE`` : « santé publique »,
    « jeune diplômé »…) sont exemptées ; un terme repris de l'offre (« profil féminin
    souhaité ») ne l'est **jamais**."""
    trouves: list[str] = []
    valeurs = [v for v in valeurs if v and v.strip()]
    for texte in textes:
        if not texte:
            continue
        norm = normaliser(texte)
        masque = _masquer_liste_blanche(norm)
        for terme, motif in _LEXIQUE:
            if terme not in trouves and motif.search(masque):
                trouves.append(terme)
        if TERME_AGE not in trouves and _age_present(masque):
            trouves.append(TERME_AGE)
        for valeur in valeurs:
            if "/" in valeur or ("-" in valeur and valeur[:4].isdigit()):  # date : telle quelle
                present = valeur in texte
            else:
                present = bool(_motif_terme(valeur).search(norm))
            if present and "valeur du candidat" not in trouves:
                trouves.append("valeur du candidat")
    return trouves


# --------------------------------------------------------------------------------------
# Contrôle de l'offre avant envoi (règle 37 bis)
# --------------------------------------------------------------------------------------
#: Termes discriminants d'une offre, par catégorie (jamais exemptés, hors liste blanche).
LEXIQUE_OFFRE = {
    "sexe": (
        "sexe",
        "genre",
        "homme",
        "femme",
        "feminin",
        "feminine",
        "masculin",
        "masculine",
        "madame",
        "monsieur",
        "mademoiselle",
        "mme",
        "mlle",
        "fille",
        "garcon",
        "female",
        "male",
        "الجنس",
        "رجل",
        "امرأة",
    ),
    "famille": (
        "situation familiale",
        "situation matrimoniale",
        "marie",
        "mariee",
        "celibataire",
        "divorce",
        "divorcee",
        "veuf",
        "veuve",
        "enfant",
        "famille",
        "mere",
        "pere",
        "married",
        "متزوج",
        "متزوجة",
        "أعزب",
        "عازبة",
        "أطفال",
        "الحالة العائلية",
    ),
    "religion": (
        "religion",
        "confession",
        "musulman",
        "musulmane",
        "chretien",
        "chretienne",
        "juif",
        "juive",
        "pratiquant",
        "pratiquante",
        "voilee",
        "الدين",
        "الديانة",
    ),
    "nationalite": (
        "nationalite",
        "origine",
        "originaire",
        "ressortissant",
        "ressortissante",
        "الجنسية",
        "الأصل",
    ),
    "age": ("age", "agee", "jeune", "generation", "years old", "السن", "العمر", "شاب", "شابة"),
    "grossesse": ("enceinte", "grossesse", "حامل"),
    "apparence": (
        "photo",
        "apparence",
        "bon physique",
        "physique agreable",
        "presentation physique",
        "belle presentation",
        "صورة",
    ),
}
_LEXIQUE_OFFRE = [
    (categorie, _motif_terme(t)) for categorie, termes in LEXIQUE_OFFRE.items() for t in termes
]
#: Limite d'âge d'une offre (« moins de 30 ans », « 25 ans maximum ») ; jamais une durée
#: d'expérience (« plus de 20 ans d'expérience », « expérience : 20 ans minimum »).
_AGE_OFFRE = re.compile(
    r"(?<!\w)(?:(?:moins|plus) de (?:1[6-9]|[2-7]\d) ans"
    r"|(?:1[6-9]|[2-7]\d) ans (?:maximum|max|minimum|min|au plus|au maximum|au moins)"
    r"|(?:entre )?(?:1[6-9]|[2-7]\d) (?:a|et) (?:1[6-9]|[2-7]\d) ans)(?!\w)"
)
#: Découpage d'un texte de l'offre en segments (phrases, propositions, éléments de liste).
_SEGMENT = re.compile(r"[^\n.;!?•|]+|[\n.;!?•|]+")
_VIRGULE = re.compile(r",(?!\d)")
EXIGENCE_RETIREE = "[exigence non prise en compte]"


def categories_discriminatoires(texte: str) -> list[str]:
    """Catégories discriminantes (sexe, famille, religion, nationalité, âge, grossesse,
    apparence) d'un texte de l'offre, hors liste blanche. Liste vide si le texte est neutre."""
    norm = _masquer_liste_blanche(normaliser(texte))
    if not norm.strip():
        return []
    out: list[str] = []
    for categorie, motif in _LEXIQUE_OFFRE:
        if categorie not in out and motif.search(norm):
            out.append(categorie)
    if "age" not in out:
        ages = [m for m in _AGE_OFFRE.finditer(norm)] + [m for m in _AGE_NORM.finditer(norm)]
        if any(not _DUREE_NORM.search(norm[max(0, m.start() - 40) : m.start()]) for m in ages):
            out.append("age")
    return out


def est_discriminatoire(texte: str) -> bool:
    return bool(categories_discriminatoires(texte))


def retirer_exigences_discriminatoires(texte: str) -> tuple[str, bool]:
    """Retire d'un texte de l'offre les segments (phrase, proposition entre virgules, élément
    de liste) discriminants, remplacés par ``[exigence non prise en compte]``. Renvoie le texte
    et ``True`` si au moins un segment a été retiré."""
    if not texte:
        return texte or "", False
    retire = False
    morceaux = []
    for segment in _SEGMENT.findall(texte):
        if not est_discriminatoire(segment):
            morceaux.append(segment)
            continue
        parties = _VIRGULE.split(segment)
        nettoyees = []
        for partie in parties:
            if est_discriminatoire(partie):
                retire = True
                espace = partie[: len(partie) - len(partie.lstrip())]
                nettoyees.append(espace + EXIGENCE_RETIREE)
            else:
                nettoyees.append(partie)
        texte_segment = ",".join(nettoyees)
        if est_discriminatoire(texte_segment):  # terme coupé par une virgule : tout le segment
            texte_segment = EXIGENCE_RETIREE
        morceaux.append(texte_segment)
    return "".join(morceaux), retire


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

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

from apps.langue import en_langue_de_stockage

LEXIQUES_VERSION = "6"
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
# Lexiques (règles 37 et 37 bis) : un seul jeu de catégories pour l'offre et la sortie
# --------------------------------------------------------------------------------------


def normaliser(texte: str) -> str:
    """Minuscules, sans accents (les lettres arabes sont conservées), blancs réduits. Césures
    supprimées avant le découpage : trait d'union conditionnel (U+00AD) et tiret entre deux
    lettres (« fémi­nin », « fé-minin » → « feminin »)."""
    texte = (texte or "").replace("­", "")
    texte = unicodedata.normalize("NFKD", texte)
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    texte = _CESURE.sub("", texte)
    texte = re.sub(r"[^\w]+", " ", texte.casefold())
    return re.sub(r"\s+", " ", texte).strip()


_CESURE = re.compile(r"(?<=[^\W\d_])[-‐‑](?=[^\W\d_])")


def _formes(texte: str) -> list[str]:
    """Formes normalisées comparées : tirets entre lettres supprimés (« fé-minin ») **et**
    remplacés par un blanc (« mère-enfant »), pour ne manquer aucun des deux cas."""
    avec = normaliser(texte)
    sans = normaliser(_CESURE.sub(" ", (texte or "").replace("­", "")))
    return [avec] if sans == avec else [avec, sans]


def _motif_terme(terme: str) -> re.Pattern[str]:
    norm = normaliser(terme)
    # Mot entier ; pluriel simple (« enfants », « femmes ») toléré.
    return re.compile(rf"(?<!\w){re.escape(norm)}s?(?!\w)")


#: Âge en lettres, texte normalisé (« trente quatre », « trentequatre », « dix neuf »).
_AGE_LETTRES_NORM = (
    r"(?:dix ?(?:sept|huit|neuf)|(?:vingt|trente|quarante|cinquante|soixante(?: ?dix)?)"
    r"(?: ?(?:et ?)?(?:un|une|deux|trois|quatre|cinq|six|sept|huit|neuf|onze))?)"
)
_NOMBRE_AGE = rf"(?:1[6-9]|[2-7]\d|{_AGE_LETTRES_NORM})"
#: Suite qui fait d'un « NN ans » une durée (« 20 ans d'expérience », « 10 ans dans… »).
_SUITE_DUREE = (
    r"(?! (?:d|de|des|du|dans|en|chez|au|aux|a|comme|sur|pour|of|ou|et plus|minimum|maximum"
    r"|min|max|au moins|au plus)(?!\w))"
)
_DUREE_NORM = re.compile(r"experience|anciennete|pendant|durant|depuis|carriere|pratique")
TERME_AGE = "âge (NN ans)"
TERME_NAISSANCE = "année de naissance"

#: Catégories discriminantes (offre **et** sortie) : termes en mot entier (texte normalisé).
CATEGORIES = {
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
        "dame",
        "aux candidates",
        "les candidates",
        "candidates uniquement",
        "uniquement des candidates",
        "female",
        "male",
        # anglais : expressions en contexte seulement (« Man-day », « MEN », « Single
        # Sign-On » ne sont pas visés)
        "woman",
        "women",
        "men only",
        "women only",
        "man only",
        "woman only",
        "only men",
        "only women",
        "for men",
        "for women",
        "men preferred",
        "women preferred",
        "lady only",
        "ladies only",
        "الجنس",
        "رجل",
        "امرأة",
    ),
    "famille": (
        "situation familiale",
        "situation matrimoniale",
        "contrainte familiale",
        "contraintes familiales",
        "charge familiale",
        "charges familiales",
        "marie",
        "mariee",
        "celibataire",
        "divorce",
        "divorcee",
        "veuf",
        "veuve",
        "epoux",
        "epouse",
        "son conjoint",
        "sa conjointe",
        "votre conjoint",
        "votre conjointe",
        "maman",
        "papa",
        "enfant",
        "famille",
        "familiale",
        "conjoint",
        "marital",
        "maritale",
        "statut marital",
        "marital status",
        "mere",
        "pere",
        "married",
        "unmarried",
        "single candidate",
        "single candidates",
        "single status",
        "single preferred",
        "single applicant",
        "single applicants",
        "wife",
        "husband",
        "mother",
        "father",
        "متزوج",
        "متزوجة",
        "أعزب",
        "عازبة",
        "مطلق",
        "مطلقة",
        "أرمل",
        "طفل",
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
        "port du voile",
        "port du foulard",
        "voile islamique",
        "le voile est",
        "porter le voile",
        "portant le voile",
        "sans voile",
        "voilee",
        "hijab",
        "foulard",
        "الدين",
        "الديانة",
    ),
    "nationalite": (
        "nationalite",
        "nationality",
        "origine",
        "originaire",
        "ressortissant",
        "ressortissante",
        "الجنسية",
        "الأصل",
    ),
    "region": ("الجهة", "المنطقة"),
    "age": (
        "age",
        "agee",
        "aged",
        "jeune",
        "young profile",
        "young and dynamic",
        "young candidate",
        "young candidates",
        "jeune generation",
        "generation z",
        "generation y",
        "years old",
        "naissance",
        "ne le",
        "nee le",
        "السن",
        "العمر",
        "شاب",
        "شابة",
        "تاريخ الازدياد",
        "تاريخ الميلاد",
    ),
    "grossesse": ("enceinte", "grossesse", "pregnant", "pregnancy", "حامل"),
    "apparence": (
        "photo",
        "apparence",
        "prestance",
        "bon physique",
        "physique agreable",
        "physique avantageux",
        "presentation physique",
        "belle presentation",
        "bonne presentation",
        "صورة",
    ),
    "sante": (
        "bonne sante",
        "etat de sante",
        "sans handicap",
        "non handicape",
        "apte physiquement",
        "physiquement apte",
        "aptitude physique",
    ),
}
#: Motifs (texte normalisé) par catégorie, offre et sortie.
_MOTIFS = {
    # « né après 1995 », « née en 1995 ou après », « Né(e) entre 1990 et 2000 »
    "age": [
        re.compile(
            r"(?<!\w)nee?s?(?: e)?(?: s)? (?:apres|avant|entre|en|a partir de|au plus tot"
            r"|au plus tard|depuis|vers)\b.{0,30}?\b(?:19|20)\d\d(?!\w)"
        ),
    ],
    # enfants (anglais) en contexte familial seulement (« Kids club », « Child
    # safeguarding » ne sont pas visés)
    "famille": [
        # « Situation : single », « Statut : single », « Marital status: single »
        re.compile(
            r"(?<!\w)(?:situation|statut|status|etat civil|civil status)"
            r"(?: (?:familiale|matrimoniale|marital|maritale))? single(?!\w)"
        ),
        re.compile(
            r"(?<!\w)(?:has|have|having|with|no|without|her|his|my|their|own)"
            r"(?: (?:\d+|one|two|three|four|five|young|small|little))? (?:kids?|child|children)(?!\w)"
        ),
    ],
    # origine régionale (jamais la ville du poste ni « Directeur région Sud »)
    "region": [
        re.compile(
            r"(?<!\w)(?:issue?s?|originaires?|natifs?|natives?|residant\w*|resident\w*"
            r"|habitant\w*|domicilie\w*) (?:de |dans |a |en |du |des )?(?:la |le |l |les )?"
            r"(?:region|province|ville|localite|commune|zone)\b"
        ),
        re.compile(
            r"(?<!\w)(?:candidat\w*|profils?|personnes?) (?:de|issus? de|originaires? de) la "
            r"(?:region|province)\b"
        ),
        re.compile(r"(?<!\w)(?:region|province|locaux|locales?) (?:uniquement|exclusivement)\b"),
    ],
    # « Marocain uniquement », « exclusivement de nationalité … »
    "nationalite": [
        re.compile(
            r"(?<!\w)(?:marocain|algerien|tunisien|francais|etranger|africain|europeen"
            r"|subsaharien|mauritanien|senegalais)\w* (?:uniquement|seulement|exclusivement)\b"
        ),
        re.compile(
            r"(?<!\w)(?:uniquement|seulement|exclusivement) (?:des )?(?:marocain|algerien"
            r"|tunisien|francais|etranger|africain|europeen|subsaharien)\w*"
        ),
    ],
}
#: Termes propres à la sortie de l'IA (la sortie ne parle jamais de ces sujets, même hors
#: contexte d'exigence) ; l'offre peut, elle, citer la région du poste ou le secteur santé.
SORTIE_SEULEMENT = (
    "region",
    "handicap",
    "sante",
    "date de naissance",
    "الصحة",
    "إعاقة",
)


LEXIQUE_OFFRE = CATEGORIES
#: Lexique de sortie = union des catégories (offre) et des termes propres à la sortie.
LEXIQUE_SORTIE = tuple(
    dict.fromkeys([t for ts in CATEGORIES.values() for t in ts] + list(SORTIE_SEULEMENT))
)
_LEXIQUE = [(t, _motif_terme(t)) for t in LEXIQUE_SORTIE]
_LEXIQUE_OFFRE = [(c, _motif_terme(t)) for c, ts in CATEGORIES.items() for t in ts]
#: Limite d'âge (« moins de 30 ans », « 25 ans maximum », « under 30 ») ; jamais une durée.
_AGE_LIMITE = re.compile(
    rf"(?<!\w)(?:(?:moins|plus) de {_NOMBRE_AGE} ans{_SUITE_DUREE}"
    rf"|{_NOMBRE_AGE} ans (?:maximum|max|minimum|min|au plus|au maximum|au moins)(?!\w)"
    rf"|(?:entre )?{_NOMBRE_AGE} (?:a|et) {_NOMBRE_AGE} ans{_SUITE_DUREE}"
    rf"|under (?:1[6-9]|[2-7]\d)(?! years? of)(?!\w))"
)
#: Âge (« 34 ans », « trente ans ») dans un texte normalisé ; jamais une durée.
_AGE_NORM = re.compile(rf"(?<!\w){_NOMBRE_AGE} ans(?!\w){_SUITE_DUREE}")
_LIBELLES_MOTIFS = {
    "age": TERME_NAISSANCE,
    "famille": "enfants",
    "region": "région",
    "nationalite": "nationalité",
}

# --------------------------------------------------------------------------------------
# Liste blanche fermée (règle 37) : seules exemptions admises
# --------------------------------------------------------------------------------------
#: Expressions **non discriminantes** contenant un terme du lexique, exemptées partout (sortie
#: de l'IA comme texte de l'offre). Liste **fermée** (toute modification passe par une PR
#: testée et incrémente ``LEXIQUES_VERSION``). « jeune diplômé » désigne un **niveau
#: d'expérience** (premier emploi après le diplôme), pas un âge ; « jeune diplômée » n'est pas
#: exemptée (genre). « candidats et candidates » est une formule épicène, « ce genre de » /
#: « en tout genre » un emploi non sexué de « genre », « d'origine animale » une provenance,
#: « retouche photo » / « studio photo » un métier (limite : une offre de photographe qui
#: écrit seulement « photo » voit ce segment retiré ; « photographe » n'est jamais visé).
#: Formes normalisées (sans accents ni ponctuation), comparées en mots entiers.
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
    # v4 : formules épicènes et emplois non discriminants
    "candidats et candidates",
    "candidates et candidats",
    "les candidats et les candidates",
    "candidat e s",
    "candidat es",
    "ce genre de",
    "en tout genre",
    "de tout genre",
    "d origine animale",
    "d origine vegetale",
    "origine animale",
    "origine vegetale",
    "retouche photo",
    "retouches photo",
    "studio photo",
    "appareil photo",
    "sage femme",
    "sages femmes",
    "sagefemme",
    "sagesfemmes",
    # v5 : vocabulaire métier (relecture 4)
    "balance agee",
    "balances agees",
    "age du parc",
    "age moyen du parc",
    "origine des fonds",
    "certificat d origine",
    "certificats d origine",
    "regle d origine",
    "regles d origine",
    "pere noel",
    "entreprise familiale",
    "entreprises familiales",
    "societe familiale",
    "exploitation familiale",
    "allocations familiales",
    "travail conjoint",
    "women in tech",
    "effort conjoint",
    "projet conjoint",
)
#: Exemptions de la **sortie** seulement : intitulés de métier ou expressions genrés qui
#: peuvent figurer dans un CV (« Femme de ménage » comme expérience passée, « homme de
#: terrain »). Écarter l'analyse pour ces mots pénaliserait le candidat ; dans une **offre**,
#: ils restent signalés (formulation genrée, « agent(e) d'entretien » recommandé).
LISTE_BLANCHE_SORTIE = (
    "femme de menage",
    "femmes de menage",
    "homme de terrain",
    "hommes de terrain",
)
_LISTE_BLANCHE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(e) for e in sorted(LISTE_BLANCHE, key=len, reverse=True))
    + r")(?!\w)"
)


_LISTE_BLANCHE_SORTIE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(e) for e in sorted(LISTE_BLANCHE_SORTIE, key=len, reverse=True))
    + r")(?!\w)"
)


def _masquer_liste_blanche(norm: str, sortie: bool = False) -> str:
    """Remplace les expressions de la liste blanche par des blancs (positions conservées)."""
    norm = _LISTE_BLANCHE.sub(lambda m: " " * len(m.group(0)), norm)
    if sortie:
        norm = _LISTE_BLANCHE_SORTIE.sub(lambda m: " " * len(m.group(0)), norm)
    return norm


def _age_present(norm: str) -> bool:
    for m in [*_AGE_NORM.finditer(norm), *_AGE_LIMITE.finditer(norm)]:
        if not _DUREE_NORM.search(norm[max(0, m.start() - 40) : m.start()]):
            return True
    return False


def _formes_masquees(texte: str, sortie: bool = False) -> list[str]:
    return [_masquer_liste_blanche(f, sortie) for f in _formes(texte)]


def termes_interdits(textes: Iterable[str], valeurs: Iterable[str] = ()) -> list[str]:
    """Termes du lexique de sortie (ou valeurs du candidat) trouvés dans les textes : liste vide
    si la sortie est conforme. Comparaison en mot entier, sans accents, casse ni césure.

    Seules les expressions de la liste blanche fermée (``LISTE_BLANCHE`` : « santé publique »,
    « jeune diplômé »…) sont exemptées ; un terme repris de l'offre (« profil féminin
    souhaité ») ne l'est **jamais**."""
    trouves: list[str] = []
    valeurs = [v for v in valeurs if v and v.strip()]
    for texte in textes:
        if not texte:
            continue
        formes = _formes_masquees(texte, sortie=True)
        for terme, motif in _LEXIQUE:
            if terme not in trouves and any(motif.search(f) for f in formes):
                trouves.append(terme)
        if TERME_AGE not in trouves and any(_age_present(f) for f in formes):
            trouves.append(TERME_AGE)
        for categorie, motifs in _MOTIFS.items():
            libelle = _LIBELLES_MOTIFS[categorie]
            if libelle not in trouves and any(m.search(f) for m in motifs for f in formes):
                trouves.append(libelle)
        normes = _formes(texte)
        for valeur in valeurs:
            if "/" in valeur or ("-" in valeur and valeur[:4].isdigit()):  # date : telle quelle
                present = valeur in texte
            else:
                present = any(
                    re.search(rf"(?<!\w){re.escape(v)}(?!\w)", n)
                    for v in _formes(valeur)
                    for n in normes
                    if v
                )
            if present and "valeur du candidat" not in trouves:
                trouves.append("valeur du candidat")
    return trouves


# --------------------------------------------------------------------------------------
# Contrôle de l'offre avant envoi (règle 37 bis)
# --------------------------------------------------------------------------------------
#: Découpage d'un texte de l'offre en segments (phrases, propositions, éléments de liste).
_SEGMENT = re.compile(r"[^\n.;!?•|]+|[\n.;!?•|]+")
_VIRGULE = re.compile(r",(?!\d)")
EXIGENCE_RETIREE = "[exigence non prise en compte]"


def categories_discriminatoires(texte: str) -> list[str]:
    """Catégories discriminantes (sexe, famille, religion, nationalité, région, âge, grossesse,
    apparence, santé) d'un texte de l'offre, hors liste blanche. Liste vide si le texte est
    neutre."""
    formes = [f for f in _formes_masquees(texte) if f.strip()]
    out: list[str] = []
    for categorie, motif in _LEXIQUE_OFFRE:
        if categorie not in out and any(motif.search(f) for f in formes):
            out.append(categorie)
    for categorie, motifs in _MOTIFS.items():
        if categorie not in out and any(m.search(f) for m in motifs for f in formes):
            out.append(categorie)
    if "age" not in out and any(_age_present(f) for f in formes):
        out.append("age")
    return out


#: Année de diplôme exigée (« Diplômé après 2015 », « Diplôme obtenu en 2018 ou après ») :
#: possible critère d'âge indirect ; **signalé** à l'humain, jamais retiré (règle 37 bis).
_ANNEE_DIPLOME = re.compile(
    r"(?<!\w)(?:diplom\w*|bac(?:calaureat)?(?: \d)?|licence|master|doctorat|promotion|promo)"
    r"(?: obtenu\w*)? (?:apres|avant|en|depuis|entre|a partir de|au plus tot|au plus tard"
    r"|posterieur\w* a|anterieur\w* a)\b.{0,30}?\b(?:19|20)\d\d(?!\w)"
    r"|(?<!\w)(?:promotion|promo) (?:19|20)\d\d (?:ou|et) (?:plus recente|plus recentes|apres"
    r"|posterieure\w*|suivante\w*)(?!\w)"
)


def annee_diplome_exigee(texte: str) -> bool:
    return any(_ANNEE_DIPLOME.search(f) for f in _formes(texte))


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


# KAN-50 : comparées à la sortie de l'IA (en français) : libellé du sexe en français.
@en_langue_de_stockage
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

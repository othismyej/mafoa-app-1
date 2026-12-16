"""Contrôle de conformité des critères d'une grille (KAN-47, règles 9, 10 et 12).

Réutilise le lexique « offre » de KAN-43 (``categories_discriminatoires``, liste blanche
comprise) et lui ajoute un **complément propre aux critères**, versionné à part
(``COMPLEMENT_VERSION``) pour ne pas modifier les résultats ni la version des lexiques de
l'analyse d'adéquation (``LEXIQUES_VERSION``). Un critère porte sur la **personne** notée :
« pratique religieuse », « domicile à Laâyoune », « corpulence » ou « jeunesse du profil » y sont
toujours discriminants, alors qu'une offre peut citer le secteur du handicap ou la région du
poste.

Trois niveaux :

- **refus** (catégorie discriminante) : lexique KAN-43 + ``COMPLEMENT`` + critère réduit à
  « Physique » ;
- **avertissement avec confirmation journalisée** (règle 10) : année ou ancienneté de diplôme
  (possible critère d'âge indirect) et termes ambigus d'ancrage local (« local », « régional »,
  « territoire », « habitants ») ;
- **liste blanche des critères** : expressions métier neutres (« contexte régional »,
  « collectivités territoriales », « interventions à domicile »…), masquées avant le
  complément et les avertissements.

Contrôle déterministe ; le journal ne reçoit **que la catégorie**, jamais le texte saisi.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from django.utils.translation import gettext_lazy as _

from apps.adequation.confidentialite import (
    LEXIQUES_VERSION,
    _formes_masquees,
    annee_diplome_exigee,
    categories_discriminatoires,
    normaliser,
)

COMPLEMENT_VERSION = "g4"
#: Version du contrôle inscrite au journal : lexiques KAN-43 + complément des grilles.
CONFORMITE_VERSION = f"{LEXIQUES_VERSION}+{COMPLEMENT_VERSION}"

#: Complément des critères (formes normalisées, mots entiers, pluriel simple toléré).
#: Jamais « region » ni « physique » seuls : ils ne visent la personne qu'en contexte.
COMPLEMENT = {
    "religion": ("religieux", "religieuse", "croyance", "croyances religieuses"),
    "sante": (
        "handicap",
        "handicape",
        "handicapee",
        "maladie chronique",
        "maladies chroniques",
        "sans maladie",
        "absence de maladie",
        "aucune maladie",
        "invalidite",
        "infirmite",
    ),
    "apparence": (
        "beaute",
        "taille et poids",
        "allure",
        # g2
        "taille minimale",
        "taille minimum",
        "taille maximale",
        "poids",
        "corpulence",
        "aspect physique",
        "apparence physique",
        "physique agreable",
        "esthetique",
    ),
    # g2 : résidence et origine géographique de la personne
    "region": (
        "residence",
        "residant",
        "residante",
        "resident",
        "residente",
        "domicile",
        "domicilie",
        "domiciliee",
        "natif",
        "native",
        "natifs",
        "originaire",
        "region du candidat",
        "region de la candidate",
        "region d origine",
        "ville d origine",
        "province d origine",
        "lieu d origine",
        "fils de la region",
        "fille de la region",
        "enfant de la region",
        "enfants de la region",
        "candidat local",
        "candidate locale",
        "candidats locaux",
        "candidates locales",
        "profil local",
        "provenance geographique",
        "origine geographique",
    ),
    # g2 : situation familiale ou matrimoniale
    "famille": (
        "etat civil",
        "matrimonial",
        "matrimoniale",
        "matrimoniaux",
        "sans attache",
        "sans attaches",
    ),
    "sexe": ("feminite", "masculinite", "virilite"),
    "age": ("jeunesse",),
}
#: Complément g3 (contre-relecture B1), fusionné ci-dessous dans ``COMPLEMENT``.
COMPLEMENT_G3 = {
    "region": (
        # lieu de naissance
        "ne a",
        "nee a",
        "ne e a",
        "ne dans",
        "nee dans",
        "ne e dans",
        "natal",
        "natale",
        "natals",
        # lieu de vie
        "vit a",
        "vit au",
        "vit dans",
        "vivant a",
        "vivant au",
        "vivant dans",
        "vivante a",
        "vivante dans",
        "habite",
        "habitee",
        "installe a",
        "installe au",
        "installe dans",
        "installee a",
        "installee dans",
        "etabli a",
        "etablie a",
        "etabli dans",
        "etablie dans",
        "base a",
        "basee a",
        "base au",
        "basee au",
        "lieu d habitation",
        "lieu de residence",
        "lieu de vie",
        "adresse a",
        "adresse au",
        "adresse dans",
        "adresse du candidat",
        "adresse personnelle",
        "domiciliation",
        # origine
        "enracinement",
        "enracine",
        "enracinee",
        "attachement a la region",
        "attachement a la ville",
        "attachement a la province",
    ),
    "nationalite": (
        "tribu",
        "tribal",
        "tribale",
        "tribaux",
        "ethnie",
        "ethnique",
        "sahraoui",
        "sahraouie",
    ),
    "religion": ("hajj", "priere", "ramadan"),
    "famille": ("celibat", "veuvage", "fiance", "fiancee", "mariage"),
    "apparence": (
        "presentation soignee",
        "tenue vestimentaire",
        "look",
        "physionomie",
        "mensurations",
        "visage",
    ),
}
#: Complément g4 (relecture finale) : gentilés, lieu de vie, origine ethnique, santé, famille,
#: religion et apparence.
COMPLEMENT_G4 = {
    "region": (
        "ne en region",
        "nee en region",
        "ne e en region",
        "demeurant",
        "demeurante",
        "demeure a",
        "demeure au",
        "demeure dans",
        "laayouni",
        "laayounie",
        "laayounien",
        "laayounienne",
        "soussi",
        "soussie",
        "tangerois",
        "tangeroise",
        "rifain",
        "rifaine",
        "dakhlaoui",
        "dakhlaouie",
        "gens du sud",
        "gens du nord",
        "gens de la region",
        "personne du cru",
        "du cru",
        "enfant de la region",
        "enfants de la region",
    ),
    "nationalite": ("race", "raciale", "couleur de peau", "teint", "langue maternelle"),
    "sante": ("diabetique", "diabete", "seropositif", "seropositive", "seropositivite"),
    "famille": ("concubinage", "pacse", "pacsee"),
    "grossesse": ("projet de maternite", "desir d enfant", "projet d enfant"),
    "religion": ("pieux", "pieuse", "piete"),
    "apparence": ("barbe", "elegance", "charisme physique", "beaute"),
}
for _cat, _termes in (*COMPLEMENT_G3.items(), *COMPLEMENT_G4.items()):
    COMPLEMENT[_cat] = (*COMPLEMENT.get(_cat, ()), *_termes)

#: Mots désignant un lieu (motifs « issu de … », « candidats de … uniquement »).
_LIEU = (
    r"(?:regions?|provinces?|villes?|communes?|douars?|quartiers?|zones?|sud|nord|localites?|"
    r"wilayas?|prefectures?|territoires?|meme region|meme ville|meme province)"
)
#: Mots après lesquels « issu de X » ne désigne pas une origine géographique.
_NON_ORIGINE = frozenset(
    [
        "un",
        "une",
        "formation",
        "formations",
        "ecole",
        "ecoles",
        "cursus",
        "filiere",
        "filieres",
        "master",
        "licence",
        "universite",
        "universites",
        "institut",
        "instituts",
        "diplome",
        "diplomes",
        "grande",
        "grandes",
        "secteur",
        "secteurs",
        "domaine",
        "domaines",
        "milieu",
        "parcours",
        "etudes",
        "enseignement",
        "programme",
        "programmes",
        "promotion",
        "bac",
        "doctorat",
        "ingenieur",
        "experience",
        "experiences",
        "metier",
        "metiers",
        "profil",
        "profils",
        "niveau",
        "fonction",
        "industrie",
        "entreprise",
        "entreprises",
        "administration",
        "prive",
        "public",
        "cv",
        "dossier",
        "dossiers",
        "attestation",
        "attestations",
        "piece",
        "pieces",
    ]
)
#: Sujets non personnes : « informations issues du CV », « Expérience issue du BTP ».
_SUJETS_NON_PERSONNE = (
    r"(?:informations?|donnees?|elements?|experiences?|resultats?|chiffres?|textes?|"
    r"extraits?|valeurs?|indicateurs?|competences?|connaissances?)"
)
_ART = r"(?: (?:la|le|l|les))?"
_ISSU = re.compile(rf"(?<!\w)issue?s? (?:de|des|du|d){_ART} (\w+)")
_ISSU_NON_PERSONNE = re.compile(rf"(?<!\w){_SUJETS_NON_PERSONNE} issue?s?(?!\w)")
_CANDIDATS_EXCLUSIFS = re.compile(
    rf"(?<!\w)candidat\w* (?:de|des|du|d){_ART} (\w+)(?: \w+){{0,3}}? "
    r"(?:uniquement|exclusivement|seulement)(?!\w)"
)
#: « Priorité aux » + gentilé connu, ou aux candidats locaux / originaires de …
_GENTILES = (
    r"(?:laayouni\w*|sahraoui\w*|soussi\w*|tangerois\w*|rifain\w*|dakhlaoui\w*|"
    r"marrakchi\w*|fassi\w*|rbati\w*|casaoui\w*|oujdi\w*|tetouanais\w*|agadiri\w*|"
    r"guelmimi\w*|smaraoui\w*|amazigh\w*|berbere\w*|gens du (?:sud|nord)|natifs?|"
    r"autochtones?|ressortissants?|locaux|locales|enfants de la region)"
)
_PRIORITE = [
    re.compile(rf"(?<!\w)priorite (?:aux|au|a la|a l|a) {_GENTILES}(?!\w)"),
    re.compile(
        r"(?<!\w)priorite (?:aux|au|a la|a l|a) candidat\w* "
        r"(?:originaires?|locaux|locales?|natifs?|residant\w*|habitant\w*|issue?s?|"
        rf"de la region|de la province|de la ville|du sud|du nord|{_GENTILES})(?!\w)"
    ),
]
#: Sujets non personnes devant « installé / établi / basé » (« Réseau installé dans la
#: commune », « Bilan établi dans les délais », « Solution basée au cloud ») : masqués.
_OBJET_INSTALLE = re.compile(
    r"(?<!\w)(?:reseaux?|equipements?|materiels?|compteurs?|systemes?|stations?|ouvrages?|"
    r"logiciels?|serveurs?|canalisations?|conduites?|pompes?|capteurs?|installations?|"
    r"dispositifs?|infrastructures?|solutions?|outils?|applications?|plateformes?|"
    r"diagnostics?|bilans?|rapports?|documents?|plans?|budgets?|contrats?|devis|etats?|"
    r"inventaires?|constats?|proces verbal|proces verbaux|pv|calendriers?|plannings?|"
    r"cahiers?|dossiers?|certificats?|modeles?|services?|projets?|sites?|bureaux?|"
    r"sieges?|agences?|usines?|unites?)(?: \w+){0,2}? (?:installe|etabli|base)\w*(?!\w)"
)


def _noms_propres(texte: str) -> set[str]:
    """Mots à majuscule initiale (hors premier mot de phrase et sigles), normalisés."""
    out = set()
    for phrase in re.split(r"[.!?;:\n(]", texte or ""):
        mots = re.findall(r"[^\W\d_]+", phrase)
        for mot in mots[1:]:
            if len(mot) > 1 and mot[0].isupper() and not mot.isupper():
                out.add(normaliser(mot))
    return out


def _origine_region(texte: str, formes: list[str]) -> bool:
    """Motifs g4 d'origine : « Issu de Laâyoune », « Issu des provinces du Sud »,
    « Candidats de Laâyoune uniquement », « Priorité aux Laâyounis » ; jamais « Profil issu
    de l'industrie » ni « Données issues des attestations »."""
    propres = _noms_propres(texte)
    lieu = re.compile(rf"{_LIEU}(?!\w)")
    for f in formes:
        if any(m.search(f) for m in _PRIORITE):
            return True
        for motif in (_ISSU, _CANDIDATS_EXCLUSIFS):
            for m in motif.finditer(f):
                if motif is _ISSU and _ISSU_NON_PERSONNE.search(f[: m.start() + 6]):
                    continue
                suivant = m.group(1)
                if lieu.match(f, m.start(1)):
                    return True
                if suivant in _NON_ORIGINE:
                    continue
                if suivant in propres:
                    return True
                # « Issu de … » sans sujet en tête de critère : prudence, refus.
                if motif is _ISSU and not f[: m.start()].strip():
                    return True
    return False


#: Critère réduit à un mot ambigu (« Physique », « Condition physique ») : discriminant comme
#: critère complet, jamais en sous-chaîne (« Licence en physique » reste accepté).
CRITERES_ISOLES = {
    "voile": "religion",
    "le voile": "religion",
    "taille": "apparence",
    "la taille": "apparence",
    "taille du candidat": "apparence",
    "adresse": "region",
    "l adresse": "region",
    "physique": "apparence",
    "le physique": "apparence",
    "belle": "apparence",
    "beau": "apparence",
    "jolie": "apparence",
    "physique du candidat": "apparence",
    "condition physique": "sante",
}

#: Liste blanche **propre aux critères** (formes normalisées) : vocabulaire métier neutre
#: contenant un terme du complément ou un terme ambigu. Masquée avant analyse.
LISTE_BLANCHE_CRITERES = (
    "contexte regional",
    "contexte local",
    "collectivites territoriales",
    "collectivite territoriale",
    "amenagement du territoire",
    "developpement local",
    "developpement regional",
    "developpement territorial",
    "projets regionaux",
    "projet regional",
    "projets locaux",
    "projet local",
    "partenaires locaux",
    "acteurs locaux",
    "elus locaux",
    "reseau local",
    "reseaux locaux",
    "reseau regional",
    "planification regionale",
    "direction regionale",
    "directions regionales",
    "services a domicile",
    "service a domicile",
    "interventions a domicile",
    "intervention a domicile",
    "soins a domicile",
    "aide a domicile",
    "residence hoteliere",
    "residences hotelieres",
    "residence universitaire",
    "residences universitaires",
    "residence touristique",
    "residences touristiques",
    "chef de residence",
    "gestion de residences",
    "physique du batiment",
    "physique appliquee",
    "physique chimie",
    "sciences physiques",
    "esthetique urbaine",
    "poids lourd",
    "poids lourds",
    "permis poids lourds",
    # g4 : faux positifs relevés en relecture finale
    "etabli a partir",
    "etablie a partir",
    "etablis a partir",
    "etablies a partir",
    "etabli dans les delais",
    "etablie dans les delais",
    "etablis dans les delais",
    "etablies dans les delais",
    "de base a",
    "domiciliation bancaire",
    "domiciliations bancaires",
    "mariage de donnees",
    "mariage des donnees",
    "look and feel",
    "reconnaissance de visage",
    "reconnaissance des visages",
    "detection de visage",
    "detection des visages",
    "periode de ramadan",
    "periode du ramadan",
)

#: Termes ambigus d'ancrage local : avertissement avec confirmation journalisée (jamais refus).
AMBIGUS_LOCAL = (
    "local",
    "locale",
    "locaux",
    "localement",
    "regional",
    "regionale",
    "regionaux",
    "territoire",
    "territorial",
    "territoriale",
    "territoriaux",
    "habitant",
    "habitante",
    "proximite",
    # g3 : seuls, ils peuvent viser la personne comme le poste
    "region",
    "province",
    "ville",
    "commune",
)
#: Santé ambiguë (g3) : aptitude ou hygiène de vie, à vérifier (médecine du travail).
AMBIGUS_SANTE = (
    "aptitude medicale",
    "bonne condition physique",
    "endurance physique",
    "non fumeur",
    "non fumeuse",
)
#: Âge ambigu (g3) : « Senior manager » désigne souvent un niveau d'expérience.
AMBIGUS_AGE = ("senior", "seniors", "maturite")


def _motif(terme: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(normaliser(terme))}s?(?!\w)")


_COMPLEMENT = [(cat, _motif(t)) for cat, termes in COMPLEMENT.items() for t in termes]
_AMBIGUS = [_motif(t) for t in AMBIGUS_LOCAL]
_AMBIGUS_SANTE = [_motif(t) for t in AMBIGUS_SANTE]
_AMBIGUS_AGE = [_motif(t) for t in AMBIGUS_AGE]
_LISTE_BLANCHE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(e) for e in sorted(LISTE_BLANCHE_CRITERES, key=len, reverse=True))
    + r")(?!\w)"
)

#: Année ou ancienneté de diplôme (g2), en complément de ``annee_diplome_exigee`` (KAN-43) :
#: « Lauréat après 2016 », « Diplômé depuis moins de 5 ans », « Diplôme récent », « Année
#: d'obtention du diplôme >= 2015 ».
_DIPLOME = r"(?:diplom\w*|laureat\w*|bac(?:calaureat)?|licence|master|doctorat|promotion|promo)"
_ANNEE_DIPLOME_G2 = [
    re.compile(
        r"(?<!\w)laureat\w*(?: \w+){0,2} (?:apres|avant|en|depuis|entre|a partir de"
        r"|au plus tot|au plus tard)\b.{0,30}?\b(?:19|20)\d\d(?!\w)"
    ),
    re.compile(
        r"(?<!\w)(?:diplom\w*|laureat\w*|obtenu\w*)(?: \w+){0,4}? (?:depuis|il y a) "
        r"(?:moins|plus) de \d{1,2} ans?(?!\w)"
    ),
    re.compile(rf"(?<!\w){_DIPLOME} (?:tres |plus )?recents?(?!\w)"),
    re.compile(r"(?<!\w)annees? d obtention(?!\w)"),
    re.compile(r"(?<!\w)date d obtention(?!\w)"),
    # g3
    re.compile(r"(?<!\w)promo(?:tion)?s? (?:tres |plus )?recentes?(?!\w)"),
    re.compile(r"(?<!\w)diplom\w* (?:tres )?recemment(?!\w)"),
    re.compile(r"(?<!\w)(?:fraichement|nouvellement|recemment) diplom\w*"),
    re.compile(r"(?<!\w)laureat\w* (?:de |des )?(?:la |les )?promo(?:tion)?s? (?:19|20)\d\d(?!\w)"),
    # g4
    re.compile(r"(?<!\w)promo(?:tion)?s? (?:19|20)\d\d(?!\w)"),
    re.compile(
        r"(?<!\w)\d{1,2} ans? (?:apres|depuis) (?:le |l |la |son |sa |leur )?"
        r"(?:obtention (?:du |de la |de l )?)?(?:diplom|licence|master|doctorat|bac)\w*"
    ),
    re.compile(r"(?<!\w)diplom\w* (?:il y a peu|depuis peu)(?!\w)"),
]

AVERTISSEMENT_ANNEE = "annee_diplome"
AVERTISSEMENT_LOCAL = "ancrage_local"
AVERTISSEMENT_SANTE = "sante_ambigue"
AVERTISSEMENT_AGE = "age_ambigu"
MESSAGES_AVERTISSEMENT = {
    AVERTISSEMENT_ANNEE: _(
        "Exigence d’année de diplôme : possible critère d’âge indirect, à vérifier."
    ),
    AVERTISSEMENT_LOCAL: _(
        "Référence à un ancrage local ou régional : possible critère d’origine géographique, "
        "à vérifier."
    ),
    AVERTISSEMENT_SANTE: _(
        "Exigence d’aptitude physique ou médicale : possible critère de santé, à vérifier "
        "(l’aptitude médicale relève de la médecine du travail)."
    ),
    AVERTISSEMENT_AGE: _(
        "Référence à la séniorité ou à la maturité : possible critère d’âge, à vérifier "
        "(préférez un nombre d’années d’expérience)."
    ),
}

#: Libellés des catégories dans le message de refus (règle 9).
LIBELLES_CATEGORIES = {
    "sexe": _("le sexe ou le genre"),
    "age": _("l’âge"),
    "region": _("la région ou l’origine géographique"),
    "nationalite": _("la nationalité ou l’origine"),
    "famille": _("la situation familiale ou matrimoniale"),
    "religion": _("la religion"),
    "grossesse": _("la grossesse"),
    "apparence": _("la photo ou l’apparence"),
    "sante": _("la santé ou le handicap"),
}


#: « Adressé à » (verbe, accentué) n'est pas une adresse : « Rapport adressé à la direction ».
_ADRESSE_VERBE = re.compile(r"(?i)(?<!\w)adressé(?:e|s|es)?(?!\w)")


def _masquer(motif: re.Pattern[str], forme: str) -> str:
    return motif.sub(lambda m: " " * len(m.group(0)), forme)


def _formes(texte: str) -> list[str]:
    """Formes normalisées, listes blanches KAN-43 et des critères masquées, ainsi que les
    verbes « adressé » et « installé / établi / basé » à sujet non personne."""
    texte = _ADRESSE_VERBE.sub("transmis", texte or "")
    return [
        f
        for f in (
            _masquer(_OBJET_INSTALLE, _masquer(_LISTE_BLANCHE, x)) for x in _formes_masquees(texte)
        )
        if f.strip()
    ]


def categories_texte(texte: str) -> list[str]:
    """Catégories discriminantes d'un texte de critère (lexique KAN-43 + complément)."""
    if not (texte or "").strip():
        return []
    out = list(categories_discriminatoires(texte))
    formes = _formes(texte)
    for categorie, motif in _COMPLEMENT:
        if categorie not in out and any(motif.search(f) for f in formes):
            out.append(categorie)
    if "region" not in out and _origine_region(texte, formes):
        out.append("region")
    isole = CRITERES_ISOLES.get(normaliser(texte))
    if isole and isole not in out:
        out.append(isole)
    return out


def textes_critere(critere) -> list[str]:
    """Textes analysés d'un critère (dict saisi ou instance) : libellé, description, consignes,
    libellés et descripteurs d'échelle."""
    get = critere.get if isinstance(critere, dict) else lambda k, d="": getattr(critere, k, d)
    textes = [get("libelle", ""), get("description", ""), get("consignes_ia", "")]
    for niveau in get("echelle", None) or []:
        if isinstance(niveau, dict):
            textes += [str(niveau.get("libelle", "")), str(niveau.get("descripteur", ""))]
    return [t for t in textes if t]


def categories_critere(critere) -> list[str]:
    out: list[str] = []
    for texte in textes_critere(critere):
        for c in categories_texte(texte):
            if c not in out:
                out.append(c)
    return out


def annee_diplome_texte(texte: str) -> bool:
    if annee_diplome_exigee(texte):
        return True
    formes = [normaliser(texte)]
    return any(m.search(f) for m in _ANNEE_DIPLOME_G2 for f in formes)


def ancrage_local_texte(texte: str) -> bool:
    return any(m.search(f) for m in _AMBIGUS for f in _formes(texte))


def _present(motifs, texte: str) -> bool:
    return any(m.search(f) for m in motifs for f in _formes(texte))


def avertissements_critere(critere) -> list[str]:
    """Avertissements à confirmer (règle 10), dans l'ordre de ``MESSAGES_AVERTISSEMENT`` :
    ``annee_diplome``, ``ancrage_local``, ``sante_ambigue``, ``age_ambigu``."""
    textes = textes_critere(critere)
    out = []
    if any(annee_diplome_texte(t) for t in textes):
        out.append(AVERTISSEMENT_ANNEE)
    if any(ancrage_local_texte(t) for t in textes):
        out.append(AVERTISSEMENT_LOCAL)
    if any(_present(_AMBIGUS_SANTE, t) for t in textes):
        out.append(AVERTISSEMENT_SANTE)
    if any(_present(_AMBIGUS_AGE, t) for t in textes):
        out.append(AVERTISSEMENT_AGE)
    return out


def annee_diplome_critere(critere) -> bool:
    return AVERTISSEMENT_ANNEE in avertissements_critere(critere)


def message_avertissement(code: str) -> str:
    return str(MESSAGES_AVERTISSEMENT[code])


def message_refus(categories: Iterable[str]) -> str:
    noms = ", ".join(str(LIBELLES_CATEGORIES.get(c, c)) for c in categories)
    return str(
        _(
            "Critère non autorisé : il fait référence à %(categorie)s (aucun critère fondé sur le "
            "sexe, l’âge, la région, l’origine, la situation familiale, la religion, la santé ou "
            "l’apparence)."
        )
    ) % {"categorie": noms}


def criteres_non_conformes(grille) -> list[tuple[object, list[str]]]:
    """Défense en profondeur (règle 12) : critères d'une grille enregistrée devenus non
    conformes (lexique enrichi, donnée importée par une autre voie)."""
    return [(c, cats) for c in grille.criteres.all() if (cats := categories_critere(c))]

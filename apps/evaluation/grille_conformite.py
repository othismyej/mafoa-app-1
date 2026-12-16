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

COMPLEMENT_VERSION = "g3"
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
for _cat, _termes in COMPLEMENT_G3.items():
    COMPLEMENT[_cat] = (*COMPLEMENT.get(_cat, ()), *_termes)

#: Motifs g3 (texte normalisé) : origine (« Issu de Laâyoune », « Issu des provinces du Sud »,
#: jamais « Issu d'une formation d'ingénieur ») et préférence de gentilé (« Priorité aux
#: Laâyounis »).
_NON_ORIGINE = (
    r"(?:une?|formation|formations|ecole|ecoles|cursus|filiere|filieres|master|licence|"
    r"universite|universites|institut|instituts|diplome|diplomes|grande|grandes|secteur|"
    r"secteurs|domaine|domaines|milieu|parcours|etudes|enseignement|programme|programmes|"
    r"promotion|bac|doctorat|ingenieur|experience|experiences|metier|metiers|profil|profils)"
)
MOTIFS_G3 = {
    "region": [
        re.compile(
            rf"(?<!\w)issue?s? (?:de|des|du|d)(?: (?:la|le|l|les))? (?!{_NON_ORIGINE}(?!\w))\w+"
        ),
        re.compile(
            r"(?<!\w)priorite (?:aux|au|a la|a l|a) (?:candidat\w* )?"
            r"\w+(?:is|ois|oise|oises|ain|aine|aines|ains|ien|iens|ienne|iennes|aoui|aouis)(?!\w)"
        ),
    ],
}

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


def _formes(texte: str) -> list[str]:
    """Formes normalisées, listes blanches KAN-43 et des critères masquées."""
    return [
        f
        for f in (
            _LISTE_BLANCHE.sub(lambda m: " " * len(m.group(0)), x) for x in _formes_masquees(texte)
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
    for categorie, motifs in MOTIFS_G3.items():
        if categorie not in out and any(m.search(f) for m in motifs for f in formes):
            out.append(categorie)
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

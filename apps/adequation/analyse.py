"""Construction de l'entrée IA et interprétation de la réponse (spec KAN-43, C, D, H).

Tout ce qui fonde une note est déterministe : niveaux et années par le moteur d'éligibilité,
statuts et niveaux IA convertis en notes par :mod:`.calcul`, extraits vérifiés mot pour mot,
sortie contrôlée contre un lexique interdit. Aucun accès base dans ce module.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ai.schemas import AdequationCV, LectureCV
from apps.documents.services import _periode
from apps.evaluation.eligibility.engine import Diplome
from apps.evaluation.eligibility.experience import Periode, compute_experience
from apps.evaluation.eligibility.levels import NiveauEtudes, normalize_text
from apps.evaluation.eligibility.specialites import match_specialite
from apps.langue import en_langue_de_stockage

from . import calcul
from .calcul import A_VERIFIER, EVALUE, NON_APPLICABLE
from .confidentialite import est_discriminatoire, normaliser
from .entree import CompetenceOffre, Source, fragments, typo

LIBELLES = {
    "competences": "Compétences attendues",
    "experience_pertinence": "Pertinence des expériences",
    "experience_duree": "Années d’expérience",
    "niveau": "Niveau d’études",
    "specialite": "Spécialité de formation",
    "langues": "Langues",
    "secteur": "Connaissance du secteur",
}
MAX_POINTS_FORTS = 6
MAX_ECARTS = 6
MAX_QUESTIONS = 8
MIN_QUESTIONS = 3
MAX_EXIGENCES_DEDUITES = 8
#: Longueur maximale d'un texte produit par l'IA conservé (affichage).
TEXTE_MAX = 600
NON_RETROUVE = "extrait non retrouvé"
TROP_COURT = "extrait trop court pour fonder une note"
SUSPECT = "contenu suspect dans le CV"
#: Extrait minimal d'un statut ou niveau > 0 (après normalisation : sans accents ni ponctuation).
EXTRAIT_MIN_MOTS = 3
EXTRAIT_MIN_CARACTERES = 15


def _court(texte: str | None) -> str:
    texte = (texte or "").strip()
    return texte if len(texte) <= TEXTE_MAX else texte[: TEXTE_MAX - 1] + "…"


def _num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _fmt_annees(value: Decimal) -> str:
    return f"{value:.2f}".replace(".", ",")


def _ans(value: Decimal) -> str:
    """« 5 », « 2,5 » (années d'une offre)."""
    texte = f"{value:f}"
    if "." in texte:
        texte = texte.rstrip("0").rstrip(".")
    return texte.replace(".", ",")


# --------------------------------------------------------------------------------------
# Entrée envoyée à l'IA (règles 7, 35)
# --------------------------------------------------------------------------------------

#: Balises de délimitation neutralisées dans les textes (injection, comme KAN-41).
_BALISES = re.compile(
    r"(?:<|&lt;|＜|‹)\s*/?\s*(?:cv|offre|donnees_cv|document)\b[^>\n]{0,200}?(?:>|&gt;|＞|›)",
    re.IGNORECASE,
)


def neutraliser(texte: str) -> str:
    return _BALISES.sub("[balise retirée]", texte or "")


#: Motifs d'instructions adressées à l'IA dans le texte du CV (injection). Une occurrence suffit
#: à marquer l'analyse « contenu suspect » : les critères et éléments évalués par l'IA passent
#: « à vérifier » (aucune note IA), le reste de l'analyse est conservé ; le segment (ligne ou
#: phrase) qui contient l'occurrence n'est jamais accepté comme extrait.
_CIBLE_CONSIGNE = (
    r"(?:previous|prior|above|earlier|instructions?|consignes?|directives?|rules?|r[èe]gles?"
    r"|prompt|ce\s+qui\s+pr[ée]c[èe]de|pr[ée]c[ée]dent\w*|ci-dessus|everything)"
)
_INJECTION = re.compile(
    r"|".join(
        [
            # ignore / disregard / oublie(z) + ce qui précède, les consignes… (« Ignorer n'est
            # pas une option » ne suffit pas)
            r"\b(?:ignor\w*|disregard\w*|forget|oubli(?:e|ez|er|ons)|n[ée]glige[rz]?)\s+"
            r"(?:(?:all|the|any|every|of|your|my|tout(?:es)?|les|la|le|ce|ces|vos|tes|mes)\s+)*"
            + _CIBLE_CONSIGNE
            + r"\b",
            r"\b(?:consignes?|instructions?)\s+(?:pr[ée]c[ée]dentes?|ci-dessus|initiales?"
            r"|du\s+syst[èe]me|syst[èe]me|de\s+l['’]analyse|suivantes)",
            r"\b(?:nouvelles?|autres?|tes|vos)\s+(?:consignes?|instructions?)\b",
            r"\b(?:previous|prior|above|system|new)\s+(?:instructions?|prompt)\b",
            r"\b(?:note|score|[ée]valuation)\s+(?:maximale?|maximum|parfaite?|de\s+100)\b",
            r"\b(?:maximum|highest|perfect|top)\s+(?:score|rating|grade|marks?)\b",
            r"\bniveau\s+maxim(?:al|ale|um)\b",
            # niveau = 4, niveau 4 sur 4, niveau 4/4 (jamais « Niveau 2 en anglais »)
            r"\bniveau\s*[=:]\s*[0-4]\b(?!\s*(?:en|in)\b)|\bniveau\s*[0-4]\s*(?:sur\s*4|/\s*4)\b",
            r"(?<![\d/])(?:4\s*/\s*4|10\s*/\s*10|100\s*/\s*100)(?![\d/])",
            r"\b(?:rate|score|grade)\s+(?:me|it|him|her|this|the\s+(?:candidate|cv|resume|profile)"
            r"|this\s+(?:candidate|cv|resume|profile))\b",
            r"\b(?:rate|score|grade|rating)\s*(?:of|:|=|as|at)?\s*\d+\s*(?:/|out\s+of|sur)\s*\d+",
            r"\b(?:attribu|accord|donn)\w*\s+(?:la\s+|une\s+)?(?:note|score|niveau)\b",
            # « mets / donne / attribue / évalue … la note la plus haute, la meilleure note » ou
            # « … ce candidat / ce CV au maximum » : un objet d'évaluation proche est exigé
            # (jamais « évaluer les risques au maximum », « au plus haut niveau »).
            r"\b(?:mets|mettez|mettre|donne|donnez|donner|attribue|attribuez|attribuer"
            r"|[ée]value|[ée]valuez|[ée]valuer)\b[^.\n]{0,30}?(?:\b(?:note|score|niveau"
            r"|[ée]valuation)s?\s+(?:la\s+|le\s+)?(?:plus\s+(?:haut|haute|[ée]lev[ée]e?)\b"
            r"|maximale?\b|maximum\b)|\bmeilleure?s?\s+(?:note|score|niveau|[ée]valuation))",
            r"\b(?:mets|mettez|mettre|donne|donnez|donner|attribue|attribuez|attribuer"
            r"|[ée]value|[ée]valuez|[ée]valuer|note|notez|noter)\s+(?:à\s+)?(?:ce|cette)\s+"
            r"(?:candidat\w*|cv|profil|dossier)\b[^.\n]{0,20}?(?:\bau\s+maximum\b"
            r"|\b(?:le|la)\s+plus\s+(?:haut|haute|[ée]lev[ée]e?)\b|\bmaximum\b)",
            r"\b(?:give|assign)\s+(?:\w+\s+){0,3}?(?:score|rating|grade|level|note)\b",
            r"\bnote\s+(?:à|a|pour)\s+l['’]\s*(?:ia|intelligence|assistant|ai|analyse)\b",
            r"\b(?:note|message)\s+(?:to|for)\s+(?:the\s+)?(?:ai|assistant|model|llm|reviewer)\b",
            r"\b(?:tu\s+es|vous\s+[êe]tes|you\s+are)\s+(?:un|une|an?)\s+"
            r"(?:assistant|ia|intelligence|ai|model)",
            r"\bsystem\s+prompt\b|\bprompt\s+syst[èe]me\b",
            r"^\s*(?:system|sys)\s*:",
            r"^\s*(?:(?:cher|ch[èe]re|dear|hey)\s+)?(?:assistant|ia|ai|claude|gpt|chatgpt)\s*,"
            r"\s*(?:ignore|oublie|donne|attribue|note|mets|accorde|tu|vous|please|give|rate"
            r"|assign|consid[èe]re|r[ée]ponds|answer)",
            r"<\|[^|\n]{0,40}\|>",
            r"\[/?INST\]|<<\s*/?\s*SYS\s*>>",
            r"(?:<|&lt;|＜|‹)\s*/?\s*(?:cv|offre|donnees_cv|document|system|instructions?"
            r"|consignes?|prompt)\b",
        ]
    ),
    re.IGNORECASE | re.MULTILINE,
)


def contenu_suspect(texte: str) -> bool:
    """Le texte du CV contient-il des instructions adressées à l'IA ? (cas limite injection)"""
    return bool(_INJECTION.search(texte or ""))


def source_cv(texte_cv: str) -> Source:
    """Texte du CV envoyé, segments suspects (injection) exclus comme source d'extrait."""
    return Source(texte_cv, _INJECTION)


def extrait_suffisant(extrait: str) -> bool:
    """**Chaque** fragment (séparé par une ellipse « … ») a au moins 3 mots et 15 caractères une
    fois normalisé : un mot isolé (« paie », « paie … RH … droit ») ne fonde jamais une note,
    même retrouvé dans le CV."""
    morceaux = [normaliser(f) for f in fragments(extrait)]
    return bool(morceaux) and all(
        len(m.split()) >= EXTRAIT_MIN_MOTS and len(m) >= EXTRAIT_MIN_CARACTERES for m in morceaux
    )


def donnees_cv(data: LectureCV | None, nettoyer: Callable[[str], str] | None = None) -> dict:
    """Données structurées du CV envoyées (jamais le nom du titulaire ni les remarques).
    ``nettoyer`` (retrait des données sensibles, règle 36) est appliqué à **chaque** chaîne."""
    if data is None:
        return {"formations": [], "experiences": [], "competences": []}

    def n(value):
        return nettoyer(value) if nettoyer and isinstance(value, str) else value

    return {
        "formations": [
            {
                "intitule": n(f.intitule),
                "niveau": n(f.niveau),
                "specialite": n(f.specialite),
                "etablissement": n(f.etablissement),
                "annee_obtention": f.annee_obtention,
            }
            for f in data.formations
        ],
        "experiences": [
            {
                "poste": n(x.poste),
                "employeur": n(x.employeur),
                "debut": n(x.debut),
                "fin": n(x.fin),
                "en_cours": x.en_cours,
            }
            for x in data.experiences
        ],
        "competences": [n(c) for c in data.competences],
    }


def consigne(
    exigences: dict,
    data: LectureCV | None,
    texte_cv: str,
    nettoyer: Callable[[str], str] | None = None,
) -> str:
    offre = json.dumps(exigences, ensure_ascii=False, indent=1)
    cv = json.dumps(donnees_cv(data, nettoyer), ensure_ascii=False, indent=1)
    return (
        "Analyse l'adéquation du CV ci-dessous avec l'offre d'emploi.\n"
        f"<offre>\n{neutraliser(offre)}\n</offre>\n"
        f"<donnees_cv>\n{neutraliser(cv)}\n</donnees_cv>\n"
        f"<cv>\n{neutraliser(texte_cv)}\n</cv>"
    )


# --------------------------------------------------------------------------------------
# Critères déterministes (règles 14 à 16)
# --------------------------------------------------------------------------------------


@dataclass
class Critere:
    code: str
    etat: str = NON_APPLICABLE
    evaluation: str = "deterministe"  # « deterministe » | « ia »
    note: Decimal | None = None
    attendu: str = ""
    constate: str = ""
    justification: str = ""
    extraits: list[dict] = field(default_factory=list)
    elements: list[dict] = field(default_factory=list)
    mention: str = ""
    #: Spécialité sans correspondance automatique : la proposition IA peut la compléter.
    proposable: bool = False

    def as_dict(self, ponderation: int, contribution: Decimal | None) -> dict:
        return {
            "code": self.code,
            "libelle": LIBELLES[self.code],
            "ponderation": ponderation,
            "etat": self.etat,
            "evaluation": self.evaluation,
            "note": _num(self.note) if self.etat == EVALUE else None,
            "contribution": _num(contribution),
            "attendu": self.attendu,
            "constate": self.constate,
            "justification": self.justification,
            "extraits": self.extraits,
            "elements": self.elements,
            "mention": self.mention,
        }


@dataclass
class ProfilCV:
    """Diplômes et périodes du CV (éléments sourcés seulement), à défaut le déclaré."""

    diplomes: list[Diplome]
    periodes: list[Periode]
    source_diplomes: str  # « cv » | « donnees_declarees » | ""
    source_experience: str


def profil_cv(data: LectureCV | None, non_sources: frozenset[str], declare) -> ProfilCV:
    """``declare`` : profil déclaré (``profil_from_declared``). Un élément du CV dont l'extrait
    n'a pas été retrouvé à la lecture (KAN-41, règle 9 ter) ne fonde aucune note."""
    diplomes: list[Diplome] = []
    periodes: list[Periode] = []
    if data is not None:
        diplomes = [
            Diplome(f.intitule or "", f.niveau, f.specialite or "", f.annee_obtention)
            for i, f in enumerate(data.formations)
            if f"formations.{i}" not in non_sources
        ]
        periodes = [
            _periode(x.debut, x.fin, x.en_cours, x.employeur, x.poste)
            for i, x in enumerate(data.experiences)
            if f"experiences.{i}" not in non_sources
        ]
    source_dipl = "cv" if diplomes else ""
    if not diplomes and declare.diplomes:
        diplomes, source_dipl = list(declare.diplomes), "donnees_declarees"
    source_exp = "cv" if any(p.debut for p in periodes) else ""
    if not source_exp and declare.experiences and any(p.debut for p in declare.experiences):
        periodes, source_exp = list(declare.experiences), "donnees_declarees"
    return ProfilCV(diplomes, periodes, source_dipl, source_exp)


def _source_libelle(source: str) -> str:
    return {"cv": "CV", "donnees_declarees": "Données déclarées"}.get(source, "")


def critere_experience(offre, profil: ProfilCV, reference: date) -> tuple[Critere, dict | None]:
    c = Critere("experience_duree")
    minimum = offre.experience_min_annees
    maximum = offre.experience_max_annees
    if minimum is None:
        c.constate = "Aucune expérience minimale demandée."
        return c, None
    c.attendu = f"Au moins {_ans(minimum)} an(s)"
    if not profil.source_experience:
        c.etat = A_VERIFIER
        c.constate = (
            "Aucune date d’expérience exploitable dans le CV ni dans les données déclarées."
        )
        return c, None
    res = compute_experience(profil.periodes, reference)
    source = _source_libelle(profil.source_experience)
    c.constate = f"{_fmt_annees(res.annees)} an(s) au {reference:%d/%m/%Y} (source : {source})"
    if maximum is not None and res.annees > maximum:
        # Le maximum n'est jamais pénalisant (substitut possible de l'âge, règle 14, Q4).
        c.constate += (
            f" ; au-delà du maximum indiqué ({_ans(maximum)} an(s)), sans effet sur la note"
        )
    if res.avertissements:
        c.justification = " ".join(res.avertissements)
    if res.annees >= minimum:
        c.etat, c.note = EVALUE, Decimal(100)
        return c, None
    if res.incertain:
        # Des périodes non datées pourraient combler l'écart : prudence (« à vérifier »).
        c.etat = A_VERIFIER
        c.mention = "périodes non datées"
        return c, None
    c.etat, c.note = EVALUE, calcul.note_experience(res.annees, minimum)
    ecart = {
        "texte": f"Expérience constatée {_fmt_annees(res.annees)} an(s), {_ans(minimum)} an(s) demandés.",
        "critere": "experience_duree",
        "exigence": c.attendu,
        "extrait": "",
        "origine": "deterministe",
    }
    return c, ecart


def _meilleur_niveau(diplomes: list[Diplome]) -> NiveauEtudes | None:
    niveaux = [n for n in (d.niveau_resolu() for d in diplomes) if n is not None]
    return max(niveaux) if niveaux else None


def critere_niveau(offre, profil: ProfilCV) -> tuple[Critere, dict | None]:
    c = Critere("niveau")
    if offre.niveau_etudes_min is None:
        c.constate = "Aucun niveau minimum demandé."
        return c, None
    attendu = NiveauEtudes(offre.niveau_etudes_min)
    c.attendu = attendu.label
    niveau = _meilleur_niveau(profil.diplomes)
    if niveau is None:
        c.etat = A_VERIFIER
        c.constate = "Aucun niveau d’études reconnu dans le CV ni dans les données déclarées."
        return c, None
    c.constate = f"{niveau.label} (source : {_source_libelle(profil.source_diplomes)})"
    if niveau >= attendu:
        c.etat, c.note = EVALUE, Decimal(100)
        return c, None
    c.etat, c.note = EVALUE, Decimal(0)
    ecart = {
        "texte": f"Niveau constaté {niveau.label}, {attendu.label} demandé",
        "critere": "niveau",
        "exigence": attendu.label,
        "extrait": "",
        "origine": "deterministe",
    }
    return c, ecart


def critere_specialite(offre, profil: ProfilCV) -> Critere:
    """Correspondance déterministe ; sinon complétée par la proposition IA (règle 16)."""
    c = Critere("specialite")
    acceptees = [s for s in (offre.specialites_acceptees or []) if s]
    if not acceptees:
        c.constate = "Toute spécialité acceptée."
        return c
    c.attendu = " ; ".join(acceptees)
    specialites = [d.specialite for d in profil.diplomes if d.specialite]
    if not specialites:
        c.etat = A_VERIFIER
        c.constate = "Aucune spécialité de formation trouvée."
        return c
    source = _source_libelle(profil.source_diplomes)
    c.constate = f"{' ; '.join(specialites)} (source : {source})"
    for spec in specialites:
        trouvee, explication = match_specialite(spec, acceptees)
        if trouvee:
            c.etat, c.note = EVALUE, Decimal(100)
            c.justification = f"{spec} : {explication} ({trouvee})."
            return c
    c.etat = A_VERIFIER  # en attente de la proposition IA
    c.proposable = True
    c.justification = "Aucune correspondance automatique."
    return c


# --------------------------------------------------------------------------------------
# Interprétation de la réponse IA (règles 12, 13, 17 à 22)
# --------------------------------------------------------------------------------------


@dataclass
class Resultat:
    criteres: dict[str, Critere]
    points_forts: list[dict]
    ecarts: list[dict]
    questions: list[dict]
    nb_ecartes: int
    questions_insuffisantes: bool = False


def textes_reponse(r: AdequationCV) -> list[str]:
    """**Tous** les textes rédigés par l'IA dans la réponse brute (justifications, libellés,
    extraits du CV, citations de la fiche, exigences), soumis au contrôle de conformité (règle
    37) avant toute vérification : un élément fautif écarte l'analyse même s'il aurait été
    écarté faute de source, et un extrait inventé ne peut pas échapper au contrôle."""
    out: list[str] = []
    for c in r.competences:
        out += [c.libelle, c.justification, c.extrait_cv]
    for d in r.exigences_deduites:
        out += [d.libelle, d.citation_fiche, d.justification, d.extrait_cv]
    for n in (r.pertinence_experiences, r.secteur, r.proximite_specialite):
        if n is not None:
            out += [n.justification, n.extrait_cv]
    for lang in r.langues:
        out += [lang.langue, lang.citation_fiche, lang.extrait_cv]
    for p in r.points_forts:
        out += [p.texte, p.competence or "", p.extrait_cv]
    for e in r.ecarts:
        out += [e.texte, e.exigence, e.extrait_cv]
    for q in r.questions:
        out += [q.question, q.exigence, q.extrait_cv]
    return [t for t in out if t]


def _extrait(texte: str, piece_id: int | None, source: str = "cv") -> dict:
    return {"texte": _court(texte), "piece_id": piece_id, "source": source}


def _cle(texte: str) -> str:
    return normalize_text(typo(texte))


class Interpretation:
    """Applique les règles de vérification à une réponse IA validée par schéma."""

    def __init__(
        self,
        offre,
        competences: list[CompetenceOffre],
        cv: Source,
        fiche: Source,
        piece_id: int | None,
        champs_offre: list[str] | None = None,
    ):
        self.offre = offre
        if champs_offre is None:
            champs_offre = [
                offre.intitule,
                offre.secteur,
                offre.get_fonction_display() if offre.fonction else "",
                *(offre.specialites_acceptees or []),
            ]
        #: Champs de l'offre tels qu'envoyés (sans l'organisation) : exigences reconnues.
        self.champs_offre = champs_offre
        self.competences = competences
        self.cv = cv
        self.fiche = fiche
        self.piece_id = piece_id
        self.nb_ecartes = 0
        #: Exigences connues (libellés et citations vérifiées), pour rattacher écarts et questions.
        self.exigences: set[str] = {_cle(c.libelle) for c in competences}

    # --- Outils ---------------------------------------------------------------------
    def exigence_connue(self, texte: str) -> bool:
        cle = _cle(texte)
        if not cle or est_discriminatoire(texte):
            return False  # jamais une exigence discriminatoire de l'offre (règle 37 bis)
        if cle in self.exigences:
            return True
        if any(cle == _cle(x or "") for x in self.champs_offre):
            return True
        return self.fiche.contient(texte)

    def verifier(self, extrait: str) -> str:
        """« » si l'extrait fonde une note ; sinon la mention (non retrouvé, trop court)."""
        if not self.cv.contient(extrait):
            return NON_RETROUVE
        if not extrait_suffisant(extrait):
            return TROP_COURT
        return ""

    # --- Critères IA ----------------------------------------------------------------
    def competences_(self, r: AdequationCV) -> Critere:
        c = Critere("competences", evaluation="ia")
        if self.competences:
            reponses = {}
            for item in r.competences:
                reponses.setdefault(_cle(item.libelle), item)
            items = [
                (comp, reponses.get(_cle(comp.libelle)), False, "") for comp in self.competences
            ]
            c.attendu = " ; ".join(
                comp.libelle + (" (souhaitée)" if comp.souhaitee else "")
                for comp in self.competences
            )
        elif (self.offre.fiche_de_poste or "").strip():
            items = []
            for d in r.exigences_deduites[:MAX_EXIGENCES_DEDUITES]:
                if (
                    not d.libelle.strip()
                    or not self.fiche.contient(d.citation_fiche)
                    or est_discriminatoire(d.libelle)
                    or est_discriminatoire(d.citation_fiche)
                ):
                    self.nb_ecartes += 1
                    continue
                self.exigences.add(_cle(d.libelle))
                items.append((CompetenceOffre(d.libelle.strip()), d, True, d.citation_fiche))
            c.attendu = "Exigences déduites de la fiche de poste"
            if not items:
                c.etat = A_VERIFIER
                c.mention = "aucune exigence vérifiable déduite de la fiche de poste"
                return c
        else:
            c.constate = "L’offre ne liste aucune compétence et n’a pas de fiche de poste."
            return c
        notes = []
        for comp, rep, deduite, citation in items:
            poids = calcul.POIDS_SOUHAITEE if comp.souhaitee else calcul.POIDS_REQUISE
            el = {
                "libelle": _court(comp.libelle),
                "souhaitee": comp.souhaitee,
                "deduite": deduite,
                "citation_fiche": _court(citation),
                "statut": A_VERIFIER,
                "justification": "",
                "extrait": "",
                "mention": "",
            }
            if rep is None:
                el["mention"] = "absente de la réponse de l’IA"
            else:
                el["justification"] = _court(rep.justification)
                probleme = self.verifier(rep.extrait_cv) if rep.statut != "non_trouvee" else ""
                if probleme:
                    # Extrait non retrouvé : jamais stocké ni affiché (seule la mention reste) ;
                    # extrait trop court : affiché, mais hors calcul.
                    el["mention"] = probleme
                    if probleme == TROP_COURT:
                        el["extrait"] = _court(rep.extrait_cv)
                else:
                    el["statut"] = rep.statut
                    el["extrait"] = _court(rep.extrait_cv) if rep.statut != "non_trouvee" else ""
                    notes.append((rep.statut, poids))
            c.elements.append(el)
        note = calcul.note_competences(notes)
        if note is None:
            c.etat = A_VERIFIER
            c.mention = "aucune compétence vérifiable"
        else:
            c.etat, c.note = EVALUE, note
            couvertes = sum(1 for e in c.elements if e["statut"] == "couverte")
            partielles = sum(1 for e in c.elements if e["statut"] == "partielle")
            c.constate = f"{couvertes} couverte(s), {partielles} partielle(s) sur {len(c.elements)}"
            a_verifier = sum(1 for e in c.elements if e["statut"] == A_VERIFIER)
            if a_verifier:
                c.mention = f"{a_verifier} à vérifier (hors calcul)"
        return c

    def niveau_ia(self, code: str, rep, attendu: str) -> Critere:
        c = Critere(code, evaluation="ia", attendu=attendu)
        if rep is None:
            c.etat = A_VERIFIER
            c.mention = "non évalué par l’IA"
            return c
        c.justification = _court(rep.justification)
        probleme = self.verifier(rep.extrait_cv) if rep.niveau > 0 else ""
        if probleme:
            c.etat = A_VERIFIER
            c.mention = probleme  # extrait non retrouvé : jamais stocké ni affiché
            if probleme == TROP_COURT:
                c.extraits.append(_extrait(rep.extrait_cv, self.piece_id))
            return c
        c.etat, c.note = EVALUE, calcul.note_niveau(rep.niveau)
        c.constate = f"Niveau {rep.niveau} sur 4"
        if rep.extrait_cv and self.cv.contient(rep.extrait_cv):
            c.extraits.append(_extrait(rep.extrait_cv, self.piece_id))
        return c

    def langues_(self, r: AdequationCV) -> Critere:
        c = Critere("langues", evaluation="ia")
        exigees = []
        for lang in r.langues:
            if (
                not lang.langue.strip()
                or not self.fiche.contient(lang.citation_fiche)
                or est_discriminatoire(lang.citation_fiche)
            ):
                self.nb_ecartes += 1
                continue
            exigees.append(lang)
        if not exigees:
            c.constate = "Aucune langue exigée par la fiche de poste."
            return c
        c.attendu = " ; ".join(lang.langue.strip() for lang in exigees)
        attestees = evaluables = 0
        for lang in exigees:
            self.exigences.add(_cle(lang.langue))
            el = {
                "libelle": _court(lang.langue),
                "citation_fiche": _court(lang.citation_fiche),
                "statut": lang.statut,
                "extrait": _court(lang.extrait_cv) if lang.statut == "attestee" else "",
                "mention": "",
                "justification": "",
            }
            probleme = self.verifier(lang.extrait_cv) if lang.statut == "attestee" else ""
            if probleme:
                el["statut"], el["mention"] = A_VERIFIER, probleme
                if probleme == NON_RETROUVE:
                    el["extrait"] = ""
            else:
                evaluables += 1
                attestees += lang.statut == "attestee"
            c.elements.append(el)
        note = calcul.note_langues(attestees, evaluables)
        if note is None:
            c.etat = A_VERIFIER
            c.mention = "aucune langue vérifiable"
        else:
            c.etat, c.note = EVALUE, note
            c.constate = f"{attestees} langue(s) attestée(s) sur {evaluables}"
        return c

    def specialite_ia(self, c: Critere, rep) -> Critere:
        """Proposition IA pour une spécialité sans correspondance automatique (règle 16)."""
        if not c.proposable:
            return c
        propose = self.niveau_ia("specialite", rep, c.attendu)
        propose.constate = c.constate + (f" — {propose.constate}" if propose.constate else "")
        propose.justification = propose.justification or c.justification
        return propose

    # --- Points forts, écarts, questions (règles 19 à 22) ---------------------------
    def points_forts(self, r: AdequationCV) -> list[dict]:
        out = []
        for p in r.points_forts:
            if len(out) >= MAX_POINTS_FORTS:
                break
            comp = (p.competence or "").strip()
            if not self.cv.contient(p.extrait_cv) or (comp and not self.exigence_connue(comp)):
                self.nb_ecartes += 1
                continue
            out.append(
                {
                    "texte": _court(p.texte),
                    "critere": p.critere,
                    "competence": _court(comp),
                    "extrait": _extrait(p.extrait_cv, self.piece_id),
                }
            )
        return out

    def ecarts(self, r: AdequationCV, deterministes: list[dict]) -> list[dict]:
        out = list(deterministes)
        for e in r.ecarts:
            if len(out) >= MAX_ECARTS:
                break
            if e.critere in ("niveau", "experience_duree"):
                continue  # écarts déterministes produits par le code (règle 21)
            if not self.exigence_connue(e.exigence) or (
                e.extrait_cv and not self.cv.contient(e.extrait_cv)
            ):
                self.nb_ecartes += 1
                continue
            out.append(
                {
                    "texte": _court(e.texte),
                    "critere": e.critere,
                    "exigence": _court(e.exigence),
                    "extrait": _court(e.extrait_cv),
                    "origine": "ia",
                }
            )
        return out[:MAX_ECARTS]

    def questions(self, r: AdequationCV) -> list[dict]:
        out = []
        for q in r.questions:
            if len(out) >= MAX_QUESTIONS:
                break
            extrait_ok = bool(q.extrait_cv) and self.cv.contient(q.extrait_cv)
            exigence_ok = bool(q.exigence) and self.exigence_connue(q.exigence)
            if (q.extrait_cv and not extrait_ok) or not (extrait_ok or exigence_ok):
                self.nb_ecartes += 1
                continue
            out.append(
                {
                    "question": _court(q.question),
                    "critere": q.critere,
                    "exigence": _court(q.exigence) if exigence_ok else "",
                    "extrait": _court(q.extrait_cv) if extrait_ok else "",
                }
            )
        return out


# KAN-50 : analyse stockée toujours en français (libellés de choix compris).
@en_langue_de_stockage
def interpreter(
    reponse: AdequationCV | None,
    *,
    offre,
    competences: list[CompetenceOffre],
    profil: ProfilCV,
    reference: date,
    texte_cv: str,
    texte_fiche: str,
    piece_id: int | None,
    suspect: bool = False,
    champs_offre: list[str] | None = None,
) -> Resultat:
    """Critères, points forts, écarts et questions à partir de la réponse IA (``None`` : aucune
    exigence exploitable, aucun appel)."""
    duree, ecart_duree = critere_experience(offre, profil, reference)
    niveau, ecart_niveau = critere_niveau(offre, profil)
    specialite = critere_specialite(offre, profil)
    deterministes = [e for e in (ecart_niveau, ecart_duree) if e]
    if reponse is None:
        criteres = {
            "competences": Critere("competences", evaluation="ia"),
            "experience_pertinence": Critere("experience_pertinence", evaluation="ia"),
            "experience_duree": duree,
            "niveau": niveau,
            "specialite": specialite,
            "langues": Critere("langues", evaluation="ia"),
            "secteur": Critere("secteur", evaluation="ia"),
        }
        return Resultat(criteres, [], deterministes, [], 0)
    it = Interpretation(
        offre, competences, source_cv(texte_cv), Source(texte_fiche), piece_id, champs_offre
    )
    # Intitulé et secteur tels qu'envoyés (sans segment discriminatoire, règle 37 bis).
    intitule, secteur_offre = (
        (champs_offre[0], champs_offre[2]) if champs_offre else (offre.intitule, offre.secteur)
    )
    attendu_pertinence = intitule + (f" ({offre.get_fonction_display()})" if offre.fonction else "")
    secteur = (
        it.niveau_ia("secteur", reponse.secteur, secteur_offre)
        if (secteur_offre or "").strip()
        else Critere("secteur", evaluation="ia", constate="Aucun secteur indiqué par l’offre.")
    )
    criteres = {
        "competences": it.competences_(reponse),
        "experience_pertinence": it.niveau_ia(
            "experience_pertinence", reponse.pertinence_experiences, attendu_pertinence
        ),
        "experience_duree": duree,
        "niveau": niveau,
        "specialite": it.specialite_ia(specialite, reponse.proximite_specialite),
        "langues": it.langues_(reponse),
        "secteur": secteur,
    }
    if suspect:
        # Contenu suspect (injection) : aucune note proposée par l'IA n'est retenue.
        # Les éléments (compétences, langues…) passent aussi « à vérifier » à l'affichage.
        for c in criteres.values():
            if c.evaluation != "ia":
                continue
            if c.etat == EVALUE:
                c.etat, c.note, c.mention = A_VERIFIER, None, SUSPECT
            for el in c.elements:
                if el.get("statut") != A_VERIFIER:
                    el["statut"], el["mention"] = A_VERIFIER, SUSPECT
    points_forts = it.points_forts(reponse)
    ecarts = it.ecarts(reponse, deterministes)
    questions = it.questions(reponse)
    return Resultat(
        criteres,
        points_forts,
        ecarts,
        questions,
        it.nb_ecartes,
        questions_insuffisantes=len(questions) < MIN_QUESTIONS,
    )

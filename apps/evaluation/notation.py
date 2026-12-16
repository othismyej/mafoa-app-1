"""Notation sur grille par l'IA et corrections humaines (KAN-47, lot 2 : règles 1 à 4, 23 à 42).

Aide au classement seulement : aucune fonction de ce module ne crée de ``Decision``, ne modifie
``Candidature.statut`` ni ne touche à ``VerificationEligibilite`` (règle 1).

- **lancement** (unitaire ou manuel) : candidature notable (règle 23), une seule notation active
  (contrainte en base), confirmation d'une relance (règle 25), contrôle de conformité des
  critères **rejoué** avec la version de lexique en vigueur (règle 12), création du ``Score``
  sous verrou de la grille (gel concurrent, règle 19), lecture KAN-41 demandée si besoin
  (règle 27), tâche Celery après validation ;
- **exécution** : au nom du lanceur revérifié, un seul appel IA (réservation atomique), entrée
  minimisée (retrait des données sensibles, pseudonymisation par ``AIClient``), contrôle de
  conformité de la sortie (règle 33) puis vérifications déterministes des citations, critère
  par critère (règles 30 à 32), calcul pur (``grille_calcul``) ;
- **corrections** : en ajout seul, motif obligatoire, concurrence contrôlée, note humaine
  prioritaire et valeurs « retenues » recalculées, journal avant / après (règles 37 à 42).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from ai.client import AIClient, AIError, ia_configuree
from ai.prompts import Prompt, load_prompt
from ai.schemas import ScoreGrille
from apps.accounts.permissions import DIRECTION_ROLES
from apps.adequation.analyse import contenu_suspect, extrait_suffisant, source_cv
from apps.adequation.confidentialite import (
    LEXIQUES_VERSION,
    retirer_donnees_sensibles,
    retirer_exigences_discriminatoires,
    termes_interdits,
    valeurs_candidat,
)
from apps.adequation.entree import Source, sans_organisation
from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.documents.lecture import MOTIFS as MOTIFS_LECTURE
from apps.documents.lecture import (
    etats_lecture,
    neutraliser_balises,
    noms_connus_candidat,
    retirer_reperes,
)
from apps.documents.models import Extraction
from apps.documents.services import TYPES_LUS, documents_de, est_courante
from apps.recruitment.models import Candidature, Concours, Piece

from . import grille_calcul as calcul
from . import grille_conformite as conformite
from .models import (
    CorrectionNote,
    Critere,
    EtatNote,
    GrilleEvaluation,
    Score,
    ScoreCritere,
    SourceAttendue,
    Verdict,
    VerificationEligibilite,
)

logger = logging.getLogger(__name__)

PROMPT_NOM, PROMPT_VERSION = "score_grille", "1"
TACHE_IA = "score_grille"
#: Notation active au-delà de ce délai : échec « délai dépassé » (règle 25).
DELAI_MINUTES = 20
JUSTIFICATION_MAX = 600
CITATIONS_MAX = 3
MOTIF_MIN, MOTIF_MAX = 10, 2000
#: Notations précédentes affichées (repliées) sur la fiche.
HISTORIQUE = 20

Statut = Score.Statut
G = GrilleEvaluation.Statut

#: Libellé permanent (règle 2).
AIDE_DECISION = _(
    "Aide à la décision, pas une décision : cette note ne modifie pas le statut de la "
    "candidature. La décision reste humaine et motivée."
)

#: Données déclarées envoyées (KAN-46, règle 43) : liste d'autorisation, jamais l'identité.
CLES_DECLAREES = (
    "formation",
    "niveau_declare",
    "experience_declaree",
    "experiences",
    "langues",
    "certificats",
    "situation_actuelle",
)
#: Type de document lu → source attendue d'un critère (règle 6).
SOURCE_DU_TYPE = {
    Piece.Type.CV: SourceAttendue.CV,
    Piece.Type.DIPLOME: SourceAttendue.DIPLOME,
    Piece.Type.ATTESTATION_TRAVAIL: SourceAttendue.ATTESTATION,
}
REF_DECLARE = "DD"

# Raisons d'un état de critère (règles 30 à 32), affichées telles quelles.
ABSENT = "absent de la réponse"
INCERTAIN = "incertitude signalée par l’IA"
NON_EVALUABLE = "Aucune information dans le dossier pour ce critère"
HORS_ECHELLE = "niveau hors échelle"
DOUBLON = "plusieurs propositions pour ce critère"
NON_RETROUVE = "extrait non retrouvé"
SOURCE_NON_ATTENDUE = "source non attendue"
TROP_COURT = "extrait trop court pour fonder une note"
NUMERISEE = "pièce numérisée : extrait non vérifiable mot pour mot"
SANS_CITATION = "aucune citation vérifiable"
SUSPECT = "contenu suspect dans le dossier"
AUCUNE_SOURCE = "aucune source exploitable"

#: Refus de lancement : code → (message, statut HTTP).
REFUS = {
    "hors_concours": (
        _("La notation sur grille ne concerne que les candidatures à un poste de concours."),
        400,
    ),
    "ia_non_configuree": (_("Notation IA indisponible : service non configuré."), 503),
    "deja_en_cours": (_("Une notation est déjà en cours pour cette candidature."), 409),
    "non_notable": ("", 400),
    "grille_non_conforme": ("", 400),
    "confirmation_requise": (
        _(
            "La note actuelle est à jour ; une nouvelle notation sera créée et remplacera l’affichage."
        ),
        200,
    ),
}
#: Motifs de non-notation (règle 23).
MOTIFS_NON_NOTABLE = {
    "retiree": _("Candidature retirée du site"),
    "sans_grille": _("Aucune grille active pour ce poste"),
    "non_eligible": _("Candidature non éligible ou rejetée : notation non proposée"),
    "eligibilite_non_verifiee": _("Éligibilité non vérifiée"),
    "moteur_non_eligible": _(
        "Classée non éligible par le moteur : statuez d’abord sur l’éligibilité"
    ),
    "concours_termine": _(
        "Le concours est terminé : les notations et corrections sont en lecture seule."
    ),
}
#: Motifs d'échec affichés sur la fiche (jamais de contenu du dossier).
MOTIFS = {
    **MOTIFS_LECTURE,
    "pages_non_lues": _("pages numérisées non lues"),
    "segment_sans_donnees": _("document numérisé sans données lues"),
    "echec": _("lecture en échec"),
    "ignoree": _("lecture ignorée"),
    "delai_depasse": _("Délai dépassé : la notation n’a pas abouti ; vous pouvez la relancer."),
    "controle_conformite": _(
        "Résultat écarté par le contrôle de conformité. Relancez la notation ; si le problème "
        "persiste, signalez-le à un administrateur."
    ),
    "dossier_trop_volumineux": _(
        "Dossier trop volumineux pour la notation automatique : notez manuellement."
    ),
    "file_indisponible": _("File de traitement indisponible : relancez la notation."),
    "erreur_interne": _(
        "La notation n’a pas abouti à la suite d’une erreur interne : vous pouvez la relancer."
    ),
    "lanceur_non_autorise": _(
        "La personne qui a lancé la notation n’y est plus autorisée : relancez-la."
    ),
    "grille_non_conforme": _("Grille non conforme : corrigez la grille avant de noter."),
    "concours_termine": _("Le concours est terminé : la notation n’a pas été exécutée."),
    "non_notable": _(
        "La candidature ne remplit plus les conditions de notation (statut, éligibilité ou "
        "grille) : la notation n’a pas été exécutée."
    ),
}
#: Mentions d'une notation (affichage).
MENTIONS = {
    "contenu_suspect": _(
        "Contenu suspect dans le dossier (instructions adressées à l’IA) : les notes proposées "
        "sont à vérifier."
    ),
    "aucune_source": _(
        "Note non calculable : aucun document lisible ni aucune donnée déclarée utile aux critères."
    ),
}
#: Mentions d'un critère.
MENTIONS_CRITERE = {
    "declaratif": _("déclaratif (données déclarées seules)"),
    "peu_fiable": _("Lecture peu fiable : vérifiez la pièce dans la visionneuse"),
}


def get_client() -> AIClient:
    """Client IA de la notation (remplacé par un client simulé dans les tests)."""
    return AIClient()


def prompt() -> Prompt:
    return load_prompt(PROMPT_NOM, PROMPT_VERSION)


def delai_limite():
    return timezone.now() - timedelta(minutes=DELAI_MINUTES)


def texte_max() -> int:
    return int(getattr(settings, "GRILLE_TEXTE_MAX", 60_000))


# --------------------------------------------------------------------------------------
# Erreurs
# --------------------------------------------------------------------------------------


class NotationIndisponible(Exception):
    """Lancement refusé : rien n'a été créé (sauf ``deja_en_cours`` : la notation active)."""

    def __init__(self, code: str, message=None, *, score: Score | None = None, **data):
        defaut, status = REFUS[code]
        self.message = message if message is not None else defaut
        super().__init__(str(self.message))
        self.code = code
        self.status = status
        self.score = score
        self.data = data


class CorrectionRefusee(Exception):
    """Correction refusée : rien n'est écrit."""

    def __init__(self, code: str, message, status: int = 400):
        super().__init__(str(message))
        self.code = code
        self.message = message
        self.status = status


# --------------------------------------------------------------------------------------
# Candidature notable (règle 23)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Notabilite:
    ok: bool
    code: str = ""

    @property
    def motif(self) -> str:
        return str(MOTIFS_NON_NOTABLE.get(self.code, "")) if self.code else ""


def grille_active(poste_id: int | None) -> GrilleEvaluation | None:
    if poste_id is None:
        return None
    return GrilleEvaluation.objects.filter(poste_concours_id=poste_id, statut=G.ACTIVE).first()


def dernier_verdict(candidature_id: int) -> str | None:
    return (
        VerificationEligibilite.objects.filter(candidature_id=candidature_id)
        .order_by("-created_at", "-id")
        .values_list("resultat", flat=True)
        .first()
    )


def notabilite(
    candidature: Candidature,
    *,
    grille: GrilleEvaluation | None,
    verdict: str | None,
    a_decision: bool,
) -> Notabilite:
    """Conditions de la règle 23 (hors configuration de l'IA), sans requête."""
    if candidature.type != Candidature.Type.CONCOURS or candidature.poste_concours_id is None:
        return Notabilite(False, "hors_concours")
    if candidature.est_absente_du_site:
        return Notabilite(False, "retiree")
    if grille is None:
        return Notabilite(False, "sans_grille")
    if candidature.statut in (Candidature.Statut.NON_ELIGIBLE, Candidature.Statut.REJETEE):
        return Notabilite(False, "non_eligible")
    if not a_decision:
        if verdict is None:
            return Notabilite(False, "eligibilite_non_verifiee")
        if verdict not in (Verdict.ELIGIBLE, Verdict.A_VERIFIER):
            return Notabilite(False, "moteur_non_eligible")
    if candidature.poste_concours.concours.statut == Concours.Statut.TERMINE:
        return Notabilite(False, "concours_termine")
    return Notabilite(True)


def candidature_notable(candidature: Candidature) -> Notabilite:
    """Fonction unique de la règle 23 (fiche, lot, service)."""
    return notabilite(
        candidature,
        grille=grille_active(candidature.poste_concours_id),
        verdict=dernier_verdict(candidature.pk),
        a_decision=candidature.decisions.exists(),
    )


# --------------------------------------------------------------------------------------
# Dossier : documents lus, données déclarées, empreinte (règles 27, 28, 31, 37)
# --------------------------------------------------------------------------------------

_PAGE = re.compile(r"^=== Page (\d+) ===$", re.MULTILINE)
#: Balises de délimitation de la consigne neutralisées dans tout contenu inséré (injection) :
#: sans borne de longueur, sur plusieurs lignes, ouverture seule si jamais refermée.
_BALISES = re.compile(
    r"(?:<|&lt;|＜|‹)\s*/?\s*(?:document|poste|criteres|donnees_declarees)\b"
    r"(?:[^<>＜＞‹›]*?(?:>|&gt;|＞|›))?",
    re.IGNORECASE,
)


def neutraliser(texte: str) -> str:
    return _BALISES.sub("[balise retirée]", neutraliser_balises(texte or ""))


def _reperes_retenus(texte: str) -> list[re.Match]:
    """Vrais repères ``=== Page N ===`` (1, 2, 3… dans l'ordre). Un repère forgé dans le
    contenu d'une page annonce une page suivante **avant** son vrai repère : pour chaque
    numéro, le dernier repère compatible avec l'ordre des suivants est retenu."""
    par_numero: dict[int, list[re.Match]] = {}
    for m in _PAGE.finditer(texte):
        par_numero.setdefault(int(m.group(1)), []).append(m)
    n = 0
    while n + 1 in par_numero:
        n += 1
    retenus: list[re.Match] = []
    limite = len(texte) + 1
    for numero in range(n, 0, -1):
        avant = [m for m in par_numero[numero] if m.start() < limite]
        if not avant:  # ordre incohérent : premier repère de chaque page, dans l’ordre
            retenus = []
            for m in _PAGE.finditer(texte):
                if int(m.group(1)) == len(retenus) + 1:
                    retenus.append(m)
            return retenus
        retenus.append(avant[-1])
        limite = avant[-1].start()
    return retenus[::-1]


def pages_de(texte: str) -> dict[int, str]:
    """Pages d'un texte lu (repères ``=== Page N ===``) ; tout autre repère du contenu est
    neutralisé (repère forgé)."""
    texte = texte or ""
    coupes = _reperes_retenus(texte)
    pages = {}
    for i, m in enumerate(coupes):
        fin = coupes[i + 1].start() if i + 1 < len(coupes) else len(texte)
        pages[i + 1] = retirer_reperes(texte[m.end() : fin]).strip()
    return pages


def texte_segment(texte: str, pages: tuple[int, int] | None) -> str:
    """Texte d'un document : tout le texte d'une pièce simple, les pages du segment pour un
    dossier combiné. Les repères de page sont reconstruits ; ceux du contenu sont neutralisés."""
    par_page = pages_de(texte)
    if not par_page:
        return retirer_reperes(texte)
    a, b = pages or (1, max(par_page))
    return "\n".join(f"=== Page {p} ===\n{par_page[p]}" for p in range(a, b + 1) if p in par_page)


def donnees_declarees_envoyees(donnees: dict | None) -> dict:
    """Données déclarées limitées à la liste d'autorisation (KAN-46, règle 43)."""
    donnees = donnees if isinstance(donnees, dict) else {}
    return {k: donnees[k] for k in CLES_DECLAREES if donnees.get(k) not in (None, "", [], {})}


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True, default=str)


def _pieces_lisibles(candidature_id: int) -> list[Piece]:
    return list(
        Piece.objects.filter(candidature_id=candidature_id, type__in=TYPES_LUS)
        .courantes()
        .order_by("type", "id")
        .prefetch_related(
            Prefetch("extractions", queryset=Extraction.objects.order_by("-created_at", "-id"))
        )
    )


def empreinte_dossier(candidature: Candidature, pieces: Iterable[Piece]) -> str:
    """Empreinte du dossier (règle 37) : pièces courantes (type, SHA-256), lecture courante de
    chacune et données déclarées. ``pieces`` : pièces de la candidature, extractions
    pré-chargées (aucune requête)."""
    lignes = []
    for p in sorted((p for p in pieces if p.est_courante), key=lambda p: p.pk):
        extraction = None
        if p.type in TYPES_LUS:
            extraction = next(
                (
                    e.pk
                    for e in sorted(
                        p.extractions.all(), key=lambda e: (e.created_at, e.pk), reverse=True
                    )
                    if est_courante(e, p)
                ),
                None,
            )
        lignes.append([p.pk, p.type, (p.sha256 or "").lower(), extraction])
    contenu = {"pieces": lignes, "declarees": candidature.donnees_declarees or {}}
    brut = json.dumps(contenu, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(brut.encode("utf-8")).hexdigest()


def empreinte_courante(candidature: Candidature) -> str:
    pieces = list(
        Piece.objects.filter(candidature_id=candidature.pk)
        .courantes()
        .prefetch_related(
            Prefetch(
                "extractions",
                queryset=Extraction.objects.defer("texte", "donnees").order_by("-created_at"),
            )
        )
    )
    return empreinte_dossier(candidature, pieces)


@dataclass
class DocumentEnvoye:
    ref: str
    piece_id: int
    extraction_id: int
    type: str
    pages: tuple[int, int] | None
    texte: str
    numerise: bool
    confiance: float | None

    @property
    def source(self) -> str:
        return str(SOURCE_DU_TYPE.get(self.type, ""))

    @property
    def pages_libelle(self) -> str:
        if not self.pages:
            return ""
        a, b = self.pages
        return str(a) if a == b else f"{a}-{b}"


@dataclass
class EtatDossier:
    """Lecture du dossier : pièces à lire, lecture en cours, lecture partielle (règle 27)."""

    a_lire: list[Piece] = field(default_factory=list)
    en_lecture: bool = False
    #: Pièces non envoyées (lecture en échec, ignorée) ou lues en partie : {piece_id, type,
    #: motif} (code du motif KAN-41, jamais de contenu).
    partielle: list[dict] = field(default_factory=list)


def etat_dossier(pieces: list[Piece]) -> EtatDossier:
    """``pieces`` : pièces lisibles courantes, extractions pré-chargées."""
    out = EtatDossier()
    for etat in etats_lecture(pieces):
        if etat.etat in ("non_lue", "obsolete"):
            out.a_lire.append(etat.piece)
        elif etat.etat == "en_cours":
            out.en_lecture = True
        elif etat.etat in ("echec", "ignoree"):
            code = etat.derniere.code if etat.derniere is not None else ""
            out.partielle.append(
                {"piece_id": etat.piece.pk, "type": etat.piece.type, "motif": code or etat.etat}
            )
        elif etat.courante is not None and etat.courante.pages_non_lues:
            out.partielle.append(
                {"piece_id": etat.piece.pk, "type": etat.piece.type, "motif": "pages_non_lues"}
            )
    return out


@dataclass
class Dossier:
    documents: list[DocumentEnvoye]
    declarees: str
    partielle: list[dict]
    empreinte: str
    pieces: list[Piece]

    def par_ref(self) -> dict[str, DocumentEnvoye]:
        return {d.ref: d for d in self.documents}

    @property
    def taille(self) -> int:
        return sum(len(d.texte) for d in self.documents) + len(self.declarees)

    def sources(self) -> set[str]:
        """Sources exploitables : documents **texte** lus et données déclarées non vides."""
        out = {d.source for d in self.documents if not d.numerise and d.texte.strip()}
        if self.declarees:
            out.add(SourceAttendue.DONNEES_DECLAREES)
        return out

    def description(self) -> list[dict]:
        """Pièces, extractions et pages utilisées (traçabilité, sans contenu)."""
        out = [
            {
                "ref": d.ref,
                "piece_id": d.piece_id,
                "extraction_id": d.extraction_id,
                "type": d.type,
                "pages": d.pages_libelle,
                "numerise": d.numerise,
                "confiance": d.confiance,
            }
            for d in self.documents
        ]
        if self.declarees:
            out.append({"ref": REF_DECLARE, "type": "donnees_declarees"})
        out += [{"ref": "", "non_envoye": True, **p} for p in self.partielle]
        return out


def preparer_dossier(candidature: Candidature) -> Dossier:
    """Documents lus courants (sauf segments « autre »), données déclarées autorisées, chacun
    passé par la neutralisation des balises et le retrait des données sensibles (règle 28)."""
    candidat = candidature.candidat

    def nettoyer(texte: str) -> str:
        return retirer_donnees_sensibles(
            neutraliser(texte),
            date_naissance=candidat.date_naissance,
            valeurs=[v for v in (candidat.ville, candidat.region) if v],
        )

    pieces = _pieces_lisibles(candidature.pk)
    etat = etat_dossier(pieces)
    partielle = list(etat.partielle)
    documents: list[DocumentEnvoye] = []
    for piece in pieces:
        courante = next(
            (e for e in piece.extractions.all() if est_courante(e, piece)),
            None,
        )
        if courante is None:
            continue
        courante.piece = piece
        numerise = courante.methode == Extraction.Methode.VISION or not (courante.texte or "")
        for doc in documents_de(courante):
            if doc.type not in SOURCE_DU_TYPE:
                continue  # segment « autre » : jamais envoyé (règle 28)
            if numerise and doc.donnees is None:
                # Segment numérisé sans bloc de données lues : rien à envoyer, compté comme
                # lecture partielle (jamais d'erreur interne).
                partielle.append(
                    {"piece_id": piece.pk, "type": doc.type, "motif": "segment_sans_donnees"}
                )
                continue
            if numerise:
                data = doc.donnees.model_dump(
                    mode="json", exclude={"nom_titulaire", "remarques", "confiance"}
                )
                texte = nettoyer(_json(data))
            else:
                texte = nettoyer(texte_segment(courante.texte, doc.pages))
            documents.append(
                DocumentEnvoye(
                    ref=f"D{len(documents) + 1}",
                    piece_id=piece.pk,
                    extraction_id=courante.pk,
                    type=doc.type,
                    pages=doc.pages,
                    texte=texte,
                    numerise=numerise,
                    confiance=doc.confiance,
                )
            )
    declarees = donnees_declarees_envoyees(candidature.donnees_declarees)
    return Dossier(
        documents=documents,
        declarees=nettoyer(_json(declarees)) if declarees else "",
        partielle=partielle,
        empreinte=empreinte_dossier(candidature, pieces_all(candidature, pieces)),
        pieces=pieces,
    )


def pieces_all(candidature: Candidature, lisibles: list[Piece]) -> list[Piece]:
    """Pièces courantes de la candidature (lisibles déjà chargées + autres types)."""
    autres = list(
        Piece.objects.filter(candidature_id=candidature.pk).exclude(type__in=TYPES_LUS).courantes()
    )
    return [*lisibles, *autres]


# --------------------------------------------------------------------------------------
# Entrée envoyée (règle 28)
# --------------------------------------------------------------------------------------


def poste_envoye(poste) -> dict:
    """Champs du poste envoyés : sans organisation (nom et variantes retirés), sans segment
    discriminatoire ; jamais la ville, le nombre de postes ni les dates."""
    concours = poste.concours

    def n(texte: str) -> str:
        return retirer_exigences_discriminatoires(sans_organisation(texte or "", concours))[0]

    return {
        "intitule": n(poste.intitule),
        "fonction": n(poste.get_fonction_display() if poste.fonction else ""),
        "secteur": n(poste.secteur),
        "missions": n(poste.missions),
        "description": n(poste.description),
    }


def criteres_envoyes(criteres: Sequence[Critere], concours=None) -> list[dict]:
    """Critères envoyés : jamais la pondération ni la note maximale (l'IA ne connaît pas le
    poids des critères) ; nom de l'organisation retiré des textes saisis."""
    libelles = dict(SourceAttendue.choices)

    def n(texte) -> str:
        texte = str(texte or "")
        return sans_organisation(texte, concours) if concours is not None else texte

    return [
        {
            "code": c.code,
            "libelle": n(c.libelle),
            "description": n(c.description),
            "echelle": [
                {
                    "niveau": k,
                    "libelle": n((x or {}).get("libelle", "")),
                    "descripteur": n((x or {}).get("descripteur", "")),
                }
                for k, x in enumerate(c.echelle or [])
            ],
            "consignes": n(c.consignes_ia),
            "sources_attendues": [str(libelles.get(s, s)) for s in (c.sources_attendues or [])],
        }
        for c in criteres
    ]


_LIBELLE_TYPE = {
    Piece.Type.CV: "CV",
    Piece.Type.DIPLOME: "Diplôme",
    Piece.Type.ATTESTATION_TRAVAIL: "Attestation de travail",
}


def consigne(poste: dict, criteres: list[dict], dossier: Dossier) -> str:
    blocs = [
        "Propose un niveau pour chaque critère de la grille, à partir du dossier ci-dessous.",
        f"<poste>\n{neutraliser(_json(poste))}\n</poste>",
        f"<criteres>\n{neutraliser(_json(criteres))}\n</criteres>",
    ]
    for d in dossier.documents:
        attributs = f'ref="{d.ref}" type="{_LIBELLE_TYPE.get(d.type, d.type)}"'
        if d.pages:
            attributs += f' pages="{d.pages_libelle}"'
        if d.numerise:
            attributs += ' numerise="oui"'
        blocs.append(f"<document {attributs}>\n{d.texte}\n</document>")
    if dossier.declarees:
        blocs.append(
            f'<donnees_declarees ref="{REF_DECLARE}">\n{dossier.declarees}\n</donnees_declarees>'
        )
    return "\n".join(blocs)


# --------------------------------------------------------------------------------------
# Interprétation de la réponse (règles 29 à 32) — déterministe, sans accès base
# --------------------------------------------------------------------------------------


def textes_reponse(reponse: ScoreGrille) -> list[str]:
    """Tous les textes rédigés par l'IA (justifications et citations), soumis au contrôle de
    conformité **avant** toute vérification (règle 33)."""
    out: list[str] = []
    for c in reponse.criteres:
        out.append(c.justification)
        out += [x.citation for x in c.extraits]
    return [t for t in out if t]


def _court(texte: str | None, maximum: int = JUSTIFICATION_MAX) -> str:
    texte = (texte or "").strip()
    return texte if len(texte) <= maximum else texte[: maximum - 1] + "…"


@dataclass
class CritereInterprete:
    critere: Critere
    etat: str
    raison: str = ""
    niveau: int | None = None
    note: Decimal | None = None
    justification: str = ""
    extraits: list[dict] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)


class _Verificateur:
    """Vérifie les citations contre le texte du document cité (``entree.Source``)."""

    def __init__(self, dossier: Dossier):
        self.documents = dossier.par_ref()
        self.sources: dict[str, Source] = {}
        self.pages: dict[str, dict[int, Source]] = {}
        for d in dossier.documents:
            if not d.numerise:
                self.sources[d.ref] = source_cv(d.texte)
                par_page = pages_de(d.texte)
                if len(par_page) > 1:
                    self.pages[d.ref] = {p: Source(t) for p, t in par_page.items()}
        self.declarees = source_cv(dossier.declarees) if dossier.declarees else None
        self.confiance_min = float(getattr(settings, "AI_CONFIANCE_MIN", 0.7))

    def verifier(self, ref: str, citation: str, sources_attendues: list[str]):
        """``(extrait, raison)`` : l'extrait vérifié, ou la raison du rejet (``NUMERISEE`` :
        ni vérifié ni rejeté)."""
        ref = (ref or "").strip().upper()
        if ref == REF_DECLARE:
            if self.declarees is None:
                return None, NON_RETROUVE
            if SourceAttendue.DONNEES_DECLAREES not in sources_attendues:
                return None, SOURCE_NON_ATTENDUE
            if not self.declarees.contient(citation):
                return None, NON_RETROUVE
            if not extrait_suffisant(citation):
                return None, TROP_COURT
            return {
                "citation": _court(citation),
                "document": REF_DECLARE,
                "piece_id": None,
                "pages": "",
                "source": SourceAttendue.DONNEES_DECLAREES.value,
            }, ""
        doc = self.documents.get(ref)
        if doc is None:
            return None, NON_RETROUVE
        if doc.source not in sources_attendues:
            return None, SOURCE_NON_ATTENDUE
        if doc.numerise:
            return None, NUMERISEE
        if not self.sources[ref].contient(citation):
            return None, NON_RETROUVE
        if not extrait_suffisant(citation):
            return None, TROP_COURT
        pages = doc.pages_libelle
        for page, source in self.pages.get(ref, {}).items():
            if source.contient(citation):
                pages = str(page)
                break
        return {
            "citation": _court(citation),
            "document": ref,
            "piece_id": doc.piece_id,
            "pages": pages,
            "source": doc.source,
            "type": doc.type,
            "peu_fiable": doc.confiance is not None and doc.confiance < self.confiance_min,
        }, ""


def interpreter(
    reponse: ScoreGrille, criteres: Sequence[Critere], dossier: Dossier, *, suspect: bool
) -> tuple[list[CritereInterprete], int]:
    """États, niveaux, notes et citations vérifiées de chaque critère de la grille ; renvoie
    aussi le nombre de citations écartées faute de source vérifiable."""
    verif = _Verificateur(dossier)
    reponses = {}
    doublons = set()
    for item in reponse.criteres:
        code = (item.code or "").strip().lower()  # code inconnu : ignoré
        if code in reponses:
            doublons.add(code)  # propositions multiples : aucune n'est retenue
        reponses.setdefault(code, item)
    ecartes = 0
    out = []
    for critere in criteres:
        r = reponses.get(critere.code.lower())
        if r is None:
            out.append(CritereInterprete(critere, calcul.A_VERIFIER, ABSENT))
            continue
        if critere.code.lower() in doublons:
            out.append(CritereInterprete(critere, calcul.A_VERIFIER, DOUBLON))
            continue
        c = CritereInterprete(critere, calcul.A_VERIFIER, justification=_court(r.justification))
        out.append(c)
        if r.statut == "incertain":
            c.raison = INCERTAIN
            continue
        if r.statut == "non_evaluable":
            c.etat, c.raison = calcul.NON_EVALUABLE, NON_EVALUABLE
            continue
        if r.niveau is None or not 0 <= r.niveau <= critere.niveau_max or critere.niveau_max < 1:
            c.raison = HORS_ECHELLE
            continue
        c.niveau = r.niveau
        raisons = []
        sources = list(critere.sources_attendues or [])
        ecartes += max(0, len(r.extraits) - CITATIONS_MAX)
        for x in r.extraits[:CITATIONS_MAX]:
            extrait, raison = verif.verifier(x.document, x.citation, sources)
            if extrait is not None:
                c.extraits.append(extrait)
            else:
                raisons.append(raison)
                if raison != NUMERISEE:
                    ecartes += 1
        if c.extraits:
            c.etat = calcul.EVALUE
            c.note = calcul.note_niveau(r.niveau, critere.niveau_max, critere.bareme_max)
            if all(e["source"] == SourceAttendue.DONNEES_DECLAREES for e in c.extraits):
                c.mentions.append("declaratif")
            if any(e.get("peu_fiable") for e in c.extraits):
                c.mentions.append("peu_fiable")
        elif not r.extraits and r.niveau == 0:
            # Niveau 0 sans citation : le dossier ne traite pas du critère (jamais noté 0).
            c.etat, c.raison = calcul.NON_EVALUABLE, NON_EVALUABLE
        elif NUMERISEE in raisons:
            c.raison = NUMERISEE
        else:
            c.raison = raisons[0] if raisons else SANS_CITATION
    if suspect:
        for c in out:
            if c.etat == calcul.EVALUE:
                c.etat, c.note, c.raison = calcul.A_VERIFIER, None, SUSPECT
    return out, ecartes


def criteres_sans_source(criteres: Sequence[Critere]) -> list[CritereInterprete]:
    return [CritereInterprete(c, calcul.A_VERIFIER, AUCUNE_SOURCE) for c in criteres]


# --------------------------------------------------------------------------------------
# Péremption et score courant (règle 37) — calculés à l'affichage, aucune écriture
# --------------------------------------------------------------------------------------


def version_anterieure(score: Score) -> bool:
    if score.statut != Statut.TERMINEE:
        return False
    if score.origine == Score.Origine.HUMAIN:
        return score.calcul_version != calcul.GRILLE_CALCUL_VERSION
    return (
        score.prompt_version != PROMPT_VERSION
        or score.lexiques_version != LEXIQUES_VERSION
        or score.conformite_version != conformite.CONFORMITE_VERSION
        or score.calcul_version != calcul.GRILLE_CALCUL_VERSION
    )


def motifs_peremption(score: Score, grille_active_id: int | None, empreinte: str) -> list[str]:
    """Codes : ``grille`` (version non active), ``dossier`` (empreinte), ``version``."""
    if score is None or score.statut != Statut.TERMINEE:
        return []
    out = []
    if score.grille_id != grille_active_id:
        out.append("grille")
    if score.empreinte_dossier != empreinte:
        out.append("dossier")
    if version_anterieure(score):
        out.append("version")
    return out


def derniere_close(candidature_id: int) -> Score | None:
    return (
        Score.objects.filter(candidature_id=candidature_id)
        .exclude(statut__in=Score.STATUTS_ACTIFS)
        .order_by("-created_at", "-id")
        .first()
    )


def score_courant(candidature_id: int) -> Score | None:
    """Score courant (règle 37) : la dernière notation close, si elle est terminée (une
    dernière notation en échec ou écartée ne laisse aucun score courant)."""
    derniere = derniere_close(candidature_id)
    return derniere if derniere is not None and derniere.statut == Statut.TERMINEE else None


# --------------------------------------------------------------------------------------
# Lancement (règles 24 à 27, 34)
# --------------------------------------------------------------------------------------


def _journal_systeme(score_id: int, candidature_id: int, avant: str, motif: str) -> None:
    """Transition faite par le système (sans utilisateur) : entrée ``update`` technique, sans
    donnée nominative."""
    log(
        AuditAction.UPDATE,
        actor_repr="système",
        object_repr=f"Notation #{score_id} (Candidature #{candidature_id})",
        before={"statut": avant},
        after={"statut": Statut.ECHEC, "motif_echec": motif},
        metadata={
            "operation": "score_grille_systeme",
            "score_id": score_id,
            "candidature_id": candidature_id,
            "motif": motif,
        },
    )


def expirer_actives(candidature_id: int) -> int:
    """Notations actives depuis plus de 20 minutes → échec « délai dépassé ». Appelé au
    lancement et par la tâche, jamais par un affichage (règle 25). Chaque passage est
    journalisé."""
    limite = delai_limite()
    expirees = list(
        Score.objects.filter(
            candidature_id=candidature_id,
            statut__in=Score.STATUTS_ACTIFS,
            created_at__lt=limite,
        ).values_list("pk", "statut")
    )
    nb = 0
    for pk, avant in expirees:
        if Score.objects.filter(pk=pk, statut__in=Score.STATUTS_ACTIFS).update(
            statut=Statut.ECHEC, motif_echec="delai_depasse", terminee_le=timezone.now()
        ):
            _journal_systeme(pk, candidature_id, avant, "delai_depasse")
            nb += 1
    return nb


def _envoyer(score_ids: list[int]) -> None:
    from .tasks import noter_sur_grille

    for pk in score_ids:
        try:
            noter_sur_grille.delay(pk)
        except Exception:  # noqa: BLE001 — broker indisponible : échec visible
            logger.exception("Notation #%s : mise en file impossible", pk)
            if Score.objects.filter(pk=pk, statut=Statut.EN_ATTENTE).update(
                statut=Statut.ECHEC, motif_echec="file_indisponible", terminee_le=timezone.now()
            ):
                cid = Score.objects.filter(pk=pk).values_list("candidature_id", flat=True).first()
                _journal_systeme(pk, cid, Statut.EN_ATTENTE, "file_indisponible")


class _GrilleNonConforme(Exception):
    def __init__(self, grille, non_conformes):
        super().__init__("grille non conforme")
        self.grille = grille
        self.non_conformes = non_conformes


def _message_non_conforme(non_conformes) -> str:
    return str(_("Grille non conforme : corrigez le critère « %(libelle)s » avant de noter.")) % {
        "libelle": non_conformes[0][0].libelle
    }


def _verrouiller(candidature: Candidature) -> GrilleEvaluation | None:
    """Verrou de la candidature puis de la grille active de son poste (gel concurrent : aucune
    modification de la grille ne peut s'intercaler entre le contrôle et la création du score)."""
    Candidature.objects.select_for_update().only("pk").get(pk=candidature.pk)
    return (
        GrilleEvaluation.objects.select_for_update(of=("self",))
        .filter(poste_concours_id=candidature.poste_concours_id, statut=G.ACTIVE)
        .first()
    )


def _creer_score(candidature: Candidature, grille: GrilleEvaluation, **champs) -> Score:
    """Création d'un score sous verrou de la grille (règle 19) ; ``figee_le`` renseigné
    explicitement dans la même transaction."""
    score = Score.objects.create(candidature=candidature, grille=grille, **champs)
    if grille.figee_le is None:
        grille.figee_le = timezone.now()
        GrilleEvaluation.objects.filter(pk=grille.pk, figee_le__isnull=True).update(
            figee_le=grille.figee_le
        )
    return score


def _controles(
    candidature: Candidature, grille: GrilleEvaluation | None, *, confirmer: bool
) -> tuple[Score | None, bool]:
    """Contrôles communs (verrous posés) ; renvoie le score courant et s'il s'agit d'une
    relance. Lève ``NotationIndisponible`` ou ``_GrilleNonConforme``."""
    expirer_actives(candidature.pk)
    active = (
        Score.objects.filter(candidature_id=candidature.pk, statut__in=Score.STATUTS_ACTIFS)
        .order_by("-created_at")
        .first()
    )
    if active is not None:
        raise NotationIndisponible("deja_en_cours", score=active)
    n = notabilite(
        candidature,
        grille=grille,
        verdict=dernier_verdict(candidature.pk),
        a_decision=candidature.decisions.exists(),
    )
    if not n.ok:
        status = 409 if n.code == "concours_termine" else 400
        exc = NotationIndisponible("non_notable", n.motif, notabilite=n.code)
        exc.status = status
        raise exc
    # Défense en profondeur (règle 12) : contrôle rejoué avec la version de lexique en vigueur.
    non_conformes = conformite.criteres_non_conformes(grille)
    if non_conformes:
        raise _GrilleNonConforme(grille, non_conformes)
    courant = score_courant(candidature.pk)
    relance = Score.objects.filter(candidature_id=candidature.pk).exists()
    if courant is not None and not confirmer:
        a_jour = not motifs_peremption(courant, grille.pk, empreinte_courante(candidature))
        nb = courant.nb_corrections
        if a_jour or nb:
            raise NotationIndisponible(
                "confirmation_requise", score=courant, a_jour=a_jour, nb_corrections=nb
            )
    return courant, relance


def _refus_non_conforme(exc: _GrilleNonConforme, candidature, user, request) -> None:
    """Refus journalisé avec la **catégorie seule**, jamais le texte du critère (règle 9)."""
    log(
        AuditAction.UPDATE,
        actor=user,
        request=request,
        obj=candidature,
        object_repr=f"Candidature #{candidature.pk}",
        metadata={
            "operation": "score_grille",
            "refus": "grille_non_conforme",
            "candidature_id": candidature.pk,
            "grille_id": exc.grille.pk,
            "version": exc.grille.version,
            "criteres": [c.code for c, _cats in exc.non_conformes],
            "categories": sorted({x for _c, cats in exc.non_conformes for x in cats}),
            "conformite_version": conformite.CONFORMITE_VERSION,
        },
    )


def _metadata_creation(score: Score, grille: GrilleEvaluation, relance: bool, **extra) -> dict:
    data = {
        "operation": "score_grille",
        "candidature_id": score.candidature_id,
        "score_id": score.pk,
        "grille_id": grille.pk,
        "poste_id": grille.poste_concours_id,
        "version": grille.version,
        "relance": relance,
        "origine": score.origine,
        "conformite_version": score.conformite_version,
    }
    if score.lot_id:
        data["lot_id"] = str(score.lot_id)
    data.update({k: v for k, v in extra.items() if v is not None})
    return data


def lancer_notation(
    candidature: Candidature,
    user,
    *,
    confirmer: bool = False,
    request=None,
    lot_id: uuid.UUID | None = None,
) -> Score:
    """« Noter sur la grille » / « Relancer la notation » (règle 24). Crée un ``Score``
    « en attente » (origine IA) et met la tâche en file après validation."""
    if candidature.type != Candidature.Type.CONCOURS or candidature.poste_concours_id is None:
        raise NotationIndisponible("hors_concours")
    if not ia_configuree():
        raise NotationIndisponible("ia_non_configuree")
    try:
        with transaction.atomic():
            grille = _verrouiller(candidature)
            _courant, relance = _controles(candidature, grille, confirmer=confirmer)
            pieces = _pieces_lisibles(candidature.pk)
            etat = etat_dossier(pieces)
            attente = bool(etat.a_lire or etat.en_lecture)
            try:
                with transaction.atomic():
                    score = _creer_score(
                        candidature,
                        grille,
                        statut=Statut.EN_ATTENTE,
                        origine=Score.Origine.IA,
                        auteur=user,
                        attente_lecture=attente,
                        prompt_version=PROMPT_VERSION,
                        lexiques_version=LEXIQUES_VERSION,
                        conformite_version=conformite.CONFORMITE_VERSION,
                        calcul_version=calcul.GRILLE_CALCUL_VERSION,
                        lot_id=lot_id,
                    )
            except IntegrityError as exc:  # lancement concurrent (contrainte d'unicité)
                raise NotationIndisponible("deja_en_cours") from exc
            log(
                AuditAction.CREATE,
                actor=user,
                obj=score,
                request=request,
                object_repr=str(score),
                metadata=_metadata_creation(
                    score,
                    grille,
                    relance,
                    attente_lecture=attente,
                    pieces_a_lire=[p.pk for p in etat.a_lire] or None,
                ),
            )
            if etat.a_lire:
                from apps.documents.lecture import mettre_en_file

                # Sans effet pour une empreinte déjà lue ou une lecture en cours (KAN-41).
                mettre_en_file(etat.a_lire, user=user)
            # Toujours mise en file : la tâche, idempotente, attend la lecture si besoin.
            transaction.on_commit(lambda: _envoyer([score.pk]))
    except _GrilleNonConforme as exc:
        _refus_non_conforme(exc, candidature, user, request)
        raise NotationIndisponible(
            "grille_non_conforme", _message_non_conforme(exc.non_conformes)
        ) from None
    return score


def noter_manuellement(
    candidature: Candidature, user, *, confirmer: bool = False, request=None
) -> Score:
    """« Noter manuellement » (règle 34, Q10) : score d'origine humaine, terminé, sans appel
    IA, tous critères « non évalués » ; les notes sont saisies par des corrections motivées."""
    if candidature.type != Candidature.Type.CONCOURS or candidature.poste_concours_id is None:
        raise NotationIndisponible("hors_concours")
    try:
        with transaction.atomic():
            grille = _verrouiller(candidature)
            _courant, relance = _controles(candidature, grille, confirmer=confirmer)
            maintenant = timezone.now()
            try:
                with transaction.atomic():
                    score = _creer_score(
                        candidature,
                        grille,
                        statut=Statut.TERMINEE,
                        origine=Score.Origine.HUMAIN,
                        auteur=user,
                        empreinte_dossier=empreinte_courante(candidature),
                        lexiques_version=LEXIQUES_VERSION,
                        conformite_version=conformite.CONFORMITE_VERSION,
                        calcul_version=calcul.GRILLE_CALCUL_VERSION,
                        couverture=0,
                        couverture_retenue=0,
                        demarree_le=maintenant,
                        terminee_le=maintenant,
                    )
            except IntegrityError as exc:
                raise NotationIndisponible("deja_en_cours") from exc
            ScoreCritere.objects.bulk_create(
                [
                    ScoreCritere(
                        score=score,
                        critere=c,
                        etat_ia=EtatNote.NON_EVALUE,
                        etat_retenu=EtatNote.NON_EVALUE,
                    )
                    for c in grille.criteres.order_by("ordre", "id")
                ]
            )
            log(
                AuditAction.CREATE,
                actor=user,
                obj=score,
                request=request,
                object_repr=str(score),
                metadata=_metadata_creation(score, grille, relance, manuelle=True),
            )
    except _GrilleNonConforme as exc:
        _refus_non_conforme(exc, candidature, user, request)
        raise NotationIndisponible(
            "grille_non_conforme", _message_non_conforme(exc.non_conformes)
        ) from None
    return score


def reprendre_apres_lecture(candidature_id: int) -> None:
    """Appelé à la fin d'une lecture de pièce (KAN-41) : met en file les notations qui
    attendaient la lecture du dossier (règle 27). Ne lance jamais de nouvelle notation."""
    ids = list(
        Score.objects.filter(
            candidature_id=candidature_id, statut=Statut.EN_ATTENTE, attente_lecture=True
        ).values_list("pk", flat=True)
    )
    if ids:
        transaction.on_commit(lambda: _envoyer(ids))


# --------------------------------------------------------------------------------------
# Exécution (règles 28 à 36) — tâche Celery idempotente
# --------------------------------------------------------------------------------------


class _Arret(Exception):
    def __init__(self, statut: str, motif: str = ""):
        super().__init__(motif)
        self.statut = statut
        self.motif = motif


def _reserver(score_id: int) -> Score | None:
    """``UPDATE … WHERE statut='en_attente'`` : une seule exécution, même relivrée (CA36)."""
    if not Score.objects.filter(pk=score_id, statut=Statut.EN_ATTENTE).update(
        statut=Statut.EN_COURS, demarree_le=timezone.now()
    ):
        return None
    return (
        Score.objects.select_related(
            "candidature__candidat",
            "candidature__poste_concours__concours__organisation",
            "grille",
            "auteur",
        )
        .filter(pk=score_id, statut=Statut.EN_COURS)
        .first()
    )


_CHAMPS_CLOTURE = (
    "statut",
    "motif_echec",
    "note_globale",
    "couverture",
    "note_retenue",
    "couverture_retenue",
    "nb_extraits_ecartes",
    "mentions",
    "empreinte_dossier",
    "documents",
    "appel_ia",
    "modele",
    "prompt_version",
    "terminee_le",
)


def executer_notation(score_id: int, *, client: AIClient | None = None) -> Score | None:
    """Exécute une notation « en attente ». Sans effet (``None``) si elle n'est plus en attente
    (relivraison) ou si la lecture du dossier qu'elle attend est encore en cours."""
    attente = (
        Score.objects.filter(pk=score_id, statut=Statut.EN_ATTENTE)
        .only("pk", "candidature_id", "attente_lecture", "created_at")
        .first()
    )
    if attente is None:
        return None
    if attente.created_at < delai_limite():
        expirer_actives(attente.candidature_id)
        return None
    if attente.attente_lecture:
        etat = etat_dossier(_pieces_lisibles(attente.candidature_id))
        if etat.en_lecture:
            return None  # reprise par ``reprendre_apres_lecture``
    score = _reserver(score_id)
    if score is None:
        return None
    criteres: list[CritereInterprete] = []
    try:
        criteres = _noter(score, client)
    except _Arret as arret:
        score.statut, score.motif_echec = arret.statut, arret.motif
        criteres = []
    except Exception as exc:  # noqa: BLE001 — jamais de notation bloquée « en cours »
        # Journal technique sans contenu du dossier (type et identifiants seuls).
        logger.error(
            "Notation #%s (candidature #%s) : erreur interne %s",
            score.pk,
            score.candidature_id,
            type(exc).__name__,
        )
        _vider(score)
        score.statut, score.motif_echec = Statut.ECHEC, "erreur_interne"
        criteres = []
    if score.statut != Statut.TERMINEE:
        _vider(score)
    score.terminee_le = timezone.now()
    with transaction.atomic():
        champs = {f: getattr(score, f) for f in _CHAMPS_CLOTURE}
        close = Score.objects.filter(pk=score.pk, statut=Statut.EN_COURS).update(**champs)
        if close and criteres:
            ScoreCritere.objects.bulk_create([_ligne(score, c) for c in criteres])
    if not close:
        # Notation close pendant l'appel (délai dépassé) : résultat abandonné, mais l'appel IA
        # éventuel reste rattaché au score et tracé (règle 35, traçabilité IA).
        logger.warning("Notation #%s close pendant l'exécution", score.pk)
        if score.appel_ia_id:
            Score.objects.filter(pk=score.pk, appel_ia__isnull=True).update(
                appel_ia_id=score.appel_ia_id, modele=score.modele
            )
        _journaliser(score, statut="abandonnee", motif="close_pendant_execution")
        return None
    _journaliser(score)
    return score


def _vider(score: Score) -> None:
    """Aucun résultat partiel n'est conservé (l'appel IA éventuel reste rattaché)."""
    score.note_globale = score.note_retenue = None
    score.couverture = score.couverture_retenue = None
    score.nb_extraits_ecartes = 0


def _ligne(score: Score, c: CritereInterprete) -> ScoreCritere:
    premier = c.extraits[0] if c.extraits else None
    return ScoreCritere(
        score=score,
        critere=c.critere,
        etat_ia=c.etat,
        raison=c.raison[:200],
        niveau_ia=c.niveau if c.etat == calcul.EVALUE else None,
        note=c.note if c.etat == calcul.EVALUE else None,
        justification=c.justification,
        extraits=c.extraits,
        extrait=premier["citation"] if premier else "",
        piece_id=premier.get("piece_id") if premier else None,
        mentions=c.mentions,
        note_retenue=c.note if c.etat == calcul.EVALUE else None,
        etat_retenu=c.etat,
    )


def _lanceur_autorise(user) -> bool:
    return bool(user and user.is_active and user.has_role(*DIRECTION_ROLES))


def _noter(score: Score, client: AIClient | None) -> list[CritereInterprete]:
    candidature = score.candidature
    grille = score.grille
    if not _lanceur_autorise(score.auteur):
        raise _Arret(Statut.ECHEC, "lanceur_non_autorise")
    if candidature.poste_concours.concours.statut == Concours.Statut.TERMINE:
        raise _Arret(Statut.ECHEC, "concours_termine")
    if not candidature_notable(candidature).ok:
        # Règle 23 revérifiée à l'exécution (décision, retrait, grille désactivée…).
        raise _Arret(Statut.ECHEC, "non_notable")
    criteres = list(grille.criteres.order_by("ordre", "id"))
    if conformite.criteres_non_conformes(grille):
        raise _Arret(Statut.ECHEC, "grille_non_conforme")
    dossier = preparer_dossier(candidature)
    score.empreinte_dossier = dossier.empreinte
    score.documents = dossier.description()
    mentions = []
    if dossier.partielle:
        mentions.append("lecture_partielle")
    utiles = dossier.sources() & {s for c in criteres for s in (c.sources_attendues or [])}
    if not utiles:
        # Aucune source exploitable (règle 35) : aucun appel IA, notation sans note.
        score.mentions = [*mentions, "aucune_source"]
        score.statut = Statut.TERMINEE
        _calculer(score, interpretes := criteres_sans_source(criteres))
        return interpretes
    if dossier.taille > texte_max():
        raise _Arret(Statut.ECHEC, "dossier_trop_volumineux")  # jamais tronqué
    suspect = any(contenu_suspect(d.texte) for d in dossier.documents) or contenu_suspect(
        dossier.declarees
    )
    if suspect:
        mentions.append("contenu_suspect")
    client = client or get_client()
    p = prompt()
    candidat = candidature.candidat
    noms, valeurs = noms_connus_candidat(candidat)
    noms.append(candidat.nom_affiche)
    score.modele = client.model
    try:
        reponse, appel = client.structured(
            task=TACHE_IA,
            prompt=p,
            user_text=consigne(
                poste_envoye(candidature.poste_concours),
                criteres_envoyes(criteres, candidature.poste_concours.concours),
                dossier,
            ),
            schema=ScoreGrille,
            known_names=noms,
            known_values=valeurs,
            candidature_id=candidature.pk,
        )
    except AIError as exc:
        score.appel_ia = exc.appel
        if exc.appel is not None:  # KAN-21 : modèle qui a refusé en dernier (repli)
            score.modele = exc.appel.modele
        raise _Arret(Statut.ECHEC, exc.code) from exc
    score.appel_ia = appel
    score.modele = appel.modele
    score.prompt_version = p.version
    score.mentions = mentions
    if termes_interdits(textes_reponse(reponse), valeurs_candidat(candidat)):
        # Toute la notation est écartée (Q18) ; l'appel IA reste tracé pour l'enquête.
        raise _Arret(Statut.ECARTEE, "controle_conformite")
    interpretes, ecartes = interpreter(reponse, criteres, dossier, suspect=suspect)
    score.nb_extraits_ecartes = ecartes
    score.statut = Statut.TERMINEE
    _calculer(score, interpretes)
    return interpretes


def _calculer(score: Score, interpretes: list[CritereInterprete]) -> None:
    res = calcul.calculer(
        [
            calcul.NoteCritere(
                c.critere.code, c.etat, c.note, c.critere.bareme_max, c.critere.ponderation
            )
            for c in interpretes
        ]
    )
    score.note_globale = score.note_retenue = res.note
    score.couverture = score.couverture_retenue = res.couverture


def _journaliser(score: Score, *, statut: str = "", motif: str = "") -> None:
    """Entrée ``ai_call`` au nom du lanceur (CA43), sans donnée nominative."""
    user = score.auteur
    duree = score.appel_ia.duree_ms if score.appel_ia_id and score.appel_ia else None
    log(
        AuditAction.AI_CALL,
        actor=user,
        actor_repr=f"{user.email} via notation sur grille" if user else "système",
        obj=score,
        object_repr=str(score),
        metadata={
            "operation": "score_grille",
            "score_id": score.pk,
            "appel_ia_id": score.appel_ia_id,
            "candidature_id": score.candidature_id,
            "grille_id": score.grille_id,
            "version": score.grille.version,
            "modele": score.modele,
            "prompt": PROMPT_NOM,
            "prompt_version": score.prompt_version,
            "lexiques_version": score.lexiques_version,
            "conformite_version": score.conformite_version,
            "calcul_version": score.calcul_version,
            "statut": statut or score.statut,
            "motif": motif or score.motif_echec,
            "duree_ms": duree,
            "nb_extraits_ecartes": score.nb_extraits_ecartes,
            **({"lot_id": str(score.lot_id)} if score.lot_id else {}),
        },
    )


# --------------------------------------------------------------------------------------
# Corrections humaines (règles 38 à 42)
# --------------------------------------------------------------------------------------

_CENTIEME = Decimal("0.01")


def lire_note(texte, bareme: Decimal) -> Decimal:
    """Note saisie : 0 à barème, 2 décimales au plus (virgule ou point)."""
    brut = str(texte or "").strip().replace(",", ".").replace(" ", "")
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,2})?", brut):
        raise CorrectionRefusee(
            "note_invalide",
            _("Saisissez une note entre 0 et %(max)s, avec 2 décimales au plus.")
            % {"max": _fmt(bareme)},
        )
    try:
        note = Decimal(brut)
    except InvalidOperation as exc:  # pragma: no cover — exclu par l'expression
        raise CorrectionRefusee("note_invalide", _("Note invalide.")) from exc
    if note < 0 or note > bareme:
        raise CorrectionRefusee(
            "note_invalide",
            _("Saisissez une note entre 0 et %(max)s, avec 2 décimales au plus.")
            % {"max": _fmt(bareme)},
        )
    return note.quantize(_CENTIEME)


def _fmt(valeur) -> str:
    if valeur is None:
        return "—"
    texte = f"{Decimal(valeur):f}"
    if "." in texte:
        texte = texte.rstrip("0").rstrip(".")
    return texte.replace(".", ",")


def lire_motif(motif) -> str:
    motif = (motif or "").strip()
    if not MOTIF_MIN <= len(motif) <= MOTIF_MAX:
        raise CorrectionRefusee(
            "motif_invalide",
            _("Le motif est obligatoire (%(min)d à %(max)d caractères).")
            % {"min": MOTIF_MIN, "max": MOTIF_MAX},
        )
    return motif


def recalculer_retenues(score: Score, lignes: Sequence[ScoreCritere]) -> calcul.ResultatNote:
    return calcul.calculer(
        [
            calcul.NoteCritere(
                ligne.critere.code,
                ligne.etat_retenu,
                ligne.note_retenue,
                ligne.critere.bareme_max,
                ligne.critere.ponderation,
            )
            for ligne in lignes
        ]
    )


def corriger(
    score: Score,
    code_critere: str,
    user,
    *,
    note=None,
    non_evaluable: bool = False,
    motif: str = "",
    derniere_correction: int | None,
    request=None,
) -> CorrectionNote:
    """Correction d'une note de critère du score courant (règle 38). ``derniere_correction`` :
    identifiant de la dernière correction connue du critère (``0`` : aucune) — contrôle de
    concurrence (règle 41)."""
    with transaction.atomic():
        score = (
            Score.objects.select_for_update(of=("self",))
            .select_related("candidature__poste_concours__concours", "grille")
            .get(pk=score.pk)
        )
        candidature = score.candidature
        if candidature.poste_concours.concours.statut == Concours.Statut.TERMINE:
            raise CorrectionRefusee(
                "concours_termine", MOTIFS_NON_NOTABLE["concours_termine"], status=409
            )
        courant = score_courant(candidature.pk)
        if courant is None or courant.pk != score.pk:
            raise CorrectionRefusee(
                "score_non_courant",
                _(
                    "Seule la notation courante (terminée) peut être corrigée : une notation "
                    "antérieure, échouée ou écartée ne se corrige pas."
                ),
            )
        lignes = list(
            ScoreCritere.objects.filter(score=score)
            .select_related("critere")
            .order_by("critere__ordre", "critere__id")
        )
        ligne = next((x for x in lignes if x.critere.code == code_critere), None)
        if ligne is None:
            raise CorrectionRefusee("critere_inconnu", _("Critère inconnu pour cette notation."))
        motif = lire_motif(motif)
        if non_evaluable:
            etat_apres, note_apres = EtatNote.NON_EVALUABLE, None
        else:
            etat_apres, note_apres = EtatNote.EVALUE, lire_note(note, ligne.critere.bareme_max)
        precedente = (
            CorrectionNote.objects.filter(score_critere=ligne)
            .order_by("-created_at", "-id")
            .values_list("pk", flat=True)
            .first()
        ) or 0
        if derniere_correction is None or derniere_correction != precedente:
            raise CorrectionRefusee(
                "concurrence",
                _("Une autre correction a été enregistrée entre-temps : vérifiez la note à jour."),
                status=409,
            )
        if ligne.etat_retenu == etat_apres and (
            etat_apres != EtatNote.EVALUE or ligne.note_retenue == note_apres
        ):
            raise CorrectionRefusee("aucune_modification", _("Aucune modification."))
        avant = {
            "critere": ligne.critere.code,
            "etat_retenu": ligne.etat_retenu,
            "note_retenue": _str(ligne.note_retenue),
            "note_retenue_globale": _str(score.note_retenue),
            "couverture_retenue": score.couverture_retenue,
        }
        correction = CorrectionNote.objects.create(
            score_critere=ligne,
            auteur=user,
            note_avant=ligne.note_retenue,
            etat_avant=ligne.etat_retenu,
            note_apres=note_apres,
            etat_apres=etat_apres,
            motif=motif,
        )
        ligne.note_retenue, ligne.etat_retenu = note_apres, etat_apres
        ScoreCritere.objects.filter(pk=ligne.pk).update(
            note_retenue=note_apres, etat_retenu=etat_apres
        )
        res = recalculer_retenues(score, lignes)
        corriges = set(
            CorrectionNote.objects.filter(score_critere__score=score).values_list(
                "score_critere_id", flat=True
            )
        )
        Score.objects.filter(pk=score.pk).update(
            note_retenue=res.note,
            couverture_retenue=res.couverture,
            nb_corrections=len(corriges),
        )
        score.note_retenue, score.couverture_retenue = res.note, res.couverture
        score.nb_corrections = len(corriges)
        log(
            AuditAction.UPDATE,
            actor=user,
            obj=score,
            request=request,
            object_repr=str(score),
            before=avant,
            after={
                "critere": ligne.critere.code,
                "etat_retenu": etat_apres,
                "note_retenue": _str(note_apres),
                "note_retenue_globale": _str(res.note),
                "couverture_retenue": res.couverture,
                "motif": motif,
            },
            metadata={
                "operation": "correction_note",
                "candidature_id": candidature.pk,
                "score_id": score.pk,
                "correction_id": correction.pk,
                "critere": ligne.critere.code,
                "grille_id": score.grille_id,
                "version": score.grille.version,
            },
        )
    return correction


def _str(valeur) -> str | None:
    return None if valeur is None else format(Decimal(valeur), "f")


def purger_notations(candidature_id: int) -> None:
    """Purge des données personnelles (KAN-31) : corrections, notes et notations de la
    candidature, dans l'ordre inverse de la chaîne ``PROTECT``. Seul point de suppression."""
    with transaction.atomic():
        CorrectionNote.objects.filter(score_critere__score__candidature_id=candidature_id)._purger()
        ScoreCritere.objects.filter(score__candidature_id=candidature_id).delete()
        Score.objects.filter(candidature_id=candidature_id).delete()

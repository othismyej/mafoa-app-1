"""Droits des personnes : accès et suppression (loi 09-08, KAN-22, règles 21 à 28).

Réservé au rôle ``admin`` (contrôle dans les vues). Aucune donnée personnelle n'est inscrite au
journal : identifiants internes, compteurs et motifs dont le nom, les coordonnées et la CIN
du candidat sont masqués.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.forms.models import model_to_dict
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from ai.models import AppelIA
from apps.adequation.models import AnalyseAdequation
from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.documents.models import Extraction
from apps.evaluation.models import (
    Anomalie,
    CorrectionNote,
    Decision,
    Score,
    ScoreCritere,
    VerificationEligibilite,
)
from apps.langue import en_langue_de_stockage
from apps.recruitment.models import Candidat, Candidature, DetailsSpontanee, Piece
from apps.recruitment.normalization import (
    normalize_cin,
    normalize_email,
    normalize_name,
    normalize_phone,
)

from . import conservation
from .masquage import masquer_motif
from .models import ExclusionSynchronisation
from .purge import supprimer_dossiers
from .verrous import verrouiller_sync_suppression

#: Taille minimale d'une recherche et nombre maximal de résultats.
RECHERCHE_MIN = 2
RESULTATS_MAX = 50
MOTIF_MIN = 10
MOTIF_MAX = 1000
MOTIF_FORCAGE_MIN = 30
VERSION_EXPORT = "1"

# Motifs de refus d'une suppression (règle 26).
RECOURS = "delai_recours"
CONCOURS_EN_COURS = "concours_en_cours"
OFFRE_EN_COURS = "offre_en_cours"
TRAITEMENT_EN_COURS = "traitement_en_cours"

LIBELLES_BLOCAGES = {
    RECOURS: gettext_lazy("un concours concerné est encore dans le délai de recours"),
    CONCOURS_EN_COURS: gettext_lazy(
        "un concours concerné n’est pas marqué « Terminé » (décisions en cours)"
    ),
    OFFRE_EN_COURS: gettext_lazy(
        "une offre d’emploi concernée est encore ouverte (décision en cours)"
    ),
    TRAITEMENT_EN_COURS: gettext_lazy("une lecture, une notation ou une analyse IA est en cours"),
}
#: Blocages qu'un forçage motivé peut lever (une tâche IA en cours ne se force pas).
BLOCAGES_FORCABLES = frozenset({RECOURS, CONCOURS_EN_COURS, OFFRE_EN_COURS})


class SuppressionRefusee(Exception):
    def __init__(self, message: str, blocages: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.blocages = blocages or []


def rechercher_candidats(q: str) -> list[Candidat]:
    """Recherche par nom (sans accents ni casse), email, téléphone ou CIN exacts."""
    q = (q or "").strip()
    if len(q) < RECHERCHE_MIN:
        return []
    filtre = Q(pk__in=[])
    nom = normalize_name(q)
    if nom:
        filtre |= Q(nom_normalise__contains=nom)
    for champ, valeur in (
        ("email_normalise", normalize_email(q)),
        ("telephone_normalise", normalize_phone(q)),
        ("cin_normalise", normalize_cin(q)),
    ):
        if valeur:
            filtre |= Q(**{champ: valeur})
    if q.isdigit():
        filtre |= Q(pk=int(q))
    return list(Candidat.objects.filter(filtre).order_by("nom_normalise", "pk")[:RESULTATS_MAX])


# --------------------------------------------------------------------------------------
# Droit d'accès : export de toutes les données détenues
# --------------------------------------------------------------------------------------

_EXCLUS = {"candidat", "candidature", "piece", "score", "score_critere"}


def _ligne(instance, *, exclure: set[str] | None = None) -> dict:
    data = model_to_dict(instance, exclude=sorted(exclure or set()))
    data["id"] = instance.pk
    for f in instance._meta.concrete_fields:
        # ``model_to_dict`` ignore les champs non modifiables (dates automatiques, clés).
        if f.name not in data and f.name not in (exclure or set()):
            data[f.name] = getattr(instance, f.attname)
    return data


def _role(user) -> str:
    if user is None:
        return "système"
    return f"Mafoa ({user.get_role_display()})"


# KAN-50 : document remis au candidat, toujours en français (libellés de choix compris).
@en_langue_de_stockage
def exporter_donnees(candidat: Candidat) -> dict:
    """Toutes les données détenues par l'application sur un candidat (règle 23)."""
    candidatures = list(
        Candidature.objects.filter(candidat=candidat)
        .select_related("poste_concours__concours", "offre")
        .order_by("date_candidature", "pk")
    )
    ids = [c.pk for c in candidatures]
    pieces = list(Piece.objects.filter(candidature_id__in=ids).order_by("pk"))
    piece_ids = [p.pk for p in pieces]
    dossiers = []
    for c in candidatures:
        ligne = _ligne(c, exclure={"candidat"})
        ligne["cible"] = c.cible_libelle
        details = DetailsSpontanee.objects.filter(candidature=c).first()
        ligne["souhaits_spontanee"] = _ligne(details, exclure={"candidature"}) if details else None
        ligne["pieces"] = [
            {
                **_ligne(p, exclure={"candidature"}),
                "extractions": [
                    _ligne(e, exclure={"piece", "declenchee_par", "appel_ia"})
                    for e in Extraction.objects.filter(piece=p).order_by("pk")
                ],
            }
            for p in pieces
            if p.candidature_id == c.pk
        ]
        ligne["verifications_eligibilite"] = [
            _ligne(v, exclure={"candidature"})
            for v in VerificationEligibilite.objects.filter(candidature=c).order_by("pk")
        ]
        ligne["notations"] = [
            {
                **_ligne(s, exclure={"candidature", "auteur", "appel_ia", "grille"}),
                "grille": str(s.grille),
                "notes": [
                    {
                        **_ligne(n, exclure={"score", "critere", "piece"}),
                        "critere": n.critere.libelle,
                        "corrections": [
                            {
                                **_ligne(k, exclure={"score_critere", "auteur"}),
                                "auteur": _role(k.auteur),
                            }
                            for k in CorrectionNote.objects.filter(score_critere=n).order_by("pk")
                        ],
                    }
                    for n in ScoreCritere.objects.filter(score=s).select_related("critere")
                ],
            }
            for s in Score.objects.filter(candidature=c).select_related("grille").order_by("pk")
        ]
        ligne["analyses_adequation"] = [
            _ligne(a, exclure={"candidature", "lance_par", "appel_ia", "extraction", "cv_piece"})
            for a in AnalyseAdequation.objects.filter(candidature=c).order_by("pk")
        ]
        ligne["anomalies"] = [
            _ligne(a, exclure={"candidature", "candidature_liee", "resolue_par", "piece"})
            for a in Anomalie.objects.filter(candidature=c).order_by("pk")
        ]
        ligne["decisions"] = [
            {**_ligne(d, exclure={"candidature", "auteur"}), "auteur": _role(d.auteur)}
            for d in Decision.objects.filter(candidature=c).select_related("auteur").order_by("pk")
        ]
        dossiers.append(ligne)
    appels = [
        {
            "id": a.pk,
            "date": a.created_at,
            "tache": a.tache,
            "modele": a.modele,
            "prompt": f"{a.prompt_nom} v{a.prompt_version}",
            "entree_pseudonymisee": a.pseudonymise,
            "texte_envoye": (a.entree or {}).get("user"),
            "sortie": a.sortie,
            "statut": a.statut,
            "candidature_id": a.candidature_id,
            "piece_id": a.piece_id,
        }
        for a in AppelIA.objects.filter(Q(candidature_id__in=ids) | Q(piece_id__in=piece_ids))
        .distinct()
        .order_by("pk")
    ]
    consultations = [
        {
            "date": e.timestamp,
            "action": e.get_action_display(),
            "vue": (e.metadata or {}).get("vue", ""),
            "objet": e.object_repr if e.content_type_id else "",
            "par": _role(e.actor),
        }
        for e in _entrees_journal(candidat.pk, ids, piece_ids)
        .select_related("actor")
        .order_by("timestamp", "pk")
    ]
    identite = _ligne(candidat)
    return {
        "format": "mafoa-droit-acces",
        "version": VERSION_EXPORT,
        "genere_le": timezone.now(),
        "responsable": "Mafoa Management",
        "candidat": identite,
        "candidatures": dossiers,
        "appels_ia": appels,
        "consultations_et_actions": consultations,
        "remarques": [
            "Les fichiers des pièces sont conservés sur le site de Mafoa Management (stockage "
            "DigitalOcean Spaces) ; l’application n’en détient que la référence et l’empreinte.",
            "Les auteurs des décisions et consultations sont indiqués par leur rôle chez Mafoa.",
        ],
    }


def _entrees_journal(candidat_id: int, candidature_ids, piece_ids):
    from apps.audit.anonymisation import entrees_du_dossier

    return entrees_du_dossier([candidat_id], candidature_ids, piece_ids)


def export_json(donnees: dict) -> str:
    import json

    return json.dumps(donnees, cls=DjangoJSONEncoder, ensure_ascii=False, indent=2)


def compter_export(donnees: dict) -> dict:
    """Compteurs de l'export, pour le journal (aucune donnée personnelle)."""
    cands = donnees["candidatures"]
    return {
        "candidatures": len(cands),
        "pieces": sum(len(c["pieces"]) for c in cands),
        "decisions": sum(len(c["decisions"]) for c in cands),
        "notations": sum(len(c["notations"]) for c in cands),
        "anomalies": sum(len(c["anomalies"]) for c in cands),
        "appels_ia": len(donnees["appels_ia"]),
        "consultations": len(donnees["consultations_et_actions"]),
    }


def journaliser_acces(candidat: Candidat, donnees: dict, *, acteur, request=None) -> None:
    log(
        AuditAction.DROIT_ACCES,
        actor=acteur,
        obj=candidat,
        request=request,
        object_repr=f"Candidat #{candidat.pk}",
        metadata={
            "operation": "droit_acces",
            "candidat_id": candidat.pk,
            "format": "json",
            "version": VERSION_EXPORT,
            **compter_export(donnees),
        },
    )


# --------------------------------------------------------------------------------------
# Droit de suppression
# --------------------------------------------------------------------------------------


@dataclass
class Blocage:
    code: str
    candidature_id: int

    @property
    def libelle(self) -> str:
        return LIBELLES_BLOCAGES[self.code]


def blocages_suppression(candidat: Candidat, reference: datetime | None = None) -> list[Blocage]:
    """Raisons de refuser la suppression immédiate (règle 26)."""
    from apps.recruitment.models import Concours, OffreEmploi

    reference = reference or timezone.now()
    candidatures = list(
        Candidature.objects.filter(candidat=candidat)
        .select_related("poste_concours__concours", "offre")
        .order_by("pk")
    )
    en_cours = conservation.traitements_en_cours(c.pk for c in candidatures)
    blocages = []
    for c in candidatures:
        if c.pk in en_cours:
            blocages.append(Blocage(TRAITEMENT_EN_COURS, c.pk))
        if c.type == Candidature.Type.CONCOURS:
            if conservation.en_delai_recours(c, reference):
                blocages.append(Blocage(RECOURS, c.pk))
            if c.poste_concours.concours.statut != Concours.Statut.TERMINE:
                blocages.append(Blocage(CONCOURS_EN_COURS, c.pk))
        elif c.type == Candidature.Type.OFFRE and c.offre.statut == OffreEmploi.Statut.OUVERTE:
            blocages.append(Blocage(OFFRE_EN_COURS, c.pk))
    return blocages


@dataclass
class ResultatDroitSuppression:
    candidat_id: int
    compteurs: dict
    force: bool
    blocages: list[str]


def supprimer_candidat(
    candidat: Candidat,
    *,
    motif: str,
    acteur,
    forcer: bool = False,
    motif_forcage: str = "",
    request=None,
    reference: datetime | None = None,
) -> ResultatDroitSuppression:
    """Suppression immédiate d'un candidat et de toutes ses données (règles 25 à 28)."""
    motif = (motif or "").strip()
    motif_forcage = (motif_forcage or "").strip()
    if len(motif) < MOTIF_MIN:
        raise SuppressionRefusee(
            _("Le motif est obligatoire (%(n)s caractères minimum).") % {"n": MOTIF_MIN}
        )
    if len(motif) > MOTIF_MAX or len(motif_forcage) > MOTIF_MAX:
        raise SuppressionRefusee(
            _("Le motif ne doit pas dépasser %(n)s caractères.") % {"n": MOTIF_MAX}
        )
    with transaction.atomic():
        # Verrou commun avec la synchronisation et verrou de la ligne : les blocages sont
        # évalués sur les candidatures telles qu'elles seront supprimées (aucun import ne
        # peut s'intercaler entre le contrôle et la suppression).
        verrouiller_sync_suppression()
        candidat = Candidat.objects.select_for_update().get(pk=candidat.pk)
        blocages = blocages_suppression(candidat, reference)
        codes = sorted({b.code for b in blocages})
        if blocages:
            if not forcer:
                raise SuppressionRefusee(
                    _(
                        "Suppression refusée : %(blocages)s. Un administrateur peut la forcer "
                        "avec un motif renforcé."
                    )
                    % {"blocages": " ; ".join(str(LIBELLES_BLOCAGES[c]) for c in codes)},
                    codes,
                )
            non_forcables = [c for c in codes if c not in BLOCAGES_FORCABLES]
            if non_forcables:
                raise SuppressionRefusee(
                    _(
                        "Suppression impossible pour l’instant : %(blocages)s. Réessayez quand "
                        "le traitement sera terminé."
                    )
                    % {"blocages": " ; ".join(str(LIBELLES_BLOCAGES[c]) for c in non_forcables)},
                    codes,
                )
            if len(motif_forcage) < MOTIF_FORCAGE_MIN:
                raise SuppressionRefusee(
                    _(
                        "Le forçage exige un motif renforcé (%(n)s caractères minimum) : base "
                        "légale, demande reçue, accord du client concerné…"
                    )
                    % {"n": MOTIF_FORCAGE_MIN},
                    codes,
                )
        force = bool(blocages) and forcer
        candidat_id = candidat.pk
        motif_journal = masquer_motif(motif, candidat)
        forcage_journal = masquer_motif(motif_forcage, candidat) if force else ""
        resultat = supprimer_dossiers(
            [],
            [candidat_id],
            motif_exclusion=ExclusionSynchronisation.Motif.SUPPRESSION,
            toutes_candidatures=True,
        )
        metadata = {
            "operation": "droit_suppression",
            "candidat_id": candidat_id,
            "motif": motif_journal,
            "force": force,
            "blocages": codes,
            **resultat.metadata(),
        }
        if force:
            metadata["motif_forcage"] = forcage_journal
        log(
            AuditAction.DROIT_SUPPRESSION,
            actor=acteur,
            request=request,
            object_repr=f"Candidat #{candidat_id}",
            metadata=metadata,
        )
    return ResultatDroitSuppression(
        candidat_id=candidat_id, compteurs=resultat.metadata(), force=force, blocages=codes
    )

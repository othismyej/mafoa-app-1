"""Suppression des données personnelles d'un dossier (KAN-22 / KAN-31).

Point d'entrée unique de suppression, partagé par la purge automatique (durée de conservation)
et par le droit de suppression (à la demande). Ordre imposé par les ``PROTECT`` :

1. notations (``purger_notations`` de KAN-47 : corrections, notes, notations) ;
2. décisions humaines (``PROTECT``) ;
3. traces d'appels IA (entrée pseudonymisée et sortie), analyses d'adéquation, anomalies,
   vérifications d'éligibilité ;
4. extractions (texte extrait et données structurées), pièces (références seulement : les
   fichiers restent dans Spaces, en lecture seule, et ne sont jamais supprimés côté site) ;
5. souhaits d'une spontanée (dont le message libre, KAN-40 règle 11), candidatures ;
6. candidats sans plus aucune candidature ;
7. entrées de l'historique de l'administration Django de ces objets (libellés nominatifs).

Puis : identifiants du site ajoutés à la liste d'exclusion (HMAC seulement) et entrées du
journal d'audit liées au dossier anonymisées (KAN-31). Aucun compteur, aucune trace ne contient
de donnée personnelle.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ai.models import AppelIA
from apps.adequation.models import AnalyseAdequation
from apps.audit.anonymisation import anonymiser_entrees, entrees_du_dossier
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
from apps.evaluation.notation import purger_notations
from apps.recruitment.models import Candidat, Candidature, DetailsSpontanee, Piece

from . import conservation, exclusions
from .models import ExclusionSynchronisation

#: Libellés des compteurs (clé du rapport → libellé du modèle Django).
COMPTEURS = {
    "candidats": "recruitment.Candidat",
    "candidatures": "recruitment.Candidature",
    "details_spontanee": "recruitment.DetailsSpontanee",
    "pieces": "recruitment.Piece",
    "extractions": "documents.Extraction",
    "verifications_eligibilite": "evaluation.VerificationEligibilite",
    "scores": "evaluation.Score",
    "notes_criteres": "evaluation.ScoreCritere",
    "corrections_notes": "evaluation.CorrectionNote",
    "decisions": "evaluation.Decision",
    "anomalies": "evaluation.Anomalie",
    "analyses_adequation": "adequation.AnalyseAdequation",
    "appels_ia": "ai.AppelIA",
}


@dataclass
class ResultatSuppression:
    compteurs: Counter = field(default_factory=Counter)
    exclusions_ajoutees: int = 0
    entrees_journal_anonymisees: int = 0
    historique_admin_supprime: int = 0

    def metadata(self) -> dict:
        return {
            **{cle: self.compteurs.get(label, 0) for cle, label in COMPTEURS.items()},
            "exclusions_ajoutees": self.exclusions_ajoutees,
            "entrees_journal_anonymisees": self.entrees_journal_anonymisees,
            "historique_admin_supprime": self.historique_admin_supprime,
        }


def _supprimer(qs, resultat: ResultatSuppression) -> None:
    _total, detail = qs.delete()
    resultat.compteurs.update(detail)


def supprimer_dossiers(
    candidature_ids, candidat_ids, *, motif_exclusion: str
) -> ResultatSuppression:
    """Supprime les candidatures et les candidats donnés et tout ce qui s'y rattache.

    Les candidats ne sont supprimés que s'il ne leur reste aucune candidature. Transaction
    unique : tout ou rien."""
    resultat = ResultatSuppression()
    with transaction.atomic():
        candidatures = list(
            Candidature.objects.select_for_update()
            .filter(Q(pk__in=list(candidature_ids)) | Q(candidat_id__in=list(candidat_ids)))
            .order_by("pk")
        )
        ids = [c.pk for c in candidatures]
        piece_ids = list(Piece.objects.filter(candidature_id__in=ids).values_list("pk", flat=True))
        sources_candidatures = [c.source_id for c in candidatures if c.source_id]
        # Seuls les candidats demandés dont toutes les candidatures partent sont supprimés.
        candidats_vises = set(candidat_ids)
        restants = set(
            Candidature.objects.filter(candidat_id__in=candidats_vises)
            .exclude(pk__in=ids)
            .values_list("candidat_id", flat=True)
        )
        candidats = sorted(candidats_vises - restants)
        sources_candidats = list(
            Candidat.objects.filter(pk__in=candidats)
            .exclude(source_id="")
            .values_list("source_id", flat=True)
        )

        for cid in ids:
            before = Counter()
            before["evaluation.CorrectionNote"] = CorrectionNote.objects.filter(
                score_critere__score__candidature_id=cid
            ).count()
            before["evaluation.ScoreCritere"] = ScoreCritere.objects.filter(
                score__candidature_id=cid
            ).count()
            before["evaluation.Score"] = Score.objects.filter(candidature_id=cid).count()
            purger_notations(cid)
            resultat.compteurs.update(before)
        _supprimer(Decision.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(
            AppelIA.objects.filter(Q(candidature_id__in=ids) | Q(piece_id__in=piece_ids)),
            resultat,
        )
        _supprimer(AnalyseAdequation.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(Anomalie.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(VerificationEligibilite.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(Extraction.objects.filter(piece_id__in=piece_ids), resultat)
        _supprimer(Piece.objects.filter(pk__in=piece_ids), resultat)
        _supprimer(DetailsSpontanee.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(Candidature.objects.filter(pk__in=ids), resultat)
        _supprimer(Candidat.objects.filter(pk__in=candidats), resultat)

        resultat.historique_admin_supprime = _supprimer_historique_admin(candidats, ids, piece_ids)
        resultat.exclusions_ajoutees = exclusions.exclure(
            ExclusionSynchronisation.TypeObjet.CANDIDATURE, sources_candidatures, motif_exclusion
        ) + exclusions.exclure(
            ExclusionSynchronisation.TypeObjet.CANDIDAT, sources_candidats, motif_exclusion
        )
        rapport = anonymiser_entrees(entrees_du_dossier(candidats, ids, piece_ids))
        resultat.entrees_journal_anonymisees = rapport.anonymisees
    return resultat


def _supprimer_historique_admin(candidat_ids, candidature_ids, piece_ids) -> int:
    """Historique de l'administration Django (``LogEntry``) : son libellé est nominatif."""
    cts = ContentType.objects.get_for_models(Candidat, Candidature, Piece)
    objets = {Candidat: candidat_ids, Candidature: candidature_ids, Piece: piece_ids}
    filtre = Q(pk__in=[])
    for modele, ct in cts.items():
        if objets[modele]:
            filtre |= Q(content_type=ct, object_id__in=[str(i) for i in objets[modele]])
    nombre, _ = LogEntry.objects.filter(filtre).delete()
    return nombre


# --------------------------------------------------------------------------------------
# Purge automatique (durée de conservation)
# --------------------------------------------------------------------------------------


@dataclass
class RapportPurge:
    simulation: bool
    reference: datetime
    compteurs: dict = field(default_factory=dict)
    ignorees: dict = field(default_factory=dict)

    def metadata(self) -> dict:
        return {
            "simulation": self.simulation,
            "reference": self.reference.isoformat(),
            "conservation_jours": settings.CONSERVATION_CANDIDATS_JOURS,
            "delai_recours_jours": settings.DELAI_RECOURS_JOURS,
            **self.compteurs,
            "ignorees": self.ignorees,
        }


class _Simulation(Exception):
    """Annule la transaction d'une simulation."""


def purger_donnees_personnelles(
    *,
    simulation: bool = False,
    acteur=None,
    acteur_repr: str = "",
    reference: datetime | None = None,
    contexte: dict | None = None,
) -> RapportPurge:
    """Purge les dossiers dont la durée de conservation est dépassée (KAN-22).

    En simulation, la suppression est exécutée dans une transaction **annulée** : compteurs
    exacts, aucune écriture conservée, aucune entrée de journal."""
    reference = reference or timezone.now()
    rapport = RapportPurge(simulation=simulation, reference=reference)
    selection = conservation.selection_a_purger(reference)
    rapport.ignorees = selection.ignorees
    try:
        with transaction.atomic():
            resultat = supprimer_dossiers(
                selection.candidatures,
                selection.candidats,
                motif_exclusion=ExclusionSynchronisation.Motif.PURGE,
            )
            rapport.compteurs = resultat.metadata()
            if simulation:
                raise _Simulation
            log(
                AuditAction.PURGE,
                actor=acteur,
                actor_repr=acteur_repr or ("" if acteur else "purge automatique"),
                object_repr="Données personnelles des candidats",
                metadata={
                    "operation": "purge_conservation",
                    **rapport.metadata(),
                    **(contexte or {}),
                },
            )
    except _Simulation:
        pass
    return rapport

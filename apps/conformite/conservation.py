"""Durées de conservation des données des candidats (KAN-22, règles 1 à 8).

Calculs déterministes, sans écriture :

- **fin d'activité** d'une candidature : la plus récente des dates suivantes — dépôt, dernière
  décision humaine, clôture du poste de concours (date et heure limites, UTC+1) ou de l'offre
  (date limite, fin de journée), dernière mise à jour du profil à la source (spontanée) ;
- une candidature est **purgeable** quand ``fin d'activité + CONSERVATION_CANDIDATS_JOURS`` est
  dépassée et, pour un concours, quand le délai de recours (``DELAI_RECOURS_JOURS`` après la
  clôture) est écoulé ;
- sans date de clôture connue, un concours non terminé ou une offre encore ouverte sont
  considérés **en cours** : jamais purgés (on ne devine pas une date).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db.models import Max
from django.utils import timezone

from apps.recruitment.models import Candidature, Concours, OffreEmploi

#: Motifs pour lesquels une candidature ancienne n'est pas purgée (compteurs du rapport).
DATE_INCONNUE = "date_cloture_inconnue"
EN_TRAITEMENT = "traitement_en_cours"


def duree_conservation() -> timedelta:
    return timedelta(days=settings.CONSERVATION_CANDIDATS_JOURS)


def delai_recours() -> timedelta:
    return timedelta(days=settings.DELAI_RECOURS_JOURS)


def _fin_de_journee(jour) -> datetime:
    return timezone.make_aware(datetime.combine(jour, time(23, 59, 59)))


def cloture_cible(c: Candidature) -> tuple[bool, datetime | None]:
    """Clôture de la cible d'une candidature : ``(connue, date)``.

    ``(True, None)`` pour une spontanée (aucune cible) ; ``(False, None)`` quand la cible est
    encore en cours sans date de clôture."""
    if c.type == Candidature.Type.CONCOURS and c.poste_concours_id:
        poste = c.poste_concours
        cloture = poste.cloture_le
        if cloture is not None:
            return True, cloture
        if poste.concours.statut == Concours.Statut.TERMINE:
            return True, poste.concours.updated_at
        return False, None
    if c.type == Candidature.Type.OFFRE and c.offre_id:
        offre = c.offre
        if offre.date_limite is not None:
            return True, _fin_de_journee(offre.date_limite)
        if offre.statut != OffreEmploi.Statut.OUVERTE:
            return True, offre.updated_at
        return False, None
    return True, None


def fin_activite(c: Candidature, derniere_decision: datetime | None = None) -> datetime | None:
    """Date de dernière activité du dossier, ou ``None`` si la cible est encore en cours sans
    date de clôture (règle 3)."""
    connue, cloture = cloture_cible(c)
    if not connue:
        return None
    dates = [c.date_candidature]
    if cloture is not None:
        dates.append(cloture)
    if derniere_decision is not None:
        dates.append(derniere_decision)
    details = getattr(c, "details_spontanee", None) if c.est_spontanee else None
    if details is not None and details.mise_a_jour_source_le:
        dates.append(details.mise_a_jour_source_le)
    return max(dates)


def en_delai_recours(c: Candidature, reference: datetime) -> bool:
    """Candidature de concours dont la clôture du poste date de moins de ``DELAI_RECOURS_JOURS``
    (ou dont le poste n'est pas encore clos)."""
    if c.type != Candidature.Type.CONCOURS or not c.poste_concours_id:
        return False
    connue, cloture = cloture_cible(c)
    if not connue or cloture is None:
        return True
    return reference < cloture + delai_recours()


def traitements_en_cours(candidature_ids) -> set[int]:
    """Candidatures dont une lecture, une notation ou une analyse IA est en file ou en cours."""
    from apps.adequation.models import AnalyseAdequation
    from apps.documents.models import Extraction
    from apps.evaluation.models import Score

    ids = list(candidature_ids)
    actifs = set(
        Score.objects.filter(candidature_id__in=ids, statut__in=Score.STATUTS_ACTIFS).values_list(
            "candidature_id", flat=True
        )
    )
    actifs |= set(
        AnalyseAdequation.objects.filter(
            candidature_id__in=ids, statut__in=AnalyseAdequation.STATUTS_ACTIFS
        ).values_list("candidature_id", flat=True)
    )
    actifs |= set(
        Extraction.objects.filter(
            piece__candidature_id__in=ids, statut__in=Extraction.STATUTS_OUVERTS
        ).values_list("piece__candidature_id", flat=True)
    )
    return actifs


@dataclass
class Selection:
    """Candidatures et candidats à purger à une date de référence."""

    candidatures: list[int]
    candidats: list[int]
    ignorees: dict[str, int]


def selection_a_purger(reference: datetime | None = None) -> Selection:
    """Candidatures purgeables et candidats sans plus aucune candidature (règles 1 à 8).

    Un candidat est supprimé quand toutes ses candidatures sont purgées ; un candidat sans
    aucune candidature l'est quand son import date de plus que la durée de conservation."""
    from apps.evaluation.models import Decision
    from apps.recruitment.models import Candidat

    reference = reference or timezone.now()
    duree = duree_conservation()
    limite = reference - duree
    # Condition nécessaire : la fin d'activité n'est jamais antérieure au dépôt.
    anciennes = list(
        Candidature.objects.filter(date_candidature__lt=limite)
        .select_related("poste_concours__concours", "offre", "details_spontanee")
        .order_by("pk")
    )
    decisions = dict(
        Decision.objects.filter(candidature__in=anciennes)
        .values("candidature_id")
        .annotate(d=Max("created_at"))
        .values_list("candidature_id", "d")
    )
    en_cours = traitements_en_cours(c.pk for c in anciennes)
    ignorees = {DATE_INCONNUE: 0, EN_TRAITEMENT: 0}
    retenues: list[Candidature] = []
    for c in anciennes:
        fin = fin_activite(c, decisions.get(c.pk))
        if fin is None:
            ignorees[DATE_INCONNUE] += 1
            continue
        if fin + duree >= reference or en_delai_recours(c, reference):
            continue
        if c.pk in en_cours:
            ignorees[EN_TRAITEMENT] += 1
            continue
        retenues.append(c)
    ids = {c.pk for c in retenues}
    candidats_touches = {c.candidat_id for c in retenues}
    restantes = set(
        Candidature.objects.filter(candidat_id__in=candidats_touches)
        .exclude(pk__in=ids)
        .values_list("candidat_id", flat=True)
    )
    candidats = candidats_touches - restantes
    # Candidats sans aucune candidature (comptes importés du site sans dépôt).
    candidats |= set(
        Candidat.objects.filter(candidatures__isnull=True, created_at__lt=limite).values_list(
            "pk", flat=True
        )
    )
    return Selection(candidatures=sorted(ids), candidats=sorted(candidats), ignorees=ignorees)

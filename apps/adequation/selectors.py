"""Colonne « Adéquation » de la liste des candidatures d'une offre (KAN-43, règle 34).

Score de la dernière analyse close, calculé en base (tri et affichage en nombre de requêtes
constant) ; « en cours » si une analyse est active.
"""

from __future__ import annotations

from django.db.models import Case, Exists, F, IntegerField, OuterRef, QuerySet, Subquery, When

from .models import AnalyseAdequation


def annoter_adequation(queryset: QuerySet) -> QuerySet:
    actives = AnalyseAdequation.objects.filter(
        candidature=OuterRef("pk"), statut__in=AnalyseAdequation.STATUTS_ACTIFS
    )
    closes = (
        AnalyseAdequation.objects.filter(candidature=OuterRef("pk"))
        .exclude(statut__in=AnalyseAdequation.STATUTS_ACTIFS)
        .order_by("-created_at", "-id")
    )
    return queryset.annotate(
        adequation_active=Exists(actives),
        adequation_id=Subquery(closes.values("pk")[:1]),
        adequation_statut=Subquery(closes.values("statut")[:1]),
        adequation_score_brut=Subquery(closes.values("score_global")[:1]),
    ).annotate(
        # Une analyse en échec ou écartée n'a pas de score (jamais utilisé pour le tri).
        adequation_score=Case(
            When(
                adequation_statut=AnalyseAdequation.Statut.TERMINEE, then=F("adequation_score_brut")
            ),
            default=None,
            output_field=IntegerField(),
        )
    )

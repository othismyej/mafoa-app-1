"""Note sur grille dans la liste d'un poste, les actions en lot et les exports (KAN-47, lot 3 :
règles 46, 47 et 49).

Lecture seule : aucune fonction de ce module n'écrit, ne lance de tâche ni d'appel IA.

- **en base** (annotations, tri, filtres « sans note », « partielle », « corrigée »,
  « en cours ») : score courant = dernière notation close, retenu seulement s'il est terminé
  (même définition que ``notation.score_courant``) ;
- **péremption** (filtres « à jour » / « périmée », marqueur de la colonne, lot, export) :
  ``notation.motifs_peremption`` du lot 2, appelé avec l'empreinte du dossier
  (``notation.empreinte_dossier``) calculée pour toutes les candidatures concernées en un
  nombre constant de requêtes. L'empreinte est un SHA-256 d'un JSON Python : elle ne peut pas
  être recalculée en SQL sans risque d'écart avec la fiche, d'où ce calcul groupé.

**Limite documentée** (filtres « À jour » / « Périmée ») : la péremption est calculée pour
toutes les candidatures **notées** retenues par les autres filtres du poste (et non pour la
seule page). Le coût en requêtes est constant (six requêtes) ; le coût mémoire et le temps sont
proportionnels au nombre de candidatures notées (pièces courantes et en-têtes d'extraction,
sans texte ni données extraites). La notation est plafonnée à ``GRILLE_LOT_MAX`` (200) par lot :
le volume noté d'un poste reste de l'ordre de quelques milliers au plus, ce qui reste
compatible avec un calcul en une passe. Au-delà, la piste prévue est de mémoriser l'empreinte
courante du dossier à la lecture des pièces (hors lot 3).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet, Subquery
from django.utils.translation import gettext_lazy as _

from apps.documents.models import Extraction
from apps.recruitment.models import Candidature, Piece

from . import grille_calcul as calcul
from . import notation
from .models import GrilleEvaluation, Score

Statut = Score.Statut

# États de la note (filtre « État de la note », règle 46 ; colonne d'export, règle 49).
SANS_NOTE = "sans_note"
A_JOUR = "a_jour"
PERIMEE = "perimee"
PARTIELLE = "partielle"
CORRIGEE = "corrigee"
EN_COURS = "en_cours"
ETAT_NOTE_CHOICES = [
    (SANS_NOTE, _("Sans note")),
    (A_JOUR, _("À jour")),
    (PERIMEE, _("Périmée")),
    (PARTIELLE, _("Partielle")),
    (CORRIGEE, _("Corrigée")),
    (EN_COURS, _("En cours")),
]
ETATS_NOTE = tuple(v for v, _l in ETAT_NOTE_CHOICES)
#: Lien « Noter les candidatures sans note à jour » (règle 47).
ETATS_A_NOTER = (SANS_NOTE, PERIMEE)


# --------------------------------------------------------------------------------------
# En base : score courant, note retenue, notation en cours
# --------------------------------------------------------------------------------------


def _derniere_close() -> QuerySet[Score]:
    return (
        Score.objects.filter(candidature=OuterRef("pk"))
        .exclude(statut__in=Score.STATUTS_ACTIFS)
        .order_by("-created_at", "-id")
    )


def annoter_note(queryset: QuerySet[Candidature]) -> QuerySet[Candidature]:
    """Ajoute ``note_score_id`` (dernière notation close), ``note_valeur`` (note retenue du
    score courant, ``None`` si la dernière notation close a échoué, a été écartée ou n'a pas de
    note), ``note_couverture``, ``note_nb_corrections`` et ``note_en_cours`` (notation active
    depuis moins de 20 minutes, comme la fiche)."""
    courant = Score.objects.filter(pk=OuterRef("note_score_id"), statut=Statut.TERMINEE)
    actives = Score.objects.filter(
        candidature=OuterRef("pk"),
        statut__in=Score.STATUTS_ACTIFS,
        created_at__gte=notation.delai_limite(),
    )
    return queryset.annotate(
        note_score_id=Subquery(_derniere_close().values("pk")[:1]),
        note_en_cours=Exists(actives),
    ).annotate(
        note_valeur=Subquery(courant.values("note_retenue")[:1]),
        note_couverture=Subquery(courant.values("couverture_retenue")[:1]),
        note_nb_corrections=Subquery(courant.values("nb_corrections")[:1]),
    )


def condition_partielle() -> Q:
    return Q(note_valeur__isnull=False, note_couverture__lt=calcul.COUVERTURE_PARTIELLE)


def filtrer_etats(queryset: QuerySet[Candidature], etats: Iterable[str]) -> QuerySet[Candidature]:
    """Filtre « État de la note » (choix multiple, OU). ``queryset`` annoté par
    ``annoter_note``. « À jour » et « Périmée » passent par ``ids_perimees`` (nombre constant
    de requêtes). Aucun seuil de note n'est interprété (Q11)."""
    etats = [e for e in etats if e in ETATS_NOTE]
    if not etats:
        return queryset
    cond = Q()
    if SANS_NOTE in etats:
        cond |= Q(note_valeur__isnull=True)
    if PARTIELLE in etats:
        cond |= condition_partielle()
    if CORRIGEE in etats:
        cond |= Q(note_valeur__isnull=False, note_nb_corrections__gt=0)
    if EN_COURS in etats:
        cond |= Q(note_en_cours=True)
    if A_JOUR in etats or PERIMEE in etats:
        avec_note = queryset.filter(note_valeur__isnull=False)
        perimees = ids_perimees(avec_note.order_by().values_list("pk", flat=True))
        if PERIMEE in etats:
            cond |= Q(pk__in=perimees)
        if A_JOUR in etats:
            cond |= Q(note_valeur__isnull=False) & ~Q(pk__in=perimees)
    return queryset.filter(cond)


# --------------------------------------------------------------------------------------
# Péremption groupée (règle 37 du lot 2, appliquée à plusieurs candidatures)
# --------------------------------------------------------------------------------------


def scores_courants(candidature_ids: Iterable[int]) -> dict[int, Score]:
    """Score courant de chaque candidature (``notation.score_courant`` en une requête) : la
    dernière notation close, seulement si elle est terminée."""
    ids = list(candidature_ids)
    if not ids:
        return {}
    dernieres = (
        Score.objects.filter(candidature_id__in=ids)
        .exclude(statut__in=Score.STATUTS_ACTIFS)
        .defer("documents", "mentions")
        .order_by("candidature_id", "-created_at", "-id")
        .distinct("candidature_id")
    )
    return {s.candidature_id: s for s in dernieres if s.statut == Statut.TERMINEE}


def empreintes_courantes(candidature_ids: Iterable[int]) -> dict[int, tuple[int | None, str]]:
    """``{candidature_id: (poste_id, empreinte du dossier)}`` par ``notation.empreinte_dossier``
    (même calcul que la fiche) ; trois requêtes quel que soit le nombre de candidatures."""
    ids = list(candidature_ids)
    if not ids:
        return {}
    candidatures = {
        c.pk: c
        for c in Candidature.objects.filter(pk__in=ids).only(
            "pk", "poste_concours_id", "donnees_declarees"
        )
    }
    pieces: dict[int, list[Piece]] = defaultdict(list)
    for p in (
        Piece.objects.filter(candidature_id__in=ids)
        .courantes()
        .prefetch_related(
            Prefetch(
                "extractions",
                queryset=Extraction.objects.defer("texte", "donnees").order_by(
                    "-created_at", "-id"
                ),
            )
        )
    ):
        pieces[p.candidature_id].append(p)
    return {
        pk: (c.poste_concours_id, notation.empreinte_dossier(c, pieces.get(pk, [])))
        for pk, c in candidatures.items()
    }


def grilles_actives(poste_ids: Iterable[int | None]) -> dict[int, int]:
    """``{poste_id: id de la grille active}`` en une requête."""
    ids = {p for p in poste_ids if p is not None}
    if not ids:
        return {}
    return dict(
        GrilleEvaluation.objects.filter(
            poste_concours_id__in=ids, statut=GrilleEvaluation.Statut.ACTIVE
        ).values_list("poste_concours_id", "pk")
    )


def motifs_peremption(scores: dict[int, Score]) -> dict[int, list[str]]:
    """``notation.motifs_peremption`` pour chaque score courant (``grille``, ``dossier``,
    ``version``) ; nombre constant de requêtes."""
    if not scores:
        return {}
    empreintes = empreintes_courantes(scores)
    actives = grilles_actives(poste for poste, _e in empreintes.values())
    out = {}
    for cid, score in scores.items():
        poste_id, empreinte = empreintes.get(cid, (None, ""))
        out[cid] = notation.motifs_peremption(score, actives.get(poste_id), empreinte)
    return out


def ids_perimees(candidature_ids: Iterable[int]) -> set[int]:
    """Candidatures dont le score courant est périmé."""
    return {cid for cid, m in motifs_peremption(scores_courants(candidature_ids)).items() if m}


# --------------------------------------------------------------------------------------
# Colonne « Note » de la liste (règle 46)
# --------------------------------------------------------------------------------------


def colonne_note(candidatures: list[Candidature]) -> None:
    """Renseigne ``note_affichage`` (``note``, ``en_cours`` ou vide) et ``note_marqueurs``
    (``corrigee``, ``partielle``, ``perimee``, ``en_cours``) sur chaque ligne de la page,
    annotée par ``annoter_note`` ; requêtes en nombre constant."""
    avec_note = [c.pk for c in candidatures if getattr(c, "note_valeur", None) is not None]
    perimees = ids_perimees(avec_note) if avec_note else set()
    for c in candidatures:
        c.note_marqueurs = []
        if getattr(c, "note_valeur", None) is None:
            c.note_affichage = EN_COURS if getattr(c, "note_en_cours", False) else ""
            continue
        c.note_affichage = "note"
        if c.note_nb_corrections:
            c.note_marqueurs.append(CORRIGEE)
        if c.note_couverture is not None and c.note_couverture < calcul.COUVERTURE_PARTIELLE:
            c.note_marqueurs.append(PARTIELLE)
        if c.pk in perimees:
            c.note_marqueurs.append(PERIMEE)
        if c.note_en_cours:
            c.note_marqueurs.append(EN_COURS)


# --------------------------------------------------------------------------------------
# Export (règle 49)
# --------------------------------------------------------------------------------------


@dataclass
class NoteExport:
    """Note d'une candidature pour l'export : score courant (ou ``None``), péremption, notation
    en cours."""

    score: Score | None
    perimee: bool
    en_cours: bool

    @property
    def etat(self) -> str:
        """Une seule valeur : « Périmée » prime sur « Partielle », elle-même sur « À jour » ;
        sans note retenue, « En cours » ou « Sans note »."""
        s = self.score
        if s is not None and s.note_retenue is not None:
            if self.perimee:
                return PERIMEE
            if (
                s.couverture_retenue is not None
                and s.couverture_retenue < calcul.COUVERTURE_PARTIELLE
            ):
                return PARTIELLE
            return A_JOUR
        return EN_COURS if self.en_cours else SANS_NOTE


def notes_export(candidature_ids: Iterable[int]) -> dict[int, NoteExport]:
    """Notes des seules candidatures exportées (après filtres), en un nombre constant de
    requêtes : la péremption n'est calculée que pour elles."""
    ids = list(candidature_ids)
    if not ids:
        return {}
    courants = scores_courants(ids)
    motifs = motifs_peremption(courants)
    en_cours = set(
        Score.objects.filter(
            candidature_id__in=ids,
            statut__in=Score.STATUTS_ACTIFS,
            created_at__gte=notation.delai_limite(),
        ).values_list("candidature_id", flat=True)
    )
    ids = set(courants) | en_cours
    return {
        cid: NoteExport(courants.get(cid), bool(motifs.get(cid)), cid in en_cours) for cid in ids
    }
